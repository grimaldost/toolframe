"""The prompt's origin in the `toolframe` extension, and who may count as the owner's words.

A plugin that reads the extension (session-workflow's owner-acts gate among them) counts a prompt as the owner's only
when its `prompt_origin` is `harness` or `command`. So the runner never passes either on: a missing or unknown origin
comes through as missing (null), and so do `harness` and `command` when an envelope names them; only the plugin's own
reading of its pending list names an origin, `adapter` or `plugin`. On opencode the plugin names neither: a prompt it did not send is `plugin`, since opencode's prompt event cannot tell a prompt typed
at its input from one another plugin injected (`tests/bridge/test_session_events_plugin.py` holds that case), and its
expansion of a command is `plugin` too, since any client of opencode's server API can run a command. The adapter's
own prompts go out through `sendPrompt`, and every one of them names the origin `plugin`; a feature that sent prompts
with origin `adapter` would need the owner's record replaced, as a scheduled or loop prompt does on Claude Code.

The joint cases run session-workflow's owner-acts gate as published, read from `TOOLFRAME_CRAFT_PROMPT_ORIGIN` (else
`TOOLFRAME_CRAFT_COLLECTION`), through
the runner (the opencode side) and through its `hooks.json` command with a Claude Code payload (the Claude Code side).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from tests.bridge.helpers import (REPO, Bridge, envelope, owner_record_path, owner_record_text, prompt_event,
                                  rows_for, seed_owner_record)
from tests.bridge.test_session_events_plugin import Home, prompt_step
from toolframe.bridge import payload

AUTHORIZING = 'pode editar o CLAUDE.md'


# ---- the runner never names an origin the plugin did not


@pytest.mark.parametrize('origin', ['adapter', 'plugin'])
def test_a_known_origin_passes_through(origin):
    data = {**envelope(prompt_event('hi'), 'C:/Users/me/work'), 'prompt_origin': origin}
    assert payload.prompt_origin(data) == origin
    assert payload.user_prompt_submit(data, adapter=None)['toolframe']['prompt_origin'] == origin


@pytest.mark.parametrize('origin', ['harness', 'command'])
def test_an_origin_a_plugin_counts_as_the_owner_s_comes_through_as_null(origin):
    # The opencode plugin names neither; an envelope that does, whoever wrote it, gets null, which a plugin reads as
    # no one's words, and keeps the prompt's own text rather than a command line.
    data = {**envelope(prompt_event('the text'), 'C:/Users/me/work'), 'prompt_origin': origin,
            'command_line': f'/demo:run {AUTHORIZING}'}
    assert payload.prompt_origin(data) is None
    got = payload.user_prompt_submit(data, adapter=None)
    assert got['toolframe']['prompt_origin'] is None
    assert got['prompt'] == 'the text'


def test_a_missing_origin_comes_through_as_null():
    data = envelope(prompt_event('hi'), 'C:/Users/me/work')
    assert 'prompt_origin' not in data
    assert payload.prompt_origin(data) is None
    assert payload.user_prompt_submit(data, adapter=None)['toolframe']['prompt_origin'] is None


@pytest.mark.parametrize('origin', [None, '', 'Harness', 'HARNESS', 'owner', 'typed', 1, True, ['harness'],
                                    {'origin': 'harness'}])
def test_an_unknown_origin_comes_through_as_null(origin):
    data = {**envelope(prompt_event('hi'), 'C:/Users/me/work'), 'prompt_origin': origin}
    assert payload.prompt_origin(data) is None
    assert payload.user_prompt_submit(data, adapter=None)['toolframe']['prompt_origin'] is None


def test_a_missing_origin_keeps_the_prompt_text_not_a_command_line():
    data = {**envelope(prompt_event('the text'), 'C:/Users/me/work'), 'command_line': '/demo:run'}
    assert payload.user_prompt_submit(data, adapter=None)['prompt'] == 'the text'


# ---- every prompt the adapter sends names the origin `plugin`

ADAPTER = REPO / 'toolframe' / 'bridge' / 'opencode'
RULE = ('a feature that sends prompts with origin `adapter` must replace the owner\'s record, as a scheduled or loop '
        'prompt does on Claude Code; until it does, every sendPrompt names the origin "plugin", never "command" or '
        '"harness", which a plugin may count as the owner\'s words')
CALL = re.compile(r'\bsendPrompt\s*\(')
DEFINITION = re.compile(r'\bsendPrompt\s*=\s*async\s*\(')
DIRECT = re.compile(r'\bsession\s*\.\s*(?:prompt|promptAsync)\s*\(')
PLUGIN_ORIGIN = re.compile(r'^\{\s*origin\s*:\s*"plugin"\s*(?:,\s*commandLine\s*)?\}$')


def code_only(text: str, *, strings: bool = True) -> str:
    """The JavaScript with its comments blanked, offsets unchanged; its string and template literals are kept, or
    blanked inside their quotes when `strings` is false."""
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in '"\'`':
            j = i + 1
            while j < n and text[j] != ch:
                j += 2 if text[j] == '\\' else 1
            if not strings:
                out[i + 1:min(j, n)] = [c if c == '\n' else ' ' for c in text[i + 1:min(j, n)]]
            i = j + 1
        elif text.startswith('//', i):
            j = text.find('\n', i)
            j = n if j < 0 else j
            out[i:j] = ' ' * (j - i)
            i = j
        elif text.startswith('/*', i):
            j = text.find('*/', i + 2)
            j = n if j < 0 else j + 2
            out[i:j] = [c if c == '\n' else ' ' for c in text[i:j]]
            i = j
        else:
            i += 1
    return ''.join(out)


def arguments(code: str, start: int) -> list[str]:
    """The top-level arguments of the call whose opening parenthesis is at `start`."""
    depth, i, args, begin = 0, start, [], start + 1
    while i < len(code):
        ch = code[i]
        if ch in '"\'`':
            j = i + 1
            while j < len(code) and code[j] != ch:
                j += 2 if code[j] == '\\' else 1
            i = j + 1
            continue
        if ch in '([{':
            depth += 1
        elif ch in ')]}':
            depth -= 1
            if depth == 0:
                args.append(code[begin:i].strip())
                return [a for a in args if a]
        elif ch == ',' and depth == 1:
            args.append(code[begin:i].strip())
            begin = i + 1
        i += 1
    raise AssertionError('a sendPrompt call is not closed')


def send_prompt_problems(text: str, name: str) -> list[str]:
    code, bare = code_only(text), code_only(text, strings=False)
    problems = []
    for found in CALL.finditer(bare):
        if DEFINITION.match(bare, found.start()):
            continue
        line = code.count('\n', 0, found.start()) + 1
        args = arguments(code, found.end() - 1)
        origin = args[2] if len(args) >= 3 else '(none, which sends the origin adapter)'
        if not PLUGIN_ORIGIN.match(origin):
            problems.append(f'{name}:{line} sends a prompt with origin {origin}')
    return problems


def direct_prompt_calls(text: str) -> list[int]:
    code = code_only(text, strings=False)
    return [code.count('\n', 0, m.start()) + 1 for m in DIRECT.finditer(code)]


def adapter_files() -> list[Path]:
    return sorted(ADAPTER.rglob('*.js'))


@pytest.mark.parametrize('source, flagged', [
    ('await bridge.sendPrompt(id, text, { origin: "plugin", commandLine });', False),
    ('await bridge.sendPrompt(id, text, { origin: "command", commandLine });', True),
    ('await bridge.sendPrompt(id, text, { origin: "adapter" });', True),
    ('await bridge.sendPrompt(id, text);', True),
    ('await bridge.sendPrompt(id, text, extra);', True),
    ('await bridge.sendPrompt(id, f(a, b), { origin: "harness" });', True),
    ('// bridge.sendPrompt(id, text);\nconst x = "sendPrompt(id, t)";', False),
    ('export const sendPrompt = async (sessionID, promptText, extra = {}) => {};', False),
])
def test_the_origin_check_reads_each_call_s_third_argument(source, flagged):
    assert bool(send_prompt_problems(source, 'fixture.js')) is flagged


def test_every_send_prompt_in_the_adapter_names_the_origin_plugin():
    problems = [p for path in adapter_files()
                for p in send_prompt_problems(path.read_text(encoding='utf-8'), path.relative_to(REPO).as_posix())]
    assert problems == [], f'{RULE}. Found: {problems}'


def test_the_adapter_sends_a_prompt_only_through_send_prompt():
    found = {path.relative_to(REPO).as_posix(): direct_prompt_calls(path.read_text(encoding='utf-8'))
             for path in adapter_files()}
    found = {name: lines for name, lines in found.items() if lines}
    assert list(found) == ['toolframe/bridge/opencode/index.js'] and len(next(iter(found.values()))) == 1, (
        'a prompt sent around sendPrompt skips the pending list, so it arrives as "plugin" without its command line; '
        f'{RULE}. Found: {found}')


# ---- both sides together: session-workflow's owner-acts gate


JOINT_VARIABLES = ('TOOLFRAME_CRAFT_PROMPT_ORIGIN', 'TOOLFRAME_CRAFT_COLLECTION')
# The first session-workflow whose owner-acts gate reads the extension.
ORIGIN_READER = (0, 33)
PINS = REPO / 'toolframe' / 'launcher' / 'pins.toml'
LIST = REPO / 'toolframe' / 'bridge' / 'allowed' / 'opencode.toml'


def version_of(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split('.')[:2])


def test_the_readme_names_every_variable_the_joint_tests_read():
    # The joint tests skip below the gate that reads the extension; a reader learns how to point them at one only
    # from the README.
    table = (REPO / 'README.md').read_text(encoding='utf-8')
    assert [name for name in JOINT_VARIABLES if f'`{name}`' not in table] == []


def test_the_pins_and_the_list_name_a_session_workflow_that_reads_the_origin():
    # Setup installs the pinned versions, and the plan runs a plugin's entries only at a version its rows name, so the
    # rule above holds as shipped only when both name a gate that reads the extension, and name the same version: a
    # pin the rows do not name leaves every entry of that plugin unrun.
    pins = tomllib.loads(PINS.read_text(encoding='utf-8'))['plugins']
    rows = tomllib.loads(LIST.read_text(encoding='utf-8'))['row']
    unpinned = sorted({(row['plugin'], row['plugin_version']) for row in rows
                       if pins.get(row['plugin']) != row['plugin_version']})
    assert unpinned == [], f'rows whose version is not the pin: {unpinned}; pins: {pins}'
    assert version_of(pins['session-workflow']) >= ORIGIN_READER, pins['session-workflow']
    assert any(row['entry'] == 'session-workflow/owner_acts_gate-prompt' for row in rows)


def session_workflow_root() -> Path:
    variable = 'TOOLFRAME_CRAFT_PROMPT_ORIGIN'
    craft = os.environ.get(variable)
    if not craft:
        variable = 'TOOLFRAME_CRAFT_COLLECTION'
        craft = os.environ.get(variable)
    if not craft:
        pytest.skip(f'{variable} is not set: the real gate is read from that tree')
    if not shutil.which('uv'):
        pytest.skip('uv is not on PATH: the published entry runs `uv run`')
    root = Path(craft) / 'plugins' / 'session-workflow'
    version = json.loads((root / '.claude-plugin' / 'plugin.json').read_text(encoding='utf-8'))['version']
    if version_of(version) < ORIGIN_READER:
        pytest.skip(f'session-workflow {version} under {variable} does not read the extension; '
                    'the gate that does is 0.33.0')
    return root


@pytest.fixture
def gate(tmp_path) -> tuple[Bridge, Path]:
    root = session_workflow_root()
    rows = rows_for(root, {'PreToolUse': ['shell', 'file.modify'], 'UserPromptSubmit': []},
                    only={'session-workflow/owner_acts_gate-pre', 'session-workflow/owner_acts_gate-prompt'})
    assert len(rows) == 2
    home = tmp_path / 'claude-home'
    home.mkdir()
    return Bridge(tmp_path, [root], rows), home


def gate_env(home: Path) -> dict:
    return {'CLAUDE_CONFIG_DIR': str(home), 'SESSION_WORKFLOW_GOVERNED_HOME': '', 'PYTHONDONTWRITEBYTECODE': '1',
            'SESSION_WORKFLOW_OWNER_ACTS_GATE': ''}


def governed_write(home: Path) -> dict:
    return {'tool': 'write', 'sessionID': 'ses_root', 'agent': 'build', 'messageID': 'msg_1', 'id': 'call_f1',
            'input': {'path': str(home / 'CLAUDE.md'), 'content': 'x\n'}}


def opencode_turn(bridge: Bridge, home: Path, origin: str | None) -> dict:
    data = envelope(prompt_event(AUTHORIZING), bridge.work)
    if origin is not None:
        data['prompt_origin'] = origin
    prompt = bridge.run('prompt', gate_env(home), data)[0]
    assert prompt['clean'] is True, prompt
    return bridge.run('pre', gate_env(home), envelope(governed_write(home), bridge.work))[0]


def after_an_authorizing_record(bridge: Bridge, home: Path, origin: str | None) -> dict:
    """The turn of `opencode_turn` after a record that authorizes the write (one an earlier build left), and a first
    write that shows it does, so a deny after the turn is the turn's clearing of that record."""
    seed_owner_record(bridge.data, AUTHORIZING)
    assert bridge.run('pre', gate_env(home), envelope(governed_write(home), bridge.work))[0]['decision'] == 'none'
    return opencode_turn(bridge, home, origin)


