"""The recorder's session driver: the hooks it loads, how it picks each command's recording, and its verdicts."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from probes import recorder
from probes.recorder import hook, run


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
    # A recorder that fails to start or times out blocks the call before it; the call after it is never blocked.
    assert hooks['hooks']['PreToolUse'][0]['hooks'][0]['onFailure'] == 'block'
    assert 'onFailure' not in hooks['hooks']['PostToolUse'][0]['hooks'][0]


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


class _Opened:
    def call_id(self, index: int) -> str:
        return f'call_tf_main_{index}'


def _never(*args, **kwargs):
    raise AssertionError('cwd_is_uv_project was called with an unknown working folder')


def test_the_uv_facts_of_an_unknown_working_folder_are_refused_without_asking_uv_enforce(monkeypatch):
    monkeypatch.setattr(run.recorder, 'cwd_is_uv_project', _never)
    for cwd in (None, ''):
        with pytest.raises(ValueError, match='working folder is unknown'):
            run.uv_facts('C:/clone', 'pip install requests', cwd)


def test_a_recording_whose_working_folder_is_unknown_fails_and_writes_no_payload_file(tmp_path, monkeypatch):
    monkeypatch.setattr(run.recorder, 'cwd_is_uv_project', _never)
    monkeypatch.setattr(run.recorder, 'expected_decision', lambda *args, **kwargs: 'block')
    driver = run.Run.__new__(run.Run)
    driver.settings = SimpleNamespace(craft_collection='C:/clone')
    driver.prefix, driver.task, driver.payloads, driver.names = 'p4', 'pr04', tmp_path / 'payloads', ['me']
    driver.rel = lambda path: Path(path).name
    driver.version = lambda harness: '2.2.5'
    driver.scrub = lambda *args, **kwargs: recorder.Scrub(paths=[], ids=[])
    driver.base = lambda *args: {}
    written = []
    driver.write = lambda data, extra: written.append((data, extra))
    event = {'tool': 'shell', 'sessionID': 'ses_test0001', 'agent': 'build', 'messageID': 'msg_test0001',
             'id': 'call_tf_main_0', 'input': {'command': 'pip install requests'}}
    log = [{'kind': 'POST', 'path': '/v1/chat/completions',
            'body': {'messages': [{'role': 'tool', 'tool_call_id': 'call_tf_main_0', 'content': hook.DENY_TEXT}]}}]
    item = {'opened': _Opened(), 'log': log, 'events': [(Path('1-0001-execute.before.json'), event)],
            'evidence': {'stub_log': 'pr04/sessions/s1/stub.jsonl'}, 'marker': [], 'foreign': [], 'context_cwd': None,
            'session': None, 'launch': SimpleNamespace(invocation='opencode run')}
    driver.command_record('opencode', 'shell-main', 'shell', 'main', 0, 'pip-install-requests', 'pip install requests',
                          item, 'run --standalone --auto', {'stub_call_ids': ['call_tf_main_0']}, [])
    ((data, extra),) = written
    assert data['verdict'] == 'fail'
    assert any('working folder is unknown' in problem for problem in data['observed']['problems'])
    assert 'working folder is unknown' in extra['cause']
    assert extra['payload_file'] is None
    assert not (tmp_path / 'payloads').exists()


def test_the_unreachable_indexes_point_at_a_closed_loopback_port():
    env = run.index_env()
    assert set(env) == {'PIP_INDEX_URL', 'UV_INDEX_URL'}
    for value in env.values():
        assert value.startswith('http://127.0.0.1:9/')
