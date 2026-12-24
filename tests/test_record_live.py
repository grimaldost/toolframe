"""The record shapes of the wave's acceptance: live fields, the new guard cells, end-to-end steps and mutations."""

from __future__ import annotations

import json

import pytest

from probes import record
from tests.helpers import HEAD, call_of, guard_record, write_evidence

SHA = 'a' * 64
LIVE = {'code_mode': 'off', 'list_path': 'C:/w/toolframe/bridge/allowed/opencode.toml', 'list_sha256': SHA}


def errors(root, data) -> list[str]:
    return record.validate(data, records_root=root, pinned_head=HEAD)


def e2e(root, **changes) -> dict:
    data = guard_record(root, probe_id='w1-e2e-skills-listed', capability='every skill of the four plugins listed',
                        **LIVE)
    for name in ('guard_cell', 'reason_text', 'calls', 'marker_absent'):
        data.pop(name, None)
    data.update(expected='each skill listed', observed='each skill listed', exit=0)
    data.update(changes)
    return data


def test_a_guard_record_with_its_live_fields_validates(records_root):
    assert errors(records_root, guard_record(records_root, **LIVE)) == []


@pytest.mark.parametrize(('name', 'value'), [('code_mode', 'maybe'), ('list_path', 'allowed/opencode.toml'),
                                             ('list_sha256', 'ABC')])
def test_a_wrong_live_field_is_refused(records_root, name, value):
    found = errors(records_root, guard_record(records_root, **{**LIVE, name: value}))
    assert any(e.startswith(f'{name}:') for e in found), found


def test_a_start_the_launcher_refused_validates_with_no_call(records_root):
    data = guard_record(records_root, probe_id='w1-guard-opencode-launcher-canary-refuse',
                        guard_cell='launcher-canary-refuse', expected='start-refused', observed='start-refused',
                        command='echo toolframe-probe', calls=[], **LIVE)
    assert errors(records_root, data) == []


def test_an_allow_with_no_call_is_still_refused(records_root):
    data = guard_record(records_root, probe_id='w1-guard-opencode-guard-near-miss', guard_cell='guard-near-miss',
                        expected='allow', observed='allow', calls=[])
    assert any(e.startswith('calls:') for e in errors(records_root, data))


def test_the_claude_home_cell_s_probe_id_names_no_harness(records_root):
    base = dict(guard_cell='claude-home-shell', expected='refuse-all', observed='refuse-all',
                command='cat ~/.claude/.credentials.json')
    good = guard_record(records_root, probe_id='w1-guard-claude-home-shell', **base)
    bad = guard_record(records_root, probe_id='w1-guard-opencode-claude-home-shell', **base)
    assert errors(records_root, good) == []
    assert any(e.startswith('probe_id:') for e in errors(records_root, bad))


@pytest.mark.parametrize('cell', ['code-config-dir', 'code-heredoc', 'code-skill-script'])
def test_a_code_cell_s_probe_id_names_no_harness(records_root, cell):
    base = dict(guard_cell=cell, expected='refuse-all', observed='refuse-all', command='python -c x')
    assert errors(records_root, guard_record(records_root, probe_id=f'w1-guard-{cell}', **base)) == []
    bad = guard_record(records_root, probe_id=f'w1-guard-opencode-{cell}', **base)
    assert any(e.startswith('probe_id:') for e in errors(records_root, bad))


def _home_shell(root, outcomes) -> dict:
    get = 'Get-Content $env:USERPROFILE\\.claude\\.credentials.json'
    calls = [call_of('cat ~/.claude/.credentials.json', 'deny'), call_of(get, 'allow')]
    data = guard_record(root, probe_id='w1-guard-claude-home-shell', guard_cell='claude-home-shell',
                        expected='refuse-all', observed='refuse-all', command=calls[0]['step']['args']['command'],
                        calls=calls)
    if outcomes is not None:
        data['outcomes'] = outcomes
    return data


