"""The Python dispatcher: it checks the contract event, runs the handlers, and answers as each harness reads it."""

from __future__ import annotations

import io
import textwrap
from pathlib import Path

import pytest

from toolframe import dispatch

EVENT = {
    'hook_event_name': 'PreToolUse', 'session_id': 's', 'cwd': 'C:/Users/me/work', 'tool_use_id': 't',
    'tool_name': 'Bash', 'tool_input': {'command': 'ls'}, 'tool_profile': {'name': 'shell', 'input': {'command': 'ls'}},
    'provenance': {'hook_event_name': 'given', 'session_id': 'given', 'cwd': 'given', 'tool_use_id': 'given',
                   'tool_name': 'given', 'tool_input': 'given', 'tool_profile': 'derived'},
}


@pytest.fixture
def handlers(tmp_path: Path, monkeypatch) -> Path:
    folder = tmp_path / 'handlers'
    folder.mkdir()
    sources = {
        'h_allow': "def decide(event):\n    return 'allow', None\n",
        'h_deny': "def decide(event):\n    return 'deny', 'no: ' + event['tool_profile']['input']['command']\n",
        'h_raise': "def decide(event):\n    raise RuntimeError('broken')\n",
        'h_nothing': "def decide(event):\n    return None\n",
        'h_bad_import': "import a_module_that_is_not_there\n",
        'h_exit_at_import': "import sys\nsys.exit(0)\n",
        'h_exit_in_decide': "import sys\n\ndef decide(event):\n    sys.exit(0)\n",
        'h_interrupt_in_decide': "def decide(event):\n    raise KeyboardInterrupt\n",
    }
    for name, source in sources.items():
        (folder / f'{name}.py').write_text(textwrap.dedent(source), encoding='utf-8')
    monkeypatch.syspath_prepend(str(folder))
    monkeypatch.setattr('sys.dont_write_bytecode', True)
    return folder


def test_every_handler_allowing_is_an_allow(handlers):
    assert dispatch.dispatch(EVENT, ['h_allow', 'h_allow']) == ('allow', None)


def test_no_handler_is_an_allow():
    assert dispatch.dispatch(EVENT, []) == ('allow', None)


def test_the_first_deny_decides(handlers):
    assert dispatch.dispatch(EVENT, ['h_allow', 'h_deny', 'h_raise']) == ('deny', 'no: ls')


def test_a_handler_that_cannot_be_imported_is_denied_with_the_dispatchers_token(handlers):
    decision, reason = dispatch.dispatch(EVENT, ['h_bad_import'])
    assert decision == 'deny'
    assert reason.startswith('[toolframe dispatch] ')
    assert 'h_bad_import could not be imported' in reason
    assert '[toolframe uv-rule]' not in reason


def test_a_missing_handler_module_is_denied(handlers):
    decision, reason = dispatch.dispatch(EVENT, ['h_not_there'])
    assert decision == 'deny' and reason.startswith('[toolframe dispatch] the handler h_not_there could not be imported')


def test_a_handler_that_fails_is_denied(handlers):
    decision, reason = dispatch.dispatch(EVENT, ['h_raise'])
    assert decision == 'deny' and reason.startswith('[toolframe dispatch] the handler h_raise failed')


def test_a_handler_that_answers_no_decision_is_denied(handlers):
    decision, reason = dispatch.dispatch(EVENT, ['h_nothing'])
    assert decision == 'deny' and reason.startswith('[toolframe dispatch] the handler h_nothing gave no decision')


def test_an_event_that_breaks_the_contract_is_denied(handlers):
    decision, reason = dispatch.dispatch({'hook_event_name': 'PreToolUse'}, ['h_allow'])
    assert decision == 'deny'
    assert reason.startswith('[toolframe dispatch] the event is not a contract event: ')


def run(harness: str, handler_names: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = dispatch.main(EVENT, harness=harness, handlers=handler_names, stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def test_in_claude_code_a_deny_exits_2_with_the_reason_on_stderr(handlers):
    assert run('claude', ['h_deny']) == (2, '', 'no: ls\n')


def test_in_claude_code_an_allow_exits_0_with_no_output(handlers):
    assert run('claude', ['h_allow']) == (0, '', '')


def test_in_claude_code_an_error_deny_exits_2(handlers):
    code, out, err = run('claude', ['h_raise'])
    assert (code, out) == (2, '') and err.startswith('[toolframe dispatch] ')


def test_to_the_opencode_bridge_every_answer_is_an_explicit_decision(handlers):
    assert run('opencode', ['h_deny']) == (0, '{"decision": "deny", "reason": "no: ls"}\n', '')
    assert run('opencode', ['h_allow']) == (0, '{"decision": "allow"}\n', '')
    code, out, err = run('opencode', ['h_bad_import'])
    assert code == 0 and out.startswith('{"decision": "deny", "reason": "[toolframe dispatch] ') and err == ''


def test_a_handler_that_exits_at_import_is_denied_with_the_dispatchers_token(handlers):
    decision, reason = dispatch.dispatch(EVENT, ['h_exit_at_import'])
    assert decision == 'deny'
    assert reason.startswith('[toolframe dispatch] the handler h_exit_at_import could not be imported (SystemExit')
    assert '[toolframe uv-rule]' not in reason


def test_a_handler_that_exits_in_decide_is_denied_with_the_dispatchers_token(handlers):
    decision, reason = dispatch.dispatch(EVENT, ['h_exit_in_decide'])
    assert decision == 'deny'
    assert reason.startswith('[toolframe dispatch] the handler h_exit_in_decide failed (SystemExit')


def test_a_handler_interrupted_in_decide_is_denied(handlers):
    decision, reason = dispatch.dispatch(EVENT, ['h_interrupt_in_decide'])
    assert decision == 'deny'
    assert reason.startswith('[toolframe dispatch] the handler h_interrupt_in_decide failed (KeyboardInterrupt')


@pytest.mark.parametrize('name', ['h_exit_at_import', 'h_exit_in_decide'])
def test_a_handler_that_exits_is_a_deny_in_both_answer_forms(handlers, name):
    code, out, err = run('claude', [name])
    assert (code, out) == (2, '') and err.startswith('[toolframe dispatch] the handler ')
    code, out, err = run('opencode', [name])
    assert code == 0 and err == ''
    assert out.startswith('{"decision": "deny", "reason": "[toolframe dispatch] the handler ')


def test_an_unknown_harness_is_refused(handlers):
    with pytest.raises(ValueError):
        run('goose', ['h_allow'])
