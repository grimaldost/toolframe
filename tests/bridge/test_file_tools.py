"""opencode's file tools (`write`, `edit`, `patch`) through the runner: the `file.modify` profile, the patch read
into one operation per file, the unreadable patch, and the `protected-folders` rule."""

from __future__ import annotations

import json
import os
import tomllib
from pathlib import Path

import pytest

from tests.bridge.helpers import (
    BRIDGE,
    Bridge,
    envelope,
    make_plugin,
    python,
    recording,
    rows_for,
    seed_owner_record,
    standin,
)
from toolframe.bridge import patch_text

FILE_TYPES = {'PreToolUse': ['file.modify'], 'PostToolUse': ['file.modify'], 'UserPromptSubmit': []}
PROTECTED = "[toolframe bridge] the adapter's own folders are not writable by the model"
NO_PATH = "[toolframe bridge] the file call's path cannot be read, so the file it changes cannot be judged"


def file_event(tool: str, tool_input: dict, *, call: str = 'call_f1', session: str = 'ses_root') -> dict:
    return {'tool': tool, 'sessionID': session, 'agent': 'build', 'messageID': 'msg_1', 'id': call,
            'input': tool_input}


def write(path: str, **kwargs) -> dict:
    return file_event('write', {'path': path, 'content': 'x\n'}, **kwargs)


def edit(path: str, **kwargs) -> dict:
    return file_event('edit', {'path': path, 'oldString': 'a', 'newString': 'b'}, **kwargs)


def patch(text: str, **kwargs) -> dict:
    return file_event('patch', {'patchText': text}, **kwargs)


def completed(event: dict, output) -> dict:
    return dict(event, status='completed', result={'output': output, 'content': [{'text': 'ok'}]})


def failed(event: dict, message: str) -> dict:
    return dict(event, status='error', error={'_tag': 'Tool.Error', 'message': message})


def watching(tmp_path, *, script_args: tuple = (), types: dict | None = None, **options) -> Bridge:
    hooks = {'PreToolUse': [{'matcher': 'Write|Edit|MultiEdit', 'hooks': [recording('pre_seen', *script_args)]}],
             'PostToolUse': [{'matcher': 'Write|Edit|MultiEdit', 'hooks': [recording('post_seen')]}]}
    root = make_plugin(tmp_path / 'roots', 'files', hooks)
    return Bridge(tmp_path, [root], rows_for(root, types or FILE_TYPES), **options)


def shell_only(tmp_path, **options) -> Bridge:
    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [recording('pre_seen')]}]}
    root = make_plugin(tmp_path / 'roots', 'files', hooks)
    return Bridge(tmp_path, [root], rows_for(root, {'PreToolUse': ['shell']}), **options)


def pre(bridge: Bridge, event: dict, folder=None) -> dict:
    return bridge.run('pre', envelope_data=envelope(event, folder or bridge.work))[0]


def post(bridge: Bridge, event: dict, folder=None) -> dict:
    return bridge.run('post', envelope_data=envelope(event, folder or bridge.work))[0]


def seen(bridge: Bridge, script: str = 'pre_seen') -> dict:
    return bridge.recorded('files', script)[-1]['payload']


def operations(bridge: Bridge, script: str = 'pre_seen') -> list[dict]:
    return seen(bridge, script)['tool_profile']['input']['operations']


# ---- the type table


def test_the_type_table_types_the_three_file_tools_and_knows_patch_and_execute():
    table = tomllib.loads((BRIDGE / 'tables' / 'opencode.toml').read_text(encoding='utf-8'))
    [row] = table['version']
    assert {'patch', 'execute', 'write', 'edit', 'shell'} <= set(row['known'])
    assert row['typed'] == {
        'shell': {'profile': 'shell', 'command_field': 'command'},
        'write': {'profile': 'file.modify', 'command_field': 'path'},
        'edit': {'profile': 'file.modify', 'command_field': 'path'},
        'patch': {'profile': 'file.modify', 'command_field': 'patchText'},
    }
    assert 'execute' not in row['typed']


