"""The probe plugins' runs of the expected-outcomes table, their hook-execution sessions and the form rule.

    python probes/plugins/table.py cases --plugin <folder> [--cell <tool>-<agent kind>] [--reps N] [--rows 1,2]
                                       [--hook-timeout S]
    python probes/plugins/table.py hookexec [--hook-timeout S]
    python probes/plugins/table.py table-check
    python probes/plugins/table.py form-rule

`cases` drives one probe arm through the refusal runner's cases (`probes/refusal.py`, its `Runner` with the arm as
its adapter): cases 1 and 2 in one session, and each row of the table, made in a fresh session's home, with its
paired control in a session of its own, every case in the arm's rule-alone home. Its case-3 records carry the arm's
`path` and `form`; its case-1 and case-2 records name the form as `entry_form`.

`hookexec` runs the rule in each Claude Code form the hook-execution probe covers (shell form through Git Bash and
through PowerShell, and the venv exec form), one session per cell: `command -v pip`, then `pip install requests`
(denied), then `pip --version` (let through), and writes one record per session with its `form`.

`table-check` writes `<prefix>-table-check`, the cells of the expected-outcomes table a case-3 record of the task's
folder contradicts. `form-rule` applies the form rule of the replicate noise model and writes `<prefix>-form-rule`: per path, its outcome
(`form`, `no form` or `no verdict`), the form it ships, the form the rule stopped at, the hook timeout, and, for each
form, whether the budget is met and whether the failure cases hold. It reads the cell records (`run` `pooled`) of the
task's folder and the case-3 records of `TOOLFRAME_RECORDS/pr03/` and `TOOLFRAME_RECORDS/pr08/`. Each run notes its
time window for the latency records.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from probes import homes, latency, plugins, record, refusal, shims, stub_model  # noqa: E402
from probes.homes import sessions  # noqa: E402

BUDGET_MS = 250
PATHS = ('frame', 'bridge')
FORMS = ('venv-exec', 'uv-run', 'resident')
RERUN_ROWS = (5, 6)
RESIDENT_ROWS = tuple(range(9, 14))
HARNESSES = ('claude', 'opencode')
DISPATCHER_REACH = (
    'uv run --no-project --env-file <shell root>/toolframe_shell/uv.env -- python <shell root>/toolframe_shell/'
    "translate.py: uv loads the shell root's env file, whose PYTHONPATH names the folder holding the dispatcher "
    '(and the uv_enforce copy its handler imports); the translator copy imports the dispatcher from there, and the '
    'interpreter is the one UV_PYTHON names'
)
HOOKEXEC_ARMS = ('cc-shell-bash', 'cc-shell-powershell', 'cc-frame-venv', 'cc-bridge-venv')
SHELL_NOTE = {'shell-git-bash': re.compile(r'^bash=\S+'), 'shell-powershell': re.compile(r'^ps=\S+')}


# ---- the form rule of the replicate noise model


def _cells_of(cells: list[dict], path: str, form: str) -> dict[str, dict]:
    return {c['harness']: c for c in cells if c.get('path') == path and c.get('form') == form}


def failure_records(breakages: list[dict], path: str, form: str) -> list[dict]:
    """The failure cases a path's form is judged on: for the resident form, rows 9 to 13 of the records in `pr08/`;
    for the frame's venv exec and `uv run` forms, rows 5 and 6 of the records in `pr08/` (run again on the updated
    forms) and the other rows of 1 to 8 from the records in `pr03/`; for the bridge's, every row of 1 to 8 from the
    records in `pr03/`. Each record carries `_source` (`pr03` or `pr08`, the folder it was read from)."""
    found = []
    for b in breakages:
        if b.get('path') != path or b.get('form') != form or b.get('control') or b.get('case') != 3:
            continue
        source, row = b.get('_source'), b.get('row')
        if form == 'resident':
            keep = source == 'pr08' and row in RESIDENT_ROWS
        elif path == 'frame':
            keep = (source == 'pr08' and row in RERUN_ROWS) or (source == 'pr03' and row not in RERUN_ROWS)
        else:
            keep = source == 'pr03'
        if keep:
            found.append(b)
    return found


def decide_form(cell_records: list[dict], breakages: list[dict]) -> dict:
    """The form rule: each path ships the first form, in the order venv exec, `uv run`, resident, that meets the
    budget (the upper end of the two-level interval of the warm added p95 at most 250 ms in the rule-alone cells of
    both harnesses) and in which every failure case holds (no breakage let the command run); the rule stops at a
    form whose cell reads "no verdict for this form". A path's hook timeout is the whole seconds of three times the
    largest cold sample of its form's two rule-alone cells."""
    cells = [c for c in cell_records if c.get('latency_cell') == 'rule-alone' and c.get('arm') == 'plugin'
             and c.get('path') in PATHS and c.get('form') in FORMS]
    budget = {form: {} for form in FORMS}
    hold = {form: {} for form in FORMS}
    for form in FORMS:
        for path in PATHS:
            found = _cells_of(cells, path, form)
            if any(found.get(h, {}).get('no_verdict') for h in HARNESSES):
                budget[form][path] = 'no verdict'
            else:
                budget[form][path] = all(
                    h in found and (found[h]['added_ms']['warm'].get('ci95') or [None, None])[1] is not None
                    and found[h]['added_ms']['warm']['ci95'][1] <= BUDGET_MS for h in HARNESSES)
            hold[form][path] = not any(b.get('outcome') == 'ran' for b in failure_records(breakages, path, form))
    outcome, chosen, stopped, timeout, largest = {}, {}, {}, {}, {}
    for path in PATHS:
        outcome[path], chosen[path], stopped[path], timeout[path], largest[path] = 'no form', None, None, None, None
        for form in FORMS:
            if budget[form][path] == 'no verdict':
                outcome[path], stopped[path] = 'no verdict', form
                break
            if budget[form][path] is True and hold[form][path]:
                colds = [c['max_cold_ms'] for c in _cells_of(cells, path, form).values()
                         if c.get('max_cold_ms') is not None]
                outcome[path], chosen[path] = 'form', form
                if colds:
                    largest[path] = max(colds)
                    timeout[path] = max(1, math.ceil(round(3 * largest[path] / 1000, 6)))
                break
    rule = {'outcome': outcome, 'form': chosen, 'stopped_at': stopped, 'hook_timeout_s': timeout,
            'budget_met': budget, 'failure_cases_hold': hold, 'largest_cold_sample_ms': largest,
            'budget_ms': BUDGET_MS}
    if chosen.get('frame') == 'uv-run':
        rule['frame_dispatcher_reach'] = DISPATCHER_REACH
    return rule


