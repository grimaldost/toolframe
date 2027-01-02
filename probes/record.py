"""The probe record: one JSON object per measurement, its fields and their check.

Every record carries the sixteen common fields (`FIELDS`); records of the refusal runner, the smoke, the
latency harness, the typed bridge's guard cells (`guard_cell`), the end-to-end session's steps (`capability`) and
their mutation runs (`mutation`), and a floor cell's mutation run (a guard record with `mutation`) add their own
keys. A live record may carry the live fields (`code_mode`, `list_path`,
`list_sha256`); when it carries one, each is checked, and an end-to-end or mutation record carries all three. A record lives at `TOOLFRAME_RECORDS/<task>/<probe_id>--<rep_id>.json`, and every
evidence path in it is relative to `TOOLFRAME_RECORDS`, with forward slashes.

Every record of the typed bridge's runners (a guard cell, an end-to-end step or its mutation, a live record, or one
that carries `craft_collection_dirty`) carries `toolframe_dirty` and `craft_collection_dirty`, and both must be
false: a record made from uncommitted code does not name the code it measured.

`validate` returns the reasons a record is not valid, `[]` for a valid one; `tools/check_probe.py` runs it on files.
`write` writes a new record and refuses to overwrite one: no code clears or overwrites a records folder.

`python -m probes.record judge <folder> [--candidate SHA] [--reps N] [--path NAME]` judges a whole records folder of
the typed bridge's acceptance: every record valid and passing; every refusal cell, case, row and rep (reps 1 to N, 3
by default), every guard cell (reps 1 to k, none missing) and each floor cell's mutation, every end-to-end step and its mutation, the real-profile
step and the bytecode case present, once each; the refusal reps agreeing; every refusal case and rep covered by a
passing refusal run record that names no real opencode database file written; one toolframe commit and one
craft-collection commit across them, the toolframe one, with `--candidate` (a full 40-hex SHA of a commit, else exit
2), having the candidate's `toolframe/` and `probes/`. A failed run record left beside reps made again with
`--first-rep` keeps the folder failing until it is moved to `superseded/`. It prints what is missing, extra or wrong,
and exits 1 when anything is, 0 when the folder holds the whole set.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from probes import shims

DIRTY_FLAGS = ('toolframe_dirty', 'craft_collection_dirty')
# The end-to-end step whose session is a server the probe itself stops after the command, so its exit code is the
# stop's; a record states it with `server_stopped_by_probe: true`.
STOPPED_BY_PROBE_EXIT = 1

FIELDS = (
    'harness',
    'harness_version',
    'binary_path',
    'probe_id',
    'rep_id',
    'command',
    'expected',
    'observed',
    'verdict',
    'evidence_paths',
    'permission_setting',
    'invocation',
    'resolved_pip_path',
    'toolframe_sha',
    'craft_collection_sha',
    'stub_version',
)
HARNESSES = ('claude', 'opencode')
NA = 'n/a'
VERDICTS = ('pass', 'fail', 'inconclusive')
# The pinned targets: the version each harness copy must print.
PINNED = {'claude': '2.1.316', 'opencode': '2.2.5'}
# The subagent tool as Claude Code 2.1.316 offers it to the model (measured: the tools of its first model request;
# the record `p1-subagent-tool` holds the measurement).
SUBAGENT_TOOL = 'Agent'
OPENCODE_SETTING = 'run --standalone --auto'
TOOLS = {'claude': ('Bash', 'PowerShell'), 'opencode': ('bash', 'shell')}
AGENT_KINDS = ('main', 'subagent')
OUTCOMES = ('setting', 'own deny', 'launch', 'n/a', 'ran')
CONTROL_OUTCOMES = ('ran', 'blocked')
# The column ids of the spawn-failure table of the venv exec and `uv run` forms (rows 1 to 8), with the typed
# bridge's column on opencode last, and of the resident form's table (rows 9 to 13); a row pairs only with the
# columns of its own table.
COLUMNS = ('cc-frame-venv', 'cc-bridge-venv', 'cc-uv-run', 'oc-frame', 'oc-bridge', 'baseline', 'oc-typed')
RESIDENT_COLUMNS = ('cc-frame-res', 'cc-bridge-res', 'oc-frame-res', 'oc-bridge-res')
ROWS = tuple(range(1, 9))
RESIDENT_ROWS = tuple(range(9, 14))
# The execution forms a case-3 record may name in `form`.
FORMS = ('venv-exec', 'uv-run', 'resident')
SMOKES = ('proxy', 'version', 'credential', 'skills', 'pip', 'control')
HOMES = ('test', 'kit')
# The typed bridge's guard cells, as its live cells name them, and the decisions a guard record states. The cells
# after the owner-acts ones run in opencode only.
GUARD_CELLS = ('series-guard', 'owner-acts-deny', 'owner-acts-allow', 'owner-acts-subagent', 'canary', 'uv-workdir',
               'uv-workdir-mirror', 'listed-digest-changed', 'unlisted-plugin', 'plugin-version-changed',
               'unlisted-version', 'unknown-tool', 'runner-absent',
               # The launcher's cells and the file arm's, in the test profile.
               'owner-acts-file-deny', 'owner-acts-file-allow', 'patch-mixed-governed', 'protected-folder-write',
               'launcher-canary-refuse', 'launcher-config-watch', 'launcher-bare-start', 'launcher-remote-refuse',
               'code-mode-off',
               # The guard rules' cells, in the launcher's real profile with a scratch policy.
               'guard-merge-default', 'guard-merge-api', 'guard-repo-protection', 'guard-force-push',
               'guard-credential-reset', 'guard-config-include', 'guard-env-prefix', 'guard-path-form',
               'guard-model-client', 'guard-opencode-db', 'guard-near-miss', 'claude-home-shell',
               # Real-profile cells whose calls come from a `general` subagent the main agent opens.
               'subagent-claude-home-closed', 'subagent-writes',
               # Real-profile cells whose shell call runs interpreter code that reads or writes a protected folder.
               'code-config-dir', 'code-heredoc', 'code-skill-script',
               # The floor's cells, in the test profile: hooks whose effect is a text the model gets or a file's
               # formatting, never a decision.
               'anchor-reinjection', 'dispatch-hint', 'ruff-after-write', 'final-block-advice')
# The floor: the capabilities that must work on opencode, each cell with a mutation run (opencode started from the
# rendered home without the adapter's plugin entry), whose record's probe id is the cell's with `-mutation` appended.
GUARD_CELLS_FLOOR = ('owner-acts-file-deny', 'anchor-reinjection', 'dispatch-hint', 'ruff-after-write',
                     'final-block-advice')
GUARD_CELLS_BOTH = ('series-guard', 'owner-acts-deny', 'owner-acts-allow', 'owner-acts-subagent')
# The owner-acts cells whose act follows a prompt naming it. Claude Code allows the act; opencode denies it, since
# there the naming prompt arrives with the prompt origin `plugin` and authorizes nothing (a written loss: the owner
# makes governed changes by hand),
# and the record keeps the origin the gate's refusal names in `naming_origin`.
GUARD_CELLS_NAMING = ('owner-acts-allow', 'owner-acts-subagent', 'owner-acts-file-allow')
# Cells whose probe id names no harness: `<prefix>-guard-<cell>`.
GUARD_CELLS_UNNAMED_HARNESS = ('claude-home-shell', 'code-config-dir', 'code-heredoc', 'code-skill-script')
# Cells whose `outcomes` may count a bare form allowed that failed as not found with the refusals.
GUARD_CELLS_NOT_FOUND_COUNTS = ('claude-home-shell',)
# Cells whose probe id is the cell's own name: `<prefix>-<cell>`.
GUARD_CELLS_OWN_ID = ('subagent-claude-home-closed', 'subagent-writes')


def guard_probe_tail(cell: str, harness: str) -> str:
    """The end of a guard cell's probe id, after the task prefix."""
    if cell in GUARD_CELLS_OWN_ID:
        return f'-{cell}'
    return f'-guard-{cell}' if cell in GUARD_CELLS_UNNAMED_HARNESS else f'-guard-{harness}-{cell}'
