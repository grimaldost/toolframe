"""The typed bridge's opencode plugin (`toolframe/bridge/opencode/index.js`), run under Node with a stand-in of the
plugin context opencode hands a plugin, in front of the bridge's runner.

Two runners stand behind the plugin here. The committed bridge folder runs its own `runner.py`, with stand-in hook
scripts as the plugin roots' entries. A copy of the bridge folder runs a wrapper `runner.py` that records how it was
started and the envelope it read, and then either hands the call to the real runner (kept beside it as
`real_runner.py`) or answers as the test's control file says: a meeting with the other runners started at once, a
sleep, an exit code, any text on stdout. The wrapper is how the tests make the runner fail in each way the plugin must
refuse on.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import tomllib
from pathlib import Path

import pytest

from tests.bridge import helpers
from tests.processes import HANG_GUARD_S, process_gone

REPO = helpers.REPO
BRIDGE = helpers.BRIDGE
PLUGIN = BRIDGE / 'opencode' / 'index.js'
README = BRIDGE / 'opencode' / 'README.md'
ROUND_PAYLOADS = REPO / 'probes' / 'payloads' / 'opencode-2.2.5'
FACT_PAYLOADS = REPO / 'probes' / 'payloads' / 'opencode-2.2.5-facts'
TAG = '[toolframe bridge]'
ENVELOPE_KEYS = {'event', 'agent_folder', 'harness_version', 'harness_version_source', 'shell_inputs',
                 'root_session_id', 'root_lookup'}
LOG_KEYS = {'time', 'source', 'command', 'native_session_id', 'root_session_id', 'root_lookup', 'call_id', 'tool',
            'type', 'entries', 'decision', 'losses', 'refusals', 'test_options'}
NONE_ANSWER = {'decision': 'none', 'reasons': [], 'entries': [], 'refusals': []}

# Imports the plugin, hands its setup a stand-in context, then runs the spec's steps in order, each a call of one
# hook the plugin registered (or several calls at once), and prints what happened as one JSON object.
DRIVER = r'''
import { copyFileSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
const [plugin, input] = process.argv.slice(2);
const spec = JSON.parse(readFileSync(input, "utf8"));
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
let sessions = spec.sessions ?? {};
const getCalls = [];
const hooks = {};
const ctx = {
  location: { directory: spec.directory },
  options: spec.options,
  tool: { hook: async (name, fn) => { hooks[name] = fn; } },
  session: {
    hook: async (name, fn) => { hooks["session." + name] = fn; },
    get: async (arg) => {
      const id = arg?.sessionID;
      getCalls.push(id);
      const known = sessions[id];
      if (known === "throw") throw new Error(`no session ${id}`);
      if (known === "null") return null;
      if (known?.delay_ms) await sleep(known.delay_ms);
      return known?.parentID ? { id, parentID: known.parentID } : { id };
    },
  },
};
if (spec.version !== null) ctx.app = { name: "cli", version: spec.version, channel: "latest" };
const out = { id: null, hooks: [], setup_error: null, results: [], get_calls: getCalls, transforms: [],
  subscribed: 0, prompts: [], exports: [] };
// The rest of the context opencode 2.2.5 offers a plugin, given only when a spec asks for it: the shell hook, the
// bus subscription, the four content transforms and the session's prompt call.
if (spec.full) {
  ctx.shell = { hook: async (name, fn) => { hooks["shell." + name] = fn; } };
  ctx.event = { subscribe: (arg) => { out.subscribed += 1; return (async function* () {})(); } };
  for (const domain of ["skill", "command", "agent", "mcp"]) {
    ctx[domain] = { transform: async (fn) => { out.transforms.push(domain); await fn({ domain }); } };
  }
  ctx.session.prompt = async (arg) => { out.prompts.push(arg); return { ok: true }; };
}
const call = async (step) => {
  const started = Date.now();
  if (step.sessions) sessions = step.sessions;
  // A step may wait first, so that a file step in a parallel group lands while a hook call is under way.
  if (step.delay_ms) await sleep(step.delay_ms);
  // File steps, run between hook calls in the plugin's process: rename, copy, write and remove.
  if (step.rename || step.copy || step.write || step.remove) {
    if (step.rename) renameSync(step.rename[0], step.rename[1]);
    if (step.copy) copyFileSync(step.copy[0], step.copy[1]);
    if (step.write) writeFileSync(step.write[0], step.write[1]);
    if (step.remove) rmSync(step.remove, { recursive: true, force: true });
    return { thrown: false, message: null, ms: 0 };
  }
  const fn = hooks[step.hook];
  if (!fn) return { thrown: true, message: `no hook ${step.hook}`, ms: 0, registered: false };
  try {
    await fn(step.event);
    return { thrown: false, message: null, ms: Date.now() - started };
  } catch (error) {
    return { thrown: true, message: String(error?.message ?? error), ms: Date.now() - started };
  }
};
try {
  const module = await import(pathToFileURL(plugin).href);
  out.id = module.default.id;
  out.exports = Object.keys(module).sort();
  await module.default.setup(ctx);
  out.hooks = Object.keys(hooks);
  for (const step of spec.steps) {
    if (step.send_prompt) {
      await module.sendPrompt(...step.send_prompt);
      out.results.push({ thrown: false, message: null, ms: 0 });
      continue;
    }
    out.results.push(step.parallel ? await Promise.all(step.parallel.map(call)) : await call(step));
  }
} catch (error) {
  out.setup_error = String(error?.stack ?? error);
}
console.log(JSON.stringify(out));
process.exit(0);
'''

# The wrapper runner of a bridge copy (see the module docstring). Its control file is `<data>/fake-runner.json`, an
# object keyed by runner command; a command with no key goes to the real runner.
FAKE_RUNNER = r'''
import io, json, os, runpy, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
args = sys.argv[1:]
command = args[0]
options = json.loads(Path(args[2]).read_text(encoding='utf-8'))
data = Path(options['data_folder'])
control_file = data / 'fake-runner.json'
control = json.loads(control_file.read_text(encoding='utf-8')) if control_file.is_file() else {}
text = '' if command == 'status' else sys.stdin.buffer.read().decode('utf-8')


def note(**fields):
    # One file per process: appends of parallel processes to one file are not atomic on Windows.
    folder = data / 'fake-runner'
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / f'{os.getpid()}-{time.time_ns()}.jsonl', 'a', encoding='utf-8') as handle:
        handle.write(json.dumps({'command': command, 'pid': os.getpid(), 'time': time.time(), **fields}) + '\n')


note(event='start', orig_argv=sys.orig_argv, executable=sys.executable, isolated=sys.flags.isolated,
     cwd=os.getcwd(), envelope=text, options_file=args[2])
mode = control.get(command)
if mode is None:
    sys.stdin = io.TextIOWrapper(io.BytesIO(text.encode('utf-8')), encoding='utf-8')
    sys.argv = [str(HERE / 'real_runner.py'), *args]
    runpy.run_path(str(HERE / 'real_runner.py'), run_name='__main__')
else:
    if mode.get('meet'):
        # Each runner leaves its id in the meeting folder and waits until `count` runners have; one left alone
        # exits 1 when the hang guard expires.
        folder = Path(mode['meet'])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / str(os.getpid())).write_text('started', encoding='utf-8')
        deadline = time.monotonic() + mode['guard_s']
        while len(list(folder.iterdir())) < mode['count']:
            if time.monotonic() > deadline:
                note(event='met-no-one')
                sys.exit(1)
            time.sleep(0.02)
    if mode.get('child_marker'):
        code = ('import time, pathlib; time.sleep(%r); pathlib.Path(%r).write_text("woke")'
                % (mode['child_sleep'], mode['child_marker']))
        child = subprocess.Popen([sys.executable, '-I', '-c', code], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        note(event='child', child_pid=child.pid)
    time.sleep(mode.get('sleep', 0))
    # `check`: whether a file the test's next step writes already exists when the runner wakes.
    note(event='woke', saw=os.path.exists(mode['check']) if mode.get('check') else None)
    if 'answer' in mode:
        sys.stdout.write(json.dumps(mode['answer']) + '\n')
    else:
        sys.stdout.write(mode.get('stdout', ''))
    sys.stdout.flush()
    sys.exit(mode.get('exit', 0))
'''

# A stand-in gate shaped like the owner-acts rule: its prompt arm records the session's prompt (overwriting the one
# before), and its pre arm denies a command that starts with `act ` unless the recorded prompt names it. A prompt
# that starts with `slow:` is recorded after 1.2 s; one that starts with `fail:` is not recorded, and the arm exits 1.
GATE = r'''
import hashlib, json, os, sys, time
from pathlib import Path

payload = json.loads(sys.stdin.read())
data = Path(os.environ['CLAUDE_PLUGIN_DATA'])
data.mkdir(parents=True, exist_ok=True)
store = data / ('prompt-' + hashlib.sha256(str(payload.get('session_id')).encode()).hexdigest())
if payload['hook_event_name'] == 'UserPromptSubmit':
    if payload['prompt'].startswith('slow:'):
        time.sleep(1.2)
    if payload['prompt'].startswith('fail:'):
        sys.exit(1)
    store.write_text(payload['prompt'], encoding='utf-8')
    sys.exit(0)
command = ((payload.get('tool_profile') or {}).get('input') or {}).get('command') or ''
said = store.read_text(encoding='utf-8') if store.is_file() else ''
if command.startswith('act ') and command not in said:
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                             'permissionDecisionReason': 'gate: the act was not named'}}))
sys.exit(0)
'''


# ---- running the plugin


def node() -> str:
    found = shutil.which('node')
    if not found:
        pytest.fail('node is not on PATH: the plugin is run under Node to test it outside opencode')
    return found


def node_env(shell: str | None = None) -> dict:
    env = {key: value for key, value in os.environ.items() if key.upper() != 'SHELL'}
    if shell is not None:
        env['SHELL'] = shell
    return env


def run_plugin(folder: Path, steps: list, *, options: dict, directory: Path, version: str | None = '2.2.5',
               sessions: dict | None = None, plugin: Path = PLUGIN, shell: str | None = None,
               timeout: float = 300, full: bool = False) -> dict:
    folder.mkdir(parents=True, exist_ok=True)
    driver = folder / 'driver.mjs'
    driver.write_text(DRIVER, encoding='utf-8')
    spec = folder / f'spec-{time.monotonic_ns()}.json'
    spec.write_text(json.dumps({'options': options, 'directory': str(directory), 'version': version,
                                'sessions': sessions or {}, 'steps': steps, 'full': full}), encoding='utf-8')
    done = subprocess.run([node(), str(driver), str(plugin), str(spec)], capture_output=True, text=True,
                          encoding='utf-8', timeout=timeout, env=node_env(shell), check=False)
    assert done.returncode == 0, (done.stdout, done.stderr)
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert out['setup_error'] is None, out['setup_error']
    return out


def before(event: dict) -> dict:
    return {'hook': 'execute.before', 'event': event}


def after(event: dict) -> dict:
    return {'hook': 'execute.after', 'event': event}


def prompt(event: dict, **extra) -> dict:
    return {'hook': 'session.prompt', 'event': event, **extra}


def read_lines(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


def mark_file(data: Path, session: str) -> Path:
    return data / 'prompt-marks' / re.sub(r'[^A-Za-z0-9_.-]', '_', session)


# ---- the bridges under test


class Home:
    """A plugin home: plugin roots, a list, a data folder and an agent folder, and the plugin's options for them, as a
    session the launcher did not start has them (`helpers.off_launcher`)."""

    def __init__(self, folder: Path, roots: list[Path], rows: list[dict], **test_options) -> None:
        self.folder = folder
        self.data = folder / 'data'
        self.work = folder / 'work'
        self.work.mkdir(parents=True, exist_ok=True)
        self.list = helpers.write_list(folder / 'list' / 'opencode.toml', rows)
        self.options = {'plugin_roots': [str(r) for r in roots], 'data_folder': str(self.data),
                        'python': helpers.python(), 'allowed_list': str(self.list),
                        **helpers.off_launcher(test_options)}

    @property
    def options_file(self) -> Path:
        return self.data / 'bridge-options.json'

    def log(self) -> list[dict]:
        return read_lines(self.data / 'bridge-log.jsonl')

    def runner_lines(self, command: str) -> list[dict]:
        return [line for line in self.log() if line['source'] == 'runner' and line['command'] == command]

    def plugin_lines(self, command: str) -> list[dict]:
        return [line for line in self.log() if line['source'] == 'plugin' and line['command'] == command]

    def recorded(self, plugin: str, script: str) -> list[dict]:
        return read_lines(self.data / 'plugins' / plugin / f'{script}.jsonl')

    def mark(self, session: str) -> Path:
        return mark_file(self.data, session)

    def run(self, steps: list, **kwargs) -> dict:
        kwargs.setdefault('directory', self.work)
        return run_plugin(self.folder / 'node', steps, options=self.options, **kwargs)


def copy_bridge(folder: Path) -> Path:
    """A copy of the bridge folder whose runner is the recording wrapper; returns the copy's plugin file."""
    copy = folder / 'bridge'
    shutil.copytree(BRIDGE, copy, ignore=shutil.ignore_patterns('__pycache__'))
    (copy / 'runner.py').rename(copy / 'real_runner.py')
    (copy / 'runner.py').write_text(FAKE_RUNNER, encoding='utf-8')
    return copy / 'opencode' / 'index.js'


