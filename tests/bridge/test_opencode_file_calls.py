"""The plugin's file calls, run under Node in front of the committed runner: `write`, `edit` and `patch` typed as
`file.modify`, and per-call state keyed on the call's id and tool name, since under Code Mode the tools `execute`
runs reach `execute.before` and `execute.after` under their own names with the outer call's id."""

from __future__ import annotations

import re

import pytest

from tests.bridge import helpers
from tests.bridge.test_opencode_plugin import Home, after, before, node, node_env

TYPES = {'PreToolUse': ['shell', 'file.modify'], 'PostToolUse': ['shell', 'file.modify'], 'UserPromptSubmit': []}


def watching(tmp_path, types: dict | None = None, **options) -> Home:
    hooks = {'PreToolUse': [{'matcher': 'Bash|Write|Edit', 'hooks': [helpers.recording('seen_pre')]}],
             'PostToolUse': [{'matcher': 'Bash|Write|Edit', 'hooks': [helpers.recording('seen_post')]}]}
    root = helpers.make_plugin(tmp_path / 'roots', 'files', hooks)
    return Home(tmp_path / 'home', [root], helpers.rows_for(root, types or TYPES), **options)


def write_call(path: str = 'new.txt', call: str = 'call_x') -> dict:
    return {'tool': 'write', 'sessionID': 'ses_root', 'agent': 'build', 'messageID': 'msg_1', 'id': call,
            'input': {'path': path, 'content': 'x\n'}}


def shell_call(call: str = 'call_x') -> dict:
    return helpers.shell_event('echo hi', call=call)


def done(event: dict) -> dict:
    if event['tool'] == 'shell':
        return helpers.after_event(event['input']['command'], call=event['id'])
    return dict(event, status='completed', result={'output': {'operation': 'write'}, 'content': [{'text': 'ok'}]})


def seqs(home: Home, command: str) -> list[tuple[str, int]]:
    return [(line['tool'], line.get('call_seq')) for line in home.runner_lines(command)]


def test_a_write_reaches_the_runner_s_pre_typed_file_modify_with_its_operations(tmp_path):
    home = watching(tmp_path)
    out = home.run([before(write_call())])
    assert out['results'] == [{'thrown': False, 'message': None, 'ms': out['results'][0]['ms']}]
    [line] = home.runner_lines('pre')
    assert line['type'] == 'file.modify'
    assert line['operations'] == [{'kind': 'write', 'path': str(home.work / 'new.txt')}]


def test_a_refused_write_throws_the_runner_s_reason(tmp_path):
    home = watching(tmp_path)
    out = home.run([before(write_call(str(home.data / 'x.txt')))])
    [result] = out['results']
    assert result['thrown'] is True
    assert result['message'] == "[toolframe bridge] the adapter's own folders are not writable by the model"


def test_a_write_passes_with_no_runner_when_file_modify_is_not_watched(tmp_path):
    home = watching(tmp_path, {'PreToolUse': ['shell'], 'PostToolUse': ['shell'], 'UserPromptSubmit': []})
    out = home.run([before(write_call(str(home.data / 'x.txt')))])
    assert out['results'][0]['thrown'] is False
    assert home.runner_lines('pre') == []


def test_a_write_reaches_pre_under_the_guard_option_when_file_modify_is_not_watched(tmp_path):
    home = watching(tmp_path, {'PreToolUse': ['shell'], 'PostToolUse': ['shell'], 'UserPromptSubmit': []},
                    real_guard=True)
    out = home.run([before(write_call(str(home.data / 'x.txt')))])
    assert out['results'][0]['thrown'] is True
    assert [line['type'] for line in home.runner_lines('pre')] == ['file.modify']


def test_calls_sharing_an_id_are_kept_apart_by_their_tool_names(tmp_path):
    home = watching(tmp_path)
    write, shell = write_call(), shell_call()
    home.run([before(write), before(shell), after(done(shell)), after(done(write))])
    assert seqs(home, 'pre') == [('write', 1), ('shell', 2)]
    assert seqs(home, 'post') == [('shell', 2), ('write', 1)]