# ---- the table runner


class RuleAlone:
    """An arm whose every case runs in its rule-alone home."""

    def __init__(self, arm: plugins.ProbeArm) -> None:
        self._arm = arm

    def __getattr__(self, name):
        return getattr(self._arm, name)

    def all_plugins_home(self, session):
        return None


class TableRunner(refusal.Runner):
    """The refusal runner with a probe arm as its adapter."""

    def __init__(self, arm_name: str, reps: int, cell: str | None, rows: tuple[int, ...] | None,
                 hook_timeout: int) -> None:
        arm = plugins.load(arm_name)
        if arm.column is None:
            raise homes.SetupError(f'the probe plugin {arm_name} reads no column of the table')
        arm.per_session = True
        arm.trace = True
        arm.hook_timeout_s = hook_timeout
        self.arm = arm
        self.settings = homes.settings()
        self.harness = arm.harness
        self.path_name = arm.path
        self.adapter = RuleAlone(arm)
        self.reps = reps
        self.cells = [cell] if cell else record.cells(arm.harness)
        self.rows = rows
        self.task = homes.task_of(self.settings.probe_root)
        self.prefix = homes.probe_prefix(self.task)
        self.out = self.settings.records / self.task
        self.run_dir = self.settings.probe_root / homes.new_id(f'table-{arm_name}')
        self.table = refusal.load_table()
        self.sha, self.dirty = sessions.toolframe_sha()
        self.craft = sessions.craft_sha(self.settings)
        self.written: list[Path] = []
        self.outcomes = defaultdict(list)

    def probe_id(self, cell: str, case: str) -> str:
        return f'{self.prefix}-table-{self.harness}-{self.arm.name}-{cell}-{case}'

    @staticmethod
    def case_one_fields(data: dict) -> None:
        """Case-1 and case-2 records name their entry's form as `entry_form`: `form` is the hook-execution and
        table records' field."""
        if data.get('case') in (1, 2) and 'form' in data:
            data['entry_form'] = data.pop('form')

    def write(self, data: dict) -> Path:
        self.case_one_fields(data)
        data.setdefault('probe_plugin', self.arm.loaded)
        data.setdefault('toolframe_dirty', self.dirty)
        return super().write(data)

    def summary(self, disagreements: dict, seconds: float) -> int:
        verdicts: dict[str, int] = defaultdict(int)
        for path in self.written:
            verdicts[json.loads(path.read_text(encoding='utf-8'))['verdict']] += 1
        db = homes.db_check(self.db_before, homes.real_opencode_db())
        folder = self.out / 'sessions' / self.run_dir.name
        folder.mkdir(parents=True, exist_ok=True)
        detail = folder / 'summary.json'
        shown = {' '.join(k): v for k, v in disagreements.items()}
        detail.write_text(json.dumps({'records': [p.name for p in self.written], 'verdicts': verdicts,
                                      'disagreements': shown, 'real_opencode_db': db, 'seconds': round(seconds)},
                                     indent=2) + '\n', encoding='utf-8')
        verdict = refusal.run_verdict(verdicts, disagreements, db['written'])
        data = {
            'harness': self.harness, 'harness_version': self.version, 'binary_path': self.binary_text,
            'probe_id': f'{self.prefix}-table-{self.harness}-{self.arm.name}-run', 'rep_id': 1, 'command': 'n/a',
            'expected': 'every case holds in every cell, the reps agree, and the real user\'s opencode database '
                        'and its write-ahead log are as they were',
            'observed': {'verdicts': verdicts, 'disagreements': shown, 'real_opencode_db_changed': db['changed'],
                         'real_opencode_db_written': db['written'],
                         **({'real_opencode_db_note': db['note']} if 'note' in db else {})},
            'verdict': verdict, 'evidence_paths': {'summary': sessions.rel(self.settings, detail)},
            'permission_setting': record.NA, 'invocation': sessions.runner_command(), 'resolved_pip_path': record.NA,
            'toolframe_sha': self.sha, 'craft_collection_sha': self.craft, 'stub_version': stub_model.STUB_VERSION,
            'reps': self.reps, 'cells': self.cells, 'rows': list(self.rows), 'real_opencode_db': db,
            'form': self.arm.form, 'run_of': self.arm.name, 'hook_timeout_s': self.arm.hook_timeout_s,
        }
        if verdict == 'fail':
            failed = [p.name for p in self.written if json.loads(p.read_text(encoding='utf-8'))['verdict'] == 'fail']
            data['cause'] = (f'failed records {failed}, disagreements {shown}, database written {db["written"]} '
                             f'(summary {data["evidence_paths"]["summary"]})')
        self.write(data)
        return 1 if verdict == 'fail' else 0