def copy_real_bridge(folder: Path) -> Path:
    """A copy of the bridge folder with its own runner, so a test may change its type table; returns its plugin."""
    copy = folder / 'bridge'
    shutil.copytree(BRIDGE, copy, ignore=shutil.ignore_patterns('__pycache__'))
    return copy / 'opencode' / 'index.js'


class FakeHome(Home):
    """A home whose plugin is a bridge copy with the recording wrapper as its runner."""

    def __init__(self, folder: Path, roots: list[Path], rows: list[dict], **test_options) -> None:
        super().__init__(folder, roots, rows, **test_options)
        self.plugin = copy_bridge(folder)
        self.data.mkdir(parents=True, exist_ok=True)

    def control(self, **modes) -> None:
        (self.data / 'fake-runner.json').write_text(json.dumps(modes), encoding='utf-8')

    def notes(self) -> list[dict]:
        folder = self.data / 'fake-runner'
        found = [line for path in sorted(folder.glob('*.jsonl')) for line in read_lines(path)] \
            if folder.is_dir() else []
        return sorted(found, key=lambda line: line['time'])

    def starts(self, command: str | None = None) -> list[dict]:
        lines = [line for line in self.notes() if line['event'] == 'start']
        return [line for line in lines if command is None or line['command'] == command]

    def envelopes(self, command: str) -> list[dict]:
        return [json.loads(line['envelope']) for line in self.starts(command)]

    def run(self, steps: list, **kwargs) -> dict:
        kwargs.setdefault('plugin', self.plugin)
        return super().run(steps, **kwargs)


def shell_plugin(folder: Path, *, pre: dict | None = None, post: dict | None = None,
                 prompt_entry: dict | None = None, name: str = 'demo') -> tuple[Path, list[dict]]:
    """A plugin root whose listed entries are recording stand-ins, and its rows."""
    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [pre or helpers.recording('gate_pre')]}]}
    if post is not None:
        hooks['PostToolUse'] = [{'matcher': 'Bash', 'hooks': [post]}]
    if prompt_entry is not None:
        hooks['UserPromptSubmit'] = [{'hooks': [prompt_entry]}]
    root = helpers.make_plugin(folder / 'roots', name, hooks)
    return root, helpers.rows_for(root)


def gate_plugin(folder: Path, timeout: float | None = 2) -> tuple[Path, list[dict]]:
    """A plugin root holding the stand-in gate as its PreToolUse and UserPromptSubmit entries, and its rows; with
    `timeout` None the entry names none, and the option `test_default_timeout_s` sets it."""
    # A 2 s timeout, so the plugin waits 7 s for the runner's prompt.
    entry = {'type': 'command', 'command': helpers.python(), 'args': ['-I', '${CLAUDE_PLUGIN_ROOT}/hooks/gate.py']}
    if timeout is not None:
        entry['timeout'] = timeout
    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [entry]}], 'UserPromptSubmit': [{'hooks': [entry]}]}
    root = helpers.make_plugin(folder / 'roots', 'gate', hooks)
    (root / 'hooks' / 'gate.py').write_text(GATE, encoding='utf-8')
    return root, helpers.rows_for(root)


@pytest.fixture
def home(tmp_path) -> Home:
    root, rows = shell_plugin(tmp_path, post=helpers.recording('gate_post'),
                              prompt_entry=helpers.recording('gate_prompt'))
    return Home(tmp_path / 'home', [root], rows)


@pytest.fixture
def fake(tmp_path) -> FakeHome:
    root, rows = shell_plugin(tmp_path, pre=helpers.recording('gate_pre', timeout=1),
                              post=helpers.recording('gate_post', timeout=2),
                              prompt_entry=helpers.recording('gate_prompt', timeout=3))
    return FakeHome(tmp_path / 'home', [root], rows)


def recorded_events() -> list[tuple[str, dict]]:
    """Every recorded `execute.before` event: the probe round's command payloads and the recorded facts' ones."""
    found = []
    for path in sorted(ROUND_PAYLOADS.glob('*.json')):
        data = json.loads(path.read_text(encoding='utf-8'))
        if data.get('hook_event') == 'execute.before':
            found.append((f'round/{path.stem}', data['payload']))
    for path in sorted(FACT_PAYLOADS.glob('*.json')):
        data = json.loads(path.read_text(encoding='utf-8'))
        if data.get('hook_event') == 'execute.before':
            found.append((f'facts/{path.stem}', data['payload']))
    return found


# The recorded events' sessions: a subagent's session has the main session as its parent.
RECORDED_SESSIONS = {'<subagent-session-id>': {'parentID': '<session-id>'}}


def table_known() -> list[str]:
    table = tomllib.loads((BRIDGE / 'tables' / 'opencode.toml').read_text(encoding='utf-8'))
    (row,) = [row for row in table['version'] if row['opencode'] == '2.2.5']
    return list(row['known'])


def plan_answer(entries: list[dict], *, unfilled: list[str] | None = None, known: list[str] | None = None) -> dict:
    watched = sorted({name for entry in entries for name in entry['types']})
    return {'ok': True, 'harness_version': '2.2.5', 'entries': entries, 'watched_types': watched,
            'known_tools': table_known() if known is None else known,
            'unfilled_watched_types': unfilled or [], 'losses': [], 'refusals': [], 'test_options': {}}


def shell_call(command: str = 'echo hi', *, session: str = 'ses_root', call: str = 'call_1', tool: str = 'shell',
               **kwargs) -> dict:
    return helpers.shell_event(command, session=session, call=call, tool=tool, **kwargs)


# ---- the plugin's form


def test_the_plugin_is_a_promise_form_plugin_that_registers_its_three_hooks(home):
    out = home.run([])
    assert out['id'] == 'toolframe-bridge'
    # The three hooks that carry the entries; the session's context and idle hooks run none yet.
    assert sorted(out['hooks']) == ['execute.after', 'execute.before', 'session.context',
                                    'session.experimental.idle', 'session.prompt']


def test_setup_runs_plan_once_and_writes_the_options_file_with_the_plugin_s_options(fake):
    fake.run([before(shell_call(call='c1')), before(shell_call(call='c2'))])
    assert [line['command'] for line in fake.starts()] == ['plan', 'pre', 'pre']
    assert json.loads(fake.options_file.read_text(encoding='utf-8')) == fake.options
    (plan,) = fake.envelopes('plan')
    assert plan['event'] is None and plan['root_session_id'] is None
    assert set(plan) == ENVELOPE_KEYS


# ---- how the runner is started


def test_the_runner_is_started_by_the_interpreter_option_with_I_in_the_bridge_folder(fake):
    fake.run([before(shell_call())])
    starts = fake.starts()
    assert [line['command'] for line in starts] == ['plan', 'pre']
    copy = fake.plugin.parent.parent
    for line in starts:
        assert line['isolated'] == 1
        assert Path(line['executable']) == Path(helpers.python())
        argv = line['orig_argv']
        assert argv[1:3] == ['-I', '-B']
        assert Path(argv[3]) == copy / 'runner.py'
        assert argv[4:] == [line['command'], '--options', str(fake.options_file)]
        # The runner's own working folder is the bridge folder, never the agent's folder.
        assert Path(line['cwd']) == copy
        assert Path(line['cwd']) != fake.work