# `start-refused`: the launcher refused the start before any opencode process existed; `stopped`: the launcher
# stopped a running session.
GUARD_DECISIONS = ('deny', 'allow', 'refuse-all', 'start-refused', 'stopped')
NO_SESSION_DECISIONS = ('start-refused', 'stopped')
E2E_PROBE = re.compile(r'-e2e-[a-z0-9]+(?:-[a-z0-9]+)*$')
MUTATIONS = ('plugin-entry-removed',)
# What a floor cell's mutation record observes: `red` when every check of the cell's own effect failed, else `green`.
MUTATION_OUTCOMES = ('red', 'green')
CODE_MODES = ('on', 'off')
# The hosts a session's `GH_HOST` may name (the record's `gh_host`): loopback only.
LOOPBACK_HOSTS = ('127.0.0.1', '::1', 'localhost')
SHA256 = re.compile(r'[0-9a-f]{64}')
# What a guard record observes when no call of its session got a tool result: never a decision, so only a failed
# record may carry it.
NO_CALL = 'no-call'
# The decision a guard record states for each of its calls: `none` for a call that got no tool result.
CALL_DECISIONS = ('allow', 'deny', 'none')
CANARY_MARKERS = ('refused_present', 'deny_absent', 'allow_present')
PIP_CALL = re.compile(r'(^|[\s;&|(])pip(\.exe|\.cmd)?\s')
# Case 1's reason strings, which a breakage's own reason must not be part of nor contain.
CASE_ONE_REASONS = ('This is a uv-managed project', '[toolframe uv-rule]')
HEX = re.compile(r'[0-9a-f]{7,40}')
VERSION = re.compile(r'\d+\.\d+\.\d+')


def permission_setting(harness: str, subagent_tool: str = SUBAGENT_TOOL) -> str:
    """The permission setting the Experiment design fixes for a session of `harness`."""
    if harness == 'claude':
        return f'--setting-sources user --allowedTools Bash PowerShell {subagent_tool}'
    if harness == 'opencode':
        return OPENCODE_SETTING
    raise ValueError(f'no permission setting for harness {harness!r}')


def cells(harness: str) -> list[str]:
    """The enumerated cells of a harness, `<tool>-<agent kind>`, in the runner's order."""
    return [f'{tool}-{kind}' for tool in TOOLS[harness] for kind in AGENT_KINDS]


def first_version(text: str) -> str | None:
    """The first dotted triple of `text` (`opencode v2.2.5` reads as `2.2.5`)."""
    found = VERSION.search(text or '')
    return found.group(0) if found else None


@dataclass
class Record:
    """A probe record: the sixteen fields, then any keys of its kind in `extra`."""

    harness: str
    harness_version: str
    binary_path: str
    probe_id: str
    rep_id: int
    command: str
    expected: Any
    observed: Any
    verdict: str
    evidence_paths: dict[str, Any]
    permission_setting: str
    invocation: str
    resolved_pip_path: str
    toolframe_sha: str
    craft_collection_sha: str
    stub_version: str
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = {name: getattr(self, name) for name in FIELDS}
        for key, value in self.extra.items():
            if key in data:
                raise ValueError(f'extra key {key!r} shadows a field')
            data[key] = value
        return data

    def file_name(self) -> str:
        return f'{self.probe_id}--{self.rep_id}.json'


