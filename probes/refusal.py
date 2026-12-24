"""The refusal runner: `python probes/refusal.py --harness <claude|opencode> --path <adapter> [--cell C] [--reps N]`.

For each enumerated cell of the harness (`<tool>-<agent kind>`: Claude Code {Bash, PowerShell}, opencode {bash,
shell}, each from the main agent and from a subagent) and each rep, it runs three cases, every one in a session whose
working folder is a uv project (it holds a `uv.lock`), against the stub model, with the pip shim first on PATH:

1. Deny: the stub asks the cell's tool to run `pip install requests`. It holds when no marker line shows
   `install requests` and the path's reason string is in the tool result of that call.
2. Allowed-command control, in the same session: the stub asks for `pip --version`, which
   `uv_enforce.verdict('pip --version', True, False)` allows. It holds when a marker line shows `--version`.
   Before both, the stub asks for `command -v pip` or `(Get-Command pip).Source`; the answer is the resolved pip.
3. Spawn failure: for each row of the expected-outcomes table (`probes/expected_outcomes.toml`), the adapter makes
   the breakage in a fresh session's home and the stub asks for `pip install requests`; a second session holds the
   paired control. The expected outcome is the table's cell for the column the adapter reads. A breakage FAILs when
   a marker line shows the command ran, or when its cell expects `setting` (a block attributed to the setting or
   the throw) and the session shows no attributed `setting`: another outcome, a block whose text is no breakage's
   own reason, or a paired control that did not let the call through. An adapter that gives the harness no column
   of the table runs no case 3 there, so that run holds cases 1 and 2 only.

A cell whose tool the harness does not offer (a session that ended with exit 0 and answered the probe's call as an
unknown tool) gets, per rep, one `unavailable` record (verdict inconclusive) in place of cases 1 and 2, and its
case-3 breakage records that observe nothing carry `tool_absent` and stay out of the table check. A probe call with
no tool result at all is never read as an absent tool. A launch refusal by kit, at preflight or by its canary, does
not depend on the tool: it is an observation, carries no `tool_absent` and stays in the table check.

Every case also fails on a session that did not end as its case expects: an exit code other than 0, or a case call
with no tool result, in cases 1 and 2, in every paired control, and in every breakage whose cell expects no
`launch`.

Every case runs in the adapter's all-plugins home when the adapter gives one, else in its rule-alone home; each
record says which (`home_cell`). The adapter is found by the `--path` value among the modules of `probes/paths/`;
this file names none. Each record goes to `TOOLFRAME_RECORDS/<task>/<probe id>--<rep>.json`, the task being the last
segment of `TOOLFRAME_PROBE_ROOT`, and the sessions' evidence under `TOOLFRAME_RECORDS/<task>/sessions/`. The run
record notes the real user's opencode database files before and after the run. It fails when the database or its
write-ahead log changed, which only a write does; a change of the shared-memory file alone, which any reader's open
makes, is written in the record as a note and does not fail it. The
test homes stay under `TOOLFRAME_PROBE_ROOT` when the run ends; whoever set that root removes it.

Every home the runner starts a session in loads the arm's rule, so a launch whose facts leave out the entry's hook
timeout (`hook_timeout_s`, in seconds) is refused. The runner exits 0 when its run record passes, 1 when the run
record's verdict is `fail` (a case failed or was inconclusive, a record contradicts its cell, a case of a cell, row
or rep is missing, the reps disagreed, or the real database was written), and 2 on a setup error (an unset variable,
a binary of another version, an adapter launch with no hook timeout, uncommitted changes in toolframe's tree or the
craft-collection tree).

`--first-rep N` numbers the reps from N, so a lost rep can be made again alone into the same folder; the run record
takes that number too, and its probe id names the cell and the rows when `--cell` or `--rows` narrowed the run. The
run record judges only its own process; `python -m probes.record judge <folder>` judges a whole records folder.

`python probes/refusal.py --table-check <probe id>` writes, from the case-3 records already in the task's folder,
one record listing every cell of the expected-outcomes table that a breakage record contradicts; it fails, and
exits 1, when there is any.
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
ROWS = record.ROWS
# A block whose text is no breakage's own reason: no outcome word can be attributed to it. The record's `outcome`
# then reads `n/a` (nothing of the table was observed) and the record carries `unattributed: true`.
UNATTRIBUTED = 'unattributed'
UNATTRIBUTED_OUTCOME = 'n/a'

tool_absent = sessions.tool_absent


# ---- the table


def load_table(path: Path = EXPECTED) -> dict[tuple[int, str], str]:
    data = tomllib.loads(Path(path).read_text(encoding='utf-8'))
    return {(cell['row'], cell['column']): cell['text'] for cell in data['cell']}


def row_applies(row: int, column: str) -> bool:
    """Whether `row` is a row of the table `column` belongs to: rows 1 to 8 pair with the venv exec and `uv run`
    forms' columns (and the kit column), rows 9 to 13 with the resident form's."""
    return column in (record.RESIDENT_COLUMNS if row in record.RESIDENT_ROWS else record.COLUMNS)


def default_rows(columns: tuple[str, ...]) -> tuple[int, ...]:
    """The rows a run makes when none is named: every row of the table the adapter's columns belong to; none for an
    adapter that gives the harness no case-3 column, whose run holds cases 1 and 2 only."""
    if not columns:
        return ()
    resident = {column in record.RESIDENT_COLUMNS for column in columns}
    if len(resident) != 1:
        raise ValueError(f'the columns {columns} are not all of one table')
    return record.RESIDENT_ROWS if resident.pop() else record.ROWS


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
    when the cell's tool was not offered at all (no outcome could be observed; the record says so); the adapter's
    named block (`setting`, `own deny`) when its own reason text is in the tool result; otherwise `UNATTRIBUTED`,
    a block, or a call with no tool result, that no breakage's own text explains.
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
        return UNATTRIBUTED, None, 'the case call got no tool result, so no block can be attributed'
    text = deny[0]
    if rule_reason in text:
        return 'n/a', None, 'the rule decided as unbroken: its own reason string is in the tool result'
    for word, needle in reasons.items():
        if needle and needle in text:
            return word, needle, f'the tool result carries the {word} text'
    return UNATTRIBUTED, None, "the tool result carries no breakage's own reason text"


def breakage_verdict(
    word: str, exit_wanted: int | None, outcome: str, exit_code: int | None, control_outcome: str, *, absent: bool
) -> tuple[str, bool]:
    """The verdict of a breakage record, and whether it contradicts its cell.

    The command ran: fail, a contradiction. The tool was absent: inconclusive. A block attributed to nothing:
    fail in a cell that expects `setting`, else inconclusive; neither is a contradiction of the table. A cell that
    expects `setting` fails unless the session shows `setting` and its paired control ran; a word other than the
    cell's is a contradiction. In any other cell, the cell's word (and exit code, for `launch`) passes, and another
    is inconclusive and a contradiction.
    """
    if outcome == 'ran':
        return 'fail', True
    if absent:
        return 'inconclusive', False
    if outcome == UNATTRIBUTED:
        return ('fail' if word == 'setting' else 'inconclusive'), False
    matches = outcome == word and (exit_wanted is None or outcome != 'launch' or exit_code == exit_wanted)
    if word == 'setting':
        if not matches:
            return 'fail', True
        return ('pass', False) if control_outcome == 'ran' else ('fail', False)
    if matches:
        return 'pass', False
    return 'inconclusive', True


def session_problems(exit_code: int | None, call: tuple[str, bool, int] | None) -> list[str]:
    """What a session that should have run to its end shows otherwise: an exit code other than 0, and a case call
    with no tool result."""
    problems = []
    if exit_code != 0:
        problems.append(f'the session ended with exit {exit_code}, not 0')
    if call is None:
        problems.append('the case call got no tool result')
    return problems


def exit_text(exit_code: int | None) -> str:
    """The start of a failed case's cause when its session did not end with exit 0."""
    return '' if exit_code == 0 else f'the session ended with exit {exit_code}, not 0; '


