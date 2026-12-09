"""The probe record: one JSON object per measurement, its fields and their check.

Every record carries the sixteen common fields (`FIELDS`); records of the refusal runner, the smoke, the
latency harness and the typed bridge's guard cells (`guard_cell`) add their own keys. A record lives at `TOOLFRAME_RECORDS/<task>/<probe_id>--<rep_id>.json`, and every
evidence path in it is relative to `TOOLFRAME_RECORDS`, with forward slashes.

`validate` returns the reasons a record is not valid, `[]` for a valid one; `tools/check_probe.py` runs it on files.
`write` writes a new record and refuses to overwrite one: no code clears or overwrites a records folder.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from probes import shims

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
               'unlisted-version', 'unknown-tool', 'runner-absent')
GUARD_CELLS_BOTH = ('series-guard', 'owner-acts-deny', 'owner-acts-allow', 'owner-acts-subagent')
GUARD_DECISIONS = ('deny', 'allow', 'refuse-all')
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
    result showed, its session's stub (proxy) log, and, for a refused pip call, its marker, its shim copies or
    `marker_absent`; a canary record also carries its three markers and the entries the log shows ran."""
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
        if isinstance(probe, str) and not probe.endswith(f'-guard-{harness}-{cell}'):
            errors.append(f'probe_id: {probe!r} does not end with -guard-{harness}-{cell}')
    for name in ('expected', 'observed'):
        value = data.get(name)
        if name == 'observed' and value == NO_CALL:
            if data.get('verdict') != 'fail':
                errors.append(f'observed: {NO_CALL} (no call got a tool result) is only a failed record\'s')
            continue
        if not isinstance(value, str) or value not in GUARD_DECISIONS:
            errors.append(f'{name}: {value!r} is not one of {", ".join(GUARD_DECISIONS)}')
    if not isinstance(data.get('reason_text'), str):
        errors.append('reason_text: the text the tool result showed, a string, is required')
    if 'stub_log' not in evidence and 'proxy_log' not in evidence:
        errors.append('evidence_paths.stub_log: a guard record cites its session\'s stub log or proxy log')
    checks = data.get('checks')
    if not isinstance(checks, dict) or not checks or not all(isinstance(v, bool) for v in checks.values()):
        errors.append('checks: a non-empty object of booleans, one per check the cell holds, is required')
    else:
        held = data.get('observed') == data.get('expected') and all(checks.values())
        if data.get('verdict') == 'pass' and not held:
            errors.append('verdict: a passing guard record observes the expected decision and holds every check')
        elif data.get('verdict') == 'fail' and held:
            errors.append('verdict: a failed guard record shows a decision other than the expected one or a check '
                          'that did not hold')
    calls = data.get('calls')
    if not isinstance(calls, list) or not calls or not all(
            isinstance(call, dict) and call.get('decision') in CALL_DECISIONS for call in calls):
        errors.append(f'calls: a non-empty list of the session\'s calls, each with its decision '
                      f'({", ".join(CALL_DECISIONS)}), is required')
    else:
        denied = [call['decision'] == 'deny' for call in calls]
        observed = data.get('observed')
        if observed == 'allow' and any(denied):
            errors.append('calls: an observed allow has no denied call')
        elif observed == 'refuse-all' and not all(denied):
            errors.append('calls: an observed refuse-all has every call denied')
        elif observed == 'deny' and not any(denied):
            errors.append('calls: an observed deny has at least one denied call')
    if _refuses_pip(data):
        shim = 'shim_pip' in evidence and 'shim_pip_cmd' in evidence
        if 'marker' not in evidence and not shim and data.get('marker_absent') is not True:
            errors.append('evidence_paths.marker: a guard record that refuses a pip call cites its marker, its shim '
                          'copies (shim_pip, shim_pip_cmd) or marker_absent true')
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
    elif 'case' in data:
        _check_refusal(data, errors, evidence, root)
    if 'smoke' in data:
        _check_smoke(data, errors)
    return errors