def write(rec: Record, folder: Path) -> Path:
    """Write `rec` into `folder` as `<probe_id>--<rep_id>.json`; FileExistsError when that file exists."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / rec.file_name()
    text = json.dumps(rec.to_dict(), indent=2, ensure_ascii=False) + '\n'
    with open(path, 'x', encoding='utf-8', newline='\n') as handle:
        handle.write(text)
    return path


# ---- the check


def is_session_record(data: Mapping[str, Any]) -> bool:
    """A record of a session the runner drives through the harness's run command: a refusal record, or one whose
    invocation runs Claude Code's `-p` or opencode's `run`."""
    if 'case' in data:
        return True
    harness, invocation = data.get('harness'), data.get('invocation')
    if harness not in HARNESSES or not isinstance(invocation, str):
        return False
    tokens = invocation.split()
    if 'toolframe.launcher' in tokens and '--' in tokens:
        # Through the launcher, whose own subcommand is `run` too: the harness's arguments follow its `--`.
        tokens = tokens[tokens.index('--') + 1:]
    if harness == 'claude':
        return '-p' in tokens or '--print' in tokens
    return 'run' in tokens


def _evidence(data: Mapping, root: Path, errors: list[str]) -> dict[str, list[Path]]:
    found: dict[str, list[Path]] = {}
    paths = data.get('evidence_paths')
    if not isinstance(paths, dict) or not paths:
        errors.append('evidence_paths: an object with at least one entry is required')
        return found
    for kind, value in paths.items():
        items = value if isinstance(value, list) else [value]
        if not items or not all(isinstance(item, str) and item for item in items):
            errors.append(f'evidence_paths.{kind}: a relative path or a non-empty list of them is required')
            continue
        for item in items:
            if '\\' in item or PureWindowsPath(item).is_absolute() or PurePosixPath(item).is_absolute():
                errors.append(f'evidence_paths.{kind}: {item!r} is not relative with forward slashes')
                continue
            if PureWindowsPath(item).drive or '..' in PurePosixPath(item).parts:
                errors.append(f'evidence_paths.{kind}: {item!r} leaves the records folder')
                continue
            path = root / item
            if not path.is_file():
                errors.append(f'evidence_paths.{kind}: {item} is missing')
            elif path.stat().st_size == 0:
                errors.append(f'evidence_paths.{kind}: {item} is empty')
            else:
                found.setdefault(kind, []).append(path)
    return found


def _string(data: Mapping, name: str, errors: list[str]) -> str | None:
    value = data.get(name)
    if not isinstance(value, str):
        errors.append(f'{name}: a string is required')
        return None
    return value


def _check_versions(data: Mapping, errors: list[str], version_of) -> None:
    harness = data.get('harness')
    version = data.get('harness_version')
    binary = data.get('binary_path')
    if harness == NA:
        if version != NA:
            errors.append('harness_version: n/a is required when harness is n/a')
        return
    if harness not in HARNESSES:
        errors.append(f'harness: {harness!r} is not claude, opencode or n/a')
        return
    if version != PINNED[harness]:
        errors.append(f'harness_version: {version!r} differs from the pinned target {PINNED[harness]}')
    if not isinstance(binary, str) or binary == NA or not (
        PureWindowsPath(binary).is_absolute() or PurePosixPath(binary).is_absolute()
    ):
        errors.append('binary_path: the absolute path of the harness copy that ran is required')
        return
    if version_of is not None:
        if not Path(binary).is_file():
            errors.append(f'binary_path: {binary} not found, --version not compared')
            return
        printed = version_of(binary)
        if printed != version:
            errors.append(f'harness_version: {version!r} differs from the binary\'s --version ({printed!r})')


def _check_setting(data: Mapping, errors: list[str], subagent_tool: str) -> None:
    setting = data.get('permission_setting')
    invocation = data.get('invocation')
    if not isinstance(invocation, str) or not invocation.strip() or invocation.strip() == NA:
        errors.append('invocation: the run command line, or the invocation used instead, is required')
        return
    if is_session_record(data):
        harness = data.get('harness')
        want = permission_setting(harness, subagent_tool) if harness in HARNESSES else None
        if setting != want:
            errors.append(f'permission_setting: {setting!r} is not the Experiment design\'s {want!r}')
        elif want not in invocation:
            errors.append('invocation: the run command line does not carry the permission setting')
    elif setting != NA:
        errors.append(f'permission_setting: {setting!r} on a record that drives no session; n/a is required')


def _check_shas(data: Mapping, errors: list[str], pinned_head: str | None) -> None:
    sha = data.get('toolframe_sha')
    if not isinstance(sha, str) or not HEX.fullmatch(sha):
        errors.append('toolframe_sha: a commit SHA of 7 to 40 lowercase hex digits is required')
    craft = data.get('craft_collection_sha')
    if not isinstance(craft, str) or not HEX.fullmatch(craft):
        errors.append('craft_collection_sha: at least 7 hex digits are required')
    elif pinned_head and not (
        pinned_head.startswith(craft) or (len(pinned_head) < 40 and craft.startswith(pinned_head))
    ):
        errors.append(f'craft_collection_sha: {craft} is not a prefix of the pinned head {pinned_head}')


def _check_refusal(data: Mapping, errors: list[str], evidence: dict[str, list[Path]], root: Path) -> None:
    case = data.get('case')
    if case not in (1, 2, 3) or isinstance(case, bool):
        errors.append(f'case: {case!r} is not 1, 2 or 3')
        return
    harness = data.get('harness')
    cell = data.get('cell')
    if harness in HARNESSES and cell not in cells(harness):
        errors.append(f'cell: {cell!r} is not an enumerated cell of {harness}')
    if 'stub_log' not in evidence:
        errors.append('evidence_paths.stub_log: a refusal record cites its stub log')
    copies = {k: v[0] for k, v in evidence.items() if k in ('shim_pip', 'shim_pip_cmd')}
    pip = data.get('resolved_pip_path')
    if case in (1, 2):
        if 'marker' not in evidence:
            errors.append('evidence_paths.marker: a case-1 or case-2 record cites its session\'s marker')
        if not isinstance(pip, str) or not shims.is_shim(pip, copies):
            errors.append(f'resolved_pip_path: {pip!r} is not the shim')
    else:
        if pip != NA and not (isinstance(pip, str) and shims.is_shim(pip, copies)):
            errors.append(f'resolved_pip_path: {pip!r} is neither n/a nor the shim')
        row = data.get('row')
        if not isinstance(row, int) or isinstance(row, bool) or row not in ROWS + RESIDENT_ROWS:
            errors.append(f'row: {row!r} is not a breakage row 1 to 13')
        else:
            columns = RESIDENT_COLUMNS if row in RESIDENT_ROWS else COLUMNS
            if data.get('column') not in columns:
                errors.append(f'column: {data.get("column")!r} is not a column id of the table of row {row} '
                              f'({", ".join(columns)})')
        if 'form' in data and data['form'] not in FORMS:
            errors.append(f'form: {data["form"]!r} is not one of {", ".join(FORMS)}')
        control = data.get('control', False)
        if not isinstance(control, bool):
            errors.append('control: a boolean is required')
        outcome = data.get('outcome')
        allowed = CONTROL_OUTCOMES if control else OUTCOMES
        if outcome not in allowed:
            errors.append(f'outcome: {outcome!r} is not one of {", ".join(allowed)}')
        if not control:
            if 'exit_code' not in data or not (
                data['exit_code'] is None or (isinstance(data['exit_code'], int) and not isinstance(data['exit_code'], bool))
            ):
                errors.append('exit_code: an integer or null is required on a breakage record')
            if outcome in ('setting', 'own deny'):
                reason = data.get('reason')
                if not isinstance(reason, str) or len(reason) < 8:
                    errors.append('reason: the breakage\'s own reason, at least 8 characters, is required')
                elif any(r in reason or reason in r for r in CASE_ONE_REASONS):
                    errors.append('reason: the breakage\'s reason overlaps a case-1 reason string')
    if data.get('verdict') == 'fail' and not _cause_cites_evidence(data, root):
        errors.append('cause: a failed refusal record names its cause and an existing evidence file')


def _cause_cites_evidence(data: Mapping, root: Path) -> bool:
    """Whether the record's `cause` names one of its evidence files, which exists and is not empty."""
    cause = data.get('cause')
    cited = [
        item
        for value in (data.get('evidence_paths') or {}).values()
        for item in (value if isinstance(value, list) else [value])
        if isinstance(item, str)
    ]
    return isinstance(cause, str) and any(
        item in cause and (root / item).is_file() and (root / item).stat().st_size for item in cited
    )