def test_repeated_calls_of_one_id_and_tool_pair_in_their_order(tmp_path):
    home = watching(tmp_path)
    first, second = write_call('a.txt'), write_call('b.txt')
    home.run([before(first), before(second), after(done(first)), after(done(second))])
    assert seqs(home, 'pre') == [('write', 1), ('write', 2)]
    assert seqs(home, 'post') == [('write', 1), ('write', 2)]


def test_a_refused_call_leaves_no_state_for_a_later_call_of_the_same_id_and_tool(tmp_path):
    home = watching(tmp_path)
    refused, allowed = write_call(str(home.data / 'x.txt')), write_call('fine.txt')
    out = home.run([before(refused), before(allowed), after(done(allowed))])
    assert [r['thrown'] for r in out['results']] == [True, False, False]
    assert seqs(home, 'pre') == [('write', 1), ('write', 2)]
    assert seqs(home, 'post') == [('write', 2)]


def test_an_execute_after_takes_the_call_s_number_before_any_early_return():
    """The kept number is taken first, so no path through `execute.after` leaves it for a later call of the same id
    and tool, a failed setup's included."""
    import subprocess

    events = (helpers.BRIDGE / 'opencode' / 'events').as_uri()
    script = (
        f"import {{ callKey, callState }} from '{events}/pre.js';\n"
        f"import {{ onExecuteAfter }} from '{events}/post.js';\n"
        "const bridge = { state: { failure: 'setup failed' }, ready: Promise.resolve() };\n"
        "const event = { id: 'call_x', tool: 'write' };\n"
        "callState(bridge).pending.set(callKey(event), [7]);\n"
        "await onExecuteAfter(bridge, event);\n"
        "console.log(JSON.stringify([...callState(bridge).pending.entries()]));\n"
    )
    done = subprocess.run([node(), '--input-type=module', '-e', script], capture_output=True, text=True,
                          env=node_env(), timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == '[]'


# ---- the README


def readme_section(title: str) -> str:
    text = (helpers.BRIDGE / 'opencode' / 'README.md').read_text(encoding='utf-8')
    found = re.search(rf'^{re.escape(title)}\n(.*?)(?=^## |\Z)', text, re.MULTILINE | re.DOTALL)
    assert found, title
    return ' '.join(found.group(1).split())



@pytest.mark.parametrize('phrase', [
    'judged as a shell call', "file arm does not see it", 'Code Mode', '`updatedInput`', 'an `ask` refuses',
    'A patch the runner cannot read passes', 'Reads are not guarded',
])
def test_the_readme_writes_the_file_tools_losses_in_words(phrase):
    assert phrase in readme_section('## Written losses of the adapter')


@pytest.mark.parametrize('phrase', [
    '`file.modify`', '`patch`', 'agent\'s folder', 'cannot be read, so the files it changes cannot be judged',
    "the adapter's own folders are not writable by the model", '`forbidden_roots`', 'junctions', '8.3 names',
    'refuses the whole call', 'id and tool name', 'first in, first out',
])
def test_the_readme_describes_the_file_tools(phrase):
    assert phrase in readme_section('## The file tools')


def test_the_readme_s_envelope_section_names_call_seq():
    assert '`call_seq`' in readme_section('## The envelope')


def test_the_readme_writes_no_loss_for_unc_paths_and_says_they_are_refused_whenever_the_rule_runs():
    assert 'UNC' not in readme_section('## Written losses of the adapter')
    assert 'with or without `real_guard`' in readme_section('## The file tools')


def test_the_readme_names_no_spec_id():
    text = (helpers.BRIDGE / 'opencode' / 'README.md').read_text(encoding='utf-8')
    assert not re.findall(r'\b[KDRMI][0-9]+\b|\b(?:F' + 'M|S' + 'V)-', text)