def a_root_prompt() -> dict:
    """A root session's prompt step, given last: after a failed setup it returns without a throw (see below)."""
    return prompt(helpers.prompt_event('hello', session='ses_root', message='m_setup'))


def assert_every_tool_call_throws_and_the_prompt_returns(out: dict, home: Home, steps: int) -> None:
    """After a failed setup, every tool call throws with the bridge's tag, and the root session's prompt, the last
    step, returns without a throw, starts no runner and writes no mark. opencode 2.2.5 answers a prompt hook that
    throws with an HTTP 500 before any model request, so a throw there would leave no tool call to refuse and the
    refusal's reason would reach no one."""
    assert len(out['results']) == steps
    *calls, prompted = out['results']
    for result in calls:
        assert result['thrown'] is True and result['message'].startswith(TAG), result
    assert prompted['thrown'] is False, prompted
    assert home.runner_lines('prompt') == []
    if isinstance(home, FakeHome):
        assert home.starts('prompt') == []
    assert not (home.data / 'prompt-marks').exists()


def test_a_relative_interpreter_option_makes_every_call_throw(fake):
    fake.options['python'] = 'python'
    out = fake.run([before(shell_call()), before(shell_call(tool='read')), a_root_prompt()])
    assert fake.starts() == []
    assert_every_tool_call_throws_and_the_prompt_returns(out, fake, 3)


def test_parallel_calls_each_start_their_own_runner_at_the_same_time(fake):
    # Each runner answers only once all three have started; run one after another, the first would wait out its
    # hang guard and exit 1, and its call would throw. The entry's 90 s timeout keeps the plugin's own timeout
    # past that guard.
    entries = [{'entry': 'demo/gate_pre-pre', 'event': 'PreToolUse', 'types': ['shell'], 'timeout_s': 90}]
    fake.control(plan={'answer': plan_answer(entries)},
                 pre={'meet': str(fake.folder / 'meeting'), 'count': 3, 'guard_s': HANG_GUARD_S,
                      'answer': NONE_ANSWER})
    out = fake.run([{'parallel': [before(shell_call(call='c1')), before(shell_call(call='c2')),
                                  before(shell_call(call='c3'))]}])
    assert [r['thrown'] for r in out['results'][0]] == [False, False, False], out['results']
    assert [line for line in fake.notes() if line['event'] == 'met-no-one'] == []
    pres = fake.starts('pre')
    assert len(pres) == 3
    assert len({line['pid'] for line in pres}) == 3
    assert len(fake.starts('plan')) == 1


# ---- the envelope


NO_CALL = object()


def expected_envelope(event: dict, home: Home, *, root: str, lookup: str, env_shell: str = '',
                      call_seq: object = NO_CALL) -> dict:
    """The runner's envelope: a tool call's also carries `call_seq`, the plugin's number of the call, kept by its
    `execute.before` and taken by its `execute.after`, null when none was kept; a prompt's carries none."""
    found = {'event': event, 'agent_folder': str(home.work), 'harness_version': '2.2.5',
             'harness_version_source': 'ctx.app.version',
             'shell_inputs': {'config_shell': None, 'env_shell': env_shell,
                              'source': ENVELOPE_SHELL_SOURCE}, 'root_session_id': root, 'root_lookup': lookup}
    if call_seq is not NO_CALL:
        found['call_seq'] = call_seq
    return found


ENVELOPE_SHELL_SOURCE = ('config_shell: not readable by a plugin, whose context has no config domain; '
                         'env_shell: process.env.SHELL in the plugin process, the empty string when unset')


def test_every_recorded_execute_before_payload_reaches_the_runner_in_the_envelope_the_runner_reads(fake):
    events = recorded_events()
    assert len([name for name, _ in events if name.startswith('round/')]) == 20
    assert len([name for name, _ in events if name.startswith('facts/')]) == 3
    fake.control(pre={'answer': NONE_ANSWER})
    out = fake.run([before(event) for _, event in events], sessions=RECORDED_SESSIONS)
    assert [r['thrown'] for r in out['results']] == [False] * len(events)
    envelopes = fake.envelopes('pre')
    assert len(envelopes) == len(events)
    for number, ((name, event), envelope) in enumerate(zip(events, envelopes), start=1):
        child = event['sessionID'] == '<subagent-session-id>'
        expected = expected_envelope(event, fake, root='<session-id>' if child else event['sessionID'],
                                     lookup='ok' if child else 'not-needed', call_seq=number)
        assert envelope == expected, name


def test_every_recorded_payload_reaches_an_entry_through_the_committed_runner_as_its_event(home):
    events = recorded_events()
    out = home.run([before(event) for _, event in events], sessions=RECORDED_SESSIONS)
    assert [r['thrown'] for r in out['results']] == [False] * len(events)
    seen = home.recorded('demo', 'gate_pre')
    assert len(seen) == len(events)
    for (name, event), line in zip(events, seen):
        payload = line['payload']
        assert (payload['tool_name'], payload['tool_input'], payload['tool_use_id']) == \
            (event['tool'], event['input'], event['id']), name
        child = event['sessionID'] == '<subagent-session-id>'
        assert payload['session_id'] == ('<session-id>' if child else event['sessionID'])
        assert payload['toolframe']['native_session_id'] == event['sessionID']
        assert payload['toolframe']['root_lookup'] == 'ok'
        assert payload['toolframe']['agent_folder'] == str(home.work)
        assert payload['tool_profile'] == {'name': 'shell', 'input': {'command': event['input']['command']}}
        # Entries run in the agent's folder, which the runner sets.
        assert Path(line['cwd']) == home.work


def test_shell_inputs_carry_shell_as_read_and_null_for_the_unreadable_config_key(fake):
    fake.control(pre={'answer': NONE_ANSWER})
    fake.run([before(shell_call())], shell='/usr/bin/bash')
    (envelope,) = fake.envelopes('pre')
    assert envelope['shell_inputs']['config_shell'] is None
    assert envelope['shell_inputs']['env_shell'] == '/usr/bin/bash'


def test_a_version_the_context_does_not_give_is_null_with_its_source_named(fake):
    fake.control(pre={'answer': NONE_ANSWER})
    fake.run([before(shell_call())], version=None)
    (plan,) = fake.envelopes('plan')
    assert plan['harness_version'] is None
    assert isinstance(plan['harness_version_source'], str) and plan['harness_version_source']
    assert plan['harness_version_source'] != 'ctx.app.version'


# ---- the decision


def test_a_deny_throws_with_the_runner_s_reasons(tmp_path):
    first = helpers.standin('first_rule', '--exit', '2', '--stderr', 'first says no')
    second = helpers.standin('second_rule', '--stdout', json.dumps(
        {'hookSpecificOutput': {'permissionDecision': 'deny', 'permissionDecisionReason': 'second says no'}}))
    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [first, second]}]}
    root = helpers.make_plugin(tmp_path / 'roots', 'demo', hooks)
    home = Home(tmp_path / 'home', [root], helpers.rows_for(root))
    (result,) = home.run([before(shell_call('pip install requests'))])['results']
    assert result['thrown'] is True
    assert 'first says no' in result['message'] and 'second says no' in result['message']
    (line,) = home.runner_lines('pre')
    assert line['decision'] == 'deny'
    for reason in ('first says no', 'second says no'):
        assert reason in result['message']


def test_a_none_decision_lets_the_call_through(home):
    (result,) = home.run([before(shell_call())])['results']
    assert result['thrown'] is False
    assert len(home.runner_lines('pre')) == 1


@pytest.mark.parametrize('mode', [
    {'exit': 1, 'answer': NONE_ANSWER},
    {'exit': 3, 'stdout': ''},
    {'stdout': ''},
    {'stdout': 'not json\n'},
    {'stdout': json.dumps(NONE_ANSWER) + '\n' + json.dumps(NONE_ANSWER) + '\n'},
    {'answer': [NONE_ANSWER]},
    {'answer': None},
    {'answer': {'decision': 'allow', 'reasons': []}},
    {'answer': {'reasons': []}},
    {'answer': {'decision': 'deny', 'reasons': 'no list'}},
    {'answer': {'decision': 'none', 'reasons': 'no list'}},
], ids=['exit-1', 'exit-3-empty', 'empty', 'not-json', 'two-objects', 'array', 'null', 'allow', 'no-decision',
        'deny-reasons-not-a-list', 'none-reasons-not-a-list'])
def test_every_runner_failure_kind_throws_with_the_bridge_tag(fake, mode):
    fake.control(pre=mode)
    (result,) = fake.run([before(shell_call())])['results']
    assert result['thrown'] is True
    assert result['message'].startswith(TAG), result['message']


def test_a_runner_that_does_not_start_at_setup_makes_every_call_throw(fake):
    fake.options['python'] = str(fake.folder / 'absent' / 'python.exe')
    out = fake.run([before(shell_call()), before({'tool': 'read', 'sessionID': 'ses_root', 'id': 'c2'}),
                    a_root_prompt()])
    assert_every_tool_call_throws_and_the_prompt_returns(out, fake, 3)
    assert fake.starts() == []


def test_a_runner_that_does_not_start_for_a_call_throws_with_the_bridge_tag(fake):
    # After setup, only runner.py is moved away (the type table stays in place), so the files the plan was built
    # from are unchanged, the call reaches the spawn, and the runner does not start.
    runner = fake.plugin.parent.parent / 'runner.py'
    out = fake.run([{'rename': [str(runner), str(runner.with_name('runner-moved.py'))]}, before(shell_call())])
    (result,) = out['results'][1:]
    assert result['thrown'] is True and result['message'].startswith(TAG), result['message']
    assert "the runner's pre exited" in result['message'], result['message']
    assert 'runner.py' in result['message'], result['message']
    assert 'changed after the plugin set up' not in result['message'], result['message']
    assert fake.starts('pre') == []


def test_a_bridge_folder_moved_after_setup_refuses_the_call_before_any_spawn(fake):
    # Moving the whole bridge folder moves the type table the plan was built from, so the call is refused as a
    # changed file and no runner is started.
    copy = fake.plugin.parent.parent
    moved = fake.folder / 'moved-bridge'
    out = fake.run([{'rename': [str(copy), str(moved)]}, before(shell_call())])
    (result,) = out['results'][1:]
    assert result['thrown'] is True and result['message'].startswith(TAG), result['message']
    assert 'changed after the plugin set up' in result['message'], result['message']
    assert fake.starts('pre') == []