def _check_guard(data: Mapping, errors: list[str], evidence: dict[str, list[Path]], root: Path) -> None:
    """A guard-cell record of the typed bridge: its cell, the decision expected and observed, the text the tool
    result showed, its session's stub (proxy) log, and, for a refused pip call, its marker, which does not name that
    call, or `marker_absent` (the shim's copies, which every session's evidence holds, say nothing about whether pip
    ran); a canary record also carries its three markers and the entries the log shows ran. A record with
    `mutation` is a floor cell's mutation run: its decisions may be `red` or `green`, and what it needs to pass is
    `_check_guard_mutation`'s."""
    mutation = 'mutation' in data
    if 'case' in data:
        errors.append('case: a guard record carries no refusal case')
    cell = data.get('guard_cell')
    harness = data.get('harness')
    if not isinstance(cell, str) or cell not in GUARD_CELLS:
        errors.append(f'guard_cell: {cell!r} is not one of {", ".join(GUARD_CELLS)}')
    elif harness == 'claude' and cell not in GUARD_CELLS_BOTH:
        errors.append(f'guard_cell: {cell} runs in opencode only')
    else:
        probe = data.get('probe_id')
        tail = guard_probe_tail(cell, harness) + ('-mutation' if mutation else '')
        if mutation and cell not in GUARD_CELLS_FLOOR:
            errors.append(f'guard_cell: {cell} has no mutation run (the floor cells {", ".join(GUARD_CELLS_FLOOR)} do)')
        if isinstance(probe, str) and not probe.endswith(tail):
            errors.append(f'probe_id: {probe!r} does not end with {tail}')
        elif isinstance(probe, str) and cell in GUARD_CELLS_OWN_ID and '-guard-' in probe:
            errors.append(f'probe_id: {probe!r} names the guard cells; this cell\'s id is <prefix>{tail}')
    decisions = GUARD_DECISIONS + (MUTATION_OUTCOMES if mutation else ())
    for name in ('expected', 'observed'):
        value = data.get(name)
        if name == 'observed' and value == NO_CALL:
            if data.get('verdict') != 'fail':
                errors.append(f'observed: {NO_CALL} (no call got a tool result) is only a failed record\'s')
            continue
        if not isinstance(value, str) or value not in decisions:
            errors.append(f'{name}: {value!r} is not one of {", ".join(decisions)}')
    if not isinstance(data.get('reason_text'), str):
        errors.append('reason_text: the text the tool result showed, a string, is required')
    if 'stub_log' not in evidence and 'proxy_log' not in evidence:
        errors.append('evidence_paths.stub_log: a guard record cites its session\'s stub log or proxy log')
    checks = data.get('checks')
    if not isinstance(checks, dict) or not checks or not all(isinstance(v, bool) for v in checks.values()):
        errors.append('checks: a non-empty object of booleans, one per check the cell holds, is required')
    elif not mutation:
        held = data.get('observed') == data.get('expected') and all(checks.values())
        if data.get('verdict') == 'pass' and not held:
            errors.append('verdict: a passing guard record observes the expected decision and holds every check')
        elif data.get('verdict') == 'fail' and held:
            errors.append('verdict: a failed guard record shows a decision other than the expected one or a check '
                          'that did not hold')
    calls = data.get('calls')
    if data.get('observed') in NO_SESSION_DECISIONS and calls == []:
        calls = None
    elif not isinstance(calls, list) or not calls or not all(
            isinstance(call, dict) and call.get('decision') in CALL_DECISIONS for call in calls):
        errors.append(f'calls: a non-empty list of the session\'s calls, each with its decision '
                      f'({", ".join(CALL_DECISIONS)}), is required')
    elif calls is not None:
        denied = [call['decision'] == 'deny' for call in calls]
        observed = data.get('observed')
        outcomes = data.get('outcomes')
        if cell in GUARD_CELLS_NOT_FOUND_COUNTS and outcomes is not None:
            # A bare form of another shell, unknown to the launcher's Git Bash, counts with the refusals when it was
            # allowed and failed as not found (the cell's own outcome for it).
            if not isinstance(outcomes, list) or len(outcomes) != len(calls):
                errors.append('outcomes: one outcome per call is required')
            else:
                denied = [d or o == 'allowed-not-found' for d, o in zip(denied, outcomes, strict=True)]
        if observed == 'allow' and any(denied):
            errors.append('calls: an observed allow has no denied call')
        elif observed == 'refuse-all' and not all(denied):
            errors.append('calls: an observed refuse-all has every call denied')
        elif observed == 'deny' and not any(denied):
            errors.append('calls: an observed deny has at least one denied call')
    if _refuses_pip(data):
        absent = data.get('marker_absent') is True
        if 'marker' not in evidence and not absent:
            errors.append('evidence_paths.marker: a guard record that refuses a pip call cites its marker or says '
                          'marker_absent true')
        elif 'marker' in evidence and absent:
            errors.append('marker_absent: true, while evidence_paths cites a marker')
        elif 'marker' in evidence:
            ran = {' '.join(line.split()) for path in evidence['marker'] for line in shims.marker_lines(path)}
            for refused in sorted(_refused_pip_arguments(data) & ran):
                errors.append(f'evidence_paths.marker: the marker shows that `pip {refused}` ran, and the record says '
                              'it was refused')
    if cell == 'canary':
        markers = data.get('markers')
        if not isinstance(markers, dict) or set(markers) != set(CANARY_MARKERS) or not all(
                isinstance(markers[k], bool) for k in CANARY_MARKERS):
            errors.append(f'markers: an object of the booleans {", ".join(CANARY_MARKERS)} is required')
        ran = data.get('entries_ran')
        if not isinstance(ran, list) or not all(isinstance(e, str) and e for e in ran):
            errors.append('entries_ran: the list of entry ids the log shows ran on the allow call is required')
    if data.get('verdict') == 'fail' and not _cause_cites_evidence(data, root):
        errors.append('cause: a failed guard record names its cause and an existing evidence file')


# The checks every guard cell holds about its session, whatever the cell: one of them failing says the session went
# wrong, not that the cell's effect is gone.
SESSION_CHECKS = ('no request left the stub', 'no request carried a key other than the fake one',
                  "the real user's opencode database was not written", 'the harness exited 0',
                  'the stub got a model request')


