"""The recorder's session driver: the hooks it loads, how it picks each command's recording, and its verdicts."""

from __future__ import annotations

from pathlib import Path

from probes.recorder import run


def test_the_claude_code_recorder_entry_runs_the_hook_on_every_shell_call_before_and_after():
    hooks = run.claude_hooks('C:/py/python.exe', 'C:/plugin/hooks/hook.py', 'C:/records/rec')
    assert set(hooks['hooks']) == {'PreToolUse', 'PostToolUse'}
    for event in ('PreToolUse', 'PostToolUse'):
        (group,) = hooks['hooks'][event]
        assert group['matcher'] == 'Bash|PowerShell'
        (entry,) = group['hooks']
        assert entry['type'] == 'command'
        assert entry['command'] == 'C:/py/python.exe'
        assert entry['args'] == ['-I', 'C:/plugin/hooks/hook.py', 'C:/records/rec']
        assert entry['timeout'] == run.HOOK_TIMEOUT_S


def test_each_command_gets_the_first_pre_execution_recording_that_carries_it():
    events = [
        (Path('1-PreToolUse.json'), {'hook_event_name': 'PreToolUse', 'tool_input': {'command': 'a'}}),
        (Path('2-PreToolUse.json'), {'hook_event_name': 'PreToolUse', 'tool_input': {'command': 'b'}}),
        (Path('3-PostToolUse.json'), {'hook_event_name': 'PostToolUse', 'tool_input': {'command': 'b'}}),
        (Path('4-PreToolUse.json'), {'hook_event_name': 'PreToolUse', 'tool_input': {'command': 'b'}}),
    ]
    assert run.pick(events, 'claude', 'pre', 'b')[0].name == '2-PreToolUse.json'
    assert run.pick(events, 'claude', 'post', 'b')[0].name == '3-PostToolUse.json'
    assert run.pick(events, 'claude', 'pre', 'c') is None
    oc = [
        (Path('1-0001-execute.before.json'), {'tool': 'shell', 'input': {'command': 'b'}}),
        (Path('1-0002-shell.create.before.json'), {'command': 'b', 'env': {}}),
        (Path('1-0003-execute.after.json'), {'tool': 'shell', 'input': {'command': 'b'}, 'status': 'completed'}),
    ]
    assert run.pick(oc, 'opencode', 'pre', 'b')[0].name == '1-0001-execute.before.json'
    assert run.pick(oc, 'opencode', 'shell', 'b')[0].name == '1-0002-shell.create.before.json'
    assert run.pick(oc, 'opencode', 'post', 'b')[0].name == '1-0003-execute.after.json'


def test_a_command_record_passes_only_when_recorded_denied_in_its_conversation_and_never_run():
    good = dict(recorded=True, denied=True, marker=[], foreign=[], in_conversation=True)
    assert run.command_verdict(**good) == ('pass', [])
    for change, why in (
        ({'recorded': False}, 'no recording'),
        ({'denied': False}, 'deny text'),
        ({'marker': ['install requests']}, 'marker'),
        ({'foreign': ['example.org:443']}, 'another host'),
        ({'in_conversation': False}, 'conversation'),
    ):
        verdict, reasons = run.command_verdict(**{**good, **change})
        assert verdict == 'fail'
        assert any(why in reason for reason in reasons), (change, reasons)


def test_the_placeholders_of_an_event_name_its_ids_by_agent_kind():
    claude = {'session_id': 's1', 'prompt_id': 'p1', 'agent_id': 'a1', 'tool_use_id': 'toolu_tf_sub_0'}
    assert dict(run.event_ids(claude, 'subagent')) == {'s1': '<session-id>', 'p1': '<prompt-id>', 'a1': '<agent-id>'}
    opencode = {'sessionID': 'ses_1', 'messageID': 'msg_1', 'id': 'call_tf_sub_0'}
    assert dict(run.event_ids(opencode, 'subagent')) == {'ses_1': '<subagent-session-id>', 'msg_1': '<message-id>'}
    assert dict(run.event_ids(opencode, 'main')) == {'ses_1': '<session-id>', 'msg_1': '<message-id>'}


def test_the_agent_id_of_a_subagent_payload_is_what_identifies_the_subagent():
    assert run.agent_id_of({'agent_id': 'a1', 'session_id': 's1'}, 'claude', 'subagent') == 'a1'
    assert run.agent_id_of({'sessionID': 'ses_2', 'agent': 'general'}, 'opencode', 'subagent') == 'ses_2'
    assert run.agent_id_of({'agent_id': 'a1'}, 'claude', 'main') is None


def test_the_machine_names_come_from_the_environment_and_the_home_folder():
    environ = {'USERNAME': 'me', 'COMPUTERNAME': 'BOX-1', 'USERDOMAIN': 'BOX-1'}
    assert run.machine_names(environ, Path('C:/Users/me')) == ['BOX-1', 'me']


def test_the_unreachable_indexes_point_at_a_closed_loopback_port():
    env = run.index_env()
    assert set(env) == {'PIP_INDEX_URL', 'UV_INDEX_URL'}
    for value in env.values():
        assert value.startswith('http://127.0.0.1:9/')