def test_a_deny_with_no_reason_still_throws_with_the_bridge_tag(fake):
    fake.control(pre={'answer': {'decision': 'deny', 'reasons': [], 'entries': [], 'refusals': []}})
    (result,) = fake.run([before(shell_call())])['results']
    assert result['thrown'] is True and result['message'].startswith(TAG)


def test_a_runner_past_the_plugin_s_timeout_is_killed_with_its_tree_and_the_call_throws(fake):
    # The plan's PreToolUse entry for shell has timeout_s 1 and the test margin is 4 s, so the plugin's timeout is
    # 5000 ms, which its refusal names. The plan answers at once (the margin bounds it too). The runner and its child
    # each sleep 20 s and only then leave their trace (the runner's `woke` note, the child's marker); once both have
    # ended, neither trace exists.
    marker = fake.folder / 'child-woke.txt'
    entries = [{'entry': 'demo/gate_pre-pre', 'event': 'PreToolUse', 'types': ['shell'], 'timeout_s': 1}]
    fake.options['test_margin_s'] = 4
    fake.control(plan={'answer': plan_answer(entries)},
                 pre={'sleep': 20, 'child_marker': str(marker), 'child_sleep': 20, 'answer': NONE_ANSWER})
    (result,) = fake.run([before(shell_call())])['results']
    assert result['thrown'] is True and result['message'].startswith(TAG)
    assert "the runner's pre did not answer within 5000 ms (the plugin's timeout)" in result['message'], \
        result['message']
    (runner,) = fake.starts('pre')
    (child,) = [line for line in fake.notes() if line['event'] == 'child']
    for what, pid in (('the runner', runner['pid']), ("the runner's child", child['child_pid'])):
        assert process_gone(pid), f'{what} (pid {pid}) still ran {HANG_GUARD_S:g} s after the call threw'
    assert not marker.exists(), "the runner's child was not killed"
    woke = [line for line in fake.notes() if line['event'] == 'woke' and line['command'] == 'pre']
    assert woke == [], 'the runner was not killed'


def test_the_plugin_s_timeout_is_the_largest_entry_timeout_of_the_call_plus_5_s(fake):
    entries = [{'entry': 'demo/a-pre', 'event': 'PreToolUse', 'types': ['shell'], 'timeout_s': 0.5},
               {'entry': 'demo/b-pre', 'event': 'PreToolUse', 'types': ['shell'], 'timeout_s': 2},
               {'entry': 'demo/c-post', 'event': 'PostToolUse', 'types': ['shell'], 'timeout_s': 30}]
    # The margin is injected at 5 s, the test option a test home uses where a test needs a short deadline. The
    # runner never answers in time (it sleeps 60 s), so the plugin stops it, and its refusal names the timeout it
    # computed: the largest PreToolUse timeout for shell (2 s) plus the margin, not 0.5 + 5, 5 or 30 + 5. The
    # verdict is the refusal's text, not how much time the runner had left.
    fake.options['test_margin_s'] = 5
    fake.control(plan={'answer': plan_answer(entries)}, pre={'sleep': 60, 'answer': NONE_ANSWER})
    (result,) = fake.run([before(shell_call())])['results']
    assert result['thrown'] is True, result
    assert "the runner's pre did not answer within 7000 ms (the plugin's timeout)" in result['message'], \
        result['message']
    assert [n for n in fake.notes() if n['event'] == 'woke' and n['command'] == 'pre'] == [], 'the runner was not stopped'


MARGIN_PROBE = r'''
import { pathToFileURL } from "node:url";
const module = await import(pathToFileURL(process.argv[2]).href);
console.log(JSON.stringify({
  margin: module.MARGIN_S,
  none: module.marginOf({}),
  absent: module.marginOf(undefined),
  injected: module.marginOf({ test_margin_s: 2 }),
  zero: module.marginOf({ test_margin_s: 0 }),
  negative: module.marginOf({ test_margin_s: -1 }),
  text: module.marginOf({ test_margin_s: "2" }),
}));
'''


def test_the_plugin_s_margin_is_30_s_unless_a_test_home_injects_a_positive_one(tmp_path):
    probe = tmp_path / 'margin.mjs'
    probe.write_text(MARGIN_PROBE, encoding='utf-8')
    done = subprocess.run([node(), str(probe), str(BRIDGE / 'opencode' / 'lib' / 'runner_call.js')],
                          capture_output=True, text=True, encoding='utf-8', timeout=120, check=False)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {'margin': 30, 'none': 30, 'absent': 30, 'injected': 2, 'zero': 30,
                                       'negative': 30, 'text': 30}


def test_a_call_whose_event_names_no_tool_throws(fake):
    out = fake.run([before({'sessionID': 'ses_root', 'id': 'c'}), before({'tool': '', 'sessionID': 'ses_root'})])
    for result in out['results']:
        assert result['thrown'] is True and result['message'].startswith(TAG)


def test_a_call_whose_root_id_names_no_mark_throws(home):
    (result,) = home.run([before(shell_call(session='..'))])['results']
    assert result['thrown'] is True and TAG in result['message']


# ---- typing by the plan's table


def test_a_known_tool_with_no_watched_type_spawns_nothing(fake):
    out = fake.run([before({'tool': 'read', 'sessionID': 'ses_root', 'id': 'c1', 'input': {'filePath': 'x'}}),
                    after({'tool': 'read', 'sessionID': 'ses_root', 'id': 'c1', 'input': {'filePath': 'x'},
                           'status': 'completed'})])
    assert [r['thrown'] for r in out['results']] == [False, False]
    assert [line['command'] for line in fake.starts()] == ['plan']
    assert fake.log() and all(line['command'] == 'plan' for line in fake.log())


def test_an_unknown_tool_passes_and_is_logged(home):
    event = {'tool': 'my_plugin_tool', 'sessionID': 'ses_root', 'id': 'call_u', 'messageID': 'm', 'input': {}}
    (result,) = home.run([before(event)])['results']
    assert result['thrown'] is False
    (line,) = home.plugin_lines('unknown-tool')
    assert set(line) == LOG_KEYS
    assert (line['tool'], line['call_id'], line['native_session_id']) == ('my_plugin_tool', 'call_u', 'ses_root')
    assert line['type'] is None and line['decision'] is None and line['test_options'] == {'test_no_launcher': True}
    assert home.runner_lines('pre') == []


def test_an_unknown_tool_is_refused_when_the_plan_says_no_known_tool_fills_a_watched_type(fake):
    entries = [{'entry': 'demo/a-pre', 'event': 'PreToolUse', 'types': ['shell'], 'timeout_s': 1}]
    fake.control(plan={'answer': plan_answer(entries, unfilled=['shell'])})
    event = {'tool': 'my_plugin_tool', 'sessionID': 'ses_root', 'id': 'call_u', 'input': {}}
    (result,) = fake.run([before(event)])['results']
    assert result['thrown'] is True and result['message'].startswith(TAG)
    assert 'shell' in result['message']


def test_a_version_with_no_table_row_refuses_every_call_of_a_watched_type(home):
    out = home.run([before(shell_call()), before({'tool': 'read', 'sessionID': 'ses_root', 'id': 'c2'})],
                   version='9.9.9')
    for result in out['results']:
        assert result['thrown'] is True and result['message'].startswith(TAG)
    assert home.runner_lines('pre') == []


def test_a_table_that_disagrees_with_the_plan_s_known_tools_makes_every_call_throw(fake):
    entries = [{'entry': 'demo/a-pre', 'event': 'PreToolUse', 'types': ['shell'], 'timeout_s': 1}]
    fake.control(plan={'answer': plan_answer(entries, known=['read', 'shell', 'something_else'])})
    out = fake.run([before(shell_call()), before({'tool': 'read', 'sessionID': 'ses_root', 'id': 'c2'}),
                    a_root_prompt()])
    assert_every_tool_call_throws_and_the_prompt_returns(out, fake, 3)
    assert fake.starts('pre') == [] and fake.starts('prompt') == []


def test_a_plan_whose_known_tools_are_a_strict_subset_of_the_table_row_types_shell_by_the_row(fake):
    entries = [{'entry': 'demo/gate_pre-pre', 'event': 'PreToolUse', 'types': ['shell'], 'timeout_s': 1}]
    known = ['read', 'shell']
    assert set(known) < set(table_known())
    fake.control(plan={'answer': plan_answer(entries, known=known)}, pre={'answer': NONE_ANSWER})
    edit = {'tool': 'edit', 'sessionID': 'ses_root', 'id': 'c2', 'input': {}}
    out = fake.run([before(shell_call()), before(edit)])
    assert [r['thrown'] for r in out['results']] == [False, False], out['results']
    (envelope,) = fake.envelopes('pre')
    assert envelope['event']['tool'] == 'shell'
    # A tool of the row that the plan does not list is not known: it passes as an unknown tool and is logged.
    (line,) = fake.plugin_lines('unknown-tool')
    assert line['tool'] == 'edit'


def test_a_plan_listing_a_known_tool_the_table_row_lacks_makes_every_call_throw(fake):
    entries = [{'entry': 'demo/gate_pre-pre', 'event': 'PreToolUse', 'types': ['shell'], 'timeout_s': 1}]
    fake.control(plan={'answer': plan_answer(entries, known=['shell', 'not_in_the_row'])})
    out = fake.run([before(shell_call()), before({'tool': 'not_in_the_row', 'sessionID': 'ses_root', 'id': 'c2'}),
                    a_root_prompt()])
    assert_every_tool_call_throws_and_the_prompt_returns(out, fake, 3)
    assert fake.starts('pre') == [] and fake.starts('prompt') == []


