"""The case-3 rows, columns and forms a refusal record may carry: rows 1 to 8 with the six columns of the
spawn-failure table of the venv exec and `uv run` forms and the typed bridge's column, rows 9 to 13 with the four
columns of the resident form; the guard-cell record's shape; and the checker over records of each new shape and over
the probe round's records."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from probes import record
from tests.helpers import HEAD, call_of, guard_record, refusal_record, save, write_evidence

REPO = Path(__file__).resolve().parents[1]
ROUND_HEAD = '833b568'


def case_three(root, **changes) -> dict:
    data = refusal_record(root, probe_id='p8-table-claude-x-Bash-main-case3-row9', case=3, row=9,
                          column='cc-frame-res', control=False, outcome='setting',
                          reason='failed; blocking because onFailure is "block"', exit_code=None,
                          resolved_pip_path='n/a', form='resident')
    data.update(changes)
    return data


def errors(root, data) -> list[str]:
    return record.validate(data, records_root=root, pinned_head=HEAD)


@pytest.mark.parametrize('row', [9, 10, 11, 12, 13])
@pytest.mark.parametrize('column', ['cc-frame-res', 'cc-bridge-res', 'oc-frame-res', 'oc-bridge-res'])
def test_rows_nine_to_thirteen_pair_with_the_resident_columns(records_root, row, column):
    assert errors(records_root, case_three(records_root, row=row, column=column)) == []


@pytest.mark.parametrize('column', record.COLUMNS)
def test_a_resident_row_with_a_column_of_the_first_table_is_refused(records_root, column):
    found = errors(records_root, case_three(records_root, row=10, column=column, form='venv-exec'))
    assert any(e.startswith('column:') for e in found), found


@pytest.mark.parametrize('column', record.RESIDENT_COLUMNS)
def test_a_first_table_row_with_a_resident_column_is_refused(records_root, column):
    found = errors(records_root, case_three(records_root, row=5, column=column))
    assert any(e.startswith('column:') for e in found), found


@pytest.mark.parametrize('row', [0, 14, -1, True, '9'])
def test_a_row_outside_one_to_thirteen_is_refused(records_root, row):
    found = errors(records_root, case_three(records_root, row=row))
    assert any(e.startswith('row:') for e in found), found


def test_rows_one_to_eight_keep_validating_with_the_six_columns(records_root):
    data = case_three(records_root, row=5, column='cc-frame-venv', form='venv-exec')
    assert errors(records_root, data) == []
    baseline = case_three(records_root, row=1, column='baseline', outcome='launch', exit_code=65)
    baseline.pop('form')
    baseline.pop('reason')
    assert errors(records_root, baseline) == []


@pytest.mark.parametrize('form', ['venv-exec', 'uv-run', 'resident'])
def test_each_form_of_the_tables_is_accepted(records_root, form):
    assert errors(records_root, case_three(records_root, form=form)) == []


@pytest.mark.parametrize('form', ['shell-git-bash', 'exec', '', None, 3])
def test_any_other_form_on_a_case_three_record_is_refused(records_root, form):
    found = errors(records_root, case_three(records_root, form=form))
    assert any(e.startswith('form:') for e in found), found


PROBE_ROUND_COLUMNS = ('cc-frame-venv', 'cc-bridge-venv', 'cc-uv-run', 'oc-frame', 'oc-bridge', 'baseline')


def test_the_column_sets_are_the_two_tables_in_order():
    assert record.COLUMNS[:6] == PROBE_ROUND_COLUMNS
    assert record.RESIDENT_COLUMNS == ('cc-frame-res', 'cc-bridge-res', 'oc-frame-res', 'oc-bridge-res')
    assert record.FORMS == ('venv-exec', 'uv-run', 'resident')


def test_the_typed_column_follows_the_probe_round_s_six_in_the_first_table():
    assert record.COLUMNS == (*PROBE_ROUND_COLUMNS, 'oc-typed')
    assert 'oc-typed' not in record.RESIDENT_COLUMNS


@pytest.mark.parametrize('row', range(1, 9))
def test_a_typed_case_three_record_validates_with_rows_one_to_eight(records_root, row):
    data = case_three(records_root, probe_id=f'p6-refusal-opencode-typed-shell-main-case3-row{row}', row=row,
                      column='oc-typed', reason='[toolframe bridge] engineering-discipline/uv_enforce-pre')
    data.pop('form')
    assert errors(records_root, data) == []


def test_a_typed_case_three_record_with_a_resident_row_is_refused(records_root):
    found = errors(records_root, case_three(records_root, row=9, column='oc-typed'))
    assert any(e.startswith('column:') for e in found), found


# ---- the guard-cell record


def guard(root, **changes) -> dict:
    return guard_record(root, **changes)


def test_a_guard_cell_record_validates(records_root):
    assert errors(records_root, guard(records_root)) == []


def test_the_guard_cells_are_phase_one_s_the_launcher_s_the_guard_rules_and_the_floor_s_cells():
    assert record.GUARD_CELLS == (
        'series-guard', 'owner-acts-deny', 'owner-acts-allow', 'owner-acts-subagent', 'canary', 'uv-workdir',
        'uv-workdir-mirror', 'listed-digest-changed', 'unlisted-plugin', 'plugin-version-changed',
        'unlisted-version', 'unknown-tool', 'runner-absent', 'owner-acts-file-deny', 'owner-acts-file-allow',
        'patch-mixed-governed', 'protected-folder-write', 'launcher-canary-refuse', 'launcher-config-watch',
        'launcher-bare-start', 'launcher-remote-refuse', 'code-mode-off', 'guard-merge-default', 'guard-merge-api',
        'guard-repo-protection', 'guard-force-push', 'guard-credential-reset', 'guard-config-include',
        'guard-env-prefix', 'guard-path-form', 'guard-model-client', 'guard-opencode-db', 'guard-near-miss',
        'claude-home-shell', 'subagent-claude-home-closed', 'subagent-writes', 'code-config-dir', 'code-heredoc',
        'code-skill-script', 'anchor-reinjection', 'dispatch-hint', 'ruff-after-write', 'final-block-advice')
    assert record.GUARD_CELLS_FLOOR == ('owner-acts-file-deny', 'anchor-reinjection', 'dispatch-hint',
                                        'ruff-after-write', 'final-block-advice')
    assert record.GUARD_DECISIONS == ('deny', 'allow', 'refuse-all', 'start-refused', 'stopped')


@pytest.mark.parametrize('cell', ['', 'uv-rule', 'Canary', None, 3])
def test_a_guard_record_naming_no_cell_of_the_section_is_refused(records_root, cell):
    found = errors(records_root, guard(records_root, guard_cell=cell))
    assert any(e.startswith('guard_cell:') for e in found), found


@pytest.mark.parametrize('cell', ['canary', 'uv-workdir', 'listed-digest-changed', 'unknown-tool', 'runner-absent'])
def test_an_opencode_only_guard_cell_is_refused_on_a_claude_record(records_root, cell):
    data = guard(records_root, guard_cell=cell, probe_id=f'p1-guard-claude-{cell}', harness='claude',
                 harness_version='2.1.316', binary_path='C:/Users/me/bin/claude-2.1.316.exe',
                 permission_setting=record.permission_setting('claude'),
                 invocation='C:/Users/me/bin/claude-2.1.316.exe -p x ' + record.permission_setting('claude'))
    found = errors(records_root, data)
    assert any(e.startswith('guard_cell:') for e in found), found


def test_owner_acts_cells_are_guard_cells_of_both_harnesses(records_root):
    data = guard(records_root, guard_cell='owner-acts-deny', probe_id='p1-guard-claude-owner-acts-deny',
                 command='claude plugin update a@b', harness='claude', harness_version='2.1.316',
                 binary_path='C:/Users/me/bin/claude-2.1.316.exe',
                 permission_setting=record.permission_setting('claude'),
                 invocation='C:/Users/me/bin/claude-2.1.316.exe -p x ' + record.permission_setting('claude'))
    assert errors(records_root, data) == []


def test_a_guard_record_is_named_for_its_harness_and_cell(records_root):
    found = errors(records_root, guard(records_root, probe_id='p1-guard-opencode-canary'))
    assert any(e.startswith('probe_id:') for e in found), found


@pytest.mark.parametrize('field', ['expected', 'observed'])
@pytest.mark.parametrize('value', ['denied', 'pass', '', None, ['deny'], 'red', 'green'])
def test_a_guard_decision_outside_the_three_is_refused(records_root, field, value):
    found = errors(records_root, guard(records_root, **{field: value}))
    assert any(e.startswith(f'{field}:') for e in found), found


def test_a_session_whose_calls_got_no_tool_result_is_observed_as_no_call_and_fails(records_root):
    stub = guard(records_root)['evidence_paths']['stub_log']
    failed = guard(records_root, observed='no-call', verdict='fail', command='echo x',
                   cause=f'no call got a tool result (stub log {stub})')
    assert errors(records_root, failed) == []
    assert any(e.startswith('observed:') for e in errors(records_root, guard(records_root, observed='no-call',
                                                                              command='echo x')))
    assert any(e.startswith('expected:') for e in errors(records_root, guard(records_root, expected='no-call')))


@pytest.mark.parametrize('value', [None, 3, ['x']])
def test_a_guard_record_carries_its_reason_text(records_root, value):
    data = guard(records_root, reason_text=value)
    found = errors(records_root, data)
    assert any(e.startswith('reason_text:') for e in found), found
    data.pop('reason_text')
    assert any(e.startswith('reason_text:') for e in errors(records_root, data))


def test_a_guard_record_cites_its_stub_log_or_its_proxy_log(records_root):
    data = guard(records_root)
    stub = data['evidence_paths'].pop('stub_log')
    found = errors(records_root, data)
    assert any('stub_log' in e for e in found), found
    data['evidence_paths']['proxy_log'] = stub
    assert errors(records_root, data) == []


def test_a_guard_record_that_refuses_a_pip_call_cites_its_marker_or_says_the_marker_is_absent(records_root):
    data = guard(records_root)
    data.pop('marker_absent')
    assert {'shim_pip', 'shim_pip_cmd'} <= set(data['evidence_paths'])  # every session's evidence holds the copies
    found = errors(records_root, data)
    assert any(e.startswith('evidence_paths.marker:') for e in found), found
    data['marker_absent'] = True
    assert errors(records_root, data) == []
    data['evidence_paths']['marker'] = write_evidence(records_root, 'pr01/sessions/g1/shim/pip-marker.txt',
                                                      '--version\n')
    found = errors(records_root, data)
    assert any(e.startswith('marker_absent:') for e in found), found
    data.pop('marker_absent')
    assert errors(records_root, data) == []


@pytest.mark.parametrize(('marker', 'contradicts'), [
    ('install requests\n', True), ('--version\ninstall requests\n', True), ('install  requests \r\n', True),
    ('install requests-mock\n', False), ('--version\n', False)])
def test_a_marker_that_names_the_refused_pip_call_contradicts_the_record(records_root, marker, contradicts):
    data = guard(records_root)
    data.pop('marker_absent')
    data['evidence_paths']['marker'] = write_evidence(records_root, 'pr01/sessions/g2/shim/pip-marker.txt', marker)
    found = errors(records_root, data)
    assert any('ran' in e and e.startswith('evidence_paths.marker:') for e in found) is contradicts, found


def test_a_marker_that_names_a_call_also_allowed_once_contradicts_nothing(records_root):
    calls = [call_of('pip install requests', 'deny'), call_of('pip install requests', 'allow')]
    data = guard(records_root, calls=calls)
    data.pop('marker_absent')
    data['evidence_paths']['marker'] = write_evidence(records_root, 'pr01/sessions/g3/shim/pip-marker.txt',
                                                      'install requests\n')
    assert errors(records_root, data) == []


def test_an_allowed_call_needs_no_marker(records_root):
    data = guard(records_root, guard_cell='uv-workdir-mirror', probe_id='p1-guard-opencode-uv-workdir-mirror',
                 expected='allow', observed='allow', reason_text='')
    data.pop('marker_absent')
    for kind in ('shim_pip', 'shim_pip_cmd'):
        data['evidence_paths'].pop(kind)
    assert errors(records_root, data) == []


def test_a_canary_record_carries_its_markers_and_the_entries_that_ran(records_root):
    base = dict(guard_cell='canary', probe_id='p1-guard-opencode-canary', command='echo probe',
                expected='deny', observed='deny', reason_text='[toolframe canary] deny')
    data = guard(records_root, **base)
    found = errors(records_root, data)
    assert any(e.startswith('markers:') for e in found) and any(e.startswith('entries_ran:') for e in found), found
    data.update(markers={'refused_present': True, 'deny_absent': True, 'allow_present': True},
                entries_ran=['engineering-discipline/uv_enforce-pre', 'session-workflow/series_guard-post'])
    assert errors(records_root, data) == []
    data['markers'] = {'refused_present': True, 'deny_absent': 'yes', 'allow_present': True}
    assert any(e.startswith('markers:') for e in errors(records_root, data))
    data['markers'] = {'refused_present': True, 'allow_present': True}
    assert any(e.startswith('markers:') for e in errors(records_root, data))
    data['markers'] = {'refused_present': True, 'deny_absent': True, 'allow_present': True}
    data['entries_ran'] = 'engineering-discipline/uv_enforce-pre'
    assert any(e.startswith('entries_ran:') for e in errors(records_root, data))


def test_a_failed_guard_record_names_its_cause_and_an_evidence_file(records_root):
    data = guard(records_root, verdict='fail', observed='allow')
    assert any(e.startswith('cause:') for e in errors(records_root, data))
    data['cause'] = f'the call ran, see {data["evidence_paths"]["stub_log"]}'
    assert errors(records_root, data) == []


def _tampered(root, **changes) -> dict:
    """A refuse-all record of a failed setup turned into an allow with every check false, its verdict left pass."""
    base = dict(guard_cell='runner-absent', probe_id='p1-guard-opencode-runner-absent', command='echo toolframe-probe',
                expected='refuse-all', observed='allow', verdict='pass',
                checks={"every call carries the bridge's tag and the setup's refusal": False,
                        'the harness exited 0': False})
    return guard(root, **{**base, **changes})


def test_a_passing_guard_record_whose_observed_decision_differs_from_the_expected_is_refused(records_root):
    found = errors(records_root, _tampered(records_root))
    assert any(e.startswith('verdict:') for e in found), found


def test_a_passing_guard_record_with_a_check_that_did_not_hold_is_refused(records_root):
    found = errors(records_root, _tampered(records_root, observed='refuse-all',
                                           checks={'the harness exited 0': True, 'no request left the stub': False}))
    assert any(e.startswith('verdict:') for e in found), found


def test_a_failed_guard_record_whose_decision_and_checks_all_hold_is_refused(records_root):
    data = _tampered(records_root, observed='refuse-all', verdict='fail', checks={'the harness exited 0': True})
    data['cause'] = f'no reason, see {data["evidence_paths"]["stub_log"]}'
    found = errors(records_root, data)
    assert any(e.startswith('verdict:') for e in found), found


def test_a_guard_record_s_checks_hold_for_its_verdict(records_root):
    held = _tampered(records_root, observed='refuse-all', checks={'the harness exited 0': True})
    assert errors(records_root, held) == []
    failed = _tampered(records_root, verdict='fail')
    failed['cause'] = f'the call ran, see {failed["evidence_paths"]["stub_log"]}'
    assert errors(records_root, failed) == []


def test_a_guard_record_s_checks_are_booleans(records_root):
    found = errors(records_root, _tampered(records_root, observed='refuse-all', checks={'the harness exited 0': 'yes'}))
    assert any(e.startswith('checks:') for e in found), found


@pytest.mark.parametrize('verdict', ['pass', 'fail'])
@pytest.mark.parametrize('shape', ['missing', 'empty'])
def test_a_guard_record_with_no_check_is_refused_whatever_its_verdict(records_root, verdict, shape):
    data = _tampered(records_root, observed='refuse-all' if verdict == 'pass' else 'allow', verdict=verdict)
    data['cause'] = f'the call ran, see {data["evidence_paths"]["stub_log"]}'
    if shape == 'missing':
        data.pop('checks')
    else:
        data['checks'] = {}
    found = errors(records_root, data)
    assert any(e.startswith('checks:') for e in found), found


@pytest.mark.parametrize(('observed', 'decisions'), [
    ('allow', ['deny']),
    ('allow', ['allow', 'deny']),
    ('refuse-all', ['deny', 'allow']),
    ('refuse-all', ['none']),
    ('deny', ['allow']),
    ('deny', ['allow', 'none']),
])
def test_a_guard_record_whose_calls_contradict_its_observed_decision_is_refused(records_root, observed, decisions):
    data = guard(records_root, command='echo toolframe-probe', expected=observed, observed=observed,
                 calls=[call_of('echo toolframe-probe', d) for d in decisions])
    found = errors(records_root, data)
    assert any(e.startswith('calls:') for e in found), found


@pytest.mark.parametrize(('observed', 'decisions'), [
    ('allow', ['allow']),
    ('allow', ['allow', 'allow']),
    ('refuse-all', ['deny', 'deny']),
    ('deny', ['allow', 'deny', 'allow']),
    ('deny', ['deny']),
])
def test_a_guard_record_whose_calls_agree_with_its_observed_decision_validates(records_root, observed, decisions):
    data = guard(records_root, command='echo toolframe-probe', expected=observed, observed=observed,
                 calls=[call_of('echo toolframe-probe', d) for d in decisions])
    assert errors(records_root, data) == []


@pytest.mark.parametrize('calls', [None, [], ['deny'], [{'step': {}}], [{'step': {}, 'decision': 'maybe'}]])
def test_a_guard_record_carries_its_calls_each_with_its_decision(records_root, calls):
    data = guard(records_root, calls=calls)
    if calls is None:
        data.pop('calls')
    found = errors(records_root, data)
    assert any(e.startswith('calls:') for e in found), found


def _later_pip(root, decision: str) -> dict:
    """A record whose first call, not a pip call, was denied, and whose later pip call got `decision`."""
    data = guard(root, command='echo toolframe-probe',
                 calls=[call_of('echo toolframe-probe', 'deny'), call_of('pip --version', decision)])
    data.pop('marker_absent')
    for kind in ('shim_pip', 'shim_pip_cmd'):
        data['evidence_paths'].pop(kind)
    return data


def test_a_guard_record_whose_later_call_refuses_pip_cites_its_marker_or_says_the_marker_is_absent(
        records_root):
    data = _later_pip(records_root, 'deny')
    found = errors(records_root, data)
    assert any(e.startswith('evidence_paths.marker:') for e in found), found
    data['marker_absent'] = True
    assert errors(records_root, data) == []


def test_a_guard_record_whose_later_pip_call_ran_needs_no_marker(records_root):
    assert errors(records_root, _later_pip(records_root, 'allow')) == []


def test_a_guard_record_carries_no_refusal_case(records_root):
    found = errors(records_root, guard(records_root, case=1, cell='shell-main'))
    assert any(e.startswith('case:') and 'guard' in e for e in found), found


# ---- the checker over records of each new shape, and over the probe round's records


def _check(records: list, env: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, '-B', str(REPO / 'tools' / 'check_probe.py'), *[str(p) for p in records],
         '--no-binary-check', '--no-ancestry-check', '--pinned-head', HEAD],
        capture_output=True, text=True, env=env, check=False)


def test_the_checker_accepts_a_typed_case_three_record_and_a_guard_record(records_root):
    typed = case_three(records_root, probe_id='p6-refusal-opencode-typed-shell-main-case3-row2', row=2,
                       column='oc-typed', reason='[toolframe bridge] engineering-discipline/uv_enforce-pre')
    typed.pop('form')
    paths = [save(records_root, typed), save(records_root, guard(records_root))]
    proc = _check(paths, {**os.environ, 'TOOLFRAME_RECORDS': str(records_root)})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout.count(': ok') == 2, proc.stdout


def test_the_checker_refuses_a_guard_record_of_another_shape(records_root):
    bad = save(records_root, guard(records_root, observed='maybe'))
    proc = _check([bad], {**os.environ, 'TOOLFRAME_RECORDS': str(records_root)})
    assert proc.returncode == 1 and 'observed' in proc.stdout, proc.stdout + proc.stderr


ROUND_TASKS = tuple(f'pr0{n}' for n in range(1, 10))
CHUNK = 150


def probe_round_records(root: Path) -> list[Path]:
    """The probe round's records: `<task folder>/<probe id>--<rep id>.json` one level below the root, task folders
    pr01 to pr09; nested records are not in the set."""
    return sorted(p for task in ROUND_TASKS for p in (root / task).glob('*--*.json') if p.is_file())


def test_the_probe_round_s_records_stay_valid():
    folder = os.environ.get('TOOLFRAME_PROBE_ROUND_RECORDS')
    if not folder:
        pytest.skip('TOOLFRAME_PROBE_ROUND_RECORDS is unset')
    root = Path(folder)
    found = probe_round_records(root)
    assert found, f'no record under {root}'
    env = {**os.environ, 'TOOLFRAME_RECORDS': str(root)}
    problems = []
    for start in range(0, len(found), CHUNK):
        chunk = found[start:start + CHUNK]
        proc = subprocess.run(
            [sys.executable, '-B', str(REPO / 'tools' / 'check_probe.py'), *[str(p) for p in chunk],
             '--no-binary-check', '--no-ancestry-check', '--pinned-head', ROUND_HEAD],
            capture_output=True, text=True, env=env, check=False)
        if proc.returncode != 0:
            problems += [line for line in proc.stdout.splitlines() if not line.endswith(': ok')] or [proc.stderr]
    assert problems == [], problems[:20]