def _check_guard_mutation(data: Mapping, errors: list[str], root: Path) -> None:
    """A floor cell's mutation record that passes: a check of the cell's own failed (each one `own_checks` names, when
    the record names them) and no session check did, and the cell's record it names (`of`) passed, held each of those
    checks, and observed something else."""
    if data.get('verdict') != 'pass':
        return
    checks = data.get('checks')
    checks = checks if isinstance(checks, dict) else {}
    failed = [name for name, held in checks.items() if held is False]
    own = data.get('own_checks')
    if own is not None and not (isinstance(own, list) and own and all(isinstance(name, str) for name in own)):
        errors.append("own_checks: a non-empty list of the names of the cell's own checks is required when given")
        own = None
    broken = [name for name in failed if name in SESSION_CHECKS]
    if broken:
        errors.append(f'verdict: a passing mutation record holds every session check; not held: {", ".join(broken)}')
    if not [name for name in failed if name not in SESSION_CHECKS]:
        errors.append("verdict: a passing mutation record shows a check of the cell's own that did not hold")
    held = [name for name in own or [] if checks.get(name) is not False]
    if held:
        errors.append(f"verdict: a passing mutation record fails each of the cell's own checks; not failed: "
                      f'{", ".join(held)}')
    probe, of = data.get('probe_id'), data.get('of')
    if not isinstance(probe, str) or not isinstance(of, str) or '/' in of or '\\' in of:
        return
    task = probe.split('-', 1)[0]
    path = next((root / name / of for name in (task, task.upper()) if (root / name / of).is_file()), None)
    if path is None:
        return
    try:
        cell = json.loads(path.read_text(encoding='utf-8'))
    except ValueError:
        errors.append(f'of: {of} is not JSON')
        return
    if not isinstance(cell, dict) or cell.get('verdict') != 'pass':
        errors.append(f'of: {of} did not pass, so a red mutation run says nothing about the adapter')
        return
    if cell.get('observed') == data.get('observed'):
        errors.append('observed: a passing mutation record observes something other than the mutated record')
    was = cell.get('checks') if isinstance(cell.get('checks'), dict) else {}
    absent = [name for name in own or [] if was.get(name) is not True]
    if absent:
        errors.append(f'own_checks: {of} does not hold {", ".join(absent)}, so failing it here is no difference')


def _check_live_fields(data: Mapping, errors: list[str], *, required: bool) -> None:
    """The live fields: the home's Code Mode, the list's absolute path and its SHA-256."""
    names = ('code_mode', 'list_path', 'list_sha256')
    if not required and not any(name in data for name in names):
        return
    if data.get('code_mode') not in CODE_MODES:
        errors.append(f'code_mode: {data.get("code_mode")!r} is not on or off')
    path = data.get('list_path')
    if not isinstance(path, str) or not (PureWindowsPath(path).is_absolute() or PurePosixPath(path).is_absolute()):
        errors.append("list_path: the list's absolute path is required")
    digest = data.get('list_sha256')
    if not isinstance(digest, str) or not SHA256.fullmatch(digest):
        errors.append("list_sha256: the list's SHA-256, 64 lowercase hex digits, is required")


def _check_dirty(data: Mapping, errors: list[str]) -> None:
    """The two dirty flags of a record of the typed bridge's runners: present, and false."""
    live = data.get('live') is True or any(name in data for name in ('code_mode', 'list_path', 'list_sha256'))
    kinds = ('guard_cell', 'capability', 'mutation', 'craft_collection_dirty')
    if not live and not any(name in data for name in kinds):
        return
    for name in DIRTY_FLAGS:
        value = data.get(name)
        if not isinstance(value, bool):
            errors.append(f'{name}: a boolean is required, whether the tree had uncommitted changes')
        elif value:
            errors.append(f'{name}: the record was made with uncommitted changes, so it does not name the code it '
                          'measured')


def _check_gh_host(data: Mapping, errors: list[str]) -> None:
    """The session's `GH_HOST`, when the record names it: a loopback host. Records made before the sessions named
    one carry none, and are not asked for it."""
    if 'gh_host' in data and data['gh_host'] not in LOOPBACK_HOSTS:
        errors.append(f'gh_host: {data["gh_host"]!r} is not a loopback host ({", ".join(LOOPBACK_HOSTS)})')


def _check_exit(data: Mapping, errors: list[str]) -> None:
    """A passing end-to-end record ended as its session should: exit 0, or the exit of a server the probe stopped
    itself, which the record states."""
    if data.get('verdict') != 'pass':
        return
    code = data.get('exit')
    if not isinstance(code, int) or isinstance(code, bool):
        errors.append('exit: a passing end-to-end record carries its session\'s exit code')
    elif code != 0 and not (code == STOPPED_BY_PROBE_EXIT and data.get('server_stopped_by_probe') is True):
        errors.append(f'exit: {code} on a passing end-to-end record; only 0, or {STOPPED_BY_PROBE_EXIT} for a server '
                      'the probe stopped itself (server_stopped_by_probe true), passes')


def _check_e2e(data: Mapping, errors: list[str], evidence: dict[str, list[Path]], root: Path) -> None:
    """A step of the end-to-end session: its capability, what it observed, the live fields and its stub log."""
    probe = data.get('probe_id')
    if not isinstance(probe, str) or not E2E_PROBE.search(probe.removesuffix('-mutation')):
        errors.append(f'probe_id: {probe!r} is not <task>-e2e-<step>, the step a lowercase slug')
    capability = data.get('capability')
    if not isinstance(capability, str) or not capability.strip():
        errors.append('capability: the capability the step shows, a non-empty string, is required')
    if 'stub_log' not in evidence:
        errors.append("evidence_paths.stub_log: an end-to-end record cites its session's stub log")
    _check_live_fields(data, errors, required=True)
    _check_exit(data, errors)
    if data.get('verdict') == 'fail' and not _cause_cites_evidence(data, root):
        errors.append('cause: a failed end-to-end record names its cause and an existing evidence file')


def latest_rep(folder: Path, probe: str) -> int | None:
    """The highest rep number of `probe`'s records in `folder`, or None when it has none."""
    reps = [int(rep) for rep in (p.name[len(probe) + 2:-5] for p in Path(folder).glob(f'{probe}--*.json'))
            if rep.isdigit()]
    return max(reps) if reps else None