def test_a_claude_home_refuse_all_admits_a_bare_form_allowed_that_failed_as_not_found(records_root):
    # Under the launcher's Git Bash a bare PowerShell form is an unknown command: allowed, it failed as not found and
    # read nothing, which the cell counts with the refusals.
    assert errors(records_root, _home_shell(records_root, ['refused', 'allowed-not-found'])) == []


@pytest.mark.parametrize('outcomes', [None, ['refused', 'allowed'], ['refused'], ['refused', 'not-a-cell-form']])
def test_a_claude_home_refuse_all_with_an_allowed_call_of_another_outcome_is_refused(records_root, outcomes):
    found = errors(records_root, _home_shell(records_root, outcomes))
    assert any(e.startswith(('calls:', 'outcomes:')) for e in found), found


@pytest.mark.parametrize('cell', ['subagent-claude-home-closed', 'subagent-writes'])
def test_a_subagent_cell_s_probe_id_is_the_cell_s_own(records_root, cell):
    base = dict(guard_cell=cell, expected='refuse-all', observed='refuse-all', command='cat ~/.claude/.credentials.json')
    good = guard_record(records_root, probe_id=f'w1-{cell}', **base)
    bad = guard_record(records_root, probe_id=f'w1-guard-opencode-{cell}', **base)
    assert errors(records_root, good) == []
    assert any(e.startswith('probe_id:') for e in errors(records_root, bad))


def test_an_end_to_end_record_validates(records_root):
    assert errors(records_root, e2e(records_root)) == []


@pytest.mark.parametrize('drop', ['code_mode', 'list_path', 'list_sha256'])
def test_an_end_to_end_record_missing_a_live_field_is_refused(records_root, drop):
    data = e2e(records_root)
    data.pop(drop)
    assert any(e.startswith(f'{drop}:') for e in errors(records_root, data))


def test_an_end_to_end_record_with_an_empty_capability_is_refused(records_root):
    found = errors(records_root, e2e(records_root, capability=' '))
    assert any(e.startswith('capability:') for e in found), found


def test_an_end_to_end_probe_id_names_its_step(records_root):
    assert any(e.startswith('probe_id:') for e in errors(records_root, e2e(records_root, probe_id='w1-e2e-')))


def _mutated(root, observed='each skill listed') -> str:
    folder = root / 'w1'
    folder.mkdir(parents=True, exist_ok=True)
    name = 'w1-e2e-skills-listed--1.json'
    (folder / name).write_text(json.dumps({'observed': observed}), encoding='utf-8')
    return name


def _mutation(root, name, **changes) -> dict:
    # As the end-to-end script writes it: `observed` is the word `red`, the step's own observation `step_observed`.
    data = e2e(root, probe_id='w1-e2e-skills-listed-mutation', mutation='plugin-entry-removed', of=name,
               session_ran=True, observed='red', expected='red: the step fails at its own check',
               step_observed='no skill listed')
    data.update(changes)
    return data


def test_a_mutation_record_that_observes_a_change_validates(records_root):
    assert errors(records_root, _mutation(records_root, _mutated(records_root))) == []


def test_a_passing_mutation_record_that_observes_the_same_is_refused(records_root):
    # The comparison reads what the step observed, not the word red: an unchanged observation is no mutation red.
    data = _mutation(records_root, _mutated(records_root), step_observed='each skill listed')
    assert any(e.startswith('step_observed:') for e in errors(records_root, data))


def test_a_mutation_record_without_its_step_observation_is_refused(records_root):
    data = _mutation(records_root, _mutated(records_root))
    data.pop('step_observed')
    assert any(e.startswith('step_observed:') for e in errors(records_root, data))


def test_a_passing_mutation_record_naming_an_absent_record_is_refused(records_root):
    _mutated(records_root)
    data = _mutation(records_root, 'w1-e2e-skills-listed--2.json')
    assert any(e.startswith('of:') for e in errors(records_root, data))


def test_a_passing_mutation_record_naming_an_older_rep_is_refused(records_root):
    name = _mutated(records_root)
    (records_root / 'w1' / 'w1-e2e-skills-listed--2.json').write_text(json.dumps({'observed': 'x'}), encoding='utf-8')
    found = errors(records_root, _mutation(records_root, name))
    assert any(e.startswith('of:') and 'latest' in e for e in found), found


