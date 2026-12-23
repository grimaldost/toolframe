"""The table runner of the probe plugins, the hook-execution check and the form rule."""

from __future__ import annotations

from pathlib import Path

import pytest

from probes import plugins
from probes.plugins import table


def cell(harness, path, form, high, max_cold=900.0, no_verdict=False, latency_cell='rule-alone'):
    """A cell record of the noise model (`run` `pooled`)."""
    return {'harness': harness, 'latency_cell': latency_cell, 'arm': 'plugin', 'path': path, 'form': form,
            'run': 'pooled', 'noise_model': True, 'no_verdict': no_verdict,
            'added_ms': {'warm': {'p50': 1.0, 'p95': 2.0, 'ci95': [1.0, high]}, 'cold': {}},
            'max_cold_ms': max_cold, 'verdict': 'pass', '_rel': f'pr09/{harness}-{path}-{form}.json'}


def all_cells(high=None, cold=None, no_verdict=()):
    """Every rule-alone cell: `high` maps (path, form) to the interval's upper end (default 150 ms)."""
    found = []
    for harness in ('claude', 'opencode'):
        for path in ('frame', 'bridge'):
            for form in ('venv-exec', 'uv-run', 'resident'):
                found.append(cell(harness, path, form, (high or {}).get((path, form), 150.0),
                                  (cold or {}).get((path, form), 900.0), (harness, path, form) in no_verdict))
    return found


def breakage(form, outcome='setting', path='frame', row=1, source='pr03'):
    return {'case': 3, 'control': False, 'form': form, 'outcome': outcome, 'path': path, 'row': row,
            '_source': source, '_rel': f'{source}/x-{path}-{form}-{row}-{outcome}.json'}


def test_each_path_ships_the_first_form_in_order_that_meets_the_budget_and_whose_failure_cases_hold():
    rule = table.decide_form(all_cells(), [breakage('venv-exec')])
    assert rule['outcome'] == {'frame': 'form', 'bridge': 'form'}
    assert rule['form'] == {'frame': 'venv-exec', 'bridge': 'venv-exec'}
    assert rule['stopped_at'] == {'frame': None, 'bridge': None}
    assert rule['hook_timeout_s'] == {'frame': 3, 'bridge': 3}
    assert rule['budget_met']['venv-exec'] == {'frame': True, 'bridge': True}


def test_a_no_verdict_venv_exec_cell_stops_the_rule_at_that_form():
    rule = table.decide_form(all_cells(no_verdict={('claude', 'frame', 'venv-exec')}), [])
    assert rule['outcome'] == {'frame': 'no verdict', 'bridge': 'form'}
    assert rule['stopped_at'] == {'frame': 'venv-exec', 'bridge': None}
    assert rule['form'] == {'frame': None, 'bridge': 'venv-exec'}
    assert rule['hook_timeout_s'] == {'frame': None, 'bridge': 3}
    assert rule['budget_met']['venv-exec']['frame'] == 'no verdict'
    assert rule['budget_met']['uv-run']['frame'] is True


def test_a_resident_form_that_meets_the_budget_ships_when_the_forms_before_it_do_not():
    high = {('bridge', 'venv-exec'): 400.0, ('bridge', 'uv-run'): 251.0, ('bridge', 'resident'): 120.0}
    rule = table.decide_form(all_cells(high, cold={('bridge', 'resident'): 2100.0}), [])
    assert rule['outcome']['bridge'] == 'form' and rule['form']['bridge'] == 'resident'
    assert rule['hook_timeout_s']['bridge'] == 7  # ceil(3 * 2.1 s)
    assert rule['budget_met']['venv-exec']['bridge'] is False and rule['budget_met']['uv-run']['bridge'] is False


def test_a_path_that_meets_the_budget_in_no_form_reads_no_form():
    high = {('frame', f): 300.0 for f in ('venv-exec', 'uv-run', 'resident')}
    rule = table.decide_form(all_cells(high), [])
    assert rule['outcome']['frame'] == 'no form' and rule['form']['frame'] is None
    assert rule['hook_timeout_s']['frame'] is None and rule['stopped_at']['frame'] is None


def test_the_budget_is_read_at_the_upper_end_of_the_interval_in_both_harnesses():
    found = all_cells()
    next(c for c in found if c['harness'] == 'opencode' and c['path'] == 'frame' and c['form'] == 'venv-exec')[
        'added_ms']['warm']['ci95'][1] = 250.5
    rule = table.decide_form(found, [])
    assert rule['budget_met']['venv-exec']['frame'] is False and rule['form']['frame'] == 'uv-run'


