"""The Claude Code-shaped payloads the runner builds from opencode's recorded events."""

from __future__ import annotations

import ast
import json
import ntpath
import re
from pathlib import Path

import pytest

from toolframe.bridge import payload as payload_module
from tests.bridge.helpers import REPO, Bridge, envelope, make_plugin, recording, rows_for

PAYLOADS = REPO / 'probes' / 'payloads'
RECORDED = sorted(p for p in (PAYLOADS / 'opencode-2.2.5').glob('*.json')
                  if json.loads(p.read_text(encoding='utf-8'))['hook_event'] == 'execute.before')
FACTS = PAYLOADS / 'opencode-2.2.5-facts'
EXTENSION = {'harness', 'harness_version', 'shell', 'agent', 'native_session_id', 'root_lookup', 'agent_folder',
             'adapter', 'route', 'prompt_origin', 'start_folder', 'session_start_detail', 'call_outcomes'}


def load(path: Path, folder: Path) -> dict:
    """A payload file with its leading `<cwd>` placeholder read as the absolute folder `folder`."""
    text = path.read_text(encoding='utf-8')
    return json.loads(text.replace('<cwd>', str(folder).replace('\\', '\\\\')))


@pytest.fixture
def bridge(tmp_path) -> Bridge:
    hooks = {'PreToolUse': [{'matcher': 'Bash|PowerShell', 'hooks': [recording('pre_seen')]}],
             'PostToolUse': [{'matcher': 'Bash|PowerShell', 'hooks': [recording('post_seen')]}],
             'UserPromptSubmit': [{'hooks': [recording('prompt_seen')]}]}
    root = make_plugin(tmp_path / 'roots', 'seen', hooks)
    return Bridge(tmp_path, [root], rows_for(root))


def seen(bridge: Bridge, script: str) -> dict:
    return bridge.recorded('seen', script)[-1]['payload']


def test_there_are_20_recorded_execute_before_payloads():
    assert len(RECORDED) == 20


@pytest.mark.parametrize('path', RECORDED, ids=lambda p: p.stem)
def test_a_recorded_execute_before_payload_keeps_opencode_s_name_and_input_and_gets_the_shell_profile(bridge, path):
    event = load(path, bridge.work)['payload']
    answer = bridge.run('pre', envelope_data=envelope(event, bridge.work))[0]
    assert answer['entries'][0]['entry'] == 'seen/pre_seen-pre'
    got = seen(bridge, 'pre_seen')
    assert got['hook_event_name'] == 'PreToolUse'
    assert got['tool_name'] == event['tool']
    assert got['tool_input'] == event['input']
    assert got['tool_use_id'] == event['id']
    assert got['tool_profile'] == {'name': 'shell', 'input': {'command': event['input']['command']}}
    assert got['session_id'] == event['sessionID']
    assert got['cwd'] == str(bridge.work)
    assert set(got['toolframe']) == EXTENSION
    assert got['toolframe']['harness'] == 'opencode'
    assert got['toolframe']['harness_version'] == '2.2.5'
    assert got['toolframe']['agent'] == event['agent']
    assert got['toolframe']['native_session_id'] == event['sessionID']
    assert got['toolframe']['agent_folder'] == str(bridge.work)
    assert got['toolframe']['root_lookup'] == 'ok'
    assert got['toolframe']['shell'] == 'unknown'


@pytest.mark.parametrize('name', ['shell-workdir-workdir-absolute.json', 'shell-workdir-workdir-relative.json'])
def test_a_shell_call_s_cwd_is_the_folder_its_command_runs_in(bridge, name):
    data = load(FACTS / name, bridge.work)
    event = data['payload']
    bridge.run('pre', envelope_data=envelope(event, data['agent_folder']))
    got = seen(bridge, 'pre_seen')
    assert got['tool_input'] == event['input']
    assert got['tool_input']['workdir'] == event['input']['workdir']
    assert ntpath.normcase(got['cwd']) == ntpath.normcase(data['observed_cwd'])
    assert got['toolframe']['agent_folder'] == data['agent_folder']


def test_a_subagent_call_carries_the_root_session_and_keeps_its_own_id(bridge):
    data = load(FACTS / 'subagent-parent-child-call.json', bridge.work)
    event = data['payload']
    root = data['session_info']['parentID']
    bridge.run('pre', envelope_data=envelope(event, data['agent_folder'], root=root, lookup='ok'))
    got = seen(bridge, 'pre_seen')
    assert got['session_id'] == root
    assert got['toolframe']['native_session_id'] == event['sessionID'] != root
    assert got['toolframe']['root_lookup'] == 'ok'
    assert got['toolframe']['agent'] == 'general'


def test_a_failed_root_lookup_uses_the_call_s_own_session_and_says_so(bridge):
    data = load(FACTS / 'subagent-parent-child-call.json', bridge.work)
    event = data['payload']
    bridge.run('pre', envelope_data=envelope(event, data['agent_folder'], root=event['sessionID'], lookup='failed'))
    got = seen(bridge, 'pre_seen')
    assert got['session_id'] == event['sessionID']
    assert got['toolframe']['root_lookup'] == 'failed'


def test_a_completed_call_with_exit_0_gives_a_stdout_response_and_the_profile_with_its_result(bridge):
    data = load(FACTS / 'execute-after-exit-0.json', bridge.work)
    event = data['payload']
    answer = bridge.run('post', envelope_data=envelope(event, data['agent_folder']))[0]
    assert answer['clean'] is True
    got = seen(bridge, 'post_seen')
    assert got['hook_event_name'] == 'PostToolUse'
    assert got['tool_name'] == 'shell' and got['tool_input'] == event['input']
    assert got['tool_use_id'] == event['id']
    assert got['tool_response'] == {'stdout': '(no output)'}
    assert got['tool_profile'] == {'name': 'shell', 'input': {'command': 'exit 0'},
                                   'result': {'output': '(no output)', 'exit_code': 0}}


