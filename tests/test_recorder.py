"""The payload recorder: its hook, its opencode plugin, the scrub of machine paths, and the payload files."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from probes import recorder
from probes.recorder import hook

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / 'probes' / 'recorder' / 'opencode' / 'index.js'
HOME = 'C:/Users/me'
CWD = HOME + '/AppData/Local/Temp/probes/pr04/run/s1/work'
TEST_HOME = HOME + '/AppData/Local/Temp/probes/pr04/run/s1/home'
PROBE_ROOT = HOME + '/AppData/Local/Temp/probes/pr04'


def claude_event(command: str, *, event: str = 'PreToolUse', tool: str = 'Bash', agent: bool = False) -> dict:
    data = {
        'session_id': '00000000-0000-4000-8000-000000000001',
        'transcript_path': TEST_HOME.replace('/', '\\') + '\\claude-config\\projects\\C--Users-me-work\\00000000-0000-4000-8000-000000000001.jsonl',
        'cwd': CWD.replace('/', '\\'),
        'prompt_id': '00000000-0000-4000-8000-000000000002',
        'permission_mode': 'default',
        'hook_event_name': event,
        'tool_name': tool,
        'tool_input': {'command': command, 'description': 'toolframe probe'},
        'tool_use_id': 'toolu_tf_sub_0',
    }
    if agent:
        data.update(agent_id='agent0001', agent_type='general-purpose')
    return data


def opencode_event(command: str, session: str = 'ses_test0001') -> dict:
    return {
        'tool': 'shell',
        'sessionID': session,
        'agent': 'build',
        'messageID': 'msg_test0001',
        'id': 'call_tf_main_0',
        'input': {'command': command},
    }


def scrubber(**changes) -> recorder.Scrub:
    values = dict(
        paths=[(CWD, '<cwd>'), (TEST_HOME, '<test-home>'), (PROBE_ROOT, '<probe-root>'), (HOME, '<user-home>')],
        ids=[('00000000-0000-4000-8000-000000000001', '<session-id>'),
             ('00000000-0000-4000-8000-000000000002', '<prompt-id>')],
        names=['me', 'DESKTOP-X1'],
    )
    values.update(changes)
    return recorder.Scrub(**values)


# ---- the command set


def test_the_command_set_is_the_five_commands_with_their_slugs():
    assert recorder.COMMANDS == (
        ('pip-install-requests', 'pip install requests'),
        ('python-m-pip-install-x', 'python -m pip install x'),
        ('py-3-m-pip-install-x', 'py -3 -m pip install x'),
        ('uv-pip-install-x', 'uv pip install x'),
        ('grep-pip-install-docs', 'grep "pip install" docs'),
    )
    assert recorder.POST_COMMAND == 'echo toolframe-probe'


@pytest.mark.skipif(not os.environ.get('TOOLFRAME_CRAFT_COLLECTION'), reason='TOOLFRAME_CRAFT_COLLECTION is unset')
def test_the_expected_decisions_are_uv_enforce_at_the_pinned_clone():
    decide = recorder.expected_decision
    clone = os.environ['TOOLFRAME_CRAFT_COLLECTION']
    found = [decide(clone, command, True) for _, command in recorder.COMMANDS]
    assert found == ['block', 'block', 'block', 'allow', 'allow']
    assert decide(clone, 'pip install requests', False) == 'allow'


# ---- the payload file names


def test_payload_paths_carry_the_harness_and_its_version(tmp_path):
    path = recorder.payload_path('claude', '2.1.316', 'Bash', 'main', 'pip-install-requests', root=tmp_path)
    assert path == tmp_path / 'claude-code-2.1.316' / 'Bash-main-pip-install-requests.json'
    path = recorder.payload_path('opencode', '2.2.5', 'shell', 'subagent', 'uv-pip-install-x', root=tmp_path)
    assert path == tmp_path / 'opencode-2.2.5' / 'shell-subagent-uv-pip-install-x.json'
    assert recorder.user_shell_path('2.2.5', root=tmp_path) == tmp_path / 'opencode-2.2.5' / 'user-shell.json'


# ---- reading a recording


def test_the_command_of_each_recording_form():
    assert recorder.recording_command(claude_event('pip install requests')) == 'pip install requests'
    assert recorder.recording_command(opencode_event('uv pip install x')) == 'uv pip install x'
    two = {'input': {'tool': 'bash', 'sessionID': 's', 'callID': 'c'}, 'output': {'args': {'command': 'pip install x'}}}
    assert recorder.recording_command(two) == 'pip install x'
    shell = {'command': 'pip install requests', 'cwd': 'x', 'timeout': 0, 'shell': 'pwsh', 'env': {}}
    assert recorder.recording_command(shell) == 'pip install requests'
    assert recorder.recording_command({'tool': 'read', 'input': {'filePath': 'x'}}) is None


def test_the_call_id_of_each_recording_form():
    assert recorder.event_call_id(opencode_event('x')) == 'call_tf_main_0'
    two = {'input': {'tool': 'bash', 'sessionID': 's', 'callID': 'call_tf_sub_2'}, 'output': {'args': {}}}
    assert recorder.event_call_id(two) == 'call_tf_sub_2'
    assert recorder.event_call_id(claude_event('x')) == 'toolu_tf_sub_0'


def test_stub_call_ids_are_the_tool_calls_the_stub_answered():
    log = [
        {'kind': 'POST', 'path': '/v1/chat/completions', 'reply': {'tool': 'shell', 'id': 'call_tf_main_0'}},
        {'kind': 'POST', 'path': '/v1/chat/completions', 'reply': {'text': 'done'}},
        {'kind': 'CONNECT-refused', 'path': 'example.org:443'},
    ]
    assert recorder.stub_call_ids(log) == ['call_tf_main_0']


# ---- the scrub of machine paths and ids


def test_the_scrub_replaces_machine_paths_ids_and_the_transcript_path_and_keeps_keys():
    scrubbed = scrubber()(claude_event('pip install requests', agent=True))
    assert scrubbed['cwd'] == '<cwd>'
    assert scrubbed['transcript_path'] == '<transcript-path>'
    assert scrubbed['session_id'] == '<session-id>'
    assert scrubbed['prompt_id'] == '<prompt-id>'
    assert scrubbed['tool_use_id'] == 'toolu_tf_sub_0'
    assert scrubbed['tool_input']['command'] == 'pip install requests'
    assert set(scrubbed) == set(claude_event('x', agent=True))
    assert recorder.leftovers(scrubbed, ['me']) == []


def test_the_scrub_maps_both_separators_and_git_bash_forms():
    scrub = scrubber()
    assert scrub(CWD.replace('/', '\\') + '\\sub') == '<cwd>\\sub'
    assert scrub('c:/users/me/AppData/Local/Temp/probes/pr04/run/s1/work') == '<cwd>'
    assert scrub('/c/Users/me/AppData/Local/Temp/probes/pr04/run/s1/work/x') == '<cwd>/x'


def test_the_scrub_replaces_a_whole_value_that_still_names_the_machine():
    scrub = scrubber()
    env = {'PATH': 'C:\\Program Files\\Git\\cmd;C:\\WINDOWS\\System32', 'COMPUTERNAME': 'DESKTOP-X1',
           'USERNAME': 'me', 'URL': 'http://127.0.0.1:9', 'TZ': 'UTC'}
    found = scrub({'env': env})['env']
    assert found['PATH'] == '<machine-path>'
    assert found['COMPUTERNAME'] == '<machine-value>'
    assert found['USERNAME'] == '<machine-value>'
    assert found['URL'] == 'http://127.0.0.1:9'
    assert found['TZ'] == 'UTC'
    assert list(found) == list(env)


def test_the_scrub_replaces_each_listed_value_that_is_not_a_path_and_keeps_every_other_value():
    scrub = scrubber(ids=[('http://127.0.0.1:50123', '<stub-url>'), ('fake-key-0001', '<fake-key>'),
                          ('password-0001', '<server-password>')])
    listed = {
        'COMPUTERNAME': 'DESKTOP-X1', 'USERDOMAIN': 'DESKTOP-X1',
        'PROCESSOR_IDENTIFIER': 'Intel64 Family 6 Model 1 Stepping 1, GenuineIntel', 'PROCESSOR_REVISION': '0a01',
        'NUMBER_OF_PROCESSORS': '8', 'STUB_API_KEY': 'fake-key-0001', 'ANTHROPIC_AUTH_TOKEN': 'fake-key-0001',
        'OPENCODE_SERVER_PASSWORD': 'password-0001', 'ALL_PROXY': 'http://127.0.0.1:50123',
    }
    kept = {
        'PROCESSOR_ARCHITECTURE': 'AMD64', 'PROCESSOR_LEVEL': '6', 'OS': 'Windows_NT', 'SYSTEMDRIVE': 'C:',
        'NO_PROXY': '127.0.0.1,localhost,::1', 'PIP_INDEX_URL': 'http://127.0.0.1:9/simple/', 'TERM': 'xterm-256color',
    }
    found = scrub({'env': {**listed, **kept}})['env']
    for key in listed:
        assert re.fullmatch(r'<[a-z-]+>', found[key]), (key, found[key])
    assert {key: found[key] for key in kept} == kept


def test_a_name_is_matched_as_a_word_and_not_inside_another_word():
    scrub = scrubber(names=['me'])
    assert scrub('some message') == 'some message'
    assert scrub('hello me') == '<machine-value>'


def test_leftovers_name_what_still_holds_a_machine_path_or_name():
    assert recorder.leftovers({'a': 'C:\\x', 'b': ['/tmp/y'], 'c': 'http://h', 'd': 'Me here'}, ['me']) == [
        'C:\\x', '/tmp/y', 'Me here']
    assert recorder.leftovers({'a': 'x/AppData/y'}, []) == ['x/AppData/y']


# ---- the payload file


def test_a_payload_file_holds_the_scrubbed_payload_its_command_and_its_expected_decision():
    data = recorder.payload_file(
        claude_event('pip install requests'), scrub=scrubber(), names=['me'], command='pip install requests',
        expected_decision='block', cwd_has_uv=True, harness='claude', harness_version='2.1.316', tool='Bash',
        kind='main',
    )
    assert data['payload']['cwd'] == '<cwd>'
    assert data['payload']['hook_event_name'] == 'PreToolUse'
    assert data['command'] == 'pip install requests'
    assert data['expected_decision'] == 'block'
    assert data['cwd_has_uv'] is True
    assert 'agent_id' not in data
    assert recorder.payload_problems(data, names=['me']) == []


def test_a_subagent_payload_file_names_the_agent_id_its_payload_carries():
    scrub = scrubber(ids=[('agent0001', '<agent-id>')])
    data = recorder.payload_file(
        claude_event('uv pip install x', agent=True), scrub=scrub, names=['me'], command='uv pip install x',
        expected_decision='allow', cwd_has_uv=True, harness='claude', harness_version='2.1.316', tool='Bash',
        kind='subagent', agent_id='agent0001',
    )
    assert data['agent_id'] == '<agent-id>'
    assert data['payload']['agent_id'] == '<agent-id>'
    assert recorder.payload_problems(data, names=['me']) == []


def test_a_payload_file_that_would_keep_a_machine_name_is_refused():
    event = dict(claude_event('pip install requests'), note='started by me')
    with pytest.raises(ValueError, match='machine'):
        recorder.payload_file(
            event, scrub=recorder.Scrub(paths=[], ids=[], names=[]), names=['me'],
            command='pip install requests', expected_decision='block', cwd_has_uv=True, harness='claude',
            harness_version='2.1.316', tool='Bash', kind='main',
        )


def test_payload_problems_name_each_broken_rule():
    good = {'payload': {'hook_event_name': 'PreToolUse', 'tool_input': {'command': 'uv pip install x'}},
            'command': 'uv pip install x', 'expected_decision': 'allow', 'cwd_has_uv': True}
    assert recorder.payload_problems(good, names=[]) == []
    assert recorder.payload_problems({**good, 'expected_decision': 'deny'}, names=[])
    assert recorder.payload_problems({**good, 'cwd_has_uv': 'yes'}, names=[])
    assert recorder.payload_problems({**good, 'command': 'pip install x'}, names=[])
    assert recorder.payload_problems({**good, 'payload': {**good['payload'], 'hook_event_name': 'PostToolUse'}},
                                     names=[], harness='claude')
    assert recorder.payload_problems({**good, 'agent_id': '<agent-id>'}, names=[])
    assert recorder.payload_problems({**good, 'payload': {'cwd': 'C:\\Users\\x'}}, names=[])


# ---- the hook


def run_hook(tmp_path: Path, stdin: bytes) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, '-I', str(REPO / 'probes' / 'recorder' / 'hook.py'), str(tmp_path)],
        input=stdin, capture_output=True, check=False,
    )


def test_the_hook_writes_the_payload_unchanged_and_denies_the_call(tmp_path):
    raw = json.dumps(claude_event('pip install requests')).encode('utf-8')
    proc = run_hook(tmp_path, raw)
    assert proc.returncode == 2
    assert proc.stderr.decode('utf-8').strip() == hook.DENY_TEXT
    written = list(tmp_path.iterdir())
    assert len(written) == 1 and written[0].read_bytes() == raw
    assert written[0].name.endswith('-PreToolUse.json')


def test_the_hook_lets_the_harmless_probe_command_through(tmp_path):
    proc = run_hook(tmp_path, json.dumps(claude_event('echo toolframe-probe')).encode('utf-8'))
    assert proc.returncode == 0
    assert proc.stderr == b''


def test_the_hook_records_a_post_execution_payload_and_never_blocks_it(tmp_path):
    raw = json.dumps(claude_event('echo toolframe-probe', event='PostToolUse')).encode('utf-8')
    proc = run_hook(tmp_path, raw)
    assert proc.returncode == 0
    assert [p.read_bytes() for p in tmp_path.iterdir()] == [raw]


def test_the_hook_denies_what_it_cannot_read(tmp_path):
    proc = run_hook(tmp_path, b'not json')
    assert proc.returncode == 2
    assert [p.read_bytes() for p in tmp_path.iterdir()] == [b'not json']


def test_the_deny_text_names_the_recorder_and_quotes_no_tool_output():
    assert 'recorder' in hook.DENY_TEXT
    for line in hook.DENY_TEXT.splitlines():
        assert not line.startswith(('ERROR:', 'error:', 'Exit code'))


# ---- the opencode plugin


def test_the_opencode_plugin_records_three_hooks_and_denies_with_the_same_text():
    text = PLUGIN.read_text(encoding='utf-8')
    assert 'export default' in text and 'async setup(ctx)' in text
    for hook_name in ('ctx.tool.hook("execute.before"', 'ctx.tool.hook("execute.after"',
                      'ctx.shell.hook("create.before"'):
        assert hook_name in text
    assert json.dumps(hook.DENY_TEXT) in text
    assert json.dumps(recorder.POST_COMMAND) in text
    assert '"exit 0"' in text
    assert 'throw new Error(DENY_TEXT)' in text


# ---- the committed payload files


def committed() -> list[tuple[Path, dict]]:
    return recorder.load_payloads()


def machine_names() -> list[str]:
    names = {Path.home().name}
    for name in ('USERNAME', 'COMPUTERNAME', 'USERDOMAIN'):
        if os.environ.get(name):
            names.add(os.environ[name])
    return sorted(n for n in names if n)


def test_every_payload_file_of_the_command_set_is_committed():
    want = set()
    for harness, version in (('claude', '2.1.316'), ('opencode', '2.2.5')):
        for tool in {'claude': ('Bash', 'PowerShell'), 'opencode': ('bash', 'shell')}[harness]:
            for kind in ('main', 'subagent'):
                for slug, _ in recorder.COMMANDS:
                    want.add(recorder.payload_path(harness, version, tool, kind, slug))
    want.add(recorder.user_shell_path('2.2.5'))
    found = {path for path, _ in committed()}
    assert sorted(str(p) for p in want - found) == []
    assert sorted(str(p) for p in found - want) == []


def test_every_committed_payload_file_is_valid_and_names_no_machine_path():
    names = machine_names()
    problems = {}
    for path, data in committed():
        harness = 'claude' if path.parent.name.startswith('claude-code-') else 'opencode'
        found = recorder.payload_problems(data, names=names, harness=harness, user_shell=path.name == 'user-shell.json')
        kind = path.stem.split('-')[1] if path.name != 'user-shell.json' else None
        if kind == 'subagent' and 'agent_id' not in data:
            found.append('a subagent file names no agent_id')
        if found:
            problems[path.name] = found
    assert problems == {}


# The keys whose value a payload file replaces whatever it holds: the ids and the transcript path, and the values that
# are not paths but still take a placeholder (the computer and domain name, the processor's identifier, revision and
# count, the test home's credential values, the stub's URL).
LISTED_KEYS = {
    'session_id', 'prompt_id', 'agent_id', 'sessionID', 'messageID', 'transcript_path',
    'COMPUTERNAME', 'USERDOMAIN', 'PROCESSOR_IDENTIFIER', 'PROCESSOR_REVISION', 'NUMBER_OF_PROCESSORS',
    'ANTHROPIC_AUTH_TOKEN', 'STUB_API_KEY', 'OPENCODE_SERVER_PASSWORD',
    'ALL_PROXY', 'HTTP_PROXY', 'HTTPS_PROXY', 'ANTHROPIC_BASE_URL',
}
PLACEHOLDER = re.compile(r'<[a-z-]+>')


def scrub_departures(raw, payload, names: list[str], where: str = '', key: str | None = None) -> list[str]:
    """Where `payload` departs from the rule against its raw recording: a value of a listed kind (a listed key, or a
    string holding a machine path or name) must hold a placeholder, and every other value must equal the recording."""
    if isinstance(raw, dict):
        if not isinstance(payload, dict) or list(payload) != list(raw):
            return [f'{where}: the keys differ']
        return [d for k in raw for d in scrub_departures(raw[k], payload[k], names, f'{where}.{k}', k)]
    if isinstance(raw, list):
        if not isinstance(payload, list) or len(payload) != len(raw):
            return [f'{where}: the lists differ']
        return [d for i, (r, p) in enumerate(zip(raw, payload)) for d in scrub_departures(r, p, names, f'{where}[{i}]')]
    listed = isinstance(raw, str) and (key in LISTED_KEYS or bool(recorder.leftovers(raw, names)))
    if listed and not (isinstance(payload, str) and payload != raw and PLACEHOLDER.search(payload)):
        return [f'{where}: a value of a listed kind is kept as recorded']
    if not listed and payload != raw:
        return [f'{where}: a value of no listed kind differs from the recording ({payload!r})']
    return []


def test_the_scrub_rule_check_catches_a_kept_listed_value_and_a_changed_other_value():
    raw = {'env': {'NUMBER_OF_PROCESSORS': '8', 'OS': 'Windows_NT', 'TEMP': 'C:\\x'}}
    assert scrub_departures(raw, {'env': {'NUMBER_OF_PROCESSORS': '<processor-count>', 'OS': 'Windows_NT',
                                          'TEMP': '<test-home>\\tmp'}}, []) == []
    assert scrub_departures(raw, raw, [])
    assert scrub_departures(raw, {'env': {'NUMBER_OF_PROCESSORS': '<processor-count>', 'OS': '<os>',
                                          'TEMP': '<machine-path>'}}, [])


@pytest.mark.skipif(not os.environ.get('TOOLFRAME_RECORDS'), reason='TOOLFRAME_RECORDS is unset')
def test_every_committed_payload_replaces_exactly_the_listed_values_of_its_recording():
    records = Path(os.environ['TOOLFRAME_RECORDS'])
    names = machine_names()
    departures = {}
    for path, data in committed():
        rec = json.loads((records / data['record']).read_text(encoding='utf-8'))
        raw = json.loads((records / rec['evidence_paths']['recording']).read_text(encoding='utf-8'))
        found = scrub_departures(raw, data['payload'], names)
        if found:
            departures[path.name] = found
    assert departures == {}


@pytest.mark.skipif(not os.environ.get('TOOLFRAME_CRAFT_COLLECTION'), reason='TOOLFRAME_CRAFT_COLLECTION is unset')
def test_every_committed_expected_decision_is_uv_enforce_at_the_pinned_clone():
    clone = os.environ['TOOLFRAME_CRAFT_COLLECTION']
    wrong = {
        path.name: data['expected_decision']
        for path, data in committed()
        if 'command' in data
        and data['expected_decision'] != recorder.expected_decision(clone, data['command'], data['cwd_has_uv'])
    }
    assert wrong == {}
