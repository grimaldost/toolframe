"""The translator: one source driven by each harness's map, which builds the contract event from the native input."""

from __future__ import annotations

import io
import json
from pathlib import Path

import pytest

from toolframe import event as contract
from toolframe import translate

MAPS = Path(translate.__file__).resolve().parent / 'maps'
CLAUDE_NATIVE = {
    'session_id': 'session-1', 'transcript_path': 'C:/Users/me/t.jsonl', 'cwd': 'C:/Users/me/work',
    'permission_mode': 'default', 'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
    'tool_input': {'command': 'pip install requests', 'description': 'x'}, 'tool_use_id': 'toolu_1',
}
OPENCODE_NATIVE = {
    'event': {'tool': 'shell', 'sessionID': 'ses_1', 'agent': 'build', 'messageID': 'msg_1', 'id': 'call_1',
              'input': {'command': 'pip install requests'}},
    'directory': 'C:/Users/me/work',
}


@pytest.fixture
def claude_map() -> dict:
    return translate.read_map(MAPS / 'claude.toml')


@pytest.fixture
def opencode_map() -> dict:
    return translate.read_map(MAPS / 'opencode.toml')


def test_each_map_names_its_harness(claude_map, opencode_map):
    assert claude_map['harness'] == 'claude'
    assert opencode_map['harness'] == 'opencode'


def test_a_claude_code_input_becomes_the_contract_event(claude_map):
    event = translate.build_event(CLAUDE_NATIVE, claude_map)
    assert contract.problems(event) == []
    assert event == {
        'hook_event_name': 'PreToolUse', 'session_id': 'session-1', 'cwd': 'C:/Users/me/work',
        'tool_use_id': 'toolu_1', 'tool_name': 'Bash',
        'tool_input': {'command': 'pip install requests', 'description': 'x'},
        'tool_profile': {'name': 'shell', 'input': {'command': 'pip install requests'}},
        'provenance': {'hook_event_name': 'given', 'session_id': 'given', 'cwd': 'given', 'tool_use_id': 'given',
                       'tool_name': 'given', 'tool_input': 'given', 'tool_profile': 'derived'},
    }


def test_an_opencode_input_becomes_the_contract_event_with_its_derived_fields(opencode_map):
    event = translate.build_event(OPENCODE_NATIVE, opencode_map)
    assert contract.problems(event) == []
    assert event['hook_event_name'] == 'PreToolUse'
    assert event['session_id'] == 'ses_1'
    assert event['cwd'] == 'C:/Users/me/work'
    assert event['tool_use_id'] == 'call_1'
    assert event['tool_name'] == 'shell'
    assert event['tool_input'] == {'command': 'pip install requests'}
    assert event['tool_profile'] == {'name': 'shell', 'input': {'command': 'pip install requests'}}
    assert event['provenance'] == {'hook_event_name': 'derived', 'session_id': 'given', 'cwd': 'derived',
                                   'tool_use_id': 'given', 'tool_name': 'given', 'tool_input': 'given',
                                   'tool_profile': 'derived'}


@pytest.mark.parametrize('tool', ['bash', 'shell'])
def test_both_opencode_shell_tools_carry_the_shell_profile(opencode_map, tool):
    native = {'event': {**OPENCODE_NATIVE['event'], 'tool': tool}, 'directory': 'C:/Users/me/work'}
    assert translate.build_event(native, opencode_map)['tool_profile']['input']['command'] == 'pip install requests'


@pytest.mark.parametrize('tool', ['Bash', 'PowerShell'])
def test_both_claude_code_shell_tools_carry_the_shell_profile(claude_map, tool):
    event = translate.build_event({**CLAUDE_NATIVE, 'tool_name': tool}, claude_map)
    assert event['tool_profile'] == contract.shell_profile('pip install requests')


def test_a_shell_call_without_a_command_has_its_profile_marked_unknown(claude_map):
    event = translate.build_event({**CLAUDE_NATIVE, 'tool_input': {'description': 'x'}}, claude_map)
    assert 'tool_profile' not in event
    assert event['provenance']['tool_profile'] == 'unknown'
    assert contract.problems(event) == []


def test_a_call_of_another_tool_has_no_profile(claude_map):
    event = translate.build_event({**CLAUDE_NATIVE, 'tool_name': 'Edit'}, claude_map)
    assert 'tool_profile' not in event
    assert event['provenance']['tool_profile'] == 'derived'


def test_a_working_folder_the_harness_does_not_give_is_marked_unknown(opencode_map):
    event = translate.build_event({'event': OPENCODE_NATIVE['event'], 'directory': None}, opencode_map)
    assert event['cwd'] is None
    assert event['provenance']['cwd'] == 'unknown'
    assert contract.problems(event) == []


def test_an_input_that_is_not_an_object_leaves_every_given_field_unknown(claude_map):
    event = translate.build_event(None, claude_map)
    assert event['provenance']['session_id'] == 'unknown'
    assert event['provenance']['tool_profile'] == 'unknown'
    assert 'tool_profile' not in event


def test_the_native_tool_input_is_kept_as_the_harness_gave_it(claude_map):
    native = {**CLAUDE_NATIVE, 'tool_input': {'command': 'ls', 'timeout': 5, 'run_in_background': False}}
    assert translate.build_event(native, claude_map)['tool_input'] == native['tool_input']


def test_the_translator_reads_handlers_and_a_trace_from_its_arguments():
    assert translate.arguments(['--handler', 'a.b', '--handler', 'c', '--trace', 'C:/t.jsonl']) == (
        ['a.b', 'c'], 'C:/t.jsonl')
    assert translate.arguments([]) == ([], None)


def test_the_translator_hands_the_event_to_the_dispatcher_and_answers(tmp_path, monkeypatch):
    shell = tmp_path / 'toolframe_shell'
    shell.mkdir()
    (shell / 'map.toml').write_bytes((MAPS / 'claude.toml').read_bytes())
    monkeypatch.setattr(translate, 'MAP', shell / 'map.toml')
    out, err = io.StringIO(), io.StringIO()
    trace = tmp_path / 'trace.jsonl'
    code = translate.main(['--trace', str(trace)], stdin=io.StringIO(json.dumps({**CLAUDE_NATIVE, 'tool_name': 'Edit'})),
                          stdout=out, stderr=err)
    assert (code, out.getvalue(), err.getvalue()) == (0, '', '')
    line = json.loads(trace.read_text(encoding='utf-8'))
    assert line['map'] == str(shell / 'map.toml')
    assert line['exit'] == 0
    assert line['translator'] == translate.__file__
    assert 'toolframe.dispatch' in line['modules']