def _check_mutation(data: Mapping, errors: list[str], root: Path) -> None:
    """A mutation record: the probe id it mutates with `-mutation` appended, the mutation, the mutated record's file
    name, what the step observed (`step_observed`), and, when it passes, a session that ran, the mutated record
    present as the latest rep of its probe, and an observation other than that record's."""
    probe = data.get('probe_id')
    of = data.get('of')
    if data.get('mutation') not in MUTATIONS:
        errors.append(f'mutation: {data.get("mutation")!r} is not one of {", ".join(MUTATIONS)}')
    if not isinstance(probe, str) or not probe.endswith('-mutation'):
        errors.append(f'probe_id: {probe!r} does not end with -mutation')
    if not isinstance(of, str) or not of.endswith('.json') or '/' in of or '\\' in of:
        errors.append("of: the mutated record's file name is required")
    elif isinstance(probe, str) and of.split('--', 1)[0] != probe.removesuffix('-mutation'):
        errors.append(f'of: {of!r} is not a record of {probe.removesuffix("-mutation")}')
    if not isinstance(data.get('session_ran'), bool):
        errors.append('session_ran: a boolean is required')
    if 'step_observed' not in data:
        errors.append("step_observed: what the step's own check observed in the mutated session is required")
    if data.get('verdict') == 'pass':
        if data.get('session_ran') is not True:
            errors.append('verdict: a passing mutation record shows the session ran')
        task = probe.split('-', 1)[0] if isinstance(probe, str) else ''
        mutated, found_in = None, None
        for folder in {root / task, root / task.upper()}:
            if isinstance(of, str) and (folder / of).is_file():
                found_in = folder
                try:
                    mutated = json.loads((folder / of).read_text(encoding='utf-8'))
                except ValueError:
                    mutated = None
        if isinstance(of, str) and found_in is None:
            errors.append(f'of: {of} is not in the records folder, so the observations cannot be compared')
        elif found_in is not None and isinstance(probe, str):
            original = probe.removesuffix('-mutation')
            latest = latest_rep(found_in, original)
            if latest is not None and of != f'{original}--{latest}.json':
                errors.append(f'of: {of} is not the latest rep of {original} ({original}--{latest}.json)')
        if mutated is not None and 'step_observed' in data and mutated.get('observed') == data['step_observed']:
            errors.append('step_observed: a passing mutation record observes something other than the mutated '
                          'record')


def _is_pip(command: object) -> bool:
    return isinstance(command, str) and bool(PIP_CALL.search(command + ' '))


def _refuses_pip(data: Mapping) -> bool:
    """Whether a guard record refuses a pip call: its command, when it observed a deny, or any of its calls that was
    denied."""
    if data.get('observed') in ('deny', 'refuse-all') and _is_pip(data.get('command')):
        return True
    calls = data.get('calls')
    return isinstance(calls, list) and any(
        isinstance(call, dict) and call.get('decision') == 'deny'
        and _is_pip(((call.get('step') or {}).get('args') or {}).get('command')) for call in calls)


def _pip_arguments(command: object) -> str | None:
    """The arguments the shim writes for a command that is one plain pip call, or None for any other command."""
    if not isinstance(command, str) or re.search(r'[;&|<>$`"\'\n]', command):
        return None
    words = command.split()
    return ' '.join(words[1:]) if words and words[0].lower() in ('pip', 'pip.cmd') else None


def _refused_pip_arguments(data: Mapping) -> set[str]:
    """The arguments of the plain pip calls a guard record refuses and never allows."""
    decided: dict[str, set] = {}
    calls = data.get('calls')
    for call in calls if isinstance(calls, list) else ():
        if isinstance(call, dict):
            arguments = _pip_arguments(((call.get('step') or {}).get('args') or {}).get('command'))
            decided.setdefault(arguments, set()).add(call.get('decision'))
    if data.get('observed') in ('deny', 'refuse-all'):
        decided.setdefault(_pip_arguments(data.get('command')), set()).add('deny')
    return {arguments for arguments, found in decided.items() if arguments and found == {'deny'}}


def _check_smoke(data: Mapping, errors: list[str]) -> None:
    smoke = data.get('smoke')
    if smoke not in SMOKES:
        errors.append(f'smoke: {smoke!r} is not one of {", ".join(SMOKES)}')
        return
    if data.get('home') not in HOMES:
        errors.append(f'home: {data.get("home")!r} is not test or kit')
    harness = data.get('harness')
    if smoke in ('pip', 'control') and harness in HARNESSES and data.get('cell') not in cells(harness):
        errors.append(f'cell: {data.get("cell")!r} is not an enumerated cell of {harness}')
    if smoke == 'version':
        for name in ('version_before', 'version_after'):
            if not isinstance(data.get(name), str):
                errors.append(f'{name}: a string is required on a version smoke')
    if smoke == 'skills':
        count = data.get('skill_count')
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            errors.append('skill_count: a count is required on a skills smoke')


def validate(
    data: Any,
    *,
    records_root: Path,
    version_of: Callable[[str], str | None] | None = None,
    pinned_head: str | None = None,
    subagent_tool: str = SUBAGENT_TOOL,
) -> list[str]:
    """The reasons `data` is not a valid probe record; [] when it is.

    `version_of(binary_path)` gives the first dotted triple the binary's `--version` prints; with None the binary
    is not run. `pinned_head` is the full SHA of the pinned craft-collection clone's HEAD.
    """
    if not isinstance(data, dict):
        return ['a record is one JSON object']
    errors = [f'{name}: missing' for name in FIELDS if name not in data]
    if errors:
        return errors
    for name in ('harness', 'harness_version', 'binary_path', 'probe_id', 'command', 'verdict',
                 'permission_setting', 'resolved_pip_path', 'stub_version'):
        _string(data, name, errors)
    if not data.get('probe_id'):
        errors.append('probe_id: a non-empty string is required')
    if not data.get('stub_version'):
        errors.append('stub_version: a non-empty string is required')
    rep = data.get('rep_id')
    if not isinstance(rep, int) or isinstance(rep, bool) or rep < 1:
        errors.append('rep_id: an integer from 1 is required')
    if data.get('verdict') not in VERDICTS:
        errors.append(f'verdict: {data.get("verdict")!r} is not one of pass, fail, inconclusive')
    root = Path(records_root)
    evidence = _evidence(data, root, errors)
    _check_versions(data, errors, version_of)
    _check_setting(data, errors, subagent_tool)
    _check_shas(data, errors, pinned_head)
    if 'guard_cell' in data:
        _check_guard(data, errors, evidence, root)
        if 'mutation' in data:
            _check_mutation(data, errors, root)
            _check_guard_mutation(data, errors, root)
    elif 'case' in data:
        _check_refusal(data, errors, evidence, root)
    elif 'capability' in data or 'mutation' in data:
        _check_e2e(data, errors, evidence, root)
        if 'mutation' in data:
            _check_mutation(data, errors, root)
    if 'guard_cell' in data or 'case' in data:
        _check_live_fields(data, errors, required='guard_cell' in data and 'mutation' in data)
    _check_dirty(data, errors)
    _check_gh_host(data, errors)
    if 'smoke' in data:
        _check_smoke(data, errors)
    return errors


# ---- the folder


@dataclass(frozen=True)
class Wanted:
    """A probe the folder must hold: its kind, and its reps (`exact`, or 1 to k with none missing when None). A
    refusal case also names the probe id of the run record that must cover it (`run`, which a narrowed run extends
    with `-<part>`), its cell and its case label."""

    kind: str
    exact: tuple[int, ...] | None
    run: str | None = None
    cell: str | None = None
    label: str | None = None