def test_a_completed_call_with_a_nonzero_exit_gives_its_output_text_and_the_profile_with_its_exit_code(bridge):
    data = load(FACTS / 'execute-after-exit-nonzero.json', bridge.work)
    bridge.run('post', envelope_data=envelope(data['payload'], data['agent_folder']))
    got = seen(bridge, 'post_seen')
    assert got['tool_response'] == '(no output)'
    assert got['tool_profile']['result'] == {'output': '(no output)', 'exit_code': 3}


def test_an_errored_call_gives_its_error_text_and_no_profile(bridge):
    data = load(FACTS / 'execute-after-error.json', bridge.work)
    bridge.run('post', envelope_data=envelope(data['payload'], data['agent_folder']))
    got = seen(bridge, 'post_seen')
    assert got['tool_response'] == 'Unable to execute command: exit 0'
    assert 'tool_profile' not in got
    assert set(got['toolframe']) == EXTENSION


def test_the_recorded_typed_prompt_arrives_without_opencode_s_quote_pair(bridge):
    data = load(FACTS / 'prompt-event-typed.json', bridge.work)
    bridge.run('prompt', envelope_data=envelope(data['payload'], data['agent_folder']))
    got = seen(bridge, 'prompt_seen')
    assert got['hook_event_name'] == 'UserPromptSubmit'
    assert got['prompt'] == data['given_prompt']
    assert set(got['toolframe']) == EXTENSION


def test_the_shell_answer_is_the_copied_rule_s(bridge):
    event = load(FACTS / 'shell-workdir-workdir-absolute.json', bridge.work)['payload']
    gitbash = r'C:\Program Files\Git\bin\bash.exe'
    bridge.run('pre', envelope_data=envelope(event, bridge.work, config_shell=gitbash, env_shell=''))
    assert seen(bridge, 'pre_seen')['toolframe']['shell'] == gitbash
    bridge.run('pre', envelope_data=envelope(event, bridge.work, config_shell=None, env_shell=''))
    assert seen(bridge, 'pre_seen')['toolframe']['shell'] == 'unknown'


def test_an_empty_shell_input_reads_as_not_set_and_a_null_one_as_not_read(bridge):
    # The envelope's convention: '' is a value read from opencode and found unset; null is a value not read.
    event = load(FACTS / 'shell-workdir-workdir-absolute.json', bridge.work)['payload']
    pwsh = r'C:\Program Files\PowerShell\7\pwsh.exe'
    bridge.run('pre', envelope_data=envelope(event, bridge.work, config_shell=pwsh, env_shell=''))
    assert seen(bridge, 'pre_seen')['toolframe']['shell'] == pwsh
    bridge.run('pre', envelope_data=envelope(event, bridge.work, config_shell=pwsh, env_shell=None))
    assert seen(bridge, 'pre_seen')['toolframe']['shell'] == 'unknown'


# ---- the module itself


def test_the_docstring_names_each_extension_field_and_its_source_on_a_line_of_its_own():
    doc = payload_module.__doc__
    for field in EXTENSION:
        lines = [line for line in doc.splitlines() if re.match(rf'\s*-?\s*`?{field}`?: \S', line)]
        assert len(lines) == 1, field
    # The sources are in plain words, never a label of a decision document.
    label = re.compile(r'\b' + 'decision' + r'\s+[0-9]', re.IGNORECASE)
    assert not label.search(doc)


def imported_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding='utf-8'))
    names = {a.name.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
    names |= {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.level and not n.module
              for a in n.names}
    return names


@pytest.mark.parametrize('name', ['payload.py', 'patch_text.py', 'paths.py'])
def test_the_module_imports_the_standard_library_and_its_standard_library_siblings_only(name):
    import sys
    siblings = {'patch_text', 'paths'}
    allowed = set(sys.stdlib_module_names) | {'__future__'}
    bridge = Path(payload_module.__file__).parent
    assert imported_names(bridge / name) <= allowed | siblings
    for sibling in siblings:
        assert imported_names(bridge / f'{sibling}.py') <= allowed


def test_the_payload_module_imports_as_a_package_module_and_as_the_runner_s_sibling():
    import subprocess
    import sys
    bridge = Path(payload_module.__file__).parent
    assert payload_module.patch_text.__name__ == 'toolframe.bridge.patch_text'
    code = 'import sys; sys.path.insert(0, sys.argv[1]); import payload; print(payload.patch_text.__name__)'
    done = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(bridge)], capture_output=True, text=True,
                          check=True)
    assert done.stdout.strip() == 'patch_text'


@pytest.mark.parametrize('agent, workdir, expected', [
    (r'C:\work', None, r'C:\work'),
    (r'C:\work', r'D:\other', r'D:\other'),
    (r'C:\work', 'C:/fwd/other', 'C:/fwd/other'),
    (r'C:\work', 'sub', r'C:\work\sub'),
    (r'C:\work', r'..\up', r'C:\up'),
    ('/home/user/work', 'sub', '/home/user/work/sub'),
    ('/home/user/work', '/abs', '/abs'),
    (r'C:\work', '', r'C:\work'),
])
def test_resolve_cwd(agent, workdir, expected):
    assert payload_module.resolve_cwd(agent, workdir) == expected
