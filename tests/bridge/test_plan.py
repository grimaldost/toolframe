"""The plan: entries per event and type, watched types, known tools, losses and digest refusals."""

from __future__ import annotations

import json
import shutil
import subprocess
import tomllib

import pytest

from tests.bridge.helpers import (BRIDGE, REPO, Bridge, envelope, hooks_digest, make_plugin, recording, rows_for,
                                  shell_event, standin)
from toolframe.bridge.entries import script_of

TAG = '[toolframe bridge]'
PAYLOADS = REPO / 'probes' / 'payloads' / 'opencode-2.2.5-facts'


def three_events(tmp_path, name='gates', version='1.0.0'):
    hooks = {
        'SessionStart': [{'matcher': 'startup', 'hooks': [standin('start')]}],
        'PreToolUse': [{'matcher': 'Bash|PowerShell', 'hooks': [recording('gate', timeout=10)]},
                       {'matcher': 'Bash|PowerShell|Edit', 'hooks': [recording('other')]}],
        'PostToolUse': [{'matcher': 'Bash|PowerShell', 'hooks': [recording('gate', timeout=7)]}],
        'UserPromptSubmit': [{'hooks': [recording('words', timeout=10)]}],
        'Stop': [{'hooks': [standin('stop')]}],
    }
    return make_plugin(tmp_path / 'roots', name, hooks, version=version)


def by_id(items, key='entry'):
    return {item[key]: item for item in items}


def test_the_plan_lists_entries_per_event_and_type_with_their_timeouts(tmp_path):
    root = three_events(tmp_path)
    rows = rows_for(root, only={'gates/gate-pre', 'gates/gate-post', 'gates/words-prompt'})
    plan = Bridge(tmp_path, [root], rows, test_no_launcher=None).plan()
    assert plan['ok'] is True
    assert plan['harness_version'] == '2.2.5'
    entries = by_id(plan['entries'])
    assert set(entries) == {'gates/gate-pre', 'gates/gate-post', 'gates/words-prompt'}
    assert entries['gates/gate-pre'] == {'entry': 'gates/gate-pre', 'event': 'PreToolUse', 'types': ['shell'],
                                         'timeout_s': 10}
    assert entries['gates/gate-post']['timeout_s'] == 7
    assert entries['gates/words-prompt']['types'] == []
    assert plan['watched_types'] == ['shell']
    assert plan['unfilled_watched_types'] == []
    assert plan['refusals'] == []
    assert plan['test_options'] == {}


def test_an_entry_with_no_timeout_gets_60_seconds(tmp_path):
    root = make_plugin(tmp_path / 'roots', 'p', {'PreToolUse': [{'hooks': [standin('gate')]}]})
    plan = Bridge(tmp_path, [root], rows_for(root)).plan()
    assert plan['entries'][0]['timeout_s'] == 60


def test_the_known_tools_are_the_table_s_row_for_the_running_version(tmp_path):
    root = three_events(tmp_path)
    plan = Bridge(tmp_path, [root], rows_for(root)).plan()
    table = tomllib.loads((BRIDGE / 'tables' / 'opencode.toml').read_text(encoding='utf-8'))
    [row] = [v for v in table['version'] if v['opencode'] == '2.2.5']
    assert plan['known_tools'] == row['known']


def test_entries_not_on_the_list_of_a_listed_plugin_are_losses(tmp_path):
    root = three_events(tmp_path)
    rows = rows_for(root, only={'gates/gate-pre'})
    bridge = Bridge(tmp_path, [root], rows)
    plan = bridge.plan()
    losses = by_id(plan['losses'])
    for lost in ('gates/other-pre', 'gates/gate-post', 'gates/words-prompt', 'gates/start-session-start',
                 'gates/stop-stop'):
        assert lost in losses, lost
        assert losses[lost]['plugin'] == 'gates' and losses[lost]['version'] == '1.0.0'
        assert 'not on the list' in losses[lost]['why']
    assert 'gates/gate-pre' not in losses
    answer = bridge.pre('echo x')
    assert [e['entry'] for e in answer['entries']] == ['gates/gate-pre']
    assert bridge.recorded('gates', 'other') == []