@pytest.mark.parametrize('table', ['absent', 'not-toml'])
def test_a_type_table_the_plugin_cannot_read_makes_every_call_throw(fake, table):
    entries = [{'entry': 'demo/gate_pre-pre', 'event': 'PreToolUse', 'types': ['shell'], 'timeout_s': 1}]
    fake.control(plan={'answer': plan_answer(entries)})
    path = fake.plugin.parent.parent / 'tables' / 'opencode.toml'
    if table == 'absent':
        path.unlink()
    else:
        path.write_text('schema = = 1\n', encoding='utf-8')
    out = fake.run([before(shell_call()), before({'tool': 'read', 'sessionID': 'ses_root', 'id': 'c2'}),
                    a_root_prompt()])
    assert_every_tool_call_throws_and_the_prompt_returns(out, fake, 3)
    assert fake.starts('pre') == [] and fake.starts('prompt') == []


# ---- a failed plan


@pytest.mark.parametrize('mode', [
    {'answer': {'ok': False, 'error': 'the list cannot be read', 'entries': [], 'watched_types': [],
                'known_tools': [], 'unfilled_watched_types': [], 'losses': [], 'refusals': [],
                'test_options': {}}},
    {'exit': 1, 'stdout': ''},
    {'stdout': 'not json'},
    {'answer': {'ok': True}},
    {'sleep': 8, 'answer': {'ok': True}},
], ids=['ok-false', 'exit-1', 'not-json', 'missing-keys', 'past-the-margin'])
def test_a_failed_plan_makes_every_call_throw(fake, mode):
    if mode.get('sleep'):
        # A plan past the margin, injected at 2 s so the test does not wait out the plugin's 30 s.
        fake.options['test_margin_s'] = 2
    fake.control(plan=mode)
    event_u = {'tool': 'my_plugin_tool', 'sessionID': 'ses_root', 'id': 'c3'}
    out = fake.run([before(shell_call()), before({'tool': 'read', 'sessionID': 'ses_root', 'id': 'c2'}),
                    before(event_u), a_root_prompt()])
    assert_every_tool_call_throws_and_the_prompt_returns(out, fake, 4)
    assert fake.starts('pre') == [] and fake.starts('prompt') == []


def test_a_failed_setup_writes_its_reason_to_the_bridge_log(fake):
    fake.control(plan={'exit': 1, 'stdout': ''})
    fake.run([before(shell_call())])
    (line,) = fake.plugin_lines('setup-failed')
    assert set(line) == LOG_KEYS | {'reason'}
    assert "the runner's plan exited 1" in line['reason'], line['reason']
    assert not line['reason'].startswith(TAG)


def test_a_setup_that_succeeds_writes_no_setup_failure(fake):
    fake.control(pre={'answer': NONE_ANSWER})
    fake.run([before(shell_call())])
    assert fake.plugin_lines('setup-failed') == []


def test_the_content_read_waits_for_the_plan_so_it_does_not_spend_the_plan_s_deadline(fake):
    # The content read is synchronous: while it runs, no timer of the plugin can see the plan's answer. The plan
    # answers at once; the content read takes 25 s, past the plan's injected 20 s margin. The plan must have answered
    # before the content read started, and setup must succeed.
    entries = [{'entry': 'demo/gate_pre-pre', 'event': 'PreToolUse', 'types': ['shell'], 'timeout_s': 1}]
    fake.options['test_margin_s'] = 20
    fake.control(plan={'answer': plan_answer(entries)}, pre={'answer': NONE_ANSWER},
                 content={'sleep': 25, 'answer': {'ok': True, 'plugins': []}})
    out = fake.run([before(shell_call())], full=True)
    (result,) = out['results']
    assert result['thrown'] is False, result['message']
    assert out['transforms'] == ['skill', 'command', 'agent', 'mcp']
    notes = fake.notes()
    (plan_woke,) = [n for n in notes if n['command'] == 'plan' and n['event'] == 'woke']
    (content_start,) = [n for n in notes if n['command'] == 'content' and n['event'] == 'start']
    assert plan_woke['time'] < content_start['time'], 'the content read started before the plan answered'


def test_a_plan_the_real_runner_refuses_makes_every_call_throw(home):
    home.options['allowed_list'] = str(home.folder / 'no-such-list.toml')
    out = home.run([before(shell_call()), before({'tool': 'read', 'sessionID': 'ses_root', 'id': 'c2'}),
                    a_root_prompt()])
    assert_every_tool_call_throws_and_the_prompt_returns(out, home, 3)


def test_options_without_a_data_folder_make_every_call_throw(home):
    del home.options['data_folder']
    out = home.run([before(shell_call()), before({'tool': 'read', 'sessionID': 'ses_root', 'id': 'c2'}),
                    a_root_prompt()])
    assert_every_tool_call_throws_and_the_prompt_returns(out, home, 3)


# ---- the root session


def test_a_subagent_s_call_carries_the_root_s_id(fake):
    fake.control(pre={'answer': NONE_ANSWER})
    sessions = {'ses_child': {'parentID': 'ses_mid'}, 'ses_mid': {'parentID': 'ses_root'}}
    fake.run([before(shell_call(session='ses_child'))], sessions=sessions)
    (envelope,) = fake.envelopes('pre')
    assert (envelope['root_session_id'], envelope['root_lookup']) == ('ses_root', 'ok')


def test_a_root_session_s_call_needs_no_lookup_answer_and_the_answer_is_cached(fake):
    fake.control(pre={'answer': NONE_ANSWER})
    out = fake.run([before(shell_call(call='c1')), before(shell_call(call='c2'))])
    assert [(e['root_session_id'], e['root_lookup']) for e in fake.envelopes('pre')] == \
        [('ses_root', 'not-needed')] * 2
    assert out['get_calls'] == ['ses_root']


def test_a_child_s_lookup_is_cached_per_session(fake):
    fake.control(pre={'answer': NONE_ANSWER})
    out = fake.run([before(shell_call(session='ses_child', call='c1')),
                    before(shell_call(session='ses_child', call='c2'))],
                   sessions={'ses_child': {'parentID': 'ses_root'}})
    assert out['get_calls'] == ['ses_child', 'ses_root']


@pytest.mark.parametrize('sessions', [
    {'ses_child': 'throw'},
    {'ses_child': 'null'},
    {'ses_child': {'parentID': 'ses_root', 'delay_ms': 10500}},
    {'ses_child': {'parentID': 's1'}, 's1': {'parentID': 's2'}, 's2': {'parentID': 's3'}, 's3': {'parentID': 's4'},
     's4': {'parentID': 's5'}},
], ids=['get-throws', 'get-null', 'past-10-s', 'deeper-than-4-levels'])
def test_a_failed_lookup_is_marked_and_the_call_judged_under_its_own_id(fake, sessions):
    fake.control(pre={'answer': NONE_ANSWER})
    (result,) = fake.run([before(shell_call(session='ses_child', call='c9'))], sessions=sessions)['results']
    assert result['thrown'] is False
    (envelope,) = fake.envelopes('pre')
    assert (envelope['root_session_id'], envelope['root_lookup']) == ('ses_child', 'failed')
    (line,) = fake.plugin_lines('lookup-failed')
    assert set(line) == LOG_KEYS
    assert (line['native_session_id'], line['root_session_id'], line['root_lookup'], line['call_id']) == \
        ('ses_child', 'ses_child', 'failed', 'c9')


def test_a_lookup_answering_after_1_5_s_finds_the_root(fake):
    # The lookup's limit is 10 s: a session store slowed by a busy machine still finds the root.
    fake.control(pre={'answer': NONE_ANSWER})
    sessions = {'ses_child': {'parentID': 'ses_root', 'delay_ms': 1500}}
    fake.run([before(shell_call(session='ses_child'))], sessions=sessions)
    (envelope,) = fake.envelopes('pre')
    assert (envelope['root_session_id'], envelope['root_lookup']) == ('ses_root', 'ok')
    assert fake.plugin_lines('lookup-failed') == []


def test_a_lookup_four_levels_deep_finds_the_root(fake):
    fake.control(pre={'answer': NONE_ANSWER})
    sessions = {'s4': {'parentID': 's3'}, 's3': {'parentID': 's2'}, 's2': {'parentID': 's1'},
                's1': {'parentID': 's0'}}
    fake.run([before(shell_call(session='s4'))], sessions=sessions)
    (envelope,) = fake.envelopes('pre')
    assert (envelope['root_session_id'], envelope['root_lookup']) == ('s0', 'ok')


def test_an_event_whose_session_id_is_not_a_string_sends_a_null_root_id_with_a_failed_lookup(fake):
    fake.control(pre={'answer': NONE_ANSWER})
    fake.run([before(shell_call(session=7, call='c7'))])
    (envelope,) = fake.envelopes('pre')
    assert 'root_session_id' in envelope
    assert (envelope['root_session_id'], envelope['root_lookup']) == (None, 'failed')
    (line,) = fake.plugin_lines('lookup-failed')
    assert set(line) == LOG_KEYS
    assert (line['root_session_id'], line['root_lookup'], line['call_id']) == (None, 'failed', 'c7')


# ---- execute.after


def test_execute_after_of_a_watched_type_with_a_listed_post_entry_spawns_post_and_waits(fake):
    # The step after the hook call writes a file; the runner, waking from its sleep, notes whether it already
    # exists. A plugin that waits for the runner returns after the runner woke, so the runner saw no file.
    returned = fake.folder / 'hook-returned.txt'
    fake.control(post={'sleep': 1.5, 'check': str(returned), 'answer': {'entries': [], 'clean': True}})
    event = helpers.after_event('exit 0', session='ses_root', call='c1')
    result, _ = fake.run([after(event), {'write': [str(returned), 'returned']}])['results']
    assert result['thrown'] is False
    woke = [line['saw'] for line in fake.notes() if line['event'] == 'woke']
    assert woke == [False], f'the hook returned before the runner answered (the runner woke: {woke})'
    (envelope,) = fake.envelopes('post')
    # No execute.before kept a number for this call, so the post envelope carries null.
    assert envelope == expected_envelope(event, fake, root='ses_root', lookup='not-needed', call_seq=None)


def test_execute_after_reaches_the_post_entry_through_the_committed_runner(home):
    event = json.loads((FACT_PAYLOADS / 'execute-after-exit-0.json').read_text(encoding='utf-8'))['payload']
    (result,) = home.run([after(event)])['results']
    assert result['thrown'] is False
    (line,) = home.recorded('demo', 'gate_post')
    assert line['payload']['hook_event_name'] == 'PostToolUse'
    assert line['payload']['tool_response'] == {'stdout': '(no output)'}
    assert len(home.runner_lines('post')) == 1


