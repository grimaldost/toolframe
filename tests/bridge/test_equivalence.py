"""The runner's answers and log lines match the first phase's runner, call for call.

The first phase's bridge folder is read from this repository's own history at its published commit, so no path names
it. Both runners run from copies of their bridge folders in a temporary folder, each with its own data folder, over
the same plugin roots and the same envelopes: the recorded opencode `execute.before` payloads and a generated set of
`plan`, `pre`, `post` and `prompt` envelopes (every ending kind, the prompt mark, the canary, a digest refusal, an
unknown version, test control and malformed envelopes). Their answers, their log lines and the payloads the entries
received must be equal apart from times, milliseconds and hooks digest values, and apart from the tools this phase's
type table adds to the known set (`ADDED_TOOLS`), which the plan answer lists, and apart from what the session events
added to every runner (`ADDED_KEYS`): the extension object's `route`, `prompt_origin`, `start_folder` and
`session_start_detail`, an ending's `context` and `continue`, and a prompt log line's `prompt_origin`. A log line's
ending `reason` that this phase keeps by its length and SHA-256, since it repeats the text the ending hands on, is
compared with the digest of the first phase's text (`hashed_reasons`).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.bridge import helpers
from tests.bridge.helpers import BRIDGE, REPO, envelope, prompt_event, shell_event

FIRST_PHASE = '75ae38a'
ROUND_PAYLOADS = REPO / 'probes' / 'payloads' / 'opencode-2.2.5'
FACT_PAYLOADS = REPO / 'probes' / 'payloads' / 'opencode-2.2.5-facts'
SHA = re.compile(r'\b[0-9a-f]{64}\b')
# Known since the file tools were typed: `patch`, offered in place of write and edit for gpt-like model ids, and
# `execute`, Code Mode's outer tool. Shell envelopes get the same answers either way.
ADDED_TOOLS = ('execute', 'patch')
NONCE = '0123456789abcdef0123'
# Added by the session events: the extension object's new fields, what an ending hands on, a prompt line's origin.
ADDED_KEYS = ('route', 'prompt_origin', 'start_folder', 'session_start_detail', 'call_outcomes', 'context', 'continue')


def first_phase_bridge(dest: Path) -> Path:
    """The bridge folder at the first phase's commit, written from git's objects; a failure without that history."""
    listed = subprocess.run(['git', '-C', str(REPO), 'ls-tree', '-r', '--name-only', FIRST_PHASE, 'toolframe/bridge'],
                            capture_output=True, text=True, check=False)
    if listed.returncode != 0 or not listed.stdout.strip():
        pytest.fail(f'the repository history does not hold {FIRST_PHASE}, the first phase\'s bridge, so the split '
                    'runner cannot be compared with it: fetch the full history (a shallow clone lacks it)',
                    pytrace=False)
    for rel in listed.stdout.splitlines():
        shown = subprocess.run(['git', '-C', str(REPO), 'show', f'{FIRST_PHASE}:{rel}'], capture_output=True,
                               check=True)
        target = dest / Path(rel).relative_to('toolframe/bridge')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(shown.stdout)
    return dest


def normalise(value, homes: list[str]):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key in ADDED_KEYS:
                continue
            if key in ('time', 'ms'):
                out[key] = None
            elif key in ('digest', 'listed_digest', 'hooks_digest'):
                out[key] = '<digest>'
            elif key == 'known_tools' and isinstance(item, list):
                out[key] = [name for name in item if name not in ADDED_TOOLS]
            else:
                out[key] = normalise(item, homes)
        return out
    if isinstance(value, list):
        return [normalise(item, homes) for item in value]
    if isinstance(value, str):
        for home in homes:
            for form in (home, home.replace('\\', '/'), home.replace('/', '\\')):
                value = value.replace(form, '<home>')
        return SHA.sub('<digest>', value)
    return value


def digest_of(text: str) -> dict:
    return {'length': len(text), 'sha256': hashlib.sha256(text.encode('utf-8')).hexdigest()}


def hashed_reasons(first: list[dict], split: list[dict]) -> None:
    """Where this phase's log line keeps an ending's `reason` by its length and SHA-256, check that form against the
    first phase's text, before `normalise` blanks every digest: the digest must be that text's, and the reason must
    repeat what the same ending hands on (its `context` or `continue`, kept in the same form), the only reason this
    phase hashes. The first phase's text is then put in that form, so the two lines still compare."""
    for line_first, line_split in zip(first, split):
        for ending_first, ending_split in zip(line_first.get('entries') or [], line_split.get('entries') or []):
            text = ending_first.get('reason') if isinstance(ending_first, dict) else None
            hashed = isinstance(ending_split, dict) and isinstance(ending_split.get('reason'), dict)
            if isinstance(text, str) and hashed:
                digest = digest_of(text)
                assert ending_split['reason'] == digest, (
                    f'the reason is kept as {ending_split["reason"]}, not as the digest of the first phase\'s '
                    f'{text!r}', ending_split)
                handed = [ending_split.get(key) for key in ('context', 'continue')]
                assert digest in handed, (f'the reason {text!r} is kept by its digest, but the ending hands on '
                                          'neither it as a context nor as a continuation', ending_split)
                ending_first['reason'] = digest