def test_a_plugin_with_no_row_runs_nothing_and_writes_its_losses(tmp_path):
    listed = make_plugin(tmp_path / 'roots', 'listed', {'PreToolUse': [{'hooks': [recording('gate')]}]})
    unlisted = make_plugin(tmp_path / 'roots', 'stranger', {'PreToolUse': [{'hooks': [recording('gate')]}]})
    bridge = Bridge(tmp_path, [listed, unlisted], rows_for(listed))
    plan = bridge.plan()
    [loss] = [loss for loss in plan['losses'] if loss['plugin'] == 'stranger']
    assert loss['entry'] == 'stranger/gate-pre' and 'no row' in loss['why']
    answer = bridge.pre('echo x')
    assert answer['decision'] == 'none'
    assert bridge.recorded('stranger', 'gate') == []
    assert len(bridge.recorded('listed', 'gate')) == 1
    [line] = [line for line in bridge.log() if line['command'] == 'pre']
    assert any(loss['plugin'] == 'stranger' for loss in line['losses'])


def test_a_plugin_version_with_no_row_runs_nothing_and_writes_its_loss(tmp_path):
    root = make_plugin(tmp_path / 'roots', 'gates', {'PreToolUse': [{'hooks': [recording('gate')]}]}, version='2.0.0')
    rows = rows_for(root)
    for row in rows:
        row['plugin_version'] = '1.0.0'
    bridge = Bridge(tmp_path, [root], rows)
    plan = bridge.plan()
    [loss] = plan['losses']
    assert loss == {'plugin': 'gates', 'version': '2.0.0', 'entry': 'gates/gate-pre', 'why': loss['why']}
    assert '2.0.0' in loss['why'] and 'no row' in loss['why']
    assert plan['entries'] == [] and plan['watched_types'] == []
    answer = bridge.pre('echo x')
    assert answer['decision'] == 'none' and answer['entries'] == []
    assert bridge.recorded('gates', 'gate') == []


def test_a_listed_plugin_whose_digest_differs_at_plan_refuses_its_watched_types(tmp_path):
    root = three_events(tmp_path)
    rows = rows_for(root, only={'gates/gate-pre', 'gates/words-prompt'})
    (root / 'hooks' / 'gate.py').write_text('raise SystemExit(0)\n', encoding='utf-8')
    bridge = Bridge(tmp_path, [root], rows)
    plan = bridge.plan()
    [refusal] = plan['refusals']
    assert refusal['plugin'] == 'gates' and refusal['digest'] == hooks_digest(root)
    assert refusal['types'] == ['shell']
    assert plan['watched_types'] == ['shell']
    answer = bridge.pre('echo x')
    assert answer['decision'] == 'deny' and answer['refusals'] == ['digest']
    assert answer['entries'] == []
    [reason] = answer['reasons']
    assert reason.startswith(TAG) and 'gates' in reason and hooks_digest(root) in reason
    assert bridge.recorded('gates', 'gate') == []


def test_a_file_changed_between_two_calls_refuses_the_second(tmp_path):
    root = three_events(tmp_path)
    bridge = Bridge(tmp_path, [root], rows_for(root, only={'gates/gate-pre'}))
    assert bridge.plan()['refusals'] == []
    assert bridge.pre('echo one')['decision'] == 'none'
    with open(root / 'hooks' / 'stop.py', 'a', encoding='utf-8') as handle:
        handle.write('# edited\n')
    answer = bridge.pre('echo two')
    assert answer['decision'] == 'deny' and answer['refusals'] == ['digest']
    assert len(bridge.recorded('gates', 'gate')) == 1