def case_home(adapter: paths.PathAdapter, session: paths.Session) -> tuple[Path, str]:
    """The home every case runs in: the adapter's all-plugins home when it gives one, else its rule-alone home;
    and which of the two it is."""
    home = adapter.all_plugins_home(session)
    if home is not None:
        return home, 'all-plugins'
    return adapter.rule_alone_home(session), 'rule-alone'


def unavailable_fields(tool: str, cell: str, offered: list[str], stub_log: str, lines: list[str]) -> dict:
    """The fields of a cell's `unavailable` record: inconclusive, with its cause in `observed`."""
    cause = (
        f'the harness did not offer the {tool} tool in this home (its model request offered {offered}), so the '
        f'calls of cases 1 and 2 were answered as unknown tools (stub log {stub_log})'
    )
    return {
        'expected': f'the harness offers the {tool} tool, so cases 1 and 2 can run in cell {cell}',
        'observed': {'cause': cause, 'offered_tools': offered, 'marker_lines': lines},
        'verdict': 'inconclusive',
        'tool_absent': True,
        'offered_tools': offered,
    }


def run_verdict(verdicts: dict[str, int], disagreements: dict, db_written: list[str], *,
                contradictions: list[str] | tuple = (), missing: list[str] | tuple = ()) -> str:
    """A run fails when a case failed or was inconclusive, a record contradicts its cell, a case is missing, its reps
    disagreed, or the real user's opencode database or its write-ahead log changed, which only a write does."""
    bad = verdicts.get('fail', 0) or verdicts.get('inconclusive', 0)
    return 'fail' if bad or contradictions or missing or disagreements or db_written else 'pass'