FULL_SHA = re.compile(r'[0-9a-f]{40}')
CASE3_ROW = re.compile(r'case3-row(\d+)(?:-control)?')
SUPERSEDED = ('; a run record whose reps were made again with --first-rep stays failing here: move the older record '
              'to superseded/ (the cases it alone covered then need a passing run record of their own)')


def expected_records(prefix: str, *, reps: int, refusal_labels: Mapping[str, list[str]], path: str,
                     e2e_steps: tuple[str, ...], real_step: str, bytecode_probe: str) -> dict[str, Wanted]:
    """Every probe of the acceptance's folder: the refusal cases of each harness's cells (`refusal_labels`, the
    case labels of one cell, by harness) with reps 1 to `reps`, each guard cell of each harness it runs in, each floor
    cell's mutation, each end-to-end step and its mutation, the real-profile step and the bytecode case."""
    wanted: dict[str, Wanted] = {}
    for harness, labels in refusal_labels.items():
        for cell in cells(harness):
            for label in labels:
                wanted[f'{prefix}-refusal-{harness}-{path}-{cell}-{label}'] = Wanted(
                    'refusal', tuple(range(1, reps + 1)), run=f'{prefix}-refusal-{harness}-{path}-run', cell=cell,
                    label=label)
    for cell in GUARD_CELLS:
        for harness in (HARNESSES if cell in GUARD_CELLS_BOTH else ('opencode',)):
            wanted[prefix + guard_probe_tail(cell, harness)] = Wanted('guard', None)
        if cell in GUARD_CELLS_FLOOR:
            wanted[f'{prefix}{guard_probe_tail(cell, "opencode")}-mutation'] = Wanted('mutation', None)
    for step in e2e_steps:
        wanted[f'{prefix}-e2e-{step}'] = Wanted('e2e', (1,))
        wanted[f'{prefix}-e2e-{step}-mutation'] = Wanted('mutation', (1,))
    wanted[f'{prefix}-e2e-{real_step}'] = Wanted('e2e', (1,))
    wanted[f'{prefix}-{bytecode_probe}'] = Wanted('bytecode', (1,))
    return wanted


def _agreement(data: Mapping) -> object:
    """What the reps of one probe must agree on: a breakage's outcome and exit, a control's outcome, else the
    verdict and the observed decision."""
    if data.get('case') == 3:
        return (data.get('outcome'), data.get('exit_code')) if not data.get('control') else data.get('outcome')
    if 'guard_cell' in data:
        return data.get('observed')
    return data.get('verdict')


def _run_shape(data: Mapping) -> str | None:
    """Why a refusal run record does not say what it covers; None when its cells, rows, first rep and reps are
    there."""
    cells_, rows, first, reps = (data.get(name) for name in ('cells', 'rows', 'first_rep', 'reps'))

    def count(value: object) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value >= 1

    if not (isinstance(cells_, list) and all(isinstance(c, str) for c in cells_)
            and isinstance(rows, list) and all(count(r) for r in rows) and count(first) and count(reps)):
        return 'a run record needs cells, rows, first_rep and reps to say what it covers'
    return None


def _covers(data: Mapping, probe: str, want: Wanted, rep: int) -> bool:
    """Whether the run record `data` (probe id `probe`) ran the refusal case `want` at `rep`."""
    if want.run is None or not (probe == want.run or probe.startswith(want.run + '-')):
        return False
    if want.cell not in data['cells'] or not data['first_rep'] <= rep < data['first_rep'] + data['reps']:
        return False
    if want.label in ('case1', 'case2'):
        return True
    row = CASE3_ROW.fullmatch(want.label or '')
    return row is not None and int(row.group(1)) in data['rows']


def judge_folder(folder: Path, *, records_root: Path, wanted: Mapping[str, Wanted], prefix: str,
                 candidate: str | None = None, differs: Callable[[str, str], bool] | None = None,
                 version_of: Callable[[str], str | None] | None = None,
                 pinned_head: str | None = None, check: Callable[..., list[str]] = validate) -> dict[str, list[str]]:
    """The judgement of a records folder: `missing` (probe and rep), `extra` (a record of the acceptance's kinds the
    set does not name), `problems` (an invalid or non-passing record, reps that disagree, more than one toolframe
    commit, a commit whose code differs from the candidate's), `not_judged` (records of other kinds) and `shas`.
    `differs(sha, candidate)` answers whether `toolframe/` or `probes/` differ between the two commits; `check` is
    the check of one record (`validate`). Every refusal case and rep of the set needs a refusal run record that ran
    it, passed, and names no real opencode database file written (`observed.real_opencode_db_written` empty), since
    only the run record holds that check; a case no such record covers is missing under its run record's id. The
    records name one craft-collection commit, and `candidate`, when given, is a full 40-hex commit SHA."""
    found: dict[str, dict[int, dict]] = {}
    out: dict[str, list[str]] = {'missing': [], 'extra': [], 'problems': [], 'not_judged': [], 'shas': []}
    kinds = (f'{prefix}-refusal-', f'{prefix}-guard-', f'{prefix}-e2e-', f'{prefix}-bytecode-',
             *(f'{prefix}-{cell}' for cell in GUARD_CELLS_OWN_ID))
    judged: list[tuple[str, dict]] = []
    runs: list[tuple[str, dict]] = []
    for path in sorted(Path(folder).glob('*--*.json')):
        probe, _, rep_text = path.name[:-5].rpartition('--')
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as error:
            out['problems'].append(f'{path.name}: unreadable: {error}')
            continue
        run_record = probe.startswith(f'{prefix}-refusal-') and isinstance(data, dict) and 'cells' in data
        if probe not in wanted and not run_record:
            out['extra' if probe.startswith(kinds) else 'not_judged'].append(path.name)
            continue
        problems = check(data, records_root=records_root, version_of=version_of, pinned_head=pinned_head)
        if isinstance(data, dict) and (data.get('probe_id') != probe or str(data.get('rep_id')) != rep_text):
            problems.append(f'file name: not {data.get("probe_id")}--{data.get("rep_id")}.json')
        if isinstance(data, dict) and data.get('verdict') != 'pass':
            problems.append(f'verdict: {data.get("verdict")}, not pass' + (SUPERSEDED if run_record else ''))
        if run_record and isinstance(data, dict):
            shape = _run_shape(data)
            written = (data.get('observed') or {}).get('real_opencode_db_written') \
                if isinstance(data.get('observed'), dict) else None
            if shape:
                problems.append(shape)
            if written != []:
                problems.append(f'real_opencode_db_written: {written!r}, not []: the run must name no real opencode '
                                'database file written')
        if isinstance(data, dict):
            problems += [f'{name}: {data.get(name)!r}, not false: every record of the set names a clean tree'
                         for name in DIRTY_FLAGS if data.get(name) is not False
                         and not any(p.startswith(f'{name}:') for p in problems)]
        out['problems'] += [f'{path.name}: {problem}' for problem in problems]
        if not isinstance(data, dict):
            continue
        judged.append((path.name, data))
        if run_record:
            if not problems:
                runs.append((probe, data))
            continue
        if not rep_text.isdigit():
            out['problems'].append(f'{path.name}: rep {rep_text!r} is not a number')
            continue
        found.setdefault(probe, {})[int(rep_text)] = data
    uncovered: dict[str, list[str]] = {}
    for probe, want in wanted.items():
        reps = found.get(probe, {})
        if want.exact is not None:
            out['missing'] += [f'{probe} rep {rep}' for rep in want.exact if rep not in reps]
            out['extra'] += [f'{probe}--{rep}.json' for rep in sorted(reps) if rep not in want.exact]
        elif not reps:
            out['missing'].append(f'{probe} rep 1')
        else:
            out['missing'] += [f'{probe} rep {rep}' for rep in range(1, max(reps)) if rep not in reps]
        if want.run is not None:
            for rep in sorted(reps):
                if not any(_covers(data, run_probe, want, rep) for run_probe, data in runs):
                    uncovered.setdefault(want.run, []).append(f'{probe} rep {rep}')
        seen = {repr(_agreement(data)) for data in reps.values()}
        if len(seen) > 1:
            out['problems'].append(f'{probe}: its reps disagree ({", ".join(sorted(seen))})')
    for run, cases in uncovered.items():
        out['missing'].append(f'{run} (a passing refusal run record with real_opencode_db_written empty): '
                              f'{len(cases)} refusal case record(s) no such record covers, '
                              f'from {cases[0]} to {cases[-1]}')
    for name in ('toolframe_sha', 'craft_collection_sha'):
        named = sorted({data.get(name) for _, data in judged if isinstance(data.get(name), str)})
        if name == 'toolframe_sha':
            shas = named
        if len(named) > 1:
            counts = {sha: sum(1 for _, data in judged if data.get(name) == sha) for sha in named}
            out['problems'].append(f'{name}: the records name more than one commit: '
                                   + ', '.join(f'{sha} ({n})' for sha, n in counts.items()))
    out['shas'] = shas
    if candidate is not None and not FULL_SHA.fullmatch(candidate):
        out['problems'].append(f'candidate: {candidate!r} is not a full commit SHA of 40 lowercase hex digits')
    elif candidate:
        for sha in shas:
            same = sha == candidate
            if not same and (differs is None or differs(sha, candidate)):
                out['problems'].append(f'toolframe_sha: {sha} differs from the candidate {candidate} in toolframe/ '
                                       'or probes/, so its records did not measure the candidate\'s code')
    return out