def test_a_crlf_checkout_of_the_same_files_keeps_the_digest(tmp_path):
    root = three_events(tmp_path)
    bridge = Bridge(tmp_path, [root], rows_for(root, only={'gates/gate-pre'}))
    script = root / 'hooks' / 'gate.py'
    script.write_bytes(script.read_bytes().replace(b'\r\n', b'\n').replace(b'\n', b'\r\n'))
    assert bridge.plan()['refusals'] == []


def test_a_version_with_no_table_row_refuses_every_call_by_an_unfilled_watched_type(tmp_path):
    root = three_events(tmp_path)
    bridge = Bridge(tmp_path, [root], rows_for(root, only={'gates/gate-pre'}))
    plan = bridge.plan(version='9.9.9')
    assert plan['ok'] is True and plan['harness_version'] == '9.9.9'
    assert plan['known_tools'] == []
    assert plan['unfilled_watched_types'] == ['shell']


def test_no_readable_version_is_planned_as_a_version_with_no_row(tmp_path):
    root = three_events(tmp_path)
    plan = Bridge(tmp_path, [root], rows_for(root, only={'gates/gate-pre'})).plan(version=None)
    assert plan['harness_version'] is None
    assert plan['known_tools'] == [] and plan['unfilled_watched_types'] == ['shell']


def test_pre_on_a_version_with_no_row_refuses(tmp_path):
    root = three_events(tmp_path)
    bridge = Bridge(tmp_path, [root], rows_for(root, only={'gates/gate-pre'}))
    answer = bridge.run('pre', envelope_data=envelope(shell_event('echo x'), bridge.work, version='9.9.9'))[0]
    assert answer['decision'] == 'deny' and answer['reasons'][0].startswith(TAG)


def test_an_unreadable_list_makes_the_plan_fail(tmp_path):
    root = three_events(tmp_path)
    bridge = Bridge(tmp_path, [root], [])
    bridge.list.write_text('schema = 2\nharness = "opencode"\n', encoding='utf-8')
    plan = bridge.plan()
    assert plan['ok'] is False
    answer = bridge.pre('echo x')
    assert answer['decision'] == 'deny' and answer['reasons'][0].startswith(TAG)


def test_an_unreadable_plugin_root_makes_the_plan_fail(tmp_path):
    bridge = Bridge(tmp_path, [tmp_path / 'nowhere'], [])
    assert bridge.plan()['ok'] is False


def test_the_committed_list_has_its_schema_and_each_row_its_fields_and_parity_record():
    data = tomllib.loads((BRIDGE / 'allowed' / 'opencode.toml').read_text(encoding='utf-8'))
    assert data['schema'] == 1 and data['harness'] == 'opencode'
    fields = {'entry', 'plugin', 'plugin_version', 'hooks_digest', 'event', 'matcher', 'command', 'args', 'types',
              'parity_record', 'parity_classes', 'marks_session'}
    for row in data.get('row', []):
        assert set(row) - {'acceptance_check'} == fields, row
        assert row['parity_record'] == row['entry'].replace('/', '--') + '.json'
        assert (BRIDGE / 'allowed' / 'parity' / row['parity_record']).is_file(), row['parity_record']


def test_every_row_of_the_committed_list_is_written_in_a_form_the_bridge_runs_without_uv():
    """A plugin that changes how it writes its hooks shows here, when its new version enters the list: run through uv,
    an entry would take its interpreter from the open folder."""
    root = '${CLAUDE_PLUGIN_ROOT}'
    for row in tomllib.loads((BRIDGE / 'allowed' / 'opencode.toml').read_text(encoding='utf-8')).get('row', []):
        assert script_of(row['command'], row['args'], root), row['entry']


