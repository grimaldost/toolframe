"""The table runner of the probe plugins, the hook-execution check and the form rule."""

from __future__ import annotations

from pathlib import Path

import pytest

from probes import plugins
from probes.plugins import table


def latency_record(harness, path, form, high, max_cold=900.0, cell='rule-alone', rel=None):
    return {'harness': harness, 'latency_cell': cell, 'arm': 'plugin', 'path': path, 'form': form,
            'added_ms': {'warm': {'p50': 1.0, 'p95': 2.0, 'ci95': [1.0, high]}, 'cold': {}},
            'max_cold_ms': max_cold, 'verdict': 'pass', '_rel': rel or f'pr03/{harness}-{path}-{form}.json'}


def all_latency(venv_high=150.0, uv_high=200.0, **cold):
    found = []
    for harness in ('claude', 'opencode'):
        for path in ('frame', 'bridge'):
            found.append(latency_record(harness, path, 'venv-exec', venv_high, cold.get('venv', 900.0)))
            found.append(latency_record(harness, path, 'uv-run', uv_high, cold.get('uv', 1500.0)))
    return found


def breakage(form, outcome='setting', path='frame', column='cc-frame-venv'):
    return {'case': 3, 'control': False, 'form': form, 'outcome': outcome, 'path': path, 'column': column,
            '_rel': f'pr03/x-{form}-{outcome}.json'}


def test_the_venv_form_ships_when_it_meets_the_budget_and_every_failure_case_holds():
    rule = table.decide_form(all_latency(), [breakage('venv-exec'), breakage('uv-run', 'own deny')])
    assert rule['form'] == 'venv-exec'
    assert rule['budget_met'] == {'frame': True, 'bridge': True}
    assert 'frame_dispatcher_reach' not in rule


def test_the_uv_run_form_ships_when_a_venv_breakage_let_the_command_run():
    rule = table.decide_form(all_latency(), [breakage('venv-exec', 'ran')])
    assert rule['form'] == 'uv-run'
    assert rule['frame_dispatcher_reach'].startswith('uv run --no-project --env-file')
    assert rule['failure_cases_hold'] == {'venv-exec': False, 'uv-run': True}


def test_the_budget_is_read_at_the_upper_end_of_the_interval_on_the_worse_harness():
    found = all_latency(venv_high=150.0)
    found[0]['added_ms']['warm']['ci95'][1] = 251.0  # claude frame venv
    rule = table.decide_form(found, [])
    assert rule['form'] == 'uv-run'
    assert rule['budget'] == {'venv-exec': {'frame': False, 'bridge': True}, 'uv-run': {'frame': True, 'bridge': True}}
    assert rule['budget_met'] == {'frame': True, 'bridge': True}


def test_a_path_that_meets_the_budget_in_neither_form_returns_the_spec_to_specify():
    found = all_latency(venv_high=300.0, uv_high=400.0)
    rule = table.decide_form(found, [])
    assert rule['budget_met'] == {'frame': False, 'bridge': False}
    assert rule['returns_to_specify'] is True


def test_the_hook_timeout_is_three_times_the_largest_cold_sample_of_the_shipped_form_in_whole_seconds():
    rule = table.decide_form(all_latency(venv=1234.0, uv=5000.0), [])
    assert rule['form'] == 'venv-exec'
    assert rule['hook_timeout_s'] == 4  # ceil(3 * 1.234 s)
    rule = table.decide_form(all_latency(venv=1000.0), [])
    assert rule['hook_timeout_s'] == 3


def test_all_plugins_cells_do_not_gate_the_budget():
    found = all_latency() + [latency_record('claude', 'frame', 'venv-exec', 900.0, cell='all-plugins')]
    assert table.decide_form(found, [])['form'] == 'venv-exec'


def test_a_missing_rule_alone_cell_leaves_the_budget_unmet():
    found = [r for r in all_latency() if not (r['harness'] == 'opencode' and r['path'] == 'bridge'
                                              and r['form'] == 'venv-exec')]
    rule = table.decide_form(found, [])
    assert rule['budget']['venv-exec']['bridge'] is False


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