class Side:
    """One runner (a bridge folder copy) with its own data folder and options."""

    def __init__(self, folder: Path, bridge: Path, roots: list[Path], list_file: Path, options: dict) -> None:
        self.folder = folder
        self.bridge = bridge
        self.data = folder / 'data'
        self.work = folder / 'work'
        self.data.mkdir(parents=True)
        self.work.mkdir(parents=True)
        self.options_file = self.data / 'bridge-options.json'
        self.options_file.write_text(json.dumps({'plugin_roots': [str(r) for r in roots], 'data_folder': str(self.data),
                                                 'python': helpers.python(), 'allowed_list': str(list_file),
                                                 **options}), encoding='utf-8')

    def run(self, command: str, data: dict | str, env: dict) -> dict:
        text = data if isinstance(data, str) else json.dumps(data)
        done = subprocess.run([helpers.python(), '-I', str(self.bridge / 'runner.py'), command, '--options',
                               str(self.options_file)], input=text, capture_output=True, text=True,
                              encoding='utf-8', env=env, timeout=120)
        assert done.returncode == 0, (command, done.stdout, done.stderr)
        return json.loads(done.stdout)

    def received(self) -> dict:
        """The payloads each recording entry received, per entry, in order."""
        found = {}
        for path in sorted((self.data / 'plugins').glob('*/*.jsonl')):
            lines = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]
            found[path.relative_to(self.data).as_posix()] = [line['payload'] for line in lines]
        return found

    def log(self) -> list[dict]:
        path = self.data / 'bridge-log.jsonl'
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()] \
            if path.is_file() else []