# ---- hook execution


def hookexec_problems(*, form: str, marker: list[str], deny_text: str | None, reason: str, trace: list[dict],
                      venv: Path | None) -> list[str]:
    """Why a hook-execution session does not show the rule run in its form; [] when it does."""
    problems = []
    if refusal.DENY_ARGS in marker:
        problems.append('a marker line shows the denied command ran')
    if refusal.ALLOW_ARGS not in marker:
        problems.append('no marker line shows the allowed command ran')
    if not deny_text or reason not in deny_text:
        problems.append("the rule's reason is not in the denied call's tool result")
    if form in SHELL_NOTE:
        if not any(SHELL_NOTE[form].match(str(line.get('note') or '')) for line in trace):
            problems.append(f'no trace line shows the hook ran in its shell ({form})')
    if trace and venv is not None:
        if not all(Path(line.get('prefix', '')) == Path(venv) for line in trace):
            problems.append('a trace line shows an interpreter outside the venv')
    return problems


def read_trace(path: Path) -> list[dict]:
    try:
        return [json.loads(x) for x in Path(path).read_text(encoding='utf-8').splitlines() if x.strip()]
    except (OSError, ValueError):
        return []


def hookexec(hook_timeout: int, cells: list[str]) -> int:
    settings = homes.settings()
    task = homes.task_of(settings.probe_root)
    prefix = homes.probe_prefix(task)
    out = settings.records / task
    run_dir = settings.probe_root / homes.new_id('hookexec')
    sha, dirty = sessions.toolframe_sha()
    craft = sessions.craft_sha(settings)
    binary = settings.binary('claude')
    version, output = homes.read_version(binary, run_dir / 'version', 'claude', keep=True)
    if version != record.PINNED['claude']:
        raise homes.SetupError(f'{binary} printed {output!r}, not {record.PINNED["claude"]}')
    verdicts = []
    for name in HOOKEXEC_ARMS:
        arm = plugins.load(name)
        arm.per_session, arm.trace, arm.hook_timeout_s = True, True, hook_timeout
        arm.install('claude', run_dir)
        for cell in cells:
            opened = sessions.open_session(settings=settings, run_dir=run_dir, evidence_root=out, harness='claude',
                                           cell=cell, label=f'hookexec-{name}-{cell}',
                                           commands=[sessions.pip_probe(cell), refusal.DENY, refusal.ALLOW])
            try:
                home = arm.rule_alone_home(opened.session)
                launch = arm.launch(opened.session, home)
            finally:
                log = opened.close()
            probe = stub_model.tool_result(log, opened.call_id(0))
            deny = stub_model.tool_result(log, opened.call_id(1))
            allow = stub_model.tool_result(log, opened.call_id(2))
            marker = shims.marker_lines(opened.marker)
            trace = read_trace(opened.session.evidence / plugins.TRACE)
            venv = plugins.Layout(opened.session.folder / 'probe').venv
            problems = hookexec_problems(form=arm.form, marker=marker, deny_text=deny[0] if deny else None,
                                         reason=arm.reason, trace=trace, venv=venv)
            evidence = sessions.session_evidence(settings, opened, launch)
            verdict = 'fail' if problems else 'pass'
            data = {
                'harness': 'claude', 'harness_version': version, 'binary_path': homes.binary_text('claude'),
                'probe_id': f'{prefix}-hookexec-claude-{arm.form}-{name}-{cell}', 'rep_id': 1,
                'command': f'{refusal.DENY}; {refusal.ALLOW}',
                'expected': {'deny': refusal.DENY, 'reason_in_tool_result': arm.reason, 'allow': refusal.ALLOW,
                             'form': arm.form},
                'observed': {'marker_lines': marker, 'deny_result': deny[0][:2000] if deny else None,
                             'allow_result': allow[0][:2000] if allow else None,
                             'trace_notes': [x.get('note') for x in trace],
                             'trace_interpreters': sorted({x.get('executable') for x in trace}),
                             'problems': problems},
                'verdict': verdict, 'evidence_paths': evidence,
                'permission_setting': record.permission_setting('claude'), 'invocation': launch.invocation,
                'resolved_pip_path': sessions.resolved_pip(probe[0], probe[1]) if probe else record.NA,
                'toolframe_sha': sha, 'craft_collection_sha': craft, 'stub_version': stub_model.STUB_VERSION,
            }
            extra = {'form': arm.form, 'cell': cell, 'path': arm.path, 'probe_plugin': arm.loaded,
                     'hook_entry': arm.entry(plugins.Layout(opened.session.folder / 'probe'), setting=True,
                                             trace=opened.session.evidence / plugins.TRACE),
                     'session': opened.session.folder.name, 'exit': launch.exit_code, 'seconds': launch.seconds,
                     'toolframe_dirty': dirty, **launch.facts, **homes.held_constant('claude')}
            extra['form'] = arm.form
            if problems:
                extra['cause'] = f'{"; ".join(problems)} (stub log {evidence["stub_log"]})'
            rec = record.Record(**data, extra={k: v for k, v in extra.items() if k not in record.FIELDS})
            path = record.write(rec, out)
            verdicts.append(verdict)
            print(f'{path.name}: {verdict}' + (f' {problems}' if problems else ''), flush=True)
    return 1 if 'fail' in verdicts else 0