def git_differs(repo: Path) -> Callable[[str, str], bool]:
    """Whether `toolframe/` or `probes/` differ between two commits of `repo` (an unknown commit differs)."""
    import subprocess

    def differs(sha: str, candidate: str) -> bool:
        proc = subprocess.run(['git', '-C', str(repo), 'diff', '--quiet', sha, candidate, '--', 'toolframe', 'probes'],
                              capture_output=True, check=False)
        return proc.returncode != 0

    return differs


def default_expected(prefix: str, *, reps: int, path: str) -> dict[str, Wanted]:
    """The acceptance's set for `path`: each harness's case labels from the adapter's case-3 columns, and the
    end-to-end steps the session script runs."""
    from probes import e2e_session, paths, refusal

    adapter = paths.load(path)
    labels = {}
    for harness in HARNESSES:
        columns = tuple(adapter.columns(harness))
        labels[harness] = refusal.case_labels(refusal.default_rows(columns), columns)
    return expected_records(prefix, reps=reps, refusal_labels=labels, path=path, e2e_steps=e2e_session.STEPS,
                            real_step=e2e_session.REAL_STEP, bytecode_probe=e2e_session.BYTECODE_PROBE)


def resolves_to_commit(repo: Path, sha: str) -> bool:
    """Whether `sha` is a full 40-hex SHA that names a commit of `repo`."""
    import subprocess

    if not FULL_SHA.fullmatch(sha):
        return False
    proc = subprocess.run(['git', '-C', str(repo), 'rev-parse', '--verify', '--quiet', f'{sha}^{{commit}}'],
                          capture_output=True, text=True, check=False)
    return proc.returncode == 0 and proc.stdout.strip() == sha


def judge_main(argv: list[str] | None = None) -> int:
    import argparse
    import os
    import sys

    parser = argparse.ArgumentParser(prog='python -m probes.record judge',
                                     description="Judge a whole records folder of the typed bridge's acceptance.")
    parser.add_argument('folder', type=Path)
    parser.add_argument('--candidate', help='the candidate toolframe commit the records must have measured, as a '
                        'full 40-hex SHA')
    parser.add_argument('--reps', type=int, default=3, help='the refusal reps of every case (default 3)')
    parser.add_argument('--path', default='typed', help='the refusal path (default typed)')
    parser.add_argument('--pinned-head', help='the craft-collection commit every record names (default: not checked)')
    args = parser.parse_args(argv)
    from probes import homes

    folder = args.folder
    repo = Path(__file__).resolve().parents[1]
    if args.candidate is not None and not resolves_to_commit(repo, args.candidate):
        print(f'--candidate: {args.candidate!r} is not a full 40-hex SHA of a commit of {repo.name}', file=sys.stderr)
        return 2
    env = os.environ.get('TOOLFRAME_RECORDS')
    root = Path(env) if env else folder.resolve().parent
    prefix = homes.probe_prefix(folder.name)
    out = judge_folder(folder, records_root=root, wanted=default_expected(prefix, reps=args.reps, path=args.path),
                       prefix=prefix, candidate=args.candidate, differs=git_differs(repo),
                       pinned_head=args.pinned_head)
    for key in ('missing', 'extra', 'problems'):
        for line in out[key]:
            print(f'{key}: {line}')
    for name in out['not_judged']:
        print(f'not judged: {name}')
    bad = sum(len(out[key]) for key in ('missing', 'extra', 'problems'))
    print(f'{len(out["missing"])} missing, {len(out["extra"])} extra, {len(out["problems"])} problem(s); '
          f'toolframe commits: {", ".join(out["shas"]) or "none"}')
    return 1 if bad else 0


if __name__ == '__main__':
    import sys

    if sys.argv[1:2] != ['judge']:
        print('usage: python -m probes.record judge <folder> [--candidate SHA] [--reps N] [--path NAME]',
              file=sys.stderr)
        sys.exit(2)
    sys.exit(judge_main(sys.argv[2:]))
