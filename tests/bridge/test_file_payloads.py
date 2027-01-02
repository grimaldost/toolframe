"""The recorded opencode 2.2.5 file-tool events (`probes/payloads/opencode-2.2.5-files/`), replayed through the
runner: each `execute.before` gives the operations the `file.modify` profile asks for, with the absolute paths
opencode itself reported writing, and each `execute.after` gives its output and result."""

from __future__ import annotations

import json
import ntpath
import os
import re
from pathlib import Path

import pytest

from tests.bridge.helpers import REPO, Bridge, envelope, make_plugin, recording, rows_for

FOLDER = REPO / 'probes' / 'payloads' / 'opencode-2.2.5-files'
FILES = sorted(FOLDER.glob('*.json'))
UNREADABLE_TEXT = 'not a patch at all'
TYPES = {'PreToolUse': ['file.modify'], 'PostToolUse': ['file.modify'], 'UserPromptSubmit': []}


def load(path: Path, case: Path) -> dict:
    """A payload file with its `<case>` placeholder read as the folder `case`."""
    text = path.read_text(encoding='utf-8')
    return json.loads(text.replace('<case>', str(case).replace('\\', '\\\\')))


def recorded(hook: str) -> list[Path]:
    return [p for p in FILES if json.loads(p.read_text(encoding='utf-8'))['hook_event'] == hook]


def partner(before: Path) -> Path | None:
    """The completed `execute.after` of the same call, when one was recorded."""
    name = before.name.replace('-before.json', '-after-completed.json')
    return FOLDER / name if (FOLDER / name).is_file() else None


recorded_on_windows = pytest.mark.skipif(os.name != 'nt', reason='the calls were recorded on Windows, with its paths')


@pytest.fixture
def bridge(tmp_path) -> Bridge:
    hooks = {'PreToolUse': [{'matcher': 'Write|Edit', 'hooks': [recording('pre_seen')]}],
             'PostToolUse': [{'matcher': 'Write|Edit', 'hooks': [recording('post_seen')]}]}
    root = make_plugin(tmp_path / 'roots', 'seen', hooks)
    return Bridge(tmp_path, [root], rows_for(root, TYPES))


def replay(bridge: Bridge, path: Path, command: str) -> tuple[dict, dict]:
    case = bridge.folder / 'case'
    data = load(path, case)
    bridge.run(command, envelope_data=envelope(data['payload'], data['agent_folder']))
    got = bridge.recorded('seen', f'{command}_seen')[-1]['payload']
    return data, got


def test_the_recorded_file_events_are_scrubbed_and_there_are_write_edit_and_patch_ones():
    tools = {json.loads(p.read_text(encoding='utf-8'))['tool'] for p in FILES}
    assert tools == {'write', 'edit', 'patch'}
    assert len(recorded('execute.before')) == 25
    for path in FILES:
        text = path.read_text(encoding='utf-8')
        assert not re.search(r'(?<![A-Za-z])[A-Za-z]:[\\/]', text), path.name
        assert '<case>' in text or 'patchText' in text, path.name
        data = json.loads(text)
        assert data['payload']['sessionID'] == '<session-id>' and data['payload']['messageID'] == '<message-id>'


@recorded_on_windows
@pytest.mark.parametrize('path', recorded('execute.before'), ids=lambda p: p.stem)
def test_a_recorded_file_call_gives_the_operations_with_the_paths_opencode_wrote(bridge, path):
    if json.loads(path.read_text(encoding='utf-8'))['payload']['input'].get('patchText') == UNREADABLE_TEXT:
        data = load(path, bridge.folder / 'case')
        answer = bridge.run('pre', envelope_data=envelope(data['payload'], data['agent_folder']))[0]
        assert answer['decision'] == 'deny' and answer['entries'] == []
        return
    data, got = replay(bridge, path, 'pre')
    event = data['payload']
    assert got['tool_name'] == event['tool'] and got['tool_input'] == event['input']
    assert got['cwd'] == data['agent_folder']
    operations = got['tool_profile']['input']['operations']
    assert got['tool_profile']['name'] == 'file.modify'
    for operation in operations:
        for key in ('path', 'from', 'to'):
            if key in operation:
                assert ntpath.isabs(operation[key]), operation
    after = partner(path)
    if after is None:
        return
    output = load(after, bridge.folder / 'case')['payload']['result']['output']
    written = [ntpath.normcase(p) for op in operations for k, p in op.items() if k in ('path', 'to')]
    if event['tool'] == 'write':
        assert [ntpath.normcase(output['target'])] == written
    elif event['tool'] == 'patch':
        for applied in output['applied']:
            assert ntpath.normcase(applied['target']) in written, (applied, operations)


@recorded_on_windows
def test_the_paths_measured_from_a_subfolder_resolve_as_opencode_resolved_them(bridge):
    case = bridge.folder / 'case'
    want = {
        'paths-00-write-before.json': case / 'work' / 'sub' / 'rel.txt',
        'paths-01-write-before.json': case / 'work' / 'up.txt',
        'paths-02-edit-before.json': case / 'work' / 'sub' / 'here.txt',
        'paths-07-write-before.json': case / 'outside.txt',
    }
    for name, expected in want.items():
        _, got = replay(bridge, FOLDER / name, 'pre')
        [operation] = got['tool_profile']['input']['operations']
        assert operation['path'] == str(expected), name


def test_an_absolute_recorded_path_is_kept_as_given(bridge):
    data, got = replay(bridge, FOLDER / 'write-edit-01-write-before.json', 'pre')
    assert got['tool_profile']['input']['operations'] == [{'kind': 'write', 'path': data['payload']['input']['path']}]


@recorded_on_windows
def test_the_recorded_move_gives_an_edit_and_a_move_and_the_added_file_a_write(bridge):
    _, got = replay(bridge, FOLDER / 'patch-04-patch-before.json', 'pre')
    work = bridge.folder / 'case' / 'work'
    assert got['tool_profile']['input']['operations'] == [
        {'kind': 'edit', 'path': str(work / 'move-src.txt')},
        {'kind': 'move', 'from': str(work / 'move-src.txt'), 'to': str(work / 'moved.txt')},
        {'kind': 'write', 'path': str(work / 'second.txt')},
    ]


@pytest.mark.parametrize('path', recorded('execute.after'), ids=lambda p: p.stem)
def test_a_recorded_file_result_gives_its_output_or_error_and_the_draft_s_result(bridge, path):
    data, got = replay(bridge, path, 'post')
    event = data['payload']
    if event['input'].get('patchText') == UNREADABLE_TEXT:
        assert got['tool_response'] == event['error']['message'] and 'tool_profile' not in got
        return
    profile = got['tool_profile']
    if event['status'] == 'completed':
        assert got['tool_response'] == event['result']['output']
        assert profile['result'] == {}
    else:
        assert got['tool_response'] == event['error']['message']
        assert profile['result'] == {'error': event['error']['message']}
    assert profile['name'] == 'file.modify' and profile['input']['operations']