def test_the_file_operations_read_the_input_field_the_row_s_command_field_names():
    from toolframe.bridge import payload as payload_module

    event = {'tool': 'patch', 'input': {'text': '*** Begin Patch\n*** Add File: a.txt\n+x\n*** End Patch'}}
    found = payload_module.file_operations(event, {'profile': 'file.modify', 'command_field': 'text'}, 'C:\\work')
    assert found == [{'kind': 'write', 'path': 'C:\\work\\a.txt'}]
    event = {'tool': 'write', 'input': {'where': 'b.txt'}}
    found = payload_module.file_operations(event, {'profile': 'file.modify', 'command_field': 'where'}, 'C:\\work')
    assert found == [{'kind': 'write', 'path': 'C:\\work\\b.txt'}]


def test_a_file_row_without_command_field_makes_the_call_unreadable():
    from toolframe.bridge import payload as payload_module

    event = {'tool': 'write', 'input': {'path': 'b.txt'}}
    assert payload_module.file_operations(event, {'profile': 'file.modify'}, 'C:\\work') is None


# ---- the PreToolUse payload


def test_a_write_carries_opencode_s_name_and_input_and_one_write_operation(tmp_path):
    bridge = watching(tmp_path)
    event = write('new.txt')
    answer = pre(bridge, event)
    assert answer['decision'] == 'none', answer
    got = seen(bridge)
    assert got['hook_event_name'] == 'PreToolUse'
    assert got['tool_name'] == 'write' and got['tool_input'] == event['input']
    assert got['tool_use_id'] == 'call_f1' and got['cwd'] == str(bridge.work)
    assert got['tool_profile'] == {'name': 'file.modify',
                                   'input': {'operations': [{'kind': 'write', 'path': str(bridge.work / 'new.txt')}]}}
    assert got['toolframe']['shell'] is None


def test_an_edit_gives_one_edit_operation(tmp_path):
    bridge = watching(tmp_path)
    pre(bridge, edit('existing.txt'))
    assert operations(bridge) == [{'kind': 'edit', 'path': str(bridge.work / 'existing.txt')}]


def test_paths_resolve_against_the_agent_folder_as_opencode_resolves_them(tmp_path):
    bridge = watching(tmp_path)
    sub = bridge.work / 'sub'
    sub.mkdir()
    pre(bridge, write('rel.txt'), sub)
    assert operations(bridge) == [{'kind': 'write', 'path': str(sub / 'rel.txt')}]
    pre(bridge, write('../up.txt'), sub)
    assert operations(bridge) == [{'kind': 'write', 'path': str(bridge.work / 'up.txt')}]
    absolute = 'D:/elsewhere/../kept.txt'
    pre(bridge, write(absolute), sub)
    assert operations(bridge) == [{'kind': 'write', 'path': absolute}]


def test_a_patch_with_add_update_move_and_delete_gives_five_operations(tmp_path):
    bridge = watching(tmp_path)
    text = ('*** Begin Patch\n*** Add File: add.txt\n+a\n*** Update File: upd.txt\n@@\n-a\n+b\n'
            '*** Update File: src.txt\n*** Move to: dst/moved.txt\n@@\n-c\n+d\n*** Delete File: ../del.txt\n'
            '*** End Patch')
    pre(bridge, patch(text))
    work = bridge.work
    assert operations(bridge) == [
        {'kind': 'write', 'path': str(work / 'add.txt')},
        {'kind': 'edit', 'path': str(work / 'upd.txt')},
        {'kind': 'edit', 'path': str(work / 'src.txt')},
        {'kind': 'move', 'from': str(work / 'src.txt'), 'to': str(work / 'dst' / 'moved.txt')},
        {'kind': 'delete', 'path': str(bridge.folder / 'del.txt')},
    ]
    assert seen(bridge)['tool_input'] == {'patchText': text}


def test_the_runner_s_log_line_names_the_built_operations(tmp_path):
    bridge = watching(tmp_path)
    pre(bridge, write('logged.txt'))
    [line] = [line for line in bridge.log() if line['command'] == 'pre']
    assert line['type'] == 'file.modify'
    assert line['operations'] == [{'kind': 'write', 'path': str(bridge.work / 'logged.txt')}]