def cleared_by_null(answer: dict) -> bool:
    return answer['decision'] == 'deny' and any(
        'Owner-acts gate: denied' in reason and 'prompt origin null' in reason for reason in answer['reasons'])


def test_an_envelope_with_no_origin_cannot_authorize_a_governed_write(gate):
    bridge, home = gate
    answer = opencode_turn(bridge, home, None)
    assert answer['decision'] == 'deny', answer
    assert any('Owner-acts gate: denied' in reason for reason in answer['reasons']), answer


def test_an_envelope_with_no_origin_clears_an_earlier_authorization(gate):
    bridge, home = gate
    answer = after_an_authorizing_record(bridge, home, None)
    assert cleared_by_null(answer), answer


COMMAND_LINE = f'/demo:run {AUTHORIZING}'
COMMAND = 'session-workflow:anchor'


def test_a_later_plugin_prompt_clears_an_earlier_authorization(gate):
    # The runner's half. Neither the plugin nor the runner passes on an origin that records the owner's words now; the
    # record seeded here stands for one an earlier build left in the data folder, and the first write shows it
    # authorizes. `plugin` reaches the gate as an origin it does not recognize, which clears that record; `adapter` in
    # its place would keep it and allow the write.
    bridge, home = gate
    seed_owner_record(bridge.data, COMMAND_LINE)
    write = envelope(governed_write(home), bridge.work)
    assert bridge.run('pre', gate_env(home), write)[0]['decision'] == 'none'
    answer = opencode_turn(bridge, home, 'plugin')
    assert answer['decision'] == 'deny', answer
    assert any('Owner-acts gate: denied' in reason for reason in answer['reasons']), answer