def test_execute_after_with_no_listed_post_entry_spawns_nothing(tmp_path):
    root, rows = shell_plugin(tmp_path)
    fake = FakeHome(tmp_path / 'home', [root], rows)
    (result,) = fake.run([after(helpers.after_event('exit 0', session='ses_root'))])['results']
    assert result['thrown'] is False
    assert fake.starts('post') == []


def test_a_failed_post_does_not_throw_since_opencode_cannot_refuse_there(fake):
    fake.control(post={'exit': 1, 'stdout': ''})
    (result,) = fake.run([after(helpers.after_event('exit 0', session='ses_root'))])['results']
    assert result['thrown'] is False
    assert len(fake.starts('post')) == 1
    (line,) = fake.plugin_lines('post-failed')
    assert set(line) == LOG_KEYS | {'error'}
    assert "the runner's post exited 1" in line['error'], line['error']


def test_a_post_past_its_deadline_writes_a_log_line_instead_of_disappearing(fake):
    # The post entry's timeout is 2 s and the margin is injected at 15 s: the plugin stops the runner after 17 s, of
    # the 60 s it sleeps. The plan answers at once (the margin bounds it too).
    entries = [{'entry': 'demo/gate_post-post', 'event': 'PostToolUse', 'types': ['shell'], 'timeout_s': 2}]
    fake.options['test_margin_s'] = 15
    fake.control(plan={'answer': plan_answer(entries)},
                 post={'sleep': 60, 'answer': {'entries': [], 'clean': True}})
    event = helpers.after_event('exit 0', session='ses_root', call='c_late')
    (result,) = fake.run([after(event)])['results']
    assert result['thrown'] is False
    (line,) = fake.plugin_lines('post-failed')
    assert line['call_id'] == 'c_late' and line['tool'] == event['tool']
    assert "the runner's post did not answer within 17000 ms" in line['error'], line['error']
    assert [n for n in fake.notes() if n['event'] == 'woke' and n['command'] == 'post'] == [], 'the runner was not stopped'


# ---- the prompt hook


def test_a_root_session_s_prompt_is_sent_and_reaches_the_entry_stripped_once(home):
    data = json.loads((FACT_PAYLOADS / 'prompt-event-typed.json').read_text(encoding='utf-8'))
    (result,) = home.run([prompt(data['payload'])])['results']
    assert result['thrown'] is False
    (line,) = home.recorded('demo', 'gate_prompt')
    assert line['payload']['prompt'] == data['given_prompt']
    assert line['payload']['session_id'] == data['payload']['sessionID']
    (log,) = home.runner_lines('prompt')
    assert log['call_id'] == data['payload']['messageID']
    assert not home.mark(data['payload']['sessionID']).exists()


def test_the_prompt_envelope_carries_the_event_as_given(fake):
    fake.control(prompt={'answer': {'entries': [], 'clean': True}})
    event = helpers.prompt_event('"quoted"', session='ses_root')
    fake.run([prompt(event)])
    (envelope,) = fake.envelopes('prompt')
    # A prompt the plugin did not send itself is `plugin`: the event cannot show it was typed at opencode's input.
    assert envelope == {**expected_envelope(event, fake, root='ses_root', lookup='not-needed'),
                        'prompt_origin': 'plugin'}


def test_a_child_session_s_prompt_is_not_sent(home):
    data = json.loads((FACT_PAYLOADS / 'prompt-event-child.json').read_text(encoding='utf-8'))
    (result,) = home.run([prompt(data['payload'])], sessions=RECORDED_SESSIONS)['results']
    assert result['thrown'] is False
    assert home.runner_lines('prompt') == []
    assert home.recorded('demo', 'gate_prompt') == []
    (line,) = home.plugin_lines('prompt-not-sent')
    assert set(line) == LOG_KEYS
    assert (line['native_session_id'], line['root_session_id'], line['root_lookup'], line['call_id']) == \
        ('<subagent-session-id>', '<session-id>', 'ok', '<message-id>')
    assert not (home.data / 'prompt-marks').exists() or list((home.data / 'prompt-marks').iterdir()) == []


def test_a_prompt_whose_root_lookup_failed_is_not_sent_and_marks_its_session(home):
    event = helpers.prompt_event('do it', session='ses_x', message='msg_x')
    (result,) = home.run([prompt(event)], sessions={'ses_x': 'throw'})['results']
    assert result['thrown'] is False
    assert home.runner_lines('prompt') == []
    (line,) = home.plugin_lines('prompt-not-sent')
    assert (line['root_session_id'], line['root_lookup'], line['call_id']) == ('ses_x', 'failed', 'msg_x')
    assert len(home.plugin_lines('lookup-failed')) == 1
    mark = json.loads(home.mark('ses_x').read_text(encoding='utf-8'))
    assert set(mark) == {'time', 'cause'} and mark['cause']


@pytest.mark.parametrize('session', ['..', '.', ''])
def test_a_prompt_for_an_id_that_names_no_mark_throws(home, session):
    event = helpers.prompt_event('do it', session=session)
    (result,) = home.run([prompt(event)])['results']
    assert result['thrown'] is True and TAG in result['message']


# Prompt B's ways of not being recorded: the lookup fails, or the runner fails or answers without a clean run.
PROMPT_B_FAILURES = {
    'lookup-failed': None,
    'runner-exit-1': {'exit': 1, 'stdout': ''},
    'runner-not-json': {'stdout': 'nope'},
    'runner-past-timeout': {'sleep': 60, 'answer': {'entries': [], 'clean': True}},
    'answer-clean-false': {'answer': {'entries': [], 'clean': False}},
    'answer-without-clean': {'answer': {'entries': []}},
    'answer-clean-not-true': {'answer': {'entries': [], 'clean': 'true'}},
}


@pytest.mark.parametrize('failure', list(PROMPT_B_FAILURES))
def test_after_prompt_a_named_an_act_a_prompt_b_not_recorded_refuses_the_act(tmp_path, failure):
    # The entry's deadline is injected wide (60 s), so a loaded machine does not fire it in the runs that must pass;
    # the runner-past-timeout case narrows it to 2 s and the margin to 20 s (the plugin waits 22 s, of the runner's
    # 60 s) for prompt B alone; the margin also bounds that process's plan, which runs the real runner.
    root, rows = gate_plugin(tmp_path, timeout=None)
    home = FakeHome(tmp_path / 'home', [root], rows, test_default_timeout_s=60)
    session = 'ses_main'
    act = shell_call('act deploy', session=session, call='c_act')
    # Prompt A names the act, and the act runs.
    first = home.run([prompt(helpers.prompt_event('please run act deploy now', session=session, message='m_a')),
                      before(act)])
    assert [r['thrown'] for r in first['results']] == [False, False], first
    # Prompt B, in a fresh plugin process, is not recorded.
    sessions = {}
    if failure == 'lookup-failed':
        sessions = {session: 'throw'}
    else:
        home.control(prompt=PROMPT_B_FAILURES[failure])
    if failure == 'runner-past-timeout':
        home.options['test_default_timeout_s'] = 2
        home.options['test_margin_s'] = 20
    second = home.run([prompt(helpers.prompt_event('something else', session=session, message='m_b'))],
                      sessions=sessions)
    home.options['test_default_timeout_s'] = 60
    home.options.pop('test_margin_s', None)
    assert second['results'][0]['thrown'] is False
    assert home.mark(session).exists()
    # The act, in another fresh process, is refused, though the gate's record still holds prompt A.
    home.control()
    (result,) = home.run([before({**act, 'id': 'c_act2'})])['results']
    assert result['thrown'] is True
    assert 'prompt not recorded' in result['message']


def test_a_later_clean_prompt_clears_the_mark_and_the_act_runs_again(tmp_path):
    root, rows = gate_plugin(tmp_path)
    home = FakeHome(tmp_path / 'home', [root], rows)
    session = 'ses_main'
    home.control(prompt={'exit': 1, 'stdout': ''})
    home.run([prompt(helpers.prompt_event('first', session=session, message='m_a'))])
    assert home.mark(session).exists()
    home.control()
    out = home.run([prompt(helpers.prompt_event('now act deploy please', session=session, message='m_b')),
                    before(shell_call('act deploy', session=session, call='c_act'))])
    assert [r['thrown'] for r in out['results']] == [False, False], out
    assert not home.mark(session).exists()


def test_a_session_first_seen_as_a_root_that_gains_a_parent_has_its_next_prompt_not_sent(fake):
    fake.control(pre={'answer': NONE_ANSWER}, prompt={'answer': {'entries': [], 'clean': True}})
    out = fake.run([before(shell_call(session='ses_s', call='c1')),
                    prompt(helpers.prompt_event('written by a parent agent', session='ses_s', message='m_s'),
                           sessions={'ses_s': {'parentID': 'ses_p'}})])
    assert [r['thrown'] for r in out['results']] == [False, False]
    assert fake.starts('prompt') == []
    (line,) = fake.plugin_lines('prompt-not-sent')
    assert (line['root_session_id'], line['root_lookup'], line['call_id']) == ('ses_p', 'ok', 'm_s')


def test_a_prompt_whose_mark_cannot_be_written_still_refuses_the_next_act_until_a_clean_prompt(tmp_path):
    root, rows = gate_plugin(tmp_path)
    home = Home(tmp_path / 'home', [root], rows)
    session = 'ses_main'
    act = shell_call('act deploy', session=session, call='c_act')
    marks = home.data / 'prompt-marks'
    out = home.run([
        prompt(helpers.prompt_event('please run act deploy now', session=session, message='m_a')),
        before(act),
        # The marks folder is replaced by a file, so neither the runner nor the plugin can write a mark.
        {'remove': str(marks)}, {'write': [str(marks), 'not a folder']},
        prompt(helpers.prompt_event('hello, do nothing', session=session, message='m_b')),
        before({**act, 'id': 'c_act2'}),
        {'remove': str(marks)},
        prompt(helpers.prompt_event('now act deploy again', session=session, message='m_c')),
        before({**act, 'id': 'c_act3'}),
    ])
    results = out['results']
    assert [results[0]['thrown'], results[1]['thrown']] == [False, False], results
    assert results[4]['thrown'] is True and results[4]['message'].startswith(TAG), results[4]
    refused = results[5]
    assert refused['thrown'] is True, refused
    assert refused['message'].startswith(TAG) and 'prompt not recorded' in refused['message'], refused
    # The refusal is the plugin's own (the runner found no mark), and the act's listed entries still ran.
    assert [line['call_id'] for line in home.runner_lines('pre')] == ['c_act', 'c_act2', 'c_act3']
    assert [line['decision'] for line in home.runner_lines('pre')] == ['none', 'none', 'none']
    assert results[7]['thrown'] is False, results[7]
    assert results[8]['thrown'] is False, results[8]