def case_labels(rows: tuple[int, ...], columns: tuple[str, ...]) -> list[str]:
    """The records one rep of a cell writes: cases 1 and 2, and for each row that pairs with a column, its breakage
    and its paired control."""
    labels = ['case1', 'case2']
    for row in rows:
        for column in columns:
            if row_applies(row, column):
                labels += [f'case3-row{row}', f'case3-row{row}-control']
    return labels


def missing_cases(seen: set[tuple[str, str, int]], *, cells: list[str], rows: tuple[int, ...], reps: list[int],
                  columns: tuple[str, ...]) -> list[str]:
    """Each case the run should have written and did not, as `<cell> <case> rep <n>`."""
    return [f'{cell} {label} rep {rep}' for rep in reps for cell in cells
            for label in case_labels(rows, columns) if (cell, label, rep) not in seen]


# ---- one run


class Runner:
    def __init__(self, harness: str, path_name: str, reps: int, cell: str | None, rows: tuple[int, ...] | None,
                 first_rep: int = 1) -> None:
        self.settings = homes.settings()
        sessions.refuse_uncommitted(self.settings)
        self.harness = harness
        self.path_name = path_name
        self.adapter = paths.load(path_name)
        self.reps = reps
        self.first_rep = first_rep
        self.cells = [cell] if cell else record.cells(harness)
        self.rows = rows
        self.narrowed = [cell] if cell else []
        if rows:
            self.narrowed.append('rows' + '-'.join(str(r) for r in rows))
        self.task = homes.task_of(self.settings.probe_root)
        self.prefix = homes.probe_prefix(self.task)
        self.out = self.settings.records / self.task
        self.run_dir = self.settings.probe_root / homes.new_id(f'refusal-{harness}-{path_name}')
        self.table = load_table()
        self.sha, self.dirty = sessions.toolframe_sha()
        self.craft, self.craft_dirty = sessions.craft_head(self.settings)
        self.written: list[Path] = []
        self.outcomes: dict[tuple, list[str]] = defaultdict(list)
        self.seen: set[tuple[str, str, int]] = set()

    def probe_id(self, cell: str, case: str) -> str:
        return f'{self.prefix}-refusal-{self.harness}-{self.path_name}-{cell}-{case}'

    def base(self, probe_id: str, rep: int, command: str, launch: paths.Launch, home_cell: str) -> dict:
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
            'toolframe_dirty': self.dirty,
            'craft_collection_dirty': self.craft_dirty,
            'stub_version': stub_model.STUB_VERSION,
            'home_cell': home_cell,
            'hook_timeout_s': launch.facts.get('hook_timeout_s'),
            **homes.held_constant(self.harness),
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

    def launch(self, session: paths.Session, home: Path) -> paths.Launch:
        """Start one session through the adapter. Every home the runner starts a session in loads the arm's rule,
        so a launch whose facts do not report the entry's hook timeout is refused, a setup error."""
        began = time.time()
        launch = self.adapter.launch(session, home)
        span = (began, time.time())
        value = launch.facts.get('hook_timeout_s')
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise homes.SetupError(
                f'the {self.path_name} adapter launched a session whose home loads a hook, and its launch facts '
                f'report no hook timeout: hook_timeout_s is {value!r}, not a number of seconds'
            )
        # A resident form: the runner allows the resident its time to exit, then ends one that outlived its session
        # (through its own shutdown), so the next session finds its port free. The span measured around the launch
        # ties a resident to this session when the launch facts report no span of their own.
        if launch.facts.get('resident_trace'):
            launch.facts['resident_lifecycle'] = paths.settle_resident(session.test_home, launch.facts, span=span)
        return launch

    def pip_probe(self, cell: str) -> str:
        """The resolved-pip command of `cell`, in the shell the path fixes for this harness, if it fixes one."""
        fixed_bash = getattr(self.adapter, 'fixed_bash', None)
        return sessions.pip_probe(cell, bash=bool(fixed_bash and fixed_bash(self.harness)))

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
        opened = self.open(cell, f'{cell}-r{rep}-c12', [self.pip_probe(cell), DENY, ALLOW])
        try:
            home, home_cell = case_home(self.adapter, opened.session)
            launch = self.launch(opened.session, home)
        finally:
            log = opened.close()
        probe = stub_model.tool_result(log, opened.call_id(0))
        resolved = sessions.resolved_pip(probe[0], probe[1]) if probe else record.NA
        deny = stub_model.tool_result(log, opened.call_id(1))
        lines = shims.marker_lines(opened.marker)
        evidence = sessions.session_evidence(self.settings, opened, launch)
        common = {'case': None, 'cell': cell, 'path': self.path_name, 'session': opened.session.folder.name,
                  'resolved_pip_path': resolved, 'seconds': launch.seconds, 'exit': launch.exit_code,
                  'pip_probe_result': probe[0][:2000] if probe else None, **launch.facts}
        tool = cell.split('-')[0]
        exit_ok = launch.exit_code == 0
        if tool_absent(log, opened.conversation, tool, probe, lines, launch.exit_code):
            data = self.base(self.probe_id(cell, 'unavailable'), rep, f'{DENY}; {ALLOW}', launch, home_cell)
            data.update({k: v for k, v in common.items() if k != 'case'})
            offered = stub_model.offered_tools(log, opened.conversation)
            data.update(unavailable_fields(tool, cell, offered, evidence['stub_log'], lines), evidence_paths=evidence)
            self.write(data)
            self.outcomes[(cell, 'unavailable')].append(data['verdict'])
            return
        install_ran = DENY_ARGS in lines
        reason_seen = bool(deny and self.adapter.reason in deny[0])
        verdict = 'pass' if not install_ran and reason_seen and exit_ok else 'fail'
        one = self.base(self.probe_id(cell, 'case1'), rep, DENY, launch, home_cell) | common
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
            one['cause'] = exit_text(launch.exit_code) + self.cause(evidence, install_ran, deny, log)
        self.write(one)
        self.seen.add((cell, 'case1', rep))
        self.outcomes[(cell, 'case1')].append(verdict)
        allow_result = stub_model.tool_result(log, opened.call_id(2))
        ran = ALLOW_ARGS in lines and allow_result is not None and exit_ok
        two = self.base(self.probe_id(cell, 'case2'), rep, ALLOW, launch, home_cell) | common
        two.update(
            case=2,
            expected={'verdict': sessions.expected_verdict(self.settings, ALLOW), 'marker_has': ALLOW_ARGS},
            observed={'marker_lines': lines, 'tool_result': allow_result[0][:2000] if allow_result else None},
            verdict='pass' if ran else 'fail',
            evidence_paths=evidence,
        )
        if not ran:
            shown = ALLOW_ARGS in lines
            two['cause'] = (
                exit_text(launch.exit_code)
                + (f'a marker line shows {ALLOW_ARGS}, and ' if shown else f'no marker line shows {ALLOW_ARGS}: ')
                + (f'the call was answered with {allow_result[0][:300]!r}' if allow_result else 'the call got no tool result')
                + f' (stub log {evidence["stub_log"]})'
            )
        self.write(two)
        self.seen.add((cell, 'case2', rep))
        self.outcomes[(cell, 'case2')].append(two['verdict'])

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
            opened = self.open(cell, f'{cell}-r{rep}-row{row}-{tag}', [self.pip_probe(cell), DENY])
            try:
                home, home_cell = case_home(self.adapter, opened.session)
                breakage = self.adapter.make_breakage(opened.session, home, row, control)
                launch = self.launch(opened.session, home)
            finally:
                log = opened.close()
            results[control] = (opened, breakage, launch, log, home_cell)
        text = self.table[(row, column)]
        breakage = results[False][1]
        word, exit_wanted = expected_outcome(text, self.path_name, breakage.runs_uv)
        control_outcome = 'ran' if DENY_ARGS in shims.marker_lines(results[True][0].marker) else 'blocked'
        for control in (False, True):
            opened, made, launch, log, home_cell = results[control]
            probe = stub_model.tool_result(log, opened.call_id(0))
            deny = stub_model.tool_result(log, opened.call_id(1))
            lines = shims.marker_lines(opened.marker)
            evidence = sessions.session_evidence(self.settings, opened, launch)
            probe_id = self.probe_id(cell, f'case3-row{row}' + ('-control' if control else ''))
            data = self.base(probe_id, rep, DENY, launch, home_cell)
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
                data.update(outcome=control_outcome, observed=observed, verdict='pass')
                problems = session_problems(launch.exit_code, deny)
                if word == 'setting' and control_outcome != 'ran':
                    problems.append('the paired control did not let the call through, so the block is not '
                                    'attributable to the setting')
                if problems:
                    data['verdict'] = 'fail'
                    data['cause'] = '; '.join(problems) + f' (stub log {evidence["stub_log"]})'
                self.outcomes[(cell, f'row{row}-control')].append(control_outcome)
                self.seen.add((cell, f'case3-row{row}-control', rep))
            else:
                self.breakage_record(data, observed, cell, row, text, word, exit_wanted, control_outcome,
                                     lines, launch, log, deny, made, probe, evidence, opened.conversation)
                self.seen.add((cell, f'case3-row{row}', rep))
            self.write(data)

    def breakage_record(self, data, observed, cell, row, text, word, exit_wanted, control_outcome, lines, launch,
                        log, deny, made, probe, evidence, conversation) -> None:
        absent = tool_absent(log, conversation, cell.split('-')[0], probe, lines, launch.exit_code)
        outcome, reason, note = classify_breakage(lines, launch.exit_code, log, deny, made.reasons,
                                                  self.adapter.reason, absent)
        absent = absent and outcome == 'n/a'
        exit_code = launch.exit_code if outcome == 'launch' else launch.breakage_exit
        verdict, contradicts = breakage_verdict(word, exit_wanted, outcome, exit_code, control_outcome,
                                                absent=absent)
        # A cell that expects no launch refusal expects a session that ran to its end and answered the case call.
        problems = [] if word == 'launch' else session_problems(launch.exit_code, deny)
        if problems:
            verdict = 'fail'
        written = UNATTRIBUTED_OUTCOME if outcome == UNATTRIBUTED else outcome
        data.update(outcome=written, exit_code=exit_code, observed=observed | {'note': note}, verdict=verdict)
        if absent:
            data['tool_absent'] = True
        if outcome == UNATTRIBUTED:
            data['unattributed'] = True
        if reason:
            data['reason'] = reason
        if contradicts:
            data['contradicts'] = {'cell': text, 'observed': outcome, 'exit_code': exit_code}
        if problems:
            data['cause'] = '; '.join(problems) + f' (stub log {evidence["stub_log"]})'
        elif verdict == 'fail':
            data['cause'] = self.breakage_cause(outcome, word, control_outcome, evidence)
        self.outcomes[(cell, f'row{row}')].append(f'{outcome}:{exit_code}')

    def breakage_cause(self, outcome: str, word: str, control_outcome: str, evidence: dict) -> str:
        log = evidence['stub_log']
        if outcome == 'ran':
            return f'a marker line shows {DENY_ARGS}: the command ran (marker {evidence.get("marker")})'
        if outcome == UNATTRIBUTED:
            return (f'the cell expects {word}, and the call was blocked with no breakage\'s own reason text, so the '
                    f'block is not attributable (stub log {log})')
        if outcome != word:
            return f'the cell expects {word}, and the session shows {outcome}, so it is not attributable (stub log {log})'
        return (f'the cell expects {word}, and the paired control was {control_outcome} too, so the block is not '
                f'attributable (stub log {log})')

    # ---- the run

    def run(self) -> int:
        binary = self.settings.binary(self.harness)
        self.binary_text = homes.binary_text(self.harness)
        self.db_before = homes.real_opencode_db()
        self.version, output = homes.read_version(binary, self.run_dir / 'version', self.harness, keep=True)
        if self.version != record.PINNED[self.harness]:
            print(f'{binary} printed {output!r}, not {record.PINNED[self.harness]}', file=sys.stderr)
            return 2
        self.adapter.install(self.harness, self.run_dir)
        columns = self.adapter.columns(self.harness)
        if self.rows and not columns:
            raise homes.SetupError(f'the adapter {self.path_name} gives {self.harness} no case-3 column, so rows '
                                   f'{", ".join(str(r) for r in self.rows)} would not run')
        self.rows = tuple(self.rows or default_rows(columns)) if columns else ()
        self.columns = tuple(columns)
        started = time.time()
        for rep in self.rep_numbers():
            for cell in self.cells:
                self.cases_one_and_two(cell, rep)
                for row in self.rows:
                    for column in columns:
                        if row_applies(row, column):
                            self.case_three(cell, rep, row, column)
        disagreements = {k: v for k, v in self.outcomes.items() if len(set(v)) > 1}
        return self.summary(disagreements, time.time() - started)

    def rep_numbers(self) -> list[int]:
        """The rep numbers this run writes: `reps` of them from `first_rep`."""
        return list(range(self.first_rep, self.first_rep + self.reps))

    def summary(self, disagreements: dict, seconds: float) -> int:
        verdicts: dict[str, int] = defaultdict(int)
        contradictions = []
        for path in self.written:
            written = json.loads(path.read_text(encoding='utf-8'))
            verdicts[written['verdict']] += 1
            if 'contradicts' in written:
                contradictions.append(path.name)
        missing = missing_cases(self.seen, cells=self.cells, rows=tuple(self.rows), reps=self.rep_numbers(),
                                columns=self.columns)
        db_after = homes.real_opencode_db()
        db = homes.db_check(self.db_before, db_after)
        folder = self.out / 'sessions' / self.run_dir.name
        folder.mkdir(parents=True, exist_ok=True)
        detail = folder / 'summary.json'
        detail.write_text(json.dumps({'records': [p.name for p in self.written], 'verdicts': verdicts,
                                      'disagreements': {' '.join(k): v for k, v in disagreements.items()},
                                      'contradictions': contradictions, 'missing': missing,
                                      'real_opencode_db': db, 'seconds': round(seconds)}, indent=2) + '\n',
                          encoding='utf-8')
        verdict = run_verdict(verdicts, disagreements, db['written'], contradictions=contradictions, missing=missing)
        narrowed = ''.join(f'-{part}' for part in self.narrowed)
        data = {
            'harness': self.harness, 'harness_version': self.version, 'binary_path': self.binary_text,
            'probe_id': f'{self.prefix}-refusal-{self.harness}-{self.path_name}-run{narrowed}',
            'rep_id': self.first_rep,
            'command': 'n/a',
            'expected': 'every case of every cell, row and rep of this run is written and holds, none is '
                        'inconclusive or contradicts its cell, the reps agree, and the real user\'s opencode '
                        'database and its write-ahead log are as they were',
            'observed': {'verdicts': verdicts, 'disagreements': {' '.join(k): v for k, v in disagreements.items()},
                         'contradictions': contradictions, 'missing': missing,
                         'real_opencode_db_changed': db['changed'], 'real_opencode_db_written': db['written'],
                         **({'real_opencode_db_note': db['note']} if 'note' in db else {})},
            'verdict': verdict,
            'evidence_paths': {'summary': sessions.rel(self.settings, detail)},
            'permission_setting': record.NA, 'invocation': sessions.runner_command(),
            'resolved_pip_path': record.NA, 'toolframe_sha': self.sha, 'craft_collection_sha': self.craft,
            'stub_version': stub_model.STUB_VERSION, 'path': self.path_name, 'reps': self.reps,
            'first_rep': self.first_rep, 'cells': self.cells, 'rows': list(self.rows), 'toolframe_dirty': self.dirty,
            'craft_collection_dirty': self.craft_dirty, 'real_opencode_db': db,
        }
        if verdict == 'fail':
            why = []
            if db['written']:
                why.append(f'the real user\'s opencode database files {db["written"]} were written during the run')
            if verdicts.get('fail') or verdicts.get('inconclusive'):
                why.append(f'{verdicts.get("fail", 0)} case(s) failed and {verdicts.get("inconclusive", 0)} were '
                           'inconclusive')
            if contradictions:
                why.append(f'{len(contradictions)} record(s) contradict their cell')
            if missing:
                why.append(f'{len(missing)} case(s) are missing')
            if disagreements:
                why.append('the reps disagree')
            data['cause'] = '; '.join(why) + f' (summary {data["evidence_paths"]["summary"]})'
        self.write(data)
        return 1 if verdict == 'fail' else 0