def replay(tmp_path: Path, roots: list[Path], rows: list[dict], steps: list, **options) -> None:
    """Run `steps` (command, envelope maker, extra environment) through both runners and compare."""
    first = first_phase_bridge(tmp_path / 'first' / 'bridge')
    split = tmp_path / 'split' / 'bridge'
    shutil.copytree(BRIDGE, split, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    list_file = helpers.write_list(tmp_path / 'list' / 'opencode.toml', rows)
    sides = [Side(tmp_path / name, bridge, roots, list_file, options)
             for name, bridge in (('first', first), ('split', split))]
    homes = [str(tmp_path / 'first'), str(tmp_path / 'split')]
    answers: list[list] = [[], []]
    for command, make, extra in steps:
        env = {key: value for key, value in os.environ.items() if key != 'TOOLFRAME_CANARY_NONCE'}
        env.update(extra or {})
        for index, side in enumerate(sides):
            data = make(side.work) if callable(make) else make
            answers[index].append((command, normalise(side.run(command, data, env), homes)))
    assert answers[0] == answers[1]
    raw = [side.log() for side in sides]
    hashed_reasons(raw[0], raw[1])
    logs = [normalise(log, homes) for log in raw]
    assert len(logs[0]) == len(steps)
    assert logs[0] == logs[1]
    received = [normalise(side.received(), homes) for side in sides]
    assert received[0] == received[1]


def gate_root(folder: Path, name: str = 'demo') -> Path:
    """A plugin root whose entries end each way an entry can end, chosen by the variable each entry is named after."""
    standin = helpers.recording

    def chooser(script: str, **kwargs) -> dict:
        return standin(script, '--exit-from-env', 'EQ_' + script.upper(), **kwargs)

    hooks = {
        'PreToolUse': [{'matcher': 'Bash', 'hooks': [
            chooser('pre_code'),
            standin('pre_deny_json', '--stdout', json.dumps({'hookSpecificOutput': {
                'permissionDecision': 'deny', 'permissionDecisionReason': 'json deny'}}), '--exit-from-env',
                'EQ_SILENT'),
            standin('pre_text', '--stdout', 'plain text, not JSON'),
        ]}],
        'PostToolUse': [{'matcher': 'Bash', 'hooks': [chooser('post_code')]}],
        'UserPromptSubmit': [{'hooks': [chooser('prompt_code')]}],
        'SessionStart': [{'matcher': 'startup', 'hooks': [standin('start_hook')]}],
    }
    return helpers.make_plugin(folder, name, hooks)


def recorded_events() -> list[dict]:
    found = []
    for folder in (ROUND_PAYLOADS, FACT_PAYLOADS):
        for path in sorted(folder.glob('*.json')):
            data = json.loads(path.read_text(encoding='utf-8'))
            if data.get('hook_event') == 'execute.before':
                found.append(data['payload'])
    return found


def pre(event: dict, **kwargs):
    return lambda work: envelope(event, work, **kwargs)


def post(command: str, **kwargs):
    return lambda work: envelope(helpers.after_event(command, **kwargs), work)


def prompt(text: str, session: str = 'ses_root'):
    return lambda work: envelope(prompt_event(text, session=session), work)


def test_the_recorded_execute_before_payloads_get_the_same_answers_and_log_lines(tmp_path):
    root = gate_root(tmp_path / 'roots')
    events = recorded_events()
    assert events, 'no recorded execute.before payloads'
    steps = [('plan', lambda work: envelope(None, work), None)]
    steps += [('pre', pre(event), None) for event in events]
    replay(tmp_path, [root], helpers.rows_for(root), steps)


def generated_steps() -> list:
    def code(name: str, value: int) -> dict:
        return {'EQ_' + name.upper(): str(value)}

    steps = [('plan', lambda work: envelope(None, work), None),
             ('plan', lambda work: envelope(None, work, version='9.9.9'), None),
             ('plan', lambda work: envelope(None, work, version=None), None)]
    # Every ending of a PreToolUse entry: no opinion, deny by exit 2, a failure by another code, and the JSON deny.
    for value in (0, 2, 1, 3):
        steps.append(('pre', pre(shell_event(f'echo {value}', call=f'c{value}')), code('pre_code', value)))
    steps.append(('pre', pre(shell_event('echo silent', call='cs')), {'EQ_SILENT': '0', 'EQ_PRE_CODE': '0'}))
    # Unknown and untyped tools, a version with no table row, workdirs, a call with no readable command.
    steps += [('pre', pre(shell_event('ls', tool='read', call='r1')), None),
              ('pre', pre(shell_event('ls', tool='made_up', call='u1')), None),
              ('pre', pre(shell_event('ls', call='v1'), version='9.9.9'), None),
              ('pre', pre(shell_event('ls', call='w1', workdir='sub')), None),
              ('pre', pre({'tool': 'shell', 'sessionID': 'ses_root', 'id': 'n1', 'input': {}}), None),
              ('pre', pre({'tool': 'shell', 'sessionID': 'ses_root', 'id': 'n2', 'input': 'text'}), None)]
    # Malformed envelopes.
    steps += [('pre', lambda work: dict(envelope(shell_event('ls'), work), event='not an object'), None),
              ('pre', lambda work: envelope({'sessionID': 'ses_root', 'id': 'x'}, work), None),
              ('post', lambda work: dict(envelope(shell_event('ls'), work), event=None), None),
              ('prompt', lambda work: envelope({'sessionID': 'ses_root', 'messageID': 'm', 'prompt': 3}, work), None),
              ('prompt', lambda work: envelope(prompt_event('hi', session=''), work), None),
              ('pre', lambda work: envelope(shell_event('ls', session='..'), work, root='..'), None)]
    # The canary: the deny command and the allow command.
    nonce = {'TOOLFRAME_CANARY_NONCE': NONCE, 'EQ_PRE_CODE': '0'}
    steps += [('pre', pre(shell_event(f'echo probe > deny-{NONCE}.marker', call='k1')), nonce),
              ('pre', pre(shell_event(f'echo probe > allow-{NONCE}.marker', call='k2')), nonce)]
    # PostToolUse endings, a completed and an errored call.
    for value in (0, 1, 2):
        steps.append(('post', post(f'echo {value}', exit_code=value, call=f'p{value}'), code('post_code', value)))
    steps.append(('post', post('broken', exit_code=None, output='it broke', call='pe'), code('post_code', 0)))
    # The prompt mark: a failing prompt marks the session, a watched call is refused, a clean prompt clears it.
    steps += [('prompt', prompt('"first"'), code('prompt_code', 1)),
              ('pre', pre(shell_event('echo after', call='m1')), code('pre_code', 0)),
              ('prompt', prompt('second'), code('prompt_code', 0)),
              ('pre', pre(shell_event('echo cleared', call='m2')), code('pre_code', 0)),
              ('prompt', prompt('in a child', session='ses_child'), code('prompt_code', 2))]
    return steps


def test_a_generated_set_of_envelopes_gets_the_same_answers_and_log_lines(tmp_path):
    root = gate_root(tmp_path / 'roots')
    replay(tmp_path, [root], helpers.rows_for(root), generated_steps())


def test_the_same_envelopes_under_test_control_get_the_same_answers(tmp_path):
    root = gate_root(tmp_path / 'roots')
    replay(tmp_path, [root], helpers.rows_for(root), generated_steps(), test_control=True,
           test_default_timeout_s=5)


def test_a_digest_refusal_and_an_unlisted_plugin_get_the_same_answers(tmp_path):
    root = gate_root(tmp_path / 'roots')
    other = gate_root(tmp_path / 'roots', 'other')
    rows = [dict(row, hooks_digest='0' * 64) for row in helpers.rows_for(root)]
    replay(tmp_path, [root, other], rows, generated_steps())



JSON_ANSWERS = {
    'ask': {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'ask',
                                   'permissionDecisionReason': 'json ask'}},
    'block': {'decision': 'block', 'reason': 'json block'},
    'allow': {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'allow',
                                     'permissionDecisionReason': 'json allow'}},
}