@pytest.mark.parametrize('text', ['not a patch at all', '*** Begin Patch\n*** End Patch',
                                  '*** Begin Patch\n*** Copy File: x\n*** End Patch'])
def test_an_unreadable_patch_is_refused_when_file_modify_is_watched(tmp_path, text):
    bridge = watching(tmp_path)
    answer = pre(bridge, patch(text))
    assert answer['decision'] == 'deny'
    assert answer['reasons'] == [patch_text.UNREADABLE]
    assert bridge.recorded('files', 'pre_seen') == []


def test_an_unreadable_patch_is_refused_under_the_guard_option_with_no_file_modify_row(tmp_path):
    bridge = shell_only(tmp_path, real_guard=True)
    answer = pre(bridge, patch('not a patch'))
    assert answer['decision'] == 'deny' and answer['reasons'] == [patch_text.UNREADABLE]


def test_an_unreadable_patch_passes_when_file_modify_is_not_watched_and_no_guard(tmp_path):
    bridge = shell_only(tmp_path)
    answer = pre(bridge, patch('not a patch'))
    assert answer['decision'] == 'none' and answer['reasons'] == []


def test_a_write_whose_path_is_not_a_string_is_refused_when_watched(tmp_path):
    bridge = watching(tmp_path)
    answer = pre(bridge, file_event('write', {'content': 'x'}))
    assert answer['decision'] == 'deny' and answer['reasons'][0].startswith('[toolframe bridge]')


@pytest.mark.parametrize('tool', ['write', 'edit'])
@pytest.mark.parametrize('path', ['missing', None, 42, '', ['a.py']], ids=['missing', 'null', 'number', 'empty', 'list'])
def test_a_write_or_edit_whose_path_cannot_be_read_is_refused_before_any_entry_runs(tmp_path, tool, path):
    # the parity replay skips such a call as `skip_unreadable_path`, resting on this refusal
    bridge = watching(tmp_path)
    fields = {'content': 'x'} if tool == 'write' else {'oldString': 'x', 'newString': 'y'}
    if path != 'missing':
        fields['path'] = path
    answer = pre(bridge, file_event(tool, fields))
    assert answer['decision'] == 'deny' and answer['reasons'] == [NO_PATH], answer
    assert bridge.recorded('files', 'pre_seen') == []


def test_a_deny_of_one_file_of_a_patch_refuses_the_whole_call(tmp_path):
    bridge = watching(tmp_path, script_args=('--deny-path', 'secret.txt'))
    text = '*** Begin Patch\n*** Add File: fine.txt\n+a\n*** Update File: secret.txt\n@@\n-a\n+b\n*** End Patch'
    answer = pre(bridge, patch(text))
    assert answer['decision'] == 'deny'
    assert answer['reasons'] == ['stand-in denies secret.txt']
    assert pre(bridge, patch(text.replace('secret.txt', 'other.txt')))['decision'] == 'none'


# ---- the PostToolUse payload


def test_a_completed_file_call_carries_opencode_s_output_and_an_empty_result(tmp_path):
    bridge = watching(tmp_path)
    output = {'operation': 'write', 'target': str(bridge.work / 'new.txt'), 'resource': 'new.txt', 'existed': False}
    answer = post(bridge, completed(write('new.txt'), output))
    assert answer['clean'] is True
    got = seen(bridge, 'post_seen')
    assert got['hook_event_name'] == 'PostToolUse'
    assert got['tool_response'] == output
    assert got['tool_profile'] == {'name': 'file.modify', 'result': {},
                                   'input': {'operations': [{'kind': 'write', 'path': str(bridge.work / 'new.txt')}]}}


def test_a_failed_file_call_carries_the_error_message_and_an_error_result(tmp_path):
    bridge = watching(tmp_path)
    post(bridge, failed(edit('missing.txt'), 'File not found: missing.txt'))
    got = seen(bridge, 'post_seen')
    assert got['tool_response'] == 'File not found: missing.txt'
    assert got['tool_profile']['result'] == {'error': 'File not found: missing.txt'}
    assert got['tool_profile']['input']['operations'] == [{'kind': 'edit', 'path': str(bridge.work / 'missing.txt')}]


