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


def test_an_input_that_is_not_an_object_leaves_every_given_field_unknown_and_breaks_the_contract(claude_map):
    event = translate.build_event(None, claude_map)
    assert event['provenance']['session_id'] == 'unknown'
    assert 'tool_profile' not in event
    assert 'tool_profile' not in event['provenance']
    assert contract.problems(event) != []


@pytest.mark.parametrize('harness', ['claude', 'opencode'])
def test_an_input_that_names_no_tool_has_no_profile_mark_and_breaks_the_contract(harness, claude_map, opencode_map):
    mapping = {'claude': claude_map, 'opencode': opencode_map}[harness]
    if harness == 'claude':
        native = {key: value for key, value in CLAUDE_NATIVE.items() if key != 'tool_name'}
    else:
        native = {**OPENCODE_NATIVE, 'event': {k: v for k, v in OPENCODE_NATIVE['event'].items() if k != 'tool'}}
    event = translate.build_event(native, mapping)
    assert event['tool_name'] is None
    assert 'tool_profile' not in event['provenance']
    assert contract.problems(event) == ['tool_name: unknown, but every PreToolUse event names its tool']


@pytest.fixture
def watched_handler(tmp_path: Path, monkeypatch) -> Path:
    """A handler that records each call it is given and allows it."""
    folder = tmp_path / 'watched_handler'
    folder.mkdir()
    calls = tmp_path / 'calls.txt'
    (folder / 'tx_watched.py').write_text(
        f"def decide(event):\n    open({str(calls)!r}, 'a').write('called\\n')\n    return 'allow', None\n",
        encoding='utf-8')
    monkeypatch.syspath_prepend(str(folder))
    monkeypatch.setattr('sys.dont_write_bytecode', True)
    return calls


def _without(mapping: dict, key: str) -> dict:
    return {k: v for k, v in mapping.items() if k != key}


BAD_INPUTS = {
    ('claude', 'not JSON'): '{"hook_event_name": "PreToolUse", ',
    ('claude', 'not an object'): '["PreToolUse", "Bash"]',
    ('claude', 'no tool_name'): json.dumps(_without(CLAUDE_NATIVE, 'tool_name')),
    ('opencode', 'not JSON'): '{"event": ',
    ('opencode', 'not an object'): '"shell"',
    ('opencode', 'no tool_name'): json.dumps({**OPENCODE_NATIVE,
                                              'event': _without(OPENCODE_NATIVE['event'], 'tool')}),
}


@pytest.mark.parametrize('harness, kind', list(BAD_INPUTS))
def test_an_input_the_translator_cannot_read_is_a_contract_error_the_dispatcher_denies(
        watched_handler, tmp_path, monkeypatch, harness, kind):
    answer = translate_with(harness, tmp_path, monkeypatch, ['tx_watched'], BAD_INPUTS[harness, kind])
    reason = assert_dispatch_deny(harness, answer)
    assert reason.startswith('[toolframe dispatch] the event is not a contract event: ')
    assert not watched_handler.exists()


def test_the_native_tool_input_is_kept_as_the_harness_gave_it(claude_map):
    native = {**CLAUDE_NATIVE, 'tool_input': {'command': 'ls', 'timeout': 5, 'run_in_background': False}}
    assert translate.build_event(native, claude_map)['tool_input'] == native['tool_input']


def test_the_translator_reads_handlers_and_a_trace_from_its_arguments():
    assert translate.arguments(['--handler', 'a.b', '--handler', 'c', '--trace', 'C:/t.jsonl']) == (
        ['a.b', 'c'], 'C:/t.jsonl')
    assert translate.arguments([]) == ([], None)


NATIVE = {'claude': CLAUDE_NATIVE, 'opencode': OPENCODE_NATIVE}


@pytest.fixture
def exiting_handlers(tmp_path: Path, monkeypatch) -> Path:
    folder = tmp_path / 'exiting_handlers'
    folder.mkdir()
    (folder / 'tx_exit_at_import.py').write_text('import sys\nsys.exit(0)\n', encoding='utf-8')
    (folder / 'tx_exit_in_decide.py').write_text('import sys\n\ndef decide(event):\n    sys.exit(0)\n',
                                                 encoding='utf-8')
    monkeypatch.syspath_prepend(str(folder))
    monkeypatch.setattr('sys.dont_write_bytecode', True)
    return folder


def translate_with(harness: str, tmp_path: Path, monkeypatch, handlers: list[str], stdin: str
                   ) -> tuple[int, str, str]:
    """Run the translator's main with `harness`'s map in place, as a shell root holds it."""
    shell = tmp_path / f'toolframe_shell_{harness}'
    shell.mkdir(exist_ok=True)
    (shell / 'map.toml').write_bytes((MAPS / f'{harness}.toml').read_bytes())
    monkeypatch.setattr(translate, 'MAP', shell / 'map.toml')
    argv = [item for name in handlers for item in ('--handler', name)]
    out, err = io.StringIO(), io.StringIO()
    code = translate.main(argv, stdin=io.StringIO(stdin), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue()


def assert_dispatch_deny(harness: str, answer: tuple[int, str, str]) -> str:
    """The answer is the dispatcher's own deny, in `harness`'s answer form; its reason."""
    code, out, err = answer
    if harness == 'claude':
        assert (code, out) == (2, '')
        reason = err.rstrip('\n')
    else:
        assert (code, err) == (0, '')
        body = json.loads(out)
        assert body['decision'] == 'deny'
        reason = body['reason']
    assert reason.startswith('[toolframe dispatch] ')
    assert '[toolframe uv-rule]' not in reason
    return reason


@pytest.mark.parametrize('harness', ['claude', 'opencode'])
@pytest.mark.parametrize('handler', ['tx_exit_at_import', 'tx_exit_in_decide'])
def test_a_handler_that_exits_is_denied_through_the_translator(exiting_handlers, tmp_path, monkeypatch, harness,
                                                                handler):
    answer = translate_with(harness, tmp_path, monkeypatch, [handler], json.dumps(NATIVE[harness]))
    assert handler in assert_dispatch_deny(harness, answer)


@pytest.mark.parametrize('harness', ['claude', 'opencode'])
@pytest.mark.parametrize('error', [SystemExit(0), KeyboardInterrupt(), RuntimeError('broken')])
def test_the_translator_denies_when_the_dispatcher_itself_raises(tmp_path, monkeypatch, harness, error):
    def raising(*args, **kwargs):
        raise error

    monkeypatch.setattr('toolframe.dispatch.dispatch', raising)
    answer = translate_with(harness, tmp_path, monkeypatch, [], json.dumps(NATIVE[harness]))
    assert type(error).__name__ in assert_dispatch_deny(harness, answer)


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
