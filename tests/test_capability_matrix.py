"""The capability matrix (`tools/capability_matrix.py`) over made-up records folders: what makes a cell tested, degraded
or absent, which records it names, and the command's exits."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from probes import e2e_session, record
from tests.helpers import TOOLFRAME_SHA, write_evidence
from tools import capability_matrix as matrix

TASK = 'w2'
GUARD = [f'guard-opencode-{cell}' for cell in record.GUARD_CELLS_FLOOR]
EXPECTED = {cell: {'owner-acts-file-deny': 'deny'}.get(cell, 'allow') for cell in record.GUARD_CELLS_FLOOR}


def base(root: Path, probe: str, rep: int, **fields) -> dict:
    return {'harness': 'opencode', 'harness_version': record.PINNED['opencode'],
            'binary_path': 'C:/Users/me/bin/opencode.exe', 'probe_id': probe, 'rep_id': rep, 'command': 'echo x',
            'verdict': 'pass', 'evidence_paths': {'stub_log': write_evidence(root, f'{TASK}/sessions/s/stub.jsonl')},
            'permission_setting': record.OPENCODE_SETTING, 'invocation': f'opencode.exe {record.OPENCODE_SETTING} x',
            'resolved_pip_path': 'n/a', 'toolframe_sha': TOOLFRAME_SHA, 'craft_collection_sha': '833b568',
            'stub_version': 'toolframe-stub 0.1.0', 'live': True, 'code_mode': 'off', 'list_path': 'C:/l.toml',
            'list_sha256': 'a' * 64, 'toolframe_dirty': False, 'craft_collection_dirty': False, 'exit': 0, **fields}


def put(root: Path, tail: str, rep: int = 1, *, mutation: bool = True, **fields) -> None:
    """The record of the probe `tail` and, with `mutation`, its mutation record; `fields` change the first."""
    folder = root / TASK
    probe = f'{TASK}-{tail}'
    calls = [{'step': {'tool': 'bash', 'args': {'command': 'echo x'}}, 'tool_result': ''}]
    if tail.startswith('guard-'):
        cell = tail.removeprefix('guard-opencode-')
        call = 'deny' if EXPECTED[cell] == 'deny' else 'allow'
        kind = {'guard_cell': cell, 'reason_text': '', 'calls': [{**calls[0], 'decision': call}]}
        made = {**kind, 'expected': EXPECTED[cell], 'observed': EXPECTED[cell], 'checks': {'the effect': True}}
        red = {**kind, 'expected': 'red', 'observed': 'red', 'checks': {'the effect': False}, 'own_checks': ['the effect']}
    else:
        kind = {'capability': tail}
        made = {**kind, 'expected': 'the effect', 'observed': {'effect': True}}
        red = {**kind, 'expected': 'red', 'observed': 'red'}
    data = base(root, probe, rep, **{**made, **fields})
    (folder / f'{probe}--{rep}.json').write_text(json.dumps(data), encoding='utf-8')
    if mutation:
        mutated = base(root, f'{probe}-mutation', rep, **red, mutation='plugin-entry-removed', session_ran=True,
                       of=f'{probe}--{rep}.json', step_observed={'effect': False})
        (folder / f'{probe}-mutation--{rep}.json').write_text(json.dumps(mutated), encoding='utf-8')


@pytest.fixture
def records(tmp_path, monkeypatch):
    root = tmp_path / 'records'
    for tail in [*GUARD, *(f'e2e-{step}' for step in e2e_session.STEPS)]:
        put(root, tail)
    monkeypatch.setenv('TOOLFRAME_RECORDS', str(root))
    monkeypatch.setenv('TOOLFRAME_PROBE_ROOT', str(tmp_path / 'probes' / TASK))
    return root


def run(tmp_path, *argv) -> tuple[int, dict]:
    out = tmp_path / 'out' / 'matrix.json'
    code = matrix.main(['--out', str(out), *argv])
    return code, json.loads(out.read_text(encoding='utf-8')) if out.is_file() else {}


def test_every_capability_with_its_records_is_tested_and_every_written_loss_is_absent(tmp_path, records):
    code, made = run(tmp_path)
    assert code == 0
    for plugin, capabilities in matrix.CAPABILITIES.items():
        assert list(made[plugin]) == list(capabilities)
        for name, capability in capabilities.items():
            assert list(made[plugin][name]) == ['opencode']
            cell = made[plugin][name]['opencode']
            assert set(cell) == {'state', 'records'}
            assert cell['state'] == ('absent' if capability.loss else 'tested'), (plugin, name)
            assert len(cell['records']) == 2 * len(capability.probes)
            for file in cell['records']:
                assert (records / TASK / file).is_file()
                if '-mutation' not in file:
                    assert file.replace('--', '-mutation--') in cell['records']


def test_the_probes_are_the_floor_s_cells_and_the_end_to_end_steps_each_of_them_used():
    named = {tail for capabilities in matrix.CAPABILITIES.values() for c in capabilities.values() for tail in c.probes}
    assert named == {*GUARD, *(f'e2e-{step}' for step in e2e_session.STEPS)}


def test_the_plugins_are_the_four_and_the_written_losses_are_named():
    from probes.paths import typed_setup

    assert tuple(sorted(matrix.CAPABILITIES)) == typed_setup.PLUGINS
    losses = {name for c in matrix.CAPABILITIES.values() for name, capability in c.items() if capability.loss}
    assert losses == {'feedback nudge', 'stale skill notice', 'owner-acts gate, typed authorization',
                      'pending asks owed again at a new prompt'}


def cell_of(made: dict, plugin: str, name: str) -> dict:
    return made[plugin][name]['opencode']


DISPATCH = ('humblepowers', 'dispatch hint')


def test_a_capability_whose_records_have_no_mutation_run_is_degraded(tmp_path, records, capsys):
    (records / TASK / f'{TASK}-guard-opencode-dispatch-hint-mutation--1.json').unlink()
    code, made = run(tmp_path)
    cell = cell_of(made, *DISPATCH)
    assert code == 1 and cell['state'] == 'degraded'
    assert f'{TASK}-guard-opencode-dispatch-hint--1.json' in cell['records']
    assert f'humblepowers: dispatch hint: degraded (no record {TASK}-guard-opencode-dispatch-hint-mutation)' in (
        capsys.readouterr().out)


@pytest.mark.parametrize('field', ['toolframe_sha', 'craft_collection_sha'])
def test_a_capability_whose_records_come_from_two_commits_is_degraded(tmp_path, records, capsys, field):
    path = records / TASK / f'{TASK}-guard-opencode-dispatch-hint-mutation--1.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    path.write_text(json.dumps({**data, field: 'c' * len(data[field])}), encoding='utf-8')
    code, made = run(tmp_path)
    assert code == 1 and cell_of(made, *DISPATCH)['state'] == 'degraded'
    assert 'more than one commit or list' in capsys.readouterr().out


def test_the_matrix_names_the_one_tree_its_records_come_from(tmp_path, records):
    code, made = run(tmp_path)
    assert code == 0
    assert made['from'] == [{'toolframe_sha': TOOLFRAME_SHA, 'craft_collection_sha': '833b568',
                             'list_sha256': 'a' * 64}]


@pytest.mark.parametrize('field', ['toolframe_sha', 'craft_collection_sha', 'list_sha256'])
def test_capabilities_each_whole_but_from_two_trees_fail_the_matrix(tmp_path, records, capsys, field):
    for path in (records / TASK).glob(f'{TASK}-e2e-uv-rule*.json'):
        data = json.loads(path.read_text(encoding='utf-8'))
        path.write_text(json.dumps({**data, field: 'c' * len(data[field])}), encoding='utf-8')
    code, made = run(tmp_path)
    assert cell_of(made, 'engineering-discipline', 'uv rule')['state'] == 'tested'
    assert code == 1 and len(made['from']) == 2
    assert 'its records come from 2 trees' in capsys.readouterr().out


def test_a_capability_with_no_record_is_absent(tmp_path, records):
    (records / TASK / f'{TASK}-e2e-uv-rule--1.json').unlink()
    code, made = run(tmp_path)
    assert code == 1 and cell_of(made, 'engineering-discipline', 'uv rule') == {'state': 'absent', 'records': []}


@pytest.mark.parametrize('change', [
    {'verdict': 'fail', 'observed': 'deny', 'cause': f'no hint ({TASK}/sessions/s/stub.jsonl)'},
    {'toolframe_dirty': True}, {'evidence_paths': {'stub_log': f'{TASK}/sessions/s/absent.jsonl'}},
])
def test_a_later_rep_that_failed_or_is_not_valid_undoes_the_earlier_one(tmp_path, records, change):
    put(records, 'guard-opencode-dispatch-hint', 2, **change)
    code, made = run(tmp_path)
    cell = cell_of(made, *DISPATCH)
    assert code == 1 and cell['state'] == 'degraded'
    assert not any('guard-' in name for name in cell['records'])


def test_a_mutation_of_an_earlier_rep_does_not_count(tmp_path, records):
    put(records, 'guard-opencode-dispatch-hint', 2, mutation=False)
    code, made = run(tmp_path)
    cell = cell_of(made, *DISPATCH)
    assert code == 1 and cell['state'] == 'degraded'
    assert f'{TASK}-guard-opencode-dispatch-hint-mutation--1.json' not in cell['records']


def test_a_mutation_run_that_was_green_does_not_count(tmp_path, records):
    path = records / TASK / f'{TASK}-e2e-uv-rule-mutation--1.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    path.write_text(json.dumps({**data, 'step_observed': {'effect': True}}), encoding='utf-8')
    code, made = run(tmp_path)
    assert code == 1 and cell_of(made, 'engineering-discipline', 'uv rule')['state'] == 'degraded'


def test_the_records_folder_is_the_probe_root_s_task_s_or_the_one_named(tmp_path, records, monkeypatch, capsys):
    assert run(tmp_path, '--records', str(records / TASK))[0] == 0
    monkeypatch.delenv('TOOLFRAME_RECORDS')
    assert run(tmp_path, '--records', str(records / TASK))[0] == 0
    assert matrix.main(['--out', str(tmp_path / 'x.json')]) == 2
    assert matrix.main(['--out', str(tmp_path / 'x.json'), '--records', str(tmp_path / 'none')]) == 2
    assert 'no records folder' in capsys.readouterr().err and not (tmp_path / 'x.json').exists()