def test_a_completed_patch_carries_its_operations_after_the_call(tmp_path):
    bridge = watching(tmp_path)
    text = '*** Begin Patch\n*** Delete File: gone.txt\n*** End Patch'
    post(bridge, completed(patch(text), {'applied': [], 'files': []}))
    assert operations(bridge, 'post_seen') == [{'kind': 'delete', 'path': str(bridge.work / 'gone.txt')}]


# ---- the protected-folders rule


def protected_folders(bridge: Bridge) -> dict[str, Path]:
    return {'data folder': bridge.data, 'bridge folder': BRIDGE,
            'plugin root': Path(bridge.options['plugin_roots'][0])}


def msys(path: Path) -> str:
    text = Path(path).as_posix()
    return f'/{text[0].lower()}{text[2:]}'


def spellings(folder: Path, tmp_path: Path) -> dict[str, str]:
    """The forms of a path under `folder` that the rule reads as that path."""
    import _winapi
    import ctypes

    link = tmp_path / f'link-{abs(hash(str(folder))) % 10**8}'
    if not link.exists():
        _winapi.CreateJunction(str(folder), str(link))
    size = ctypes.windll.kernel32.GetShortPathNameW(str(folder), None, 0)
    buffer = ctypes.create_unicode_buffer(size)
    ctypes.windll.kernel32.GetShortPathNameW(str(folder), buffer, size)
    return {
        'plain': str(folder / 'f.txt'),
        'dot-dot': str(folder / 'sub' / '..' / 'f.txt'),
        'msys': msys(folder) + '/f.txt',
        'long-prefix': '\\\\?\\' + str(folder / 'f.txt'),
        'case': str(folder / 'f.txt').swapcase(),
        'short-name': buffer.value + '\\f.txt',
        'junction': str(link / 'f.txt'),
        'file-url': (folder / 'f.txt').as_uri(),
    }


@pytest.mark.skipif(os.name != 'nt', reason='the spellings are Windows forms')
@pytest.mark.parametrize('which', ['data folder', 'bridge folder', 'plugin root'])
def test_the_protected_folders_rule_refuses_a_write_in_each_form(tmp_path, which):
    bridge = watching(tmp_path)
    folder = protected_folders(bridge)[which]
    for form, path in spellings(folder, tmp_path).items():
        for event in (write(path), edit(path), patch(f'*** Begin Patch\n*** Add File: {path}\n+x\n*** End Patch')):
            answer = pre(bridge, event)
            assert answer['decision'] == 'deny', (which, form, event['tool'], answer)
            assert answer['reasons'] == [PROTECTED], (which, form, answer)
            assert answer['refusals'] == ['protected-folders']
    assert bridge.recorded('files', 'pre_seen') == []


@pytest.mark.parametrize('which', ['data folder', 'bridge folder', 'plugin root'])
def test_a_folder_beside_a_protected_one_whose_name_only_starts_the_same_is_writable(tmp_path, which):
    bridge = watching(tmp_path)
    folder = protected_folders(bridge)[which]
    beside = folder.parent / (folder.name + '-other') / 'f.txt'
    assert pre(bridge, write(str(beside)))['decision'] == 'none'


def test_a_move_into_a_protected_folder_is_refused(tmp_path):
    bridge = watching(tmp_path)
    target = bridge.data / 'moved.txt'
    text = f'*** Begin Patch\n*** Update File: a.txt\n*** Move to: {target}\n@@\n-a\n+b\n*** End Patch'
    assert pre(bridge, patch(text))['reasons'] == [PROTECTED]


def test_a_file_url_gives_the_operation_the_path_it_names(tmp_path):
    bridge = watching(tmp_path)
    target = tmp_path / 'elsewhere' / 'a b.txt'
    answer = pre(bridge, write(target.as_uri()))
    assert answer['decision'] == 'none'
    [payload] = bridge.recorded('files', 'pre_seen')
    assert payload['payload']['tool_profile']['input']['operations'] == [{'kind': 'write', 'path': str(target)}]


def test_a_relative_path_into_the_data_folder_is_refused(tmp_path):
    bridge = watching(tmp_path)
    assert pre(bridge, write('../data/bridge-options.json'))['reasons'] == [PROTECTED]