def test_a_missing_cell_leaves_the_budget_unmet():
    found = [c for c in all_cells() if not (c['harness'] == 'opencode' and c['path'] == 'bridge'
                                            and c['form'] == 'venv-exec')]
    assert table.decide_form(found, [])['budget_met']['venv-exec']['bridge'] is False


def test_a_failure_case_that_let_the_command_run_rules_its_form_out():
    rule = table.decide_form(all_cells(), [breakage('venv-exec', 'ran', row=5, source='pr08')])
    assert rule['failure_cases_hold']['venv-exec'] == {'frame': False, 'bridge': True}
    assert rule['form'] == {'frame': 'uv-run', 'bridge': 'venv-exec'}


def test_the_frame_venv_and_uv_forms_read_rows_5_and_6_from_p8_and_their_other_rows_from_p3():
    superseded = breakage('venv-exec', 'ran', row=5, source='pr03')
    assert table.decide_form(all_cells(), [superseded, breakage('venv-exec', row=5, source='pr08')])[
        'failure_cases_hold']['venv-exec']['frame'] is True
    assert table.decide_form(all_cells(), [breakage('venv-exec', 'ran', row=2, source='pr03')])[
        'failure_cases_hold']['venv-exec']['frame'] is False
    bridge = breakage('venv-exec', 'ran', path='bridge', row=5, source='pr03')
    assert table.decide_form(all_cells(), [bridge])['failure_cases_hold']['venv-exec']['bridge'] is False


def test_the_resident_form_reads_rows_9_to_13_from_p8():
    ran = breakage('resident', 'ran', path='bridge', row=11, source='pr08')
    high = {('bridge', 'venv-exec'): 400.0, ('bridge', 'uv-run'): 400.0}
    rule = table.decide_form(all_cells(high), [ran])
    assert rule['failure_cases_hold']['resident']['bridge'] is False
    assert rule['outcome']['bridge'] == 'no form'


def test_all_plugins_cells_do_not_gate_the_budget():
    found = all_cells() + [cell('claude', 'frame', 'venv-exec', 900.0, latency_cell='all-plugins')]
    assert table.decide_form(found, [])['form']['frame'] == 'venv-exec'


def test_the_form_rule_command_writes_its_record_from_fixed_records(tmp_path, monkeypatch):
    import json

    from probes import record

    records = tmp_path / 'records'
    for key, value in {'TOOLFRAME_RECORDS': records, 'TOOLFRAME_PROBE_ROOT': tmp_path / 'probe' / 'pr09',
                       'TOOLFRAME_CRAFT_COLLECTION': tmp_path / 'craft', 'TOOLFRAME_CLAUDE_BIN': 'C:/x/claude.exe',
                       'TOOLFRAME_OPENCODE_BIN': 'C:/x/opencode.exe', 'TOOLFRAME_PYTHON': 'C:/x/python.exe'}.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.setattr(table.sessions, 'craft_sha', lambda settings: '833b568')
    high = {('bridge', 'venv-exec'): 400.0, ('bridge', 'uv-run'): 400.0}
    (records / 'pr09').mkdir(parents=True)
    log = records / 'pr09' / 'latency' / 'log.jsonl'
    log.parent.mkdir()
    log.write_text('{}\n', encoding='utf-8')
    for i, data in enumerate(all_cells(high, no_verdict={('claude', 'frame', 'venv-exec')})):
        data.pop('_rel')
        data.update(probe_id=f'p9-latency-cell-{i}', rep_id=1, evidence_paths={'sample_log': ['pr09/latency/log.jsonl']})
        (records / 'pr09' / f'p9-latency-cell-{i}--1.json').write_text(json.dumps(data), encoding='utf-8')
    for source, row, form, path in (('pr03', 1, 'venv-exec', 'bridge'), ('pr08', 5, 'venv-exec', 'frame'),
                                    ('pr08', 9, 'resident', 'bridge')):
        (records / source).mkdir(exist_ok=True)
        data = breakage(form, path=path, row=row, source=source)
        data.pop('_rel'), data.pop('_source')
        (records / source / f'x-{row}--1.json').write_text(json.dumps(data), encoding='utf-8')
    assert table.main(['form-rule']) == 1
    found = json.loads((records / 'pr09' / 'p9-form-rule--1.json').read_text(encoding='utf-8'))
    assert record.validate(found, records_root=records) == []
    assert found['outcome'] == {'frame': 'no verdict', 'bridge': 'form'}
    assert found['form'] == {'frame': None, 'bridge': 'resident'}
    assert found['stopped_at'] == {'frame': 'venv-exec', 'bridge': None}
    assert found['hook_timeout_s'] == {'frame': None, 'bridge': 3}
    assert found['verdict'] == 'inconclusive'
    assert set(found['budget_met']) == {'venv-exec', 'uv-run', 'resident'}
    assert set(found['failure_cases_hold']) == {'venv-exec', 'uv-run', 'resident'}
    assert 'pr03/x-1--1.json' in found['evidence_paths']['case3_records']