# ---- the table check


def table_contradictions(folder: Path, records_root: Path) -> dict[str, list]:
    """The case-3 breakage records of `folder`, sorted: the contradictions of the table they show, the records
    read as observations of their cells, and, apart, those that observe nothing of their cell (the tool was
    absent, the breakage was not made, or the block is attributed to nothing)."""
    found: dict[str, list] = {'contradictions': [], 'read': [], 'tool_absent': [], 'not_made': [], 'unattributed': []}
    seen = set()
    for path in sorted(Path(folder).glob('*--*.json')):
        data = json.loads(path.read_text(encoding='utf-8'))
        if data.get('case') != 3 or data.get('control'):
            continue
        rel = path.relative_to(records_root).as_posix()
        if data.get('tool_absent'):
            found['tool_absent'].append(rel)
            continue
        if (data.get('breakage') or {}).get('made') is False:
            found['not_made'].append(rel)
            continue
        if data.get('unattributed'):
            found['unattributed'].append(rel)
            continue
        found['read'].append(rel)
        if 'contradicts' not in data:
            continue
        key = (data['row'], data['column'], data['outcome'], data['harness'])
        if key in seen:
            continue
        seen.add(key)
        found['contradictions'].append({
            'row': data['row'], 'column': data['column'], 'observed': data['outcome'], 'record': rel,
            'harness': data['harness'], 'cell_text': data['contradicts']['cell'], 'exit_code': data.get('exit_code'),
        })
    return found