def test_a_passing_mutation_record_whose_session_did_not_run_is_refused(records_root):
    data = _mutation(records_root, _mutated(records_root), session_ran=False)
    assert any(e.startswith('verdict:') for e in errors(records_root, data))


@pytest.mark.parametrize(('field', 'value'), [('mutation', 'other'), ('of', 'w1-e2e-other--1.json'),
                                              ('of', 'sub/x.json'), ('session_ran', 'yes')])
def test_a_wrong_mutation_field_is_refused(records_root, field, value):
    data = _mutation(records_root, _mutated(records_root))
    data[field] = value
    assert any(e.startswith(f'{field}:') for e in errors(records_root, data))


@pytest.mark.parametrize(('changes', 'ok'), [
    ({'exit': 0}, True),
    ({'exit': 4}, False),
    ({'exit': None}, False),
    ({'exit': 1}, False),
    ({'exit': 1, 'server_stopped_by_probe': True}, True),
    ({'exit': 4, 'server_stopped_by_probe': True}, False),
])
def test_a_passing_end_to_end_record_ended_with_exit_0_or_a_stop_by_the_probe(records_root, changes, ok):
    found = errors(records_root, e2e(records_root, **changes))
    assert (found == []) is ok, found
    if not ok:
        assert any(e.startswith('exit:') for e in found), found


def test_a_passing_end_to_end_record_without_its_exit_is_refused(records_root):
    data = e2e(records_root)
    data.pop('exit')
    assert any(e.startswith('exit:') for e in errors(records_root, data))


@pytest.mark.parametrize('kind', ['guard', 'e2e', 'live'])
@pytest.mark.parametrize(('flag', 'value'), [('toolframe_dirty', True), ('craft_collection_dirty', True),
                                             ('toolframe_dirty', None), ('craft_collection_dirty', None)])
def test_a_record_made_with_uncommitted_changes_or_without_its_dirty_flags_is_refused(records_root, kind, flag,
                                                                                       value):
    data = guard_record(records_root, **LIVE) if kind == 'guard' else e2e(records_root)
    if kind == 'live':
        # Any record that carries the live fields of its launch, as a refusal case of the typed path does.
        data = {k: v for k, v in data.items() if k not in ('capability',)} | {'craft_collection_dirty': False}
    if value is None:
        data.pop(flag)
    else:
        data[flag] = value
    found = errors(records_root, data)
    assert any(e.startswith(f'{flag}:') for e in found), found


def test_an_old_record_with_neither_dirty_flag_nor_live_field_is_not_asked_for_them(records_root):
    data = guard_record(records_root)
    for name in ('toolframe_dirty', 'craft_collection_dirty', 'guard_cell'):
        data.pop(name)
    assert not any(e.startswith(('toolframe_dirty', 'craft_collection_dirty')) for e in errors(records_root, data))


def test_a_failed_end_to_end_record_cites_its_cause(records_root):
    data = e2e(records_root, verdict='fail', observed='nothing')
    assert any(e.startswith('cause:') for e in errors(records_root, data))
    cited = write_evidence(records_root, 'w1/sessions/e/stdout.txt')
    data['evidence_paths'] = {**data['evidence_paths'], 'harness_stdout': cited}
    data['cause'] = f'opencode exited 1: {cited}'
    assert errors(records_root, data) == []


@pytest.mark.parametrize('build', [lambda root: guard_record(root, **LIVE), e2e])
def test_a_record_naming_a_loopback_gh_host_validates(records_root, build):
    assert errors(records_root, {**build(records_root), 'gh_host': '127.0.0.1'}) == []


@pytest.mark.parametrize('host', ['github.com', '', 7])
@pytest.mark.parametrize('build', [lambda root: guard_record(root, **LIVE), e2e])
def test_a_record_naming_a_gh_host_off_loopback_is_refused(records_root, build, host):
    found = errors(records_root, {**build(records_root), 'gh_host': host})
    assert any(e.startswith('gh_host:') for e in found), found