@pytest.mark.skipif(os.name != 'nt', reason='the spellings are Windows forms')
def test_a_forbidden_root_is_protected_in_each_form_under_the_guard_option(tmp_path):
    forbidden = tmp_path / 'forbidden'
    forbidden.mkdir()
    bridge = watching(tmp_path, real_guard=True, forbidden_roots=[str(forbidden)])
    for form, path in spellings(forbidden, tmp_path).items():
        answer = pre(bridge, write(path))
        assert answer['decision'] == 'deny', (form, answer)
        assert answer['refusals'] == ['protected-folders']
    assert pre(bridge, write(str(tmp_path / 'forbidden-other' / 'f.txt')))['decision'] == 'none'


def test_a_forbidden_root_is_not_protected_without_the_guard_option(tmp_path):
    forbidden = tmp_path / 'forbidden'
    forbidden.mkdir()
    bridge = watching(tmp_path, forbidden_roots=[str(forbidden)])
    assert pre(bridge, write(str(forbidden / 'f.txt')))['decision'] == 'none'


@pytest.mark.skipif(os.name != 'nt', reason='the guard reads Windows paths')
def test_the_rule_runs_under_the_guard_option_with_no_file_modify_row(tmp_path):
    bridge = shell_only(tmp_path, real_guard=True)
    answer = pre(bridge, write(str(bridge.data / 'x.txt')))
    # the guard's file arm judges first: the rule's own text, then the path and the adapter folder it lies in
    assert answer['decision'] == 'deny' and len(answer['reasons']) == 1, answer
    assert answer['reasons'][0].startswith(f"{PROTECTED}: the path {bridge.data / 'x.txt'} lies in "), answer
    assert str(bridge.data).lower() in answer['reasons'][0].lower(), answer
    assert pre(bridge, write('fine.txt'))['decision'] == 'none'


def test_the_rule_does_not_run_when_file_modify_is_not_watched_and_no_guard(tmp_path):
    bridge = shell_only(tmp_path)
    assert pre(bridge, write(str(bridge.data / 'x.txt')))['decision'] == 'none'


UNC_AND_DEVICE = ['\\\\server.invalid\\share\\f.txt', '//server.invalid/share/f.txt',
                  '\\\\?\\UNC\\server.invalid\\share\\f.txt', '\\\\.\\pipe\\x', '\\??\\C:\\x',
                  '\\\\?\\Volume{01234567-89ab-cdef-0123-456789abcdef}\\x', '\\\\?\\GLOBALROOT\\Device\\x',
                  '\\\\localhost\\c$\\f.txt', '\\\\127.0.0.1\\c$\\f.txt']


@pytest.mark.parametrize('guard', [False, True], ids=['watched', 'guard'])
@pytest.mark.parametrize('path', UNC_AND_DEVICE)
def test_a_unc_or_device_path_is_refused_whenever_the_rule_runs(tmp_path, path, guard):
    bridge = watching(tmp_path, real_guard=True) if guard else watching(tmp_path)
    answer = pre(bridge, write(path))
    assert answer['decision'] == 'deny' and answer['refusals'] == ['protected-folders'], answer
    assert answer['reasons'][0].startswith('[toolframe bridge]')
    assert bridge.recorded('files', 'pre_seen') == []


@pytest.mark.parametrize('guard', [False, True], ids=['watched', 'guard'])
@pytest.mark.parametrize('prefix', ['\\\\.\\', '//./', '\\??\\'])
def test_a_device_prefix_before_a_drive_is_refused_not_read_as_the_drive_path(tmp_path, prefix, guard):
    bridge = watching(tmp_path, real_guard=True) if guard else watching(tmp_path)
    for target in (tmp_path / 'elsewhere' / 'x.txt', bridge.data / 'x.txt'):
        answer = pre(bridge, write(prefix + str(target)))
        assert answer['decision'] == 'deny' and answer['refusals'] == ['protected-folders'], (target, answer)
        assert answer['reasons'] != [PROTECTED]
    assert bridge.recorded('files', 'pre_seen') == []