def test_neither_a_command_nor_an_injected_sentence_authorizes_a_governed_write(tmp_path, monkeypatch):
    """The plugin, its content delivery, the runner and the real gate together, each step after a seeded record that
    authorizes the write (one an earlier build left), so each prompt must clear it. Another plugin injects the
    authorizing sentence: it reaches the prompt hook as `plugin`, the record is cleared and the write denied (as
    `adapter` it would keep the record). The record is seeded again, and the person runs a registered command with the
    sentence as its arguments: its expansion is `plugin` too, with the command line as the prompt, and the write is
    denied. While the bridge sent `command` for an expansion, the command line was recorded as the owner's words and
    that write was allowed."""
    root = session_workflow_root()
    rows = rows_for(root, {'PreToolUse': ['shell', 'file.modify'], 'UserPromptSubmit': []},
                    only={'session-workflow/owner_acts_gate-pre', 'session-workflow/owner_acts_gate-prompt'})
    claude_home = tmp_path / 'claude-home'
    claude_home.mkdir()
    for name, value in gate_env(claude_home).items():
        monkeypatch.setenv(name, value)
    home = Home(tmp_path / 'home', root, rows)
    write = governed_write(claude_home)
    record = owner_record_path(home.data)
    seed = {'write_file': {'path': str(record), 'text': owner_record_text(COMMAND_LINE)}}
    out = home.run([
        prompt_step('Run the tests.', message='msg_0'),
        seed,
        {'hook': 'execute.before', 'event': {**write, 'messageID': 'msg_0', 'id': 'call_0'}},
        prompt_step(AUTHORIZING, message='msg_1'),
        {'hook': 'execute.before', 'event': {**write, 'messageID': 'msg_1', 'id': 'call_1'}},
        seed,
        {'run_command': {'name': COMMAND, 'sessionID': 'ses_root', 'text': AUTHORIZING}},
        {'deliver_sent': {'message': 'msg_2'}},
        {'hook': 'execute.before', 'event': {**write, 'messageID': 'msg_2', 'id': 'call_2'}},
    ], commands=True)
    assert COMMAND in out['command_names'], out['command_names']
    results = out['results']
    assert [r['thrown'] for r in (results[0], results[1], results[3], results[5], results[6], results[7])] == [
        False] * 6, results
    # The seeded record authorizes: the write after it is allowed, so each deny below is the clearing's.
    assert results[2]['thrown'] is False, results[2]
    for denied in (results[4], results[8]):
        assert denied['thrown'] is True, denied
        assert 'Owner-acts gate: denied' in denied['message'], denied
        assert 'prompt origin "plugin"' in denied['message'], denied
    left = json.loads(record.read_text(encoding='utf-8'))
    # The record's field is `discarded` from session-workflow 0.35.0 on, and `discarded_origin` before it.
    assert left['prompt'] is None and left.get('discarded', left.get('discarded_origin')) == '"plugin"', left