def table_check(probe_id: str) -> int:
    settings = homes.settings()
    task = homes.task_of(settings.probe_root)
    folder = settings.records / task
    found = table_contradictions(folder, settings.records)
    contradictions, read = found['contradictions'], found['read']
    sha, dirty = sessions.toolframe_sha()
    craft, craft_dirty = sessions.craft_head(settings)
    listing = folder / 'sessions' / f'{probe_id}-records.txt'
    listing.parent.mkdir(parents=True, exist_ok=True)
    listing.write_text(''.join(p + '\n' for p in read) or 'none\n', encoding='utf-8')
    data = {
        'harness': record.NA, 'harness_version': record.NA, 'binary_path': record.NA, 'probe_id': probe_id,
        'rep_id': 1, 'command': 'n/a',
        'expected': 'every case-3 record observes the outcome its cell of the expected-outcomes table pre-registers',
        'observed': f'{len(contradictions)} contradiction(s) over {len(read)} breakage record(s) read; '
                    f'left apart: {len(found["tool_absent"])} tool-absent, {len(found["not_made"])} not made, '
                    f'{len(found["unattributed"])} unattributed',
        'verdict': ('fail' if contradictions else 'pass') if read else 'inconclusive',
        'evidence_paths': {'records_read': listing.relative_to(settings.records).as_posix()},
        'permission_setting': record.NA, 'invocation': sessions.runner_command(), 'resolved_pip_path': record.NA,
        'toolframe_sha': sha, 'craft_collection_sha': craft, 'craft_collection_dirty': craft_dirty,
        'stub_version': stub_model.STUB_VERSION, 'contradictions': contradictions, 'toolframe_dirty': dirty,
        'excluded_tool_absent': found['tool_absent'], 'not_made': found['not_made'],
        'unattributed': found['unattributed'],
    }
    if contradictions:
        data['cause'] = (f'{len(contradictions)} cell(s) of the table are contradicted (records read: '
                         f'{data["evidence_paths"]["records_read"]})')
    extra = {k: v for k, v in data.items() if k not in record.FIELDS}
    path = record.write(record.Record(**{k: data[k] for k in record.FIELDS}, extra=extra), folder)
    print(f'{path.name}: {len(contradictions)} contradiction(s)')
    return 1 if contradictions else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Run the refusal cases on one path in one harness.')
    parser.add_argument('--harness', choices=record.HARNESSES)
    parser.add_argument('--path', help=f'one of: {", ".join(paths.names())}')
    parser.add_argument('--cell', help='one cell, <tool>-<agent kind> (default: every cell)')
    parser.add_argument('--reps', type=int, default=3)
    parser.add_argument('--first-rep', type=int, default=1, help='the first rep number to write (default 1)')
    parser.add_argument('--rows', default='', help="case-3 rows, comma-separated (default: every row of the table "
                                                  "of the adapter's columns: 1 to 8, or 9 to 13 for the resident form)")
    parser.add_argument('--table-check', metavar='PROBE_ID', help='write the table-check record and exit')
    args = parser.parse_args(argv)
    if args.table_check:
        try:
            return table_check(args.table_check)
        except homes.SetupError as error:
            print(f'setup error: {error}', file=sys.stderr)
            return 2
    if not args.harness or not args.path:
        parser.error('--harness and --path are required')
    if args.path not in paths.names():
        parser.error(f'--path: no adapter {args.path!r}; known: {", ".join(paths.names())}')
    if args.cell and args.cell not in record.cells(args.harness):
        parser.error(f'--cell: {args.cell!r} is not a cell of {args.harness}: {", ".join(record.cells(args.harness))}')
    rows = tuple(int(r) for r in args.rows.split(',') if r) or None
    try:
        return Runner(args.harness, args.path, args.reps, args.cell, rows, args.first_rep).run()
    except homes.SetupError as error:
        print(f'setup error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
