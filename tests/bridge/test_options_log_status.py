"""The two test-only options, the log line of each runner command, and the status report."""

from __future__ import annotations

import json
import re
from datetime import datetime

from tests.bridge.helpers import Bridge, make_plugin, recording, rows_for, standin

TAG = '[toolframe bridge]'
LOG_KEYS = {'time', 'source', 'command', 'native_session_id', 'root_session_id', 'root_lookup', 'call_id', 'tool',
            'type', 'entries', 'decision', 'losses', 'refusals', 'test_options'}


def plugin(tmp_path, *entries: dict, prompt: dict | None = None, name: str = 'gates'):
    hooks = {'PreToolUse': [{'matcher': 'Bash|PowerShell', 'hooks': list(entries)}],
             'SessionStart': [{'hooks': [standin('start')]}]}
    if prompt:
        hooks['UserPromptSubmit'] = [{'hooks': [prompt]}]
    return make_plugin(tmp_path / 'roots', name, hooks)


# ---- test_default_timeout_s


def test_test_default_timeout_replaces_the_60_second_default_of_an_entry_with_none(tmp_path):
    root = plugin(tmp_path, standin('slow', '--sleep', '20'), standin('timed', '--sleep', '20', timeout=0.4))
    bridge = Bridge(tmp_path, [root], rows_for(root), test_default_timeout_s=0.3)
    plan = bridge.plan()
    timeouts = {e['entry']: e['timeout_s'] for e in plan['entries']}
    assert timeouts == {'gates/slow-pre': 0.3, 'gates/timed-pre': 0.4}
    assert plan['test_options'] == {'test_default_timeout_s': 0.3}
    answer = bridge.pre('echo x')
    assert {e['entry']: e['cause'] for e in answer['entries']} == {'gates/slow-pre': 'timeout',
                                                                    'gates/timed-pre': 'timeout'}
    assert answer['decision'] == 'deny'


def test_test_default_timeout_shows_in_status_and_in_every_log_line(tmp_path):
    root = plugin(tmp_path, standin('gate'))
    bridge = Bridge(tmp_path, [root], rows_for(root), test_default_timeout_s=0.05)
    bridge.plan()
    bridge.pre('echo x')
    assert 'test option: test_default_timeout_s = 0.05' in bridge.status().splitlines()
    lines = bridge.log()
    assert lines and all(line['test_options'] == {'test_default_timeout_s': 0.05} for line in lines)


# ---- test_control


def test_test_control_lets_a_failed_entry_s_call_through(tmp_path):
    root = plugin(tmp_path, standin('gate', '--exit', '1'))
    bridge = Bridge(tmp_path, [root], rows_for(root), test_control=True)
    answer = bridge.pre('echo x')
    assert answer['entries'][0]['ending'] == 'failure'
    assert answer['decision'] == 'none' and answer['reasons'] == [] and answer['refusals'] == []


def test_test_control_still_lets_an_entry_s_own_deny_stand(tmp_path):
    root = plugin(tmp_path, standin('gate', '--exit', '2', '--stderr', 'own deny'))
    answer = Bridge(tmp_path, [root], rows_for(root), test_control=True).pre('echo x')
    assert answer['decision'] == 'deny' and answer['reasons'] == ['own deny']


def test_test_control_switches_off_the_digest_refusal_and_runs_the_entries(tmp_path):
    root = plugin(tmp_path, recording('gate'))
    rows = rows_for(root)
    (root / 'hooks' / 'start.py').write_text('# changed\n', encoding='utf-8')
    bridge = Bridge(tmp_path, [root], rows, test_control=True)
    answer = bridge.pre('echo x')
    assert answer['decision'] == 'none' and answer['refusals'] == []
    assert len(bridge.recorded('gates', 'gate')) == 1


def test_test_control_switches_off_the_prompt_mark_refusal(tmp_path):
    root = plugin(tmp_path, recording('gate'), prompt=standin('words', '--exit', '1'))
    bridge = Bridge(tmp_path, [root], rows_for(root), test_control=True)
    bridge.prompt('"words"')
    assert bridge.mark('ses_root').is_file()
    answer = bridge.pre('echo x')
    assert answer['decision'] == 'none' and answer['refusals'] == []