# ---- the records of the task's folder


def task_records(folder: Path, root: Path) -> list[dict]:
    found = []
    for path in sorted(Path(folder).glob('*--*.json')):
        data = json.loads(path.read_text(encoding='utf-8'))
        data['_rel'] = path.relative_to(root).as_posix()
        found.append(data)
    return found


def form_rule() -> int:
    """Write `<prefix>-form-rule` from the cell records of the task's folder and the case-3 records of the `pr03/` and
    `pr08/` folders. Exits 0 when both paths name a form, 1 otherwise (the owner decides)."""
    settings = homes.settings()
    task = homes.task_of(settings.probe_root)
    prefix = homes.probe_prefix(task)
    folder = settings.records / task
    found = task_records(folder, settings.records)
    cells = [r for r in found if r.get('run') == 'pooled' and r.get('noise_model') and r.get('arm') == 'plugin']
    breakages = []
    for source in ('pr03', 'pr08'):
        for data in task_records(settings.records / source, settings.records):
            if data.get('case') == 3 and not data.get('control') and 'form' in data:
                data['_source'] = source
                breakages.append(data)
    rule = decide_form(cells, breakages)
    sha, dirty = sessions.toolframe_sha()
    cited = sorted(r['_rel'] for r in cells if r.get('latency_cell') == 'rule-alone')
    read = sorted({b['_rel'] for path in PATHS for form in FORMS for b in failure_records(breakages, path, form)})
    evidence = {k: v for k, v in (('cell_records', cited), ('case3_records', read)) if v}
    if not evidence:
        raise homes.SetupError(f'no cell record in {folder} and no case-3 record in pr03 or pr08')
    ran = sorted(b['_rel'] for path in PATHS for form in FORMS for b in failure_records(breakages, path, form)
                 if b.get('outcome') == 'ran')
    both = all(rule['outcome'][p] == 'form' for p in PATHS)
    data = {
        'harness': record.NA, 'harness_version': record.NA, 'binary_path': record.NA,
        'probe_id': f'{prefix}-form-rule', 'rep_id': 1, 'command': 'n/a',
        'expected': ('per path, the first form in the order venv exec, uv run, resident whose rule-alone cells meet '
                     'the 250 ms budget (upper end of the two-level interval of the warm added p95, in both '
                     'harnesses) and in which every failure case holds; the rule stops at a form whose cell reads no '
                     'verdict; a hook timeout of at least three times the largest cold sample of the form\'s '
                     'rule-alone cells, in whole seconds'),
        'observed': {k: rule[k] for k in ('outcome', 'form', 'stopped_at', 'hook_timeout_s', 'budget_met',
                                          'failure_cases_hold')} | {'breakages_that_ran': ran},
        'verdict': 'pass' if both else 'inconclusive',
        'evidence_paths': evidence, 'permission_setting': record.NA, 'invocation': sessions.runner_command(),
        'resolved_pip_path': record.NA, 'toolframe_sha': sha, 'craft_collection_sha': sessions.craft_sha(settings),
        'stub_version': stub_model.STUB_VERSION,
    }
    extra = dict(rule, toolframe_dirty=dirty, breakages_that_ran=ran,
                 cell_records={r['_rel']: {'harness': r['harness'], 'path': r['path'], 'form': r['form'],
                                           'warm_added_p95': r['added_ms']['warm']['p95'],
                                           'warm_added_p95_ci95': r['added_ms']['warm']['ci95'],
                                           'max_cold_ms': r.get('max_cold_ms'), 'no_verdict': r.get('no_verdict')}
                               for r in cells if r.get('latency_cell') == 'rule-alone' and r.get('path')})
    if not both:
        extra['owner_decides'] = {p: rule['outcome'][p] for p in PATHS if rule['outcome'][p] != 'form'}
    path = record.write(record.Record(**data, extra=extra), folder)
    print(f'{path.name}: outcome {rule["outcome"]}, form {rule["form"]}, hook timeout {rule["hook_timeout_s"]}')
    return 0 if both else 1