@pytest.mark.parametrize('rule', ['allows', 'denies'])
def test_under_test_control_a_failed_prompt_refuses_nothing_and_the_entries_decide_the_next_call(tmp_path, rule):
    pre = (helpers.recording('rule') if rule == 'allows'
           else helpers.recording('rule', '--exit', '2', '--stderr', 'rule says no'))
    root, rows = shell_plugin(tmp_path, pre=pre, prompt_entry=helpers.standin('prompt_rule', '--exit', '1'))
    home = Home(tmp_path / 'home', [root], rows, test_control=True)
    out = home.run([prompt(helpers.prompt_event('hello', session='ses_root', message='m_1')),
                    before(shell_call(session='ses_root', call='c1'))])
    prompted, called = out['results']
    assert prompted['thrown'] is False, prompted
    assert home.mark('ses_root').exists()
    # The call reached pre, and its listed entry decided it; no prompt-not-recorded refusal stands beside it.
    assert [line['call_id'] for line in home.runner_lines('pre')] == ['c1']
    assert len(home.recorded('demo', 'rule')) == 1
    if rule == 'allows':
        assert called['thrown'] is False, called
    else:
        assert called['thrown'] is True and 'rule says no' in called['message'], called
    assert 'prompt not recorded' not in (called['message'] or '')


def test_a_marked_session_s_refusal_carries_the_failing_entry_s_own_text_and_pre_ran(tmp_path):
    # The prompt entry and the call's entry fail alike, each with its own stderr text, as a broken interpreter does.
    broken = ('--exit', '1', '--stderr', 'error: no interpreter found at UV_PYTHON')
    root, rows = shell_plugin(tmp_path, pre=helpers.standin('rule', *broken),
                              prompt_entry=helpers.standin('prompt_rule', *broken))
    home = Home(tmp_path / 'home', [root], rows)
    marks = home.data / 'prompt-marks'
    out = home.run([
        # The marks folder is a file, so the session's mark cannot be written by the runner or the plugin.
        {'remove': str(marks)}, {'write': [str(marks), 'not a folder']},
        prompt(helpers.prompt_event('hello', session='ses_root', message='m_1')),
        before(shell_call(session='ses_root', call='c1')),
    ])
    prompted, called = out['results'][2:]
    assert prompted['thrown'] is True and prompted['message'].startswith(TAG), prompted
    assert called['thrown'] is True, called
    assert 'prompt not recorded' in called['message'], called
    assert 'error: no interpreter found at UV_PYTHON' in called['message'], called
    assert called['message'].count('prompt not recorded') == 1, called
    assert [line['call_id'] for line in home.runner_lines('pre')] == ['c1']


def test_a_marked_session_s_refusal_is_said_once_beside_the_runner_s_own(tmp_path):
    # The prompt entry fails and the runner writes its mark; the next call's entry denies with its own text.
    root, rows = shell_plugin(tmp_path, pre=helpers.standin('rule', '--exit', '2', '--stderr', 'rule says no'),
                              prompt_entry=helpers.standin('prompt_rule', '--exit', '1'))
    home = Home(tmp_path / 'home', [root], rows)
    out = home.run([prompt(helpers.prompt_event('hello', session='ses_root', message='m_1')),
                    before(shell_call(session='ses_root', call='c1'))])
    prompted, called = out['results']
    assert prompted['thrown'] is False, prompted
    assert called['thrown'] is True, called
    assert 'rule says no' in called['message'], called
    assert called['message'].count('prompt not recorded') == 1, called
    (line,) = home.runner_lines('pre')
    assert 'mark' in line['refusals']


def test_a_marked_session_s_call_whose_pre_fails_throws_the_failure_with_the_refusal(tmp_path):
    root, rows = gate_plugin(tmp_path)
    home = FakeHome(tmp_path / 'home', [root], rows)
    home.control(prompt={'exit': 1, 'stdout': ''}, pre={'stdout': 'not json\n'})
    out = home.run([prompt(helpers.prompt_event('hello', session='ses_main', message='m_1')),
                    before(shell_call('echo hi', session='ses_main', call='c1'))])
    prompted, called = out['results']
    assert prompted['thrown'] is False, prompted
    assert called['thrown'] is True and called['message'].startswith(TAG), called
    assert 'did not answer one JSON object' in called['message'], called
    assert 'prompt not recorded' in called['message'], called
    assert len(home.starts('pre')) == 1


def test_prompts_of_one_session_are_judged_in_the_order_they_were_delivered(tmp_path):
    root, rows = gate_plugin(tmp_path)
    home = Home(tmp_path / 'home', [root], rows)
    session = 'ses_main'
    out = home.run([
        prompt(helpers.prompt_event('please run act deploy now', session=session, message='m_a')),
        # B is delivered first and is slow and clean; C is delivered second and fails at once.
        {'parallel': [prompt(helpers.prompt_event('slow: please act deploy', session=session, message='m_b')),
                      prompt(helpers.prompt_event('fail: nothing', session=session, message='m_c'))]},
        before(shell_call('act deploy', session=session, call='c_act')),
    ])
    assert out['results'][0]['thrown'] is False
    assert [r['thrown'] for r in out['results'][1]] == [False, False], out['results'][1]
    act = out['results'][2]
    assert act['thrown'] is True and 'prompt not recorded' in act['message'], act
    assert home.mark(session).exists()
    assert [line['call_id'] for line in home.runner_lines('prompt')] == ['m_a', 'm_b', 'm_c']


# ---- the files the plan was built from


def deny_home(folder: Path) -> tuple[Home, Path, Path]:
    """A home whose one listed PreToolUse entry denies every shell call, run by a bridge copy with its own runner;
    returns the home, its plugin root and the copy's plugin file."""
    deny = helpers.standin('rule', '--exit', '2', '--stderr', 'rule says no')
    root = helpers.make_plugin(folder / 'roots', 'demo', {'PreToolUse': [{'matcher': 'Bash', 'hooks': [deny]}]})
    return Home(folder / 'home', [root], helpers.rows_for(root)), root, copy_real_bridge(folder)


CHANGED_FILES = ['options-without-roots', 'options-with-test-control', 'list-emptied', 'table-without-typed-shell',
                 'plugin-version-changed']


@pytest.mark.parametrize('change', CHANGED_FILES)
def test_a_file_the_plan_was_built_from_changed_after_setup_refuses_the_call_until_it_is_restored(tmp_path, change):
    home, root, plugin = deny_home(tmp_path)
    table = plugin.parent.parent / 'tables' / 'opencode.toml'
    target, changed = {
        'options-without-roots': (home.options_file, json.dumps({**home.options, 'plugin_roots': []})),
        'options-with-test-control': (home.options_file, json.dumps({**home.options, 'test_control': True})),
        'list-emptied': (home.list, 'schema = 1\nharness = "opencode"\n'),
        'table-without-typed-shell': (table, table.read_text(encoding='utf-8').split('[version.typed.shell]')[0]),
        'plugin-version-changed': (root / '.claude-plugin' / 'plugin.json',
                                   json.dumps({'name': 'demo', 'version': '1.0.1'})),
    }[change]
    backup = tmp_path / 'backup'
    out = home.run([before(shell_call(call='c1')), {'copy': [str(target), str(backup)]},
                    {'write': [str(target), changed]}, before(shell_call(call='c2')),
                    {'copy': [str(backup), str(target)]}, before(shell_call(call='c3'))], plugin=plugin)
    first, _, _, second, _, third = out['results']
    assert first['thrown'] is True and 'rule says no' in first['message'], first
    assert second['thrown'] is True, second
    assert second['message'].startswith(TAG) and 'changed after the plugin set up' in second['message'], second
    assert 'rule says no' not in second['message']
    assert third['thrown'] is True and 'rule says no' in third['message'], third
    assert [line['call_id'] for line in home.runner_lines('pre')] == ['c1', 'c3']


def test_a_file_changed_while_pre_s_runner_runs_refuses_the_call(tmp_path):
    # The listed entry has no opinion and takes 2.5 s, so the options file is rewritten after the plugin's check
    # before the spawn, while the runner and its entry are running.
    slow = helpers.standin('rule', '--sleep', '2.5')
    root = helpers.make_plugin(tmp_path / 'roots', 'demo', {'PreToolUse': [{'matcher': 'Bash', 'hooks': [slow]}]})
    home = Home(tmp_path / 'home', [root], helpers.rows_for(root))
    plugin = copy_real_bridge(tmp_path)
    backup = tmp_path / 'backup'
    changed = json.dumps({**home.options, 'plugin_roots': []})
    out = home.run([before(shell_call(call='c1')), {'copy': [str(home.options_file), str(backup)]},
                    {'parallel': [before(shell_call(call='c2')),
                                  {'delay_ms': 800, 'write': [str(home.options_file), changed]}]},
                    {'copy': [str(backup), str(home.options_file)]}, before(shell_call(call='c3'))], plugin=plugin)
    first, _, (second, _), _, third = out['results']
    assert first['thrown'] is False, first
    assert second['thrown'] is True, second
    assert second['message'].startswith(TAG) and 'changed after the plugin set up' in second['message'], second
    assert third['thrown'] is False, third
    # The runner did start for c2: the change was found after it answered.
    assert [line['call_id'] for line in home.runner_lines('pre')] == ['c1', 'c2', 'c3']