@pytest.mark.parametrize('origin', ['harness', 'command'])
def test_an_envelope_naming_an_owner_origin_cannot_authorize_a_governed_write(gate, origin):
    # The runner gives `harness` and `command` null, so a sentence that would authorize under either reaches the
    # gate as no one's words, whoever wrote the envelope.
    bridge, home = gate
    answer = opencode_turn(bridge, home, origin)
    assert answer['decision'] == 'deny', answer
    assert any('Owner-acts gate: denied' in reason for reason in answer['reasons']), answer


@pytest.mark.parametrize('origin', ['harness', 'command'])
def test_an_envelope_naming_an_owner_origin_clears_an_earlier_authorization(gate, origin):
    bridge, home = gate
    answer = after_an_authorizing_record(bridge, home, origin)
    assert cleared_by_null(answer), answer


def claude_code_hook(root: Path, flag: str, body: dict, home: Path, data: Path) -> subprocess.CompletedProcess:
    """The owner-acts gate's entry for `flag`, run as its `hooks.json` command with a Claude Code payload."""
    hooks = json.loads((root / 'hooks' / 'hooks.json').read_text(encoding='utf-8'))['hooks']
    [entry] = [e for groups in hooks.values() for g in groups for e in g['hooks']
               if any('owner_acts_gate.py' in a for a in e.get('args', [])) and flag in e['args']]
    argv = [entry['command'], *(a.replace('${CLAUDE_PLUGIN_ROOT}', str(root)) for a in entry['args'])]
    dropped = {'CLAUDE_CONFIG_DIR', 'SESSION_WORKFLOW_GOVERNED_HOME', 'SESSION_WORKFLOW_OWNER_ACTS_GATE',
               'SESSION_WORKFLOW_OWNER_ACTS_GATE_DIR'}
    env = {k: v for k, v in os.environ.items() if k.upper() not in dropped}
    env.update(CLAUDE_PLUGIN_ROOT=str(root), CLAUDE_PLUGIN_DATA=str(data), CLAUDE_CONFIG_DIR=str(home),
               PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
    done = subprocess.run(argv, input=json.dumps(body), capture_output=True, text=True, encoding='utf-8', env=env,
                          check=False, timeout=120)  # a hang guard only; nothing here is judged on elapsed time
    assert done.returncode in (0, 2), (done.returncode, done.stdout, done.stderr)
    return done


def denied(done: subprocess.CompletedProcess) -> bool:
    if done.returncode == 2:
        return True
    lines = [line for line in done.stdout.splitlines() if line.strip()]
    if not lines:
        return False
    decision = json.loads(lines[-1]).get('hookSpecificOutput', {}).get('permissionDecision')
    return decision == 'deny'


def claude_code_turn(tmp_path: Path, sentence: str) -> subprocess.CompletedProcess:
    root = session_workflow_root()
    home, data, work = tmp_path / 'claude-home', tmp_path / 'plugin-data', tmp_path / 'work'
    for folder in (home, data, work):
        folder.mkdir()
    common = {'session_id': 'cc-session-0001', 'cwd': str(work), 'transcript_path': str(tmp_path / 't.jsonl')}
    prompt = claude_code_hook(root, '--prompt-submit', {**common, 'hook_event_name': 'UserPromptSubmit',
                                                         'prompt': sentence}, home, data)
    assert not denied(prompt), prompt.stdout
    return claude_code_hook(root, '--pre-tool-use', {
        **common, 'hook_event_name': 'PreToolUse', 'tool_name': 'Write', 'tool_use_id': 'toolu_1',
        'tool_input': {'file_path': str(home / 'CLAUDE.md'), 'content': 'x\n'}}, home, data)


def test_a_claude_code_payload_with_the_sentence_still_authorizes_the_write(tmp_path):
    done = claude_code_turn(tmp_path, AUTHORIZING)
    assert not denied(done), (done.stdout, done.stderr)


def test_a_claude_code_payload_without_the_sentence_is_still_denied(tmp_path):
    done = claude_code_turn(tmp_path, 'Run the tests.')
    assert denied(done), (done.stdout, done.stderr)