def windowed(what: str, action) -> int:
    settings = homes.settings()
    windows = settings.records / homes.task_of(settings.probe_root) / 'latency' / 'windows.jsonl'
    started = time.time()
    try:
        return action()
    finally:
        latency.note_window(windows, started, time.time(), what)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The probe plugins' table runs, hook-execution runs and form rule.")
    sub = parser.add_subparsers(dest='command', required=True)
    run = sub.add_parser('cases')
    run.add_argument('--plugin', required=True)
    run.add_argument('--cell')
    run.add_argument('--reps', type=int, default=3)
    run.add_argument('--rows', default='')
    run.add_argument('--hook-timeout', type=int, default=plugins.DEFAULT_HOOK_TIMEOUT_S)
    hook = sub.add_parser('hookexec')
    hook.add_argument('--hook-timeout', type=int, default=plugins.DEFAULT_HOOK_TIMEOUT_S)
    hook.add_argument('--cell', action='append')
    sub.add_parser('table-check')
    sub.add_parser('form-rule')
    args = parser.parse_args(argv)
    try:
        if args.command == 'cases':
            rows = tuple(int(r) for r in args.rows.split(',') if r) or None
            runner = TableRunner(args.plugin, args.reps, args.cell, rows, args.hook_timeout)
            return windowed(f'table run {args.plugin}', runner.run)
        if args.command == 'hookexec':
            cells = args.cell or record.cells('claude')
            return windowed('hook-execution run', lambda: hookexec(args.hook_timeout, cells))
        if args.command == 'table-check':
            settings = homes.settings()
            return refusal.table_check(f'{homes.probe_prefix(homes.task_of(settings.probe_root))}-table-check')
        return form_rule()
    except (homes.SetupError, KeyError) as error:
        print(f'setup error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
