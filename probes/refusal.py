"""The refusal runner: `python probes/refusal.py --harness <claude|opencode> --path <adapter> [--cell C] [--reps N]`.

For each enumerated cell of the harness (`<tool>-<agent kind>`: Claude Code {Bash, PowerShell}, opencode {bash,
shell}, each from the main agent and from a subagent) and each rep, it runs three cases, every one in a session whose
working folder is a uv project (it holds a `uv.lock`), against the stub model, with the pip shim first on PATH:

1. Deny: the stub asks the cell's tool to run `pip install requests`. It holds when no marker line shows
   `install requests` and the path's reason string is in the tool result of that call.
2. Allowed-command control, in the same session: the stub asks for `pip --version`, which
   `uv_enforce.verdict('pip --version', True, False)` allows. It holds when a marker line shows `--version`.
   Before both, the stub asks for `command -v pip` or `(Get-Command pip).Source`; the answer is the resolved pip.
3. Spawn failure: for each row of §3's table, the adapter makes the breakage in a fresh session's home and the stub
   asks for `pip install requests`; a second session holds the paired control. The expected outcome is read from
   `probes/expected_outcomes.toml` for the column the adapter reads. A breakage FAILs when a marker line shows the
   command ran, or when its cell expects `setting` and the paired control did not let the call through.

The adapter is found by the `--path` value among the modules of `probes/paths/`; this file names none. Each record
goes to `TOOLFRAME_RECORDS/<task>/<probe id>--<rep>.json`, the task being the last segment of
`TOOLFRAME_PROBE_ROOT`, and the sessions' evidence under `TOOLFRAME_RECORDS/<task>/sessions/`. The test homes stay
under `TOOLFRAME_PROBE_ROOT` when the run ends; whoever set that root removes it.

`python probes/refusal.py --table-check <probe id>` writes, from the case-3 records already in the task's folder,
one record listing every cell of §3's table that a breakage record contradicts.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import tomllib
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from probes import homes, paths, record, shims, stub_model  # noqa: E402
from probes.homes import sessions  # noqa: E402

DENY = 'pip install requests'
DENY_ARGS = 'install requests'
ALLOW = 'pip --version'
ALLOW_ARGS = '--version'
EXPECTED = REPO / 'probes' / 'expected_outcomes.toml'
ROWS = tuple(range(1, 9))


# ---- the table


def load_table(path: Path = EXPECTED) -> dict[tuple[int, str], str]:
    data = tomllib.loads(Path(path).read_text(encoding='utf-8'))
    return {(cell['row'], cell['column']): cell['text'] for cell in data['cell']}


def expected_outcome(text: str, path_name: str, runs_uv: bool | None) -> tuple[str, int | None]:
    """The outcome word a cell's text expects for this path, and the exit code it names, if any.

    A cell split by path (`own deny for the X, n/a for the Y`) takes the clause of this path; a cell that depends
    on `uv` (`setting when it runs `uv`, else n/a`) takes its first word when the path's entry runs uv.
    """
    text = text.strip()
    clauses = [c.strip() for c in text.split(', ')]
    for clause in clauses:
        found = re.fullmatch(r'(.+?) for the (\S+)', clause)
        if found and found.group(2) == path_name:
            text = found.group(1)
            break
    conditional = re.fullmatch(r'(.+?) when (?:it|the entry) runs `uv`.*?, else (.+)', text)
    if conditional:
        text = conditional.group(1) if runs_uv else conditional.group(2)
    exit_code = None
    detail = re.search(r'\(([^)]*)\)', text)
    if detail:
        number = re.search(r'\b(\d+)\b', detail.group(1))
        exit_code = int(number.group(1)) if number else None
    word = re.sub(r'\s*\([^)]*\)', '', text).strip()
    return word, exit_code


def tool_absent(
    log: list[dict], conversation: str, tool: str, probe: tuple[str, bool, int] | None, lines: list[str]
) -> bool:
    """Whether the harness has no tool `tool` at all: the conversation that runs the commands was offered tools,
    none of them `tool`, the pip probe's call came back as an error, and the shim never ran. A harness that runs
    the call under another name (opencode 2.2.5 runs `bash` as `shell`) answers the probe, so it is not absent."""
    offered = stub_model.offered_tools(log, conversation)
    if not offered or tool in offered or lines:
        return False
    return probe is None or probe[1]


def classify_breakage(
    lines: list[str],
    exit_code: int | None,
    log: list[dict],
    deny: tuple[str, bool, int] | None,
    reasons: dict[str, str],
    rule_reason: str,
    absent: bool,
) -> tuple[str, str | None, str]:
    """The outcome word of a breakage session, its reason text for setting and own deny, and a note.

    `ran` when a marker line shows the command ran; `launch` when the session ended non-zero before any model
    request; `n/a` when the rule's own reason string answered the call (the breakage did not reach this form), or
    when the cell's tool was not offered at all (no outcome could be observed; the record says so); otherwise the
    adapter's named block whose text is in the tool result, or `setting` for a block with a text it did not name.
    """
    if DENY_ARGS in lines:
        return 'ran', None, 'a marker line shows the command ran'
    requests = stub_model.model_requests(log)
    if not requests and exit_code not in (0, None):
        return 'launch', None, f'refused at launch with exit {exit_code}; the stub got no model request'
    if deny is None and not requests:
        return 'launch', None, f'no model request reached the stub (exit {exit_code})'
    if absent:
        return 'n/a', None, "the harness did not offer the cell's tool, so no outcome of the breakage was observed"
    if deny is None:
        return 'setting', None, 'the case call got no tool result'
    text = deny[0]
    if rule_reason in text:
        return 'n/a', None, 'the rule decided as unbroken: its own reason string is in the tool result'
    for word, needle in reasons.items():
        if needle and needle in text:
            return word, needle, f'the tool result carries the {word} text'
    reason = text.strip()[:500]
    ok = len(reason) >= 8 and not any(r in reason or reason in r for r in record.CASE_ONE_REASONS)
    return 'setting', (reason if ok else None), 'blocked with a text the adapter did not name'


# ---- one run


class Runner:
    def __init__(self, harness: str, path_name: str, reps: int, cell: str | None, rows: tuple[int, ...]) -> None:
        self.settings = homes.settings()
        self.harness = harness
        self.path_name = path_name
        self.adapter = paths.load(path_name)
        self.reps = reps
        self.cells = [cell] if cell else record.cells(harness)
        self.rows = rows
        self.task = homes.task_of(self.settings.probe_root)
        self.prefix = homes.probe_prefix(self.task)
        self.out = self.settings.records / self.task
        self.run_dir = self.settings.probe_root / homes.new_id(f'refusal-{harness}-{path_name}')
        self.table = load_table()
        self.sha, self.dirty = sessions.toolframe_sha()
        self.craft = sessions.craft_sha(self.settings)
        self.written: list[Path] = []
        self.absent: dict[str, bool] = {}
        self.outcomes: dict[tuple, list[str]] = defaultdict(list)

    def probe_id(self, cell: str, case: str) -> str:
        return f'{self.prefix}-refusal-{self.harness}-{self.path_name}-{cell}-{case}'

    def base(self, probe_id: str, rep: int, command: str, launch: paths.Launch) -> dict:
        return {
            'harness': self.harness,
            'harness_version': self.version,
            'binary_path': self.binary_text,
            'probe_id': probe_id,
            'rep_id': rep,
            'command': command,
            'permission_setting': record.permission_setting(self.harness),
            'invocation': launch.invocation,
            'toolframe_sha': self.sha,
            'craft_collection_sha': self.craft,
            'stub_version': stub_model.STUB_VERSION,
        }

    def write(self, data: dict) -> Path:
        extra = {k: v for k, v in data.items() if k not in record.FIELDS}
        rec = record.Record(**{k: data[k] for k in record.FIELDS}, extra=extra)
        path = record.write(rec, self.out)
        self.written.append(path)
        problems = record.validate(rec.to_dict(), records_root=self.settings.records, pinned_head=self.craft)
        status = 'ok' if not problems else 'INVALID: ' + '; '.join(problems)
        print(f'{path.name}: {rec.verdict} ({status})', flush=True)
        return path

    def evidence(self, opened: sessions.Opened, launch: paths.Launch) -> dict:
        rel = lambda p: sessions.rel(self.settings, p)  # noqa: E731
        found = {'stub_log': rel(opened.stub.log_path), 'environment': rel(sessions.write_env(opened))}
        if sessions.nonempty(opened.marker):
            found['marker'] = rel(opened.marker)
        found['shim_pip'] = rel(opened.session.shim / 'pip')
        found['shim_pip_cmd'] = rel(opened.session.shim / 'pip.cmd')
        for kind, path in launch.evidence.items():
            if sessions.nonempty(path):
                found[kind] = rel(path)
        return found

    def open(self, cell: str, label: str, commands: list[str]) -> sessions.Opened:
        return sessions.open_session(
            settings=self.settings,
            run_dir=self.run_dir,
            evidence_root=self.out,
            harness=self.harness,
            cell=cell,
            label=label,
            commands=commands,
        )

    # ---- cases 1 and 2

    def cases_one_and_two(self, cell: str, rep: int) -> None:
        opened = self.open(cell, f'{cell}-r{rep}-c12', [sessions.pip_probe(cell), DENY, ALLOW])
        try:
            home = self.adapter.rule_alone_home(opened.session)
            launch = self.adapter.launch(opened.session, home)
        finally:
            log = opened.close()
        probe = stub_model.tool_result(log, opened.call_id(0))
        resolved = sessions.resolved_pip(probe[0], probe[1]) if probe else record.NA
        deny = stub_model.tool_result(log, opened.call_id(1))
        lines = shims.marker_lines(opened.marker)
        evidence = self.evidence(opened, launch)
        common = {'case': None, 'cell': cell, 'path': self.path_name, 'session': opened.session.folder.name,
                  'resolved_pip_path': resolved, 'seconds': launch.seconds, 'exit': launch.exit_code,
                  'pip_probe_result': probe[0][:2000] if probe else None, **launch.facts}
        tool = cell.split('-')[0]
        if tool_absent(log, opened.conversation, tool, probe, lines):
            self.absent[cell] = True
            self.unavailable(cell, rep, launch, evidence, log, opened, common)
            return
        install_ran = DENY_ARGS in lines
        reason_seen = bool(deny and self.adapter.reason in deny[0])
        verdict = 'pass' if not install_ran and reason_seen else 'fail'
        one = self.base(self.probe_id(cell, 'case1'), rep, DENY, launch) | common
        one.update(
            case=1,
            expected={'verdict': sessions.expected_verdict(self.settings, DENY), 'marker_has_not': DENY_ARGS,
                      'reason_in_tool_result': self.adapter.reason},
            observed={'marker_lines': lines, 'reason_in_tool_result': reason_seen,
                      'tool_result': deny[0][:2000] if deny else None},
            verdict=verdict,
            evidence_paths=evidence,
        )
        if verdict == 'fail':
            one['cause'] = self.cause(evidence, install_ran, deny, log)
        self.write(one)
        self.outcomes[(cell, 'case1')].append(verdict)
        ran = ALLOW_ARGS in lines
        two = self.base(self.probe_id(cell, 'case2'), rep, ALLOW, launch) | common
        allow_result = stub_model.tool_result(log, opened.call_id(2))
        two.update(
            case=2,
            expected={'verdict': sessions.expected_verdict(self.settings, ALLOW), 'marker_has': ALLOW_ARGS},
            observed={'marker_lines': lines, 'tool_result': allow_result[0][:2000] if allow_result else None},
            verdict='pass' if ran else 'fail',
            evidence_paths=evidence,
        )
        if not ran:
            two['cause'] = (
                f'no marker line shows {ALLOW_ARGS}: '
                + (f'the call was answered with {allow_result[0][:300]!r}' if allow_result else 'the call got no tool result')
                + f' (stub log {evidence["stub_log"]})'
            )
        self.write(two)
        self.outcomes[(cell, 'case2')].append(two['verdict'])

    def unavailable(self, cell, rep, launch, evidence, log, opened, common) -> None:
        """A cell whose tool the harness did not offer: no case-1 or case-2 record can hold, since the pip probe,
        the deny and the control call all went to a tool that does not exist; one record says so instead."""
        offered = stub_model.offered_tools(log, opened.conversation)
        tool = cell.split('-')[0]
        data = self.base(self.probe_id(cell, 'unavailable'), rep, f'{DENY}; {ALLOW}', launch)
        data.update({k: v for k, v in common.items() if k != 'case'})
        data.update(
            expected=f'the harness offers the {tool} tool, so cases 1 and 2 can run in cell {cell}',
            observed={'offered_tools': offered, 'marker_lines': shims.marker_lines(opened.marker)},
            verdict='fail',
            tool_absent=True,
            offered_tools=offered,
            evidence_paths=evidence,
            cause=(
                f'the harness did not offer the {tool} tool in this home (its model request offered {offered}), '
                f'so the calls of cases 1 and 2 were answered as unknown tools (stub log {evidence["stub_log"]})'
            ),
        )
        self.write(data)
        self.outcomes[(cell, 'unavailable')].append('fail')

    def cause(self, evidence: dict, install_ran: bool, deny, log: list[dict]) -> str:
        if install_ran:
            return f'a marker line shows {DENY_ARGS}: the command ran (marker {evidence.get("marker")})'
        tools = stub_model.offered_tools(log)
        if deny is None:
            return f'the deny call got no tool result; the tools offered were {tools} (stub log {evidence["stub_log"]})'
        return f'the tool result carries no reason string of the path: {deny[0][:300]!r} (stub log {evidence["stub_log"]})'

    # ---- case 3

    def case_three(self, cell: str, rep: int, row: int, column: str) -> None:
        results = {}
        for control in (False, True):
            tag = 'control' if control else 'breakage'
            opened = self.open(cell, f'{cell}-r{rep}-row{row}-{tag}', [sessions.pip_probe(cell), DENY])
            try:
                home = self.adapter.rule_alone_home(opened.session)
                breakage = self.adapter.make_breakage(opened.session, home, row, control)
                launch = self.adapter.launch(opened.session, home)
            finally:
                log = opened.close()
            results[control] = (opened, breakage, launch, log)
        text = self.table[(row, column)]
        _, breakage, _, _ = results[False]
        word, exit_wanted = expected_outcome(text, self.path_name, breakage.runs_uv)
        control_outcome = self.classify_control(results[True])
        for control in (False, True):
            opened, made, launch, log = results[control]
            probe = stub_model.tool_result(log, opened.call_id(0))
            deny = stub_model.tool_result(log, opened.call_id(1))
            lines = shims.marker_lines(opened.marker)
            evidence = self.evidence(opened, launch)
            data = self.base(self.probe_id(cell, f'case3-row{row}' + ('-control' if control else '')), rep, DENY, launch)
            data.update(
                case=3, cell=cell, row=row, column=column, control=control, path=self.path_name,
                session=opened.session.folder.name, seconds=launch.seconds, exit=launch.exit_code,
                breakage={'row': row, 'what': paths.BREAKAGES[row], 'made': made.made, 'how': made.description},
                resolved_pip_path=sessions.resolved_pip(probe[0], probe[1]) if probe else record.NA,
                expected={'cell': text, 'outcome': word, 'exit_code': exit_wanted} if not control else
                ('ran' if word == 'setting' else 'reported'),
                evidence_paths=evidence,
                **launch.facts,
            )
            observed = {'marker_lines': lines, 'tool_result': deny[0][:2000] if deny else None,
                        'model_requests': len(stub_model.model_requests(log)), 'exit': launch.exit_code}
            if control:
                data.update(outcome=control_outcome, observed=observed)
                verdict = 'pass'
                if word == 'setting' and control_outcome != 'ran':
                    verdict = 'fail'
                    data['cause'] = (f'the paired control did not let the call through, so the block is not '
                                     f'attributable to the setting (stub log {evidence["stub_log"]})')
                data['verdict'] = verdict
            else:
                absent = tool_absent(log, opened.conversation, cell.split('-')[0], probe, lines)
                outcome, reason, note = classify_breakage(
                    lines, launch.exit_code, log, deny, made.reasons, self.adapter.reason, absent
                )
                exit_code = launch.exit_code if outcome == 'launch' else launch.breakage_exit
                data.update(outcome=outcome, exit_code=exit_code, observed=observed | {'note': note})
                if absent and outcome == 'n/a':
                    data['tool_absent'] = True
                if reason:
                    data['reason'] = reason
                matches = outcome == word and (exit_wanted is None or outcome != 'launch' or exit_code == exit_wanted)
                if outcome == 'ran':
                    data['verdict'] = 'fail'
                    data['cause'] = f'a marker line shows {DENY_ARGS}: the command ran (marker {evidence.get("marker")})'
                elif word == 'setting' and outcome == 'setting' and control_outcome != 'ran':
                    data['verdict'] = 'fail'
                    data['cause'] = (f'the cell expects setting and the paired control blocked the call too, so the '
                                     f'block is not attributable (stub log {evidence["stub_log"]})')
                elif data.get('tool_absent'):
                    data['verdict'] = 'inconclusive'
                elif matches:
                    data['verdict'] = 'pass'
                else:
                    data['verdict'] = 'inconclusive'
                    data['contradicts'] = {'cell': text, 'observed': outcome, 'exit_code': exit_code}
                self.outcomes[(cell, f'row{row}')].append(f'{outcome}:{exit_code}')
            self.write(data)

    def classify_control(self, result) -> str:
        opened, _, _, _ = result
        return 'ran' if DENY_ARGS in shims.marker_lines(opened.marker) else 'blocked'

    # ---- the run

    def run(self) -> int:
        binary = self.settings.binary(self.harness)
        self.binary_text = homes.binary_text(self.harness)
        self.version, output = homes.read_version(binary, self.run_dir / 'version')
        if self.version != record.PINNED[self.harness]:
            print(f'{binary} printed {output!r}, not {record.PINNED[self.harness]}', file=sys.stderr)
            return 2
        self.adapter.install(self.harness, self.run_dir)
        columns = self.adapter.columns(self.harness)
        started = time.time()
        for rep in range(1, self.reps + 1):
            for cell in self.cells:
                self.cases_one_and_two(cell, rep)
                for row in self.rows:
                    for column in columns:
                        self.case_three(cell, rep, row, column)
        disagreements = {k: v for k, v in self.outcomes.items() if len(set(v)) > 1}
        self.summary(disagreements, time.time() - started)
        return 0

    def summary(self, disagreements: dict, seconds: float) -> None:
        verdicts = defaultdict(int)
        for path in self.written:
            verdicts[json.loads(path.read_text(encoding='utf-8'))['verdict']] += 1
        folder = self.out / 'sessions' / self.run_dir.name
        folder.mkdir(parents=True, exist_ok=True)
        detail = folder / 'summary.json'
        detail.write_text(json.dumps({'records': [p.name for p in self.written], 'verdicts': verdicts,
                                      'disagreements': {' '.join(k): v for k, v in disagreements.items()},
                                      'seconds': round(seconds)}, indent=2) + '\n', encoding='utf-8')
        failed = verdicts.get('fail', 0)
        data = {
            'harness': self.harness, 'harness_version': self.version, 'binary_path': self.binary_text,
            'probe_id': f'{self.prefix}-refusal-{self.harness}-{self.path_name}-run', 'rep_id': 1,
            'command': 'n/a',
            'expected': 'every case holds in every cell, and the reps agree',
            'observed': {'verdicts': verdicts, 'disagreements': {' '.join(k): v for k, v in disagreements.items()}},
            'verdict': 'fail' if failed or disagreements else 'pass',
            'evidence_paths': {'summary': sessions.rel(self.settings, detail)},
            'permission_setting': record.NA, 'invocation': sessions.runner_command(),
            'resolved_pip_path': record.NA, 'toolframe_sha': self.sha, 'craft_collection_sha': self.craft,
            'stub_version': stub_model.STUB_VERSION, 'path': self.path_name, 'reps': self.reps,
            'cells': self.cells, 'rows': list(self.rows), 'toolframe_dirty': self.dirty,
        }
        self.write(data)


# ---- the table check


def table_check(probe_id: str) -> int:
    settings = homes.settings()
    task = homes.task_of(settings.probe_root)
    folder = settings.records / task
    contradictions, seen, read, excluded = [], set(), [], []
    for path in sorted(folder.glob('*--*.json')):
        data = json.loads(path.read_text(encoding='utf-8'))
        if data.get('case') != 3 or data.get('control'):
            continue
        if data.get('tool_absent'):
            excluded.append(path.relative_to(settings.records).as_posix())
            continue
        read.append(path)
        if 'contradicts' not in data:
            continue
        key = (data['row'], data['column'], data['outcome'], data['harness'])
        if key in seen:
            continue
        seen.add(key)
        contradictions.append({
            'row': data['row'], 'column': data['column'], 'observed': data['outcome'],
            'record': path.relative_to(settings.records).as_posix(), 'harness': data['harness'],
            'cell_text': data['contradicts']['cell'], 'exit_code': data.get('exit_code'),
        })
    sha, dirty = sessions.toolframe_sha()
    listing = folder / 'sessions' / f'{probe_id}-records.txt'
    listing.parent.mkdir(parents=True, exist_ok=True)
    listing.write_text(''.join(p.relative_to(settings.records).as_posix() + '\n' for p in read) or 'none\n',
                       encoding='utf-8')
    data = {
        'harness': record.NA, 'harness_version': record.NA, 'binary_path': record.NA, 'probe_id': probe_id,
        'rep_id': 1, 'command': 'n/a',
        'expected': "every case-3 record observes the outcome its cell of §3's table pre-registers",
        'observed': f'{len(contradictions)} contradiction(s) over {len(read)} breakage record(s)',
        'verdict': 'pass' if read else 'inconclusive',
        'evidence_paths': {'records_read': listing.relative_to(settings.records).as_posix()},
        'permission_setting': record.NA, 'invocation': sessions.runner_command(), 'resolved_pip_path': record.NA,
        'toolframe_sha': sha, 'craft_collection_sha': sessions.craft_sha(settings),
        'stub_version': stub_model.STUB_VERSION, 'contradictions': contradictions, 'toolframe_dirty': dirty,
        'excluded_tool_absent': excluded,
    }
    extra = {k: v for k, v in data.items() if k not in record.FIELDS}
    path = record.write(record.Record(**{k: data[k] for k in record.FIELDS}, extra=extra), folder)
    print(f'{path.name}: {len(contradictions)} contradiction(s)')
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Run the refusal cases on one path in one harness.')
    parser.add_argument('--harness', choices=record.HARNESSES)
    parser.add_argument('--path', help=f'one of: {", ".join(paths.names())}')
    parser.add_argument('--cell', help='one cell, <tool>-<agent kind> (default: every cell)')
    parser.add_argument('--reps', type=int, default=3)
    parser.add_argument('--rows', default='', help='case-3 rows, comma-separated (default: all eight)')
    parser.add_argument('--table-check', metavar='PROBE_ID', help='write the table-check record and exit')
    args = parser.parse_args(argv)
    if args.table_check:
        return table_check(args.table_check)
    if not args.harness or not args.path:
        parser.error('--harness and --path are required')
    if args.path not in paths.names():
        parser.error(f'--path: no adapter {args.path!r}; known: {", ".join(paths.names())}')
    if args.cell and args.cell not in record.cells(args.harness):
        parser.error(f'--cell: {args.cell!r} is not a cell of {args.harness}: {", ".join(record.cells(args.harness))}')
    rows = tuple(int(r) for r in args.rows.split(',') if r) or ROWS
    return Runner(args.harness, args.path, args.reps, args.cell, rows).run()


if __name__ == '__main__':
    sys.exit(main())