def test_a_file_changed_after_setup_marks_the_prompt_s_session_without_a_throw_and_fails_the_post(tmp_path):
    # The prompt hook does not throw (opencode 2.2.5 answers a throwing prompt hook with an HTTP 500 before any model
    # request): it writes the session's mark, and the next watched call is refused naming the changed file.
    root, rows = shell_plugin(tmp_path, post=helpers.recording('gate_post'),
                              prompt_entry=helpers.recording('gate_prompt'))
    home = Home(tmp_path / 'home', [root], rows)
    out = home.run([{'write': [str(home.list), 'schema = 1\nharness = "opencode"\n']},
                    prompt(helpers.prompt_event('hello', session='ses_root', message='m_1')),
                    after(helpers.after_event('exit 0', session='ses_root')),
                    before(shell_call(session='ses_root', call='c1'))])
    _, prompted, posted, called = out['results']
    assert prompted['thrown'] is False, prompted
    mark = json.loads(home.mark('ses_root').read_text(encoding='utf-8'))
    assert 'changed after the plugin set up' in mark['cause'], mark
    # A failed post is not thrown, since opencode cannot refuse after the call.
    assert posted['thrown'] is False
    assert called['thrown'] is True and called['message'].startswith(TAG), called
    assert 'changed after the plugin set up' in called['message'] and str(home.list) in called['message'], called
    assert 'prompt not recorded' in called['message'], called
    assert home.runner_lines('prompt') == [] and home.runner_lines('post') == [] and home.runner_lines('pre') == []
    assert home.recorded('demo', 'gate_prompt') == [] and home.recorded('demo', 'gate_post') == []


def test_a_file_changed_while_the_prompt_s_runner_runs_marks_its_session_without_a_throw(tmp_path):
    # The listed prompt entry takes 2.5 s, so the list is rewritten after the plugin's check before the spawn, while
    # the runner runs; the runner's clean run clears its own mark, and the plugin, finding the change after the
    # answer, writes the mark again.
    root, rows = shell_plugin(tmp_path, prompt_entry=helpers.standin('prompt_rule', '--sleep', '2.5'))
    home = Home(tmp_path / 'home', [root], rows)
    out = home.run([{'parallel': [prompt(helpers.prompt_event('hello', session='ses_root', message='m_1')),
                                  {'delay_ms': 800, 'write': [str(home.list), 'schema = 1\nharness = "opencode"\n']}]},
                    before(shell_call(session='ses_root', call='c1'))])
    (prompted, _), called = out['results']
    assert prompted['thrown'] is False, prompted
    assert [line['call_id'] for line in home.runner_lines('prompt')] == ['m_1']
    mark = json.loads(home.mark('ses_root').read_text(encoding='utf-8'))
    assert 'changed after the plugin set up' in mark['cause'], mark
    assert called['thrown'] is True and called['message'].startswith(TAG), called
    assert 'changed after the plugin set up' in called['message'] and str(home.list) in called['message'], called
    assert home.runner_lines('pre') == []


def test_a_file_changed_after_setup_with_a_mark_that_cannot_be_written_still_throws_from_the_prompt(tmp_path):
    # Its one way left to fail closed: with no mark, the earlier prompt would stay in force for a later process.
    root, rows = shell_plugin(tmp_path, prompt_entry=helpers.recording('gate_prompt'))
    home = Home(tmp_path / 'home', [root], rows)
    marks = home.data / 'prompt-marks'
    out = home.run([{'remove': str(marks)}, {'write': [str(marks), 'not a folder']},
                    {'write': [str(home.list), 'schema = 1\nharness = "opencode"\n']},
                    prompt(helpers.prompt_event('hello', session='ses_root', message='m_1'))])
    prompted = out['results'][3]
    assert prompted['thrown'] is True and prompted['message'].startswith(TAG), prompted
    assert 'could not be written' in prompted['message'], prompted
    assert home.runner_lines('prompt') == []


# ---- the README


CONTRACT_SECTION = "## Losses against harness-kit's opencode contract"
MARKS = ('carried', 'not carried in this phase', 'changed under C')


def contract_loss_ids() -> list[str]:
    value = os.environ.get('TOOLFRAME_KIT_REFERENCE')
    if not value:
        pytest.skip('TOOLFRAME_KIT_REFERENCE is unset: the contract is read from the pinned reference')
    contract = Path(value) / 'harness-kit' / 'src' / 'harness_kit' / 'contracts' / 'opencode.toml'
    return [loss['id'] for loss in tomllib.loads(contract.read_text(encoding='utf-8'))['loss']]


def section(text: str, heading: str) -> str:
    assert heading in text, heading
    return text.split(heading, 1)[1].split('\n## ', 1)[0]


def test_the_readme_marks_every_loss_of_harness_kit_s_contract_once():
    ids = contract_loss_ids()
    assert len(ids) == 15
    body = section(README.read_text(encoding='utf-8'), CONTRACT_SECTION)
    found = {}
    for line in body.splitlines():
        if not line.startswith('- '):
            continue
        matched = re.fullmatch(r'- ([a-z0-9-]+): (.+?) — (.+)', line)
        assert matched, line
        loss, mark, why = matched.groups()
        assert loss not in found, loss
        assert mark in MARKS, line
        assert why.strip(), line
        found[loss] = mark
    assert sorted(found) == sorted(ids)


@pytest.mark.parametrize('phrase', [
    '`!`', 'execute.before', 'PreCompact, SubagentStop', 'file arm', 'governed home', 'PostToolBatch', 'Stop',
    'cmd', 'Code Mode', 'series record', 'not on the list', 'is_owner_typed',
    "subagent's own session id", 'plugin version', 'type table',
])
def test_the_readme_s_own_losses_name_each_written_loss(phrase):
    text = README.read_text(encoding='utf-8')
    body = section(text, '## Written losses of the adapter')
    assert phrase in body


@pytest.mark.parametrize('phrase', [
    'plugin_roots', 'data_folder', 'python', 'allowed_list', 'test_default_timeout_s', 'test_control',
    'test_margin_s', '"package"', '"options"', 'bridge folder', "agent's folder", '-I',
])
def test_the_readme_states_the_install_shape_options_and_folders(phrase):
    assert phrase in README.read_text(encoding='utf-8')


def test_the_readme_holds_no_section_mark_task_name_or_home_path():
    text = README.read_text(encoding='utf-8')
    assert chr(0xA7) not in text
    assert not re.search(r'\bP[0-9]{1,2}\b', text)
    assert not re.search(r'[A-Za-z]:[\\/]Users[\\/](?!me\b)', text)
    assert not owner_answer_labels(text)


def owner_answer_labels(text: str) -> list[str]:
    """The labels of the owner's answers a text holds, the word followed by a digit, which the public repository
    never carries."""
    return re.findall(r'\bdecision [0-9]', text, flags=re.IGNORECASE)


def test_the_label_check_finds_a_label_of_the_owner_s_answers():
    label = 'decision' + ' ' + str(2)
    assert owner_answer_labels(f'as owner {label} says') == [label]
    assert owner_answer_labels('the decision is deny') == []


def contract_lines() -> dict[str, tuple[str, str]]:
    body = section(README.read_text(encoding='utf-8'), CONTRACT_SECTION)
    found = {}
    for line in body.splitlines():
        matched = re.fullmatch(r'- ([a-z0-9-]+): (.+?) — (.+)', line)
        if matched:
            found[matched.group(1)] = (matched.group(2), matched.group(3))
    return found


def test_the_readme_marks_the_prompt_origin_loss_carried():
    mark, why = contract_lines()['prompt-origin-unproved']
    assert mark == 'carried'
    assert 'is_owner_typed' in why


@pytest.mark.parametrize(('loss', 'phrases'), [
    ('prompt-note-lost-keeps-earlier', ['stand-in context', 'unmeasured', 'throw from the prompt hook']),
    ('owner-typed-shell-unjudged', ['private server', 'unmeasured']),
    ('facts-do-not-cross-runs', ['earlier run', 'continued session', 'as `plugin` and clears it', 'only until']),
])
def test_the_readme_s_contract_lines_say_what_was_measured_and_in_which_direction(loss, phrases):
    _, why = contract_lines()[loss]
    for phrase in phrases:
        assert phrase in why, (loss, phrase)


def test_the_readme_does_not_say_an_earlier_run_s_prompt_stays_in_force():
    # A continued session's next prompt reaches the owner-acts gate as `plugin`, which clears its record.
    _, why = contract_lines()['facts-do-not-cross-runs']
    assert 'stays in force' not in why, why


@pytest.mark.parametrize('phrase', [
    'data folder', 'writable by the model', 'options file', 'after the plugin set up',
    'refuses every runner call until the file is restored', 'before opencode starts', 'share a data folder',
])
def test_the_readme_writes_the_data_folder_and_the_files_changed_after_setup_as_losses(phrase):
    body = section(README.read_text(encoding='utf-8'), '## Written losses of the adapter')
    assert phrase in body


def test_the_readme_writes_the_window_a_file_written_and_restored_during_one_runner_leaves():
    body = section(README.read_text(encoding='utf-8'), '## Written losses of the adapter')
    assert 'written and restored again while one runner runs' in body


@pytest.mark.parametrize('phrase', [
    'and again after it answers', 'the listed entries still run', 'refuses nothing under `test_control`',
])
def test_the_readme_says_how_the_plugin_checks_files_and_refuses_a_marked_session(phrase):
    text = README.read_text(encoding='utf-8')
    assert 'with no runner started' not in text
    assert phrase in text


def test_the_readme_says_the_prompt_hook_throws_only_when_it_cannot_write_the_mark_and_why():
    text = ' '.join(README.read_text(encoding='utf-8').split())
    for gone in ('and so does every prompt', 'a prompt marks its session and throws'):
        assert gone not in text, gone
    for phrase in ('UnexpectedStatus: 500', 'writes no mark and returns without throwing',
                   'refused naming the file', 'throws only when it cannot write the session\'s mark'):
        assert phrase in text, phrase


def test_the_readme_says_the_list_is_held_to_its_parity_records_as_a_gate_not_at_run_time():
    text = README.read_text(encoding='utf-8')
    assert "exactly the list's rows that" not in text
    for phrase in ('plugin version and hooks digest match', 'as a gate, not at run time'):
        assert phrase in text, phrase


@pytest.mark.parametrize('phrase', [
    'some were lost', 'loaded and judging shell', 'no listed entry for shell', 'about 70 s',
    'bounds a plugin\'s setup is unmeasured',
])
def test_the_readme_names_the_log_lines_the_canary_s_reach_and_the_setup_time(phrase):
    assert phrase in README.read_text(encoding='utf-8')