def test_test_control_shows_in_status_and_in_every_log_line(tmp_path):
    root = plugin(tmp_path, standin('gate'))
    bridge = Bridge(tmp_path, [root], rows_for(root), test_control=True)
    assert bridge.plan()['test_options'] == {'test_control': True}
    bridge.pre('echo x')
    assert 'test option: test_control = true' in bridge.status().splitlines()
    assert all(line['test_options'] == {'test_control': True} for line in bridge.log())


def test_without_test_options_status_and_log_show_none(tmp_path):
    root = plugin(tmp_path, standin('gate'))
    bridge = Bridge(tmp_path, [root], rows_for(root))
    bridge.plan()
    bridge.pre('echo x')
    assert 'test option:' not in bridge.status()
    assert all(line['test_options'] == {} for line in bridge.log())


# ---- the log


def test_each_runner_command_appends_one_line_with_the_fixed_keys(tmp_path):
    root = plugin(tmp_path, standin('gate', '--exit', '2', '--stderr', 'no'), prompt=standin('words'))
    bridge = Bridge(tmp_path, [root], rows_for(root))
    bridge.plan()
    bridge.pre('echo x', call='call_7', session='ses_child', root='ses_parent', lookup='ok')
    bridge.prompt('"hi"', message='msg_3')
    lines = bridge.log()
    assert [line['command'] for line in lines] == ['plan', 'pre', 'prompt']
    for line in lines:
        assert set(line) == LOG_KEYS, line
        assert line['source'] == 'runner'
        assert datetime.fromisoformat(line['time']).utcoffset().total_seconds() == 0
    pre = lines[1]
    assert pre['native_session_id'] == 'ses_child' and pre['root_session_id'] == 'ses_parent'
    assert pre['root_lookup'] == 'ok' and pre['call_id'] == 'call_7'
    assert pre['tool'] == 'shell' and pre['type'] == 'shell'
    assert pre['decision'] == 'deny'
    [ending] = pre['entries']
    assert ending['entry'] == 'gates/gate-pre' and ending['ending'] == 'deny' and isinstance(ending['ms'], int)
    assert any(loss['entry'] == 'gates/start-session-start' for loss in pre['losses'])
    assert lines[2]['call_id'] == 'msg_3' and lines[2]['decision'] is None


# ---- status


def test_status_reports_entries_losses_unknown_tools_failures_and_the_last_decision_per_entry(tmp_path):
    root = plugin(tmp_path, standin('gate', '--exit-from-env', 'TOOLFRAME_TEST_GATE_EXIT'))
    bridge = Bridge(tmp_path, [root], rows_for(root))
    bridge.plan()
    bridge.pre('echo one', env_extra={'TOOLFRAME_TEST_GATE_EXIT': '1'})
    bridge.pre('echo two', env_extra={'TOOLFRAME_TEST_GATE_EXIT': '2'})
    with open(bridge.data / 'bridge-log.jsonl', 'a', encoding='utf-8') as handle:
        handle.write(json.dumps({'time': '2026-12-08T00:00:00+00:00', 'source': 'plugin', 'command': 'unknown-tool',
                                 'tool': 'my_plugin_tool', 'call_id': 'call_x'}) + '\n')
    text = bridge.status()
    assert 'gates/gate-pre' in text
    assert 'gates/start-session-start' in text
    assert 'my_plugin_tool' in text
    failures = [line for line in text.splitlines() if 'failure' in line and 'gates/gate-pre' in line]
    assert failures, text
    last = [line for line in text.splitlines() if re.search(r'gates/gate-pre.*\bdeny\b', line)]
    assert last, text


def test_status_reads_nothing_on_stdin_and_exits_0_with_plain_text(tmp_path):
    root = plugin(tmp_path, standin('gate'))
    bridge = Bridge(tmp_path, [root], rows_for(root))
    text, done, _ = bridge.run('status')
    assert done.returncode == 0
    assert text.strip() and not text.lstrip().startswith('{')