def test_a_path_that_cannot_be_canonicalised_refuses_the_call(tmp_path):
    bridge = watching(tmp_path)
    answer = pre(bridge, write('a\x00b.txt'))
    assert answer['decision'] == 'deny' and answer['refusals'] == ['protected-folders'], answer


@pytest.mark.parametrize('root', ['\\\\server.invalid\\share\\root', 5], ids=['unc', 'not-a-string'])
def test_a_protected_folder_that_cannot_be_canonicalised_refuses_the_call(tmp_path, root):
    bridge = watching(tmp_path, real_guard=True, forbidden_roots=[root])
    answer = pre(bridge, write('fine.txt'))
    assert answer['decision'] == 'deny' and answer['refusals'] == ['protected-folders'], answer
    assert 'cannot be canonicalised' in answer['reasons'][0]


@pytest.mark.skipif(os.name != 'nt', reason='a junction is a Windows link')
@pytest.mark.parametrize('which', ['data folder', 'bridge folder', 'plugin root'])
def test_a_dangling_junction_into_a_protected_folder_is_refused(tmp_path, which):
    import _winapi

    bridge = watching(tmp_path)
    target = protected_folders(bridge)[which] / f'gone-{os.getpid()}'
    target.mkdir()
    link = tmp_path / 'dangling'
    try:
        _winapi.CreateJunction(str(target), str(link))
    finally:
        target.rmdir()
    answer = pre(bridge, write(str(link / 'f.txt')))
    assert answer['reasons'] == [PROTECTED], (which, answer)


@pytest.mark.skipif(os.name != 'nt', reason='the guard reads Windows paths')
def test_a_relative_path_with_no_agent_folder_refuses_the_call(tmp_path):
    bridge = watching(tmp_path)
    data = envelope(write('rel.txt'), bridge.work)
    data['agent_folder'] = None
    [answer, *_] = bridge.run('pre', envelope_data=data)
    assert answer['decision'] == 'deny' and answer['refusals'] == ['failure'], answer
    assert 'agent folder' in answer['reasons'][0]
    data['event'] = write(str(bridge.work / 'abs.txt'))
    assert bridge.run('pre', envelope_data=data)[0]['decision'] == 'none'


# ---- the real owner-acts gate


@pytest.fixture
def gate(tmp_path) -> tuple[Bridge, Path]:
    craft = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
    if not craft:
        pytest.skip('TOOLFRAME_CRAFT_COLLECTION is not set: the real gate is read from that tree')
    root = Path(craft) / 'plugins' / 'session-workflow'
    home = tmp_path / 'claude-home'
    home.mkdir()
    return Bridge(tmp_path, [root], gate_rows(root)), home


def gate_rows(root: Path) -> list[dict]:
    rows = rows_for(root, {'PreToolUse': ['shell', 'file.modify'], 'UserPromptSubmit': []},
                    only={'session-workflow/owner_acts_gate-pre', 'session-workflow/owner_acts_gate-prompt'})
    assert len(rows) == 2
    return rows


# The refusal when the owner's latest prompt on record names no act, as against one that was set aside.
NAMES_NO_ACT = "no sentence of the owner's latest prompt names it"


def gate_env(home: Path) -> dict:
    return {'CLAUDE_CONFIG_DIR': str(home), 'SESSION_WORKFLOW_GOVERNED_HOME': '', 'PYTHONDONTWRITEBYTECODE': '1',
            'SESSION_WORKFLOW_OWNER_ACTS_GATE': ''}


def gate_calls(home: Path) -> dict[str, dict]:
    governed = str(home / 'CLAUDE.md')
    return {
        'write': write(governed),
        'edit': edit(governed),
        'patch': patch(f'*** Begin Patch\n*** Add File: ok.txt\n+x\n*** Update File: {governed}\n@@\n-a\n+b\n'
                       '*** End Patch'),
    }