def test_the_type_table_has_one_row_for_2_2_5_with_every_offered_tool_and_shell_and_the_file_tools_typed():
    table = tomllib.loads((BRIDGE / 'tables' / 'opencode.toml').read_text(encoding='utf-8'))
    assert table['schema'] == 1
    [row] = table['version']
    assert row['opencode'] == '2.2.5'
    offered = json.loads((PAYLOADS / 'version-and-tools-context.json').read_text(encoding='utf-8'))['offered_tools']
    # The tools of a home with Code Mode off and a model id that is not gpt-like, plus `patch`, which a gpt-like
    # model id is offered instead of `write` and `edit`, and Code Mode's `execute`, known with no profile.
    assert sorted(row['known']) == sorted([*offered, 'patch', 'execute'])
    assert row['typed']['shell'] == {'profile': 'shell', 'command_field': 'command'}
    assert {name for name, spec in row['typed'].items() if spec['profile'] == 'file.modify'} == {
        'write', 'edit', 'patch'}
    assert 'execute' not in row['typed']


def test_the_plan_records_toolframe_s_commit_from_the_git_files(tmp_path):
    root = three_events(tmp_path)
    bridge = Bridge(tmp_path, [root], rows_for(root, only={'gates/gate-pre'}))
    bridge.plan()
    head = subprocess.run(['git', '-C', str(REPO), 'rev-parse', 'HEAD'], capture_output=True, text=True,
                          check=True).stdout.strip()
    bridge.pre('echo x')
    [seen] = bridge.recorded('gates', 'gate')
    assert seen['payload']['toolframe']['adapter'] == head


def test_a_bridge_folder_outside_a_repository_records_no_commit(tmp_path):
    copy = tmp_path / 'copy' / 'bridge'
    shutil.copytree(BRIDGE, copy, ignore=shutil.ignore_patterns('__pycache__'))
    root = three_events(tmp_path)
    bridge = Bridge(tmp_path / 'b', [root], rows_for(root, only={'gates/gate-pre'}), runner=copy / 'runner.py')
    assert bridge.plan()['ok'] is True
    bridge.pre('echo x')
    [seen] = bridge.recorded('gates', 'gate')
    assert seen['payload']['toolframe']['adapter'] is None


# ---- a SessionStart entry's matcher read as Claude Code reads it, by the function the parity replay uses

def _plan_module():
    import sys

    if str(BRIDGE) not in sys.path:
        sys.path.insert(0, str(BRIDGE))
    import bridge_plan

    return bridge_plan


@pytest.mark.parametrize(('matcher', 'source', 'runs'), [
    ('startup, resume', 'resume', True), ('startup , resume', 'startup', True), ('^start', 'startup', True),
    ('comp.*', 'compact', True), ('compact|resume', 'startup', False), ('resume', 'resumed', False),
    ('', 'clear', True), ('*', 'compact', True),
])
def test_a_session_start_entry_runs_for_the_sources_its_matcher_covers_as_claude_code_reads_it(matcher, source, runs):
    bridge_plan = _plan_module()
    assert bridge_plan.picks('SessionStart', matcher, [], 'SessionStart', None, source) is runs


@pytest.mark.parametrize('matcher', ['(?<n>startup)', '[^]', r'\p{L}+', '(unclosed'])
def test_a_session_start_matcher_the_adapter_cannot_read_never_runs_and_is_named_with_its_reason(tmp_path, matcher):
    bridge_plan = _plan_module()
    assert bridge_plan.picks('SessionStart', matcher, [], 'SessionStart', None, 'startup') is False
    root = make_plugin(tmp_path / 'roots', 'demo', {'SessionStart': [{'matcher': matcher,
                                                                      'hooks': [standin('start')]}]})
    plan = Bridge(tmp_path, [root], rows_for(root, {'SessionStart': []}), test_no_launcher=None).plan()
    assert plan['ok'] is True, plan
    assert plan['entries'] == [], plan
    [loss] = plan['losses']
    assert loss['entry'] == 'demo/start-session-start' and 'matcher' in loss['why'] and matcher in loss['why'], loss