def test_the_table_runner_runs_every_case_in_the_rule_alone_home():
    arm = plugins.load('cc-frame-venv')
    view = table.RuleAlone(arm)
    assert view.all_plugins_home(object()) is None
    assert view.reason == arm.reason and view.columns('claude') == ('cc-frame-venv',)


def test_table_probe_ids_name_the_arm_and_case_records_keep_the_entry_form_apart():
    runner = object.__new__(table.TableRunner)
    runner.__dict__.update(prefix='p3', harness='opencode', arm=plugins.load('oc-frame-uv'))
    assert runner.probe_id('shell-main', 'case3-row2') == 'p3-table-opencode-oc-frame-uv-shell-main-case3-row2'
    data = {'case': 1, 'form': 'uv-run'}
    table.TableRunner.case_one_fields(data)
    assert 'form' not in data and data['entry_form'] == 'uv-run'
    data = {'case': 3, 'form': 'uv-run'}
    table.TableRunner.case_one_fields(data)
    assert data['form'] == 'uv-run'


@pytest.mark.parametrize(('form', 'note', 'ok'), [
    ('shell-git-bash', 'bash=5.2.37(1)-release', True),
    ('shell-git-bash', 'bash=', False),
    ('shell-powershell', 'ps=7.6.10', True),
    ('shell-powershell', 'ps=', False),
    ('venv-exec', None, True),
])
def test_a_hook_execution_holds_when_the_rule_denied_allowed_and_ran_in_its_shell(form, note, ok):
    trace = [{'executable': 'C:/h/probe/venv/Scripts/python.exe', 'prefix': 'C:/h/probe/venv', 'note': note,
              'command': 'pip install requests', 'decision': 'deny'}]
    problems = table.hookexec_problems(form=form, marker=['--version'], deny_text='... [toolframe uv-rule] x',
                                       reason='[toolframe uv-rule]', trace=trace, venv=Path('C:/h/probe/venv'))
    assert (problems == []) is ok, problems


def test_a_hook_execution_fails_when_the_command_ran_or_the_allowed_one_did_not():
    problems = table.hookexec_problems(form='venv-exec', marker=['install requests'], deny_text='x',
                                       reason='[toolframe uv-rule]', trace=[], venv=None)
    assert len(problems) == 3


def test_no_subcommand_of_the_table_runner_reads_as_a_harness_run_command():
    from probes import record

    for command in ('cases --plugin oc-frame-uv', 'hookexec', 'table-check', 'form-rule'):
        invocation = f'C:/Users/me/python.exe probes/plugins/table.py {command}'
        assert not record.is_session_record({'harness': 'opencode', 'invocation': invocation})
        assert not record.is_session_record({'harness': 'claude', 'invocation': invocation})


def test_through_the_launcher_only_opencode_s_own_run_command_reads_as_a_harness_run_command():
    # The launcher's own subcommand is `run` too; a served start (`-- serve`) is not a run session, and its record
    # carries no run setting.
    from probes import e2e_session, record

    launcher = 'C:/py/python.exe -m toolframe.launcher run --policy C:/h/policy.toml --home C:/h/launcher-home --'
    served = f'{launcher} serve --hostname 127.0.0.1 --port 51507'
    ran = f'{launcher} run --standalone --auto --format json --model stub/stub-model "hello"'
    assert not record.is_session_record({'harness': 'opencode', 'invocation': served})
    assert record.is_session_record({'harness': 'opencode', 'invocation': ran})
    assert e2e_session.setting_of(served) == record.NA
    assert e2e_session.setting_of(ran) == record.permission_setting('opencode')
