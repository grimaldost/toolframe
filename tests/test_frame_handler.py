"""The uv deny handler: it reads the command from the event's tool_profile only, and decides with uv_enforce at the
pinned SHA, imported from the clone."""

from __future__ import annotations

import importlib
import os
from pathlib import Path

import pytest

from probes.homes import sessions
from toolframe import dispatch

HANDLER = 'examples.uv_rule.handler'
GIVEN = {'hook_event_name': 'given', 'session_id': 'given', 'cwd': 'given', 'tool_use_id': 'given',
         'tool_name': 'given', 'tool_input': 'given', 'tool_profile': 'derived'}


@pytest.fixture
def uv_enforce():
    value = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
    if not value:
        pytest.skip('TOOLFRAME_CRAFT_COLLECTION is unset: the handler imports uv_enforce from the pinned clone')
    return sessions.uv_enforce(value)


@pytest.fixture
def handler(uv_enforce):
    return importlib.import_module(HANDLER)


@pytest.fixture
def uv_project(tmp_path: Path) -> Path:
    folder = tmp_path / 'work'
    folder.mkdir()
    (folder / 'uv.lock').write_bytes(b'')
    return folder


def test_a_synthetic_event_whose_tool_input_lacks_the_command_is_decided_from_its_tool_profile(uv_enforce, handler,
                                                                                              uv_project):
    synthetic = {
        'hook_event_name': 'PreToolUse',
        'session_id': 'synthetic-session',
        'cwd': str(uv_project),
        'tool_use_id': 'synthetic-call',
        'tool_name': 'Bash',
        'tool_input': {},
        'tool_profile': {'name': 'shell', 'input': {'command': 'pip install requests'}},
        'provenance': {'hook_event_name': 'given', 'session_id': 'given', 'cwd': 'given', 'tool_use_id': 'given',
                       'tool_name': 'given', 'tool_input': 'given', 'tool_profile': 'derived'},
    }
    expected = uv_enforce.verdict('pip install requests', uv_enforce.cwd_is_uv_project(str(uv_project)), False)
    assert expected == 'block'
    decision, reason = dispatch.dispatch(synthetic, [HANDLER])
    assert decision == 'deny'
    assert reason.startswith('[toolframe uv-rule] ')
    assert '`pip install`' in reason


def test_the_command_in_tool_input_is_never_read(handler, uv_project):
    event = {'hook_event_name': 'PreToolUse', 'session_id': 's', 'cwd': str(uv_project), 'tool_use_id': 't',
             'tool_name': 'Bash', 'tool_input': {'command': 'pip install requests'},
             'tool_profile': {'name': 'shell', 'input': {'command': 'uv pip install x'}}, 'provenance': GIVEN}
    assert handler.decide(event) == ('allow', None)


@pytest.mark.parametrize('command', ['pip install requests', 'python -m pip install x', 'py -3 -m pip install x',
                                     'uv pip install x', 'grep "pip install" docs', 'pip --version',
                                     'echo toolframe-probe'])
def test_the_decision_is_uv_enforces_verdict(uv_enforce, handler, uv_project, command):
    event = {'hook_event_name': 'PreToolUse', 'session_id': 's', 'cwd': str(uv_project), 'tool_use_id': 't',
             'tool_name': 'PowerShell', 'tool_input': {'command': command},
             'tool_profile': {'name': 'shell', 'input': {'command': command}}, 'provenance': GIVEN}
    decision, _ = handler.decide(event)
    want = uv_enforce.verdict(command, True, False)
    assert decision == ('deny' if want == 'block' else 'allow')


def test_outside_a_uv_project_pip_is_allowed(handler, tmp_path):
    event = {'hook_event_name': 'PreToolUse', 'session_id': 's', 'cwd': str(tmp_path), 'tool_use_id': 't',
             'tool_name': 'Bash', 'tool_input': {'command': 'pip install requests'},
             'tool_profile': {'name': 'shell', 'input': {'command': 'pip install requests'}}, 'provenance': GIVEN}
    assert handler.decide(event) == ('allow', None)


def test_claude_allow_pip_is_read_as_uv_enforce_reads_it(handler, uv_project, monkeypatch):
    event = {'hook_event_name': 'PreToolUse', 'session_id': 's', 'cwd': str(uv_project), 'tool_use_id': 't',
             'tool_name': 'Bash', 'tool_input': {'command': 'pip install requests'},
             'tool_profile': {'name': 'shell', 'input': {'command': 'pip install requests'}}, 'provenance': GIVEN}
    monkeypatch.setenv('CLAUDE_ALLOW_PIP', '1')
    assert handler.decide(event) == ('allow', None)
    monkeypatch.setenv('CLAUDE_ALLOW_PIP', 'yes')
    assert handler.decide(event)[0] == 'deny'


def test_a_call_with_no_profile_is_outside_the_rule(handler, uv_project):
    event = {'hook_event_name': 'PreToolUse', 'session_id': 's', 'cwd': str(uv_project), 'tool_use_id': 't',
             'tool_name': 'Edit', 'tool_input': {'command': 'pip install requests'}, 'provenance': GIVEN}
    assert handler.decide(event) == ('allow', None)


def test_a_shell_call_whose_profile_is_marked_unknown_is_denied_with_a_reason(handler, uv_project):
    event = {'hook_event_name': 'PreToolUse', 'session_id': 's', 'cwd': str(uv_project), 'tool_use_id': 't',
             'tool_name': 'Bash', 'tool_input': {}, 'provenance': {**GIVEN, 'tool_profile': 'unknown'}}
    decision, reason = handler.decide(event)
    assert decision == 'deny'
    assert reason.startswith('[toolframe uv-rule] ') and 'command is unknown' in reason


def test_a_call_whose_working_folder_is_unknown_is_denied_with_a_reason(handler):
    event = {'hook_event_name': 'PreToolUse', 'session_id': 's', 'cwd': None, 'tool_use_id': 't',
             'tool_name': 'shell', 'tool_input': {'command': 'echo toolframe-probe'},
             'tool_profile': {'name': 'shell', 'input': {'command': 'echo toolframe-probe'}},
             'provenance': {**GIVEN, 'cwd': 'unknown'}}
    decision, reason = handler.decide(event)
    assert decision == 'deny'
    assert reason.startswith('[toolframe uv-rule] ') and 'working folder' in reason


def test_a_profile_that_is_not_the_shell_profile_is_outside_the_rule(handler, uv_project):
    event = {'hook_event_name': 'PreToolUse', 'session_id': 's', 'cwd': str(uv_project), 'tool_use_id': 't',
             'tool_name': 'Read', 'tool_input': {}, 'tool_profile': {'name': 'read', 'input': {}},
             'provenance': GIVEN}
    assert handler.decide(event) == ('allow', None)