@pytest.mark.parametrize('kind', sorted(JSON_ANSWERS))
def test_an_ask_a_block_and_a_json_allow_get_the_same_answers(tmp_path, kind):
    answer = json.dumps(JSON_ANSWERS[kind])
    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [helpers.recording(f'pre_{kind}', '--stdout', answer)]}],
             'PostToolUse': [{'matcher': 'Bash', 'hooks': [helpers.recording(f'post_{kind}', '--stdout', answer)]}]}
    root = helpers.make_plugin(tmp_path / 'roots', kind, hooks)
    steps = [('plan', lambda work: envelope(None, work), None),
             ('pre', pre(shell_event(f'echo {kind}', call='j1')), None),
             ('pre', pre(shell_event(f'echo {kind} 2', call='j2', workdir='sub')), None),
             ('post', post(f'echo {kind}', call='j1'), None)]
    replay(tmp_path, [root], helpers.rows_for(root), steps)


def test_a_timed_out_and_an_unstartable_entry_get_the_same_answers(tmp_path):
    # The slow entry records nothing: an entry stopped at its timeout may be stopped before or after it records,
    # by how fast its interpreter starts, so what it received is no evidence either way.
    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [helpers.standin('slow', '--sleep', '5'),
                                                          {'type': 'command', 'command': 'no-such-program-here',
                                                           'args': []},
                                                          {'type': 'command', 'command': 'no-args'}]}]}
    root = helpers.make_plugin(tmp_path / 'roots', 'slow', hooks)
    steps = [('plan', lambda work: envelope(None, work), None),
             ('pre', pre(shell_event('echo slow', call='t1')), None)]
    replay(tmp_path, [root], helpers.rows_for(root), steps, test_default_timeout_s=1)