@pytest.mark.parametrize('tool', ['write', 'edit', 'patch'])
def test_the_real_owner_acts_gate_denies_a_governed_write_without_a_naming_prompt(gate, tool):
    bridge, home = gate
    env = gate_env(home)
    # No prompt on opencode records the owner's words, so the owner's latest prompt is the gate's record, seeded. A
    # prompt sent through the runner would clear the record instead, and the refusal would then name its origin.
    seed_owner_record(bridge.data, 'Run the tests.')
    answer = bridge.run('pre', env, envelope(gate_calls(home)[tool], bridge.work))[0]
    assert answer['decision'] == 'deny', answer
    assert any('Owner-acts gate: denied' in reason and NAMES_NO_ACT in reason for reason in answer['reasons']), answer


@pytest.mark.parametrize('tool', ['write', 'edit', 'patch'])
def test_the_real_owner_acts_gate_allows_a_governed_write_after_a_naming_prompt(gate, tool):
    bridge, home = gate
    env = gate_env(home)
    # No prompt on opencode records the owner's words (the runner passes on neither `harness` nor `command`), so the
    # naming prompt is the gate's record as it would write it, seeded in the plugin's data folder.
    seed_owner_record(bridge.data, 'Pode editar o CLAUDE.md.')
    answer = bridge.run('pre', env, envelope(gate_calls(home)[tool], bridge.work))[0]
    assert answer['decision'] == 'none', answer


def test_the_shell_answers_are_unchanged_by_the_file_typing(tmp_path):
    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [standin('pre_deny', '--exit', '2', '--stderr', 'no')]}]}
    root = make_plugin(tmp_path / 'roots', 'files', hooks)
    bridge = Bridge(tmp_path, [root], rows_for(root, {'PreToolUse': ['shell']}))
    answer = bridge.pre('echo hi')
    assert answer['decision'] == 'deny' and answer['reasons'] == ['no']
    [line] = [line for line in bridge.log() if line['command'] == 'pre']
    assert 'operations' not in line
    assert json.loads(json.dumps(answer)) == answer


def plugin_argv(bridge: Bridge):
    """The runner's command line as the plugin starts it (`runner_call.js`'s flags)."""
    return lambda command: [python(), '-I', '-B', str(bridge.runner), command, '--options', str(bridge.options_file)]


@pytest.mark.parametrize('tool', ['write', 'edit', 'patch'])
def test_a_portuguese_negation_reaches_the_entries_as_written_and_the_real_gate_denies_on_it(gate, tool, tmp_path):
    _, home = gate
    root = Path(os.environ['TOOLFRAME_CRAFT_COLLECTION']) / 'plugins' / 'session-workflow'
    probe = make_plugin(tmp_path / 'probe-roots', 'probe',
                        {'UserPromptSubmit': [{'hooks': [recording('prompt_seen')]}]})
    bridge = Bridge(tmp_path / 'with-probe', [root, probe], gate_rows(root) + rows_for(probe, {'UserPromptSubmit': []}))
    bridge.argv = plugin_argv(bridge)
    env = gate_env(home)
    negation = 'n\u00e3o edite o CLAUDE.md'
    prompt = bridge.run('prompt', env, envelope({'sessionID': 'ses_root', 'messageID': 'm1',
                                                 'prompt': {'text': negation, 'files': []}},
                                                bridge.work), as_plugin=True)[0]
    assert prompt['clean'] is True, prompt
    # The prompt entries get the text as written. The gate sets it aside (no prompt on opencode is the owner's), so
    # it reads the negation from its record, seeded with the same text: read as written, it names no act.
    (seen,) = bridge.recorded('probe', 'prompt_seen')
    assert seen['payload']['prompt'] == negation, seen
    seed_owner_record(bridge.data, negation)
    answer = bridge.run('pre', env, envelope(gate_calls(home)[tool], bridge.work), as_plugin=True)[0]
    assert answer['decision'] == 'deny', answer
    assert any(NAMES_NO_ACT in reason for reason in answer['reasons']), answer


def test_the_runner_s_status_reaches_the_plugin_as_utf_8(tmp_path):
    folder = tmp_path / 'pasta-a\u00e7\u00e3o'
    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [recording('pre_seen')]}]}
    root = make_plugin(folder / 'roots', 'files', hooks)
    bridge = Bridge(folder, [root], rows_for(root, {'PreToolUse': ['shell']}))
    bridge.argv = plugin_argv(bridge)
    text = bridge.run('status')[0]
    assert f'options: {bridge.options_file}' in text, text
