"""The plugin's session events under Node, with a stand-in of the plugin context opencode 2.2.5 hands a plugin (its
session's `context`, `get`, `prompt`, `synthetic` and instruction entries, and a bus the test feeds), in front of the
committed runner with stand-in hook entries: SessionStart by startup, resume, fork and compaction, the prompt route,
the prompt's origin through `sendPrompt`, Stop with its bound and `stop_hook_active`, PostToolBatch per model step
with refused calls, and the post route."""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import Path

import pytest

from tests.bridge import helpers
from tests.bridge.test_opencode_plugin import PLUGIN, copy_real_bridge, node, node_env, read_lines

JSON_CONTEXT = json.dumps({'hookSpecificOutput': {'hookEventName': 'X', 'additionalContext': 'post context'}})
# The first 8 hex digits of the SHA-256 of `events/starter-session-start`, the entry id the key is made from.
KEY_DIGEST = hashlib.sha256(b'events/starter-session-start').hexdigest()[:8]
TYPES = {'PreToolUse': ['shell'], 'PostToolUse': ['shell'], 'UserPromptSubmit': [], 'SessionStart': [], 'Stop': [],
         'PostToolBatch': []}

# Imports the plugin, hands its setup a stand-in context, runs the steps in order and prints what happened.
DRIVER = r'''
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";
import { pathToFileURL } from "node:url";
const [plugin, input] = process.argv.slice(2);
const spec = JSON.parse(readFileSync(input, "utf8"));
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
let sessions = spec.sessions ?? {};
let histories = spec.histories ?? {};
let firstGetDone = false;
// `throws`: the stand-in methods that throw, each the number of calls that throw (`true`: every call).
const throws = { ...(spec.throws ?? {}) };
const fail = (name) => {
  const left = throws[name];
  if (!left) return;
  if (typeof left === "number") throws[name] = left - 1;
  throw new Error(`${name} failed for the test`);
};
const hooks = {};
const out = { results: [], prompts: [], synthetics: [], puts: [], contexts_read: [], setup_error: null, order: [] };
const queue = [];
let wake = null;
// With `spec.commands`, the command transform registers the plugin's commands here, as opencode's would.
const commands = {};
const bus = async function* () {
  while (true) {
    while (queue.length) yield queue.shift();
    await new Promise((done) => { wake = done; });
  }
};
const ctx = {
  location: { directory: spec.directory },
  options: spec.options,
  app: { name: "cli", version: "2.2.5" },
  tool: { hook: async (name, fn) => { hooks[name] = fn; } },
  event: { subscribe: () => bus() },
  ...(spec.commands ? { command: { transform: async (fn) => {
    await fn({ add: (info) => { commands[info.name] = info; } });
  } } } : {}),
  session: {
    hook: async (name, fn) => { hooks["session." + name] = fn; },
    get: async ({ sessionID }) => {
      // `slow_first_get_ms`: the first lookup of the run answers late, as a busy server would.
      if (spec.slow_first_get_ms && !firstGetDone) { firstGetDone = true; await sleep(spec.slow_first_get_ms); }
      firstGetDone = true;
      return { id: sessionID, ...(sessions[sessionID] ?? {}),
      location: { directory: (sessions[sessionID] ?? {}).directory ?? spec.directory } };
    },
    context: async ({ sessionID }) => {
      out.contexts_read.push(sessionID);
      fail("context");
      return histories[sessionID] ?? [];
    },
    prompt: async (arg) => { out.prompts.push(arg); out.order.push("prompt"); return {}; },
    synthetic: async (arg) => { fail("synthetic"); out.synthetics.push(arg); out.order.push("synthetic"); return {}; },
    instructions: { entry: { put: async (arg) => {
      fail("put");
      // opencode 2.2.5 refuses a key outside this pattern (measured).
      if (!/^[a-z0-9][a-z0-9._-]*$/.test(arg.key)) throw new Error(`Expected a string matching the RegExp at key`);
      out.puts.push(arg); out.order.push("put"); return {};
    } } },
  },
};
const call = async (step) => {
  if (step.histories) histories = { ...histories, ...step.histories };
  if (step.sessions) sessions = { ...sessions, ...step.sessions };
  if (step.sleep_ms) { await sleep(step.sleep_ms); return { thrown: false }; }
  // `until_puts`: wait, up to 60 s, until that many instruction entries were put, so a test waits on state, not time.
  if (step.until_puts) {
    const end = Date.now() + 60000;
    while (out.puts.length < step.until_puts && Date.now() < end) await sleep(25);
    return { thrown: false };
  }
  // `write`: replace a file's text, as a change after setup would.
  if (step.write) { writeFileSync(step.write.path, step.write.text, "utf8"); return { thrown: false }; }
  if (step.bus) {
    if (step.delay_ms) await sleep(step.delay_ms);
    queue.push(step.bus);
    if (wake) { const w = wake; wake = null; w(); }
    await sleep(step.wait_ms ?? 50);
    return { thrown: false };
  }
  const fn = hooks[step.hook];
  if (!fn) return { thrown: true, message: `no hook ${step.hook}` };
  try {
    await fn(step.event);
    out.order.push(step.hook);
    return { thrown: false, event: step.event };
  } catch (error) {
    return { thrown: true, message: String(error?.message ?? error) };
  }
};
try {
  const module = await import(pathToFileURL(plugin).href);
  await module.default.setup(ctx);
  out.command_names = Object.keys(commands).sort();
  for (const step of spec.steps) {
    if (step.send_prompt) {
      await module.sendPrompt(...step.send_prompt);
      out.results.push({ thrown: false });
      continue;
    }
    // `run_command`: the person runs a registered command, as opencode's command call does.
    if (step.run_command) {
      const { name, sessionID, text } = step.run_command;
      try {
        await commands[name].execute({ sessionID, prompt: { text }, delivery: "steer" });
        out.results.push({ thrown: false });
      } catch (error) {
        out.results.push({ thrown: true, message: String(error?.message ?? error) });
      }
      continue;
    }
    // `write_file`: a file written between steps, as a record an earlier run left (`{path, text}`).
    if (step.write_file) {
      mkdirSync(dirname(step.write_file.path), { recursive: true });
      writeFileSync(step.write_file.path, step.write_file.text, "utf8");
      out.results.push({ thrown: false });
      continue;
    }
    // `deliver_sent`: the last prompt the plugin sent reaches its prompt hook, as opencode delivers it.
    if (step.deliver_sent) {
      const sent = out.prompts.at(-1);
      out.results.push(await call({ hook: "session.prompt", event: { sessionID: sent.sessionID,
        messageID: step.deliver_sent.message, prompt: { text: sent.text, files: [] }, delivery: "steer" } }));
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


class Home:
    def __init__(self, folder: Path, root: Path, rows: list[dict], **options) -> None:
        self.folder = folder
        self.data = folder / 'data'
        self.work = folder / 'work'
        self.work.mkdir(parents=True, exist_ok=True)
        self.listing = helpers.write_list(folder / 'list' / 'opencode.toml', rows)
        self.options = {'plugin_roots': [str(root)], 'data_folder': str(self.data), 'python': helpers.python(),
                        'allowed_list': str(self.listing), 'test_no_launcher': True, **options}

    def run(self, steps: list, *, sessions: dict | None = None, histories: dict | None = None,
            plugin: Path = PLUGIN, slow_first_get: int = 0, throws: dict | None = None,
            commands: bool = False) -> dict:
        folder = self.folder / 'node'
        folder.mkdir(parents=True, exist_ok=True)
        driver = folder / 'driver.mjs'
        driver.write_text(DRIVER, encoding='utf-8')
        spec = folder / f'spec-{time.monotonic_ns()}.json'
        spec.write_text(json.dumps({'options': self.options, 'directory': str(self.work), 'steps': steps,
                                    'sessions': sessions or {}, 'histories': histories or {},
                                    'slow_first_get_ms': slow_first_get, 'throws': throws or {},
                                    'commands': commands}), encoding='utf-8')
        done = subprocess.run([node(), str(driver), str(plugin), str(spec)], capture_output=True, text=True,
                              encoding='utf-8', timeout=600, env=node_env(), check=False)
        assert done.returncode == 0, (done.stdout, done.stderr)
        out = json.loads(done.stdout.strip().splitlines()[-1])
        assert out['setup_error'] is None, out['setup_error']
        # A plan that fails is kept, not thrown, and then no session event runs: a test that expects nothing to run
        # would pass on it.
        assert not [line for line in self.log() if line.get('command') == 'setup-failed']
        self.last = out
        return out

    def log(self) -> list[dict]:
        return read_lines(self.data / 'bridge-log.jsonl')

    def recorded(self, script: str) -> list[dict]:
        return read_lines(self.data / 'plugins' / 'events' / f'{script}.jsonl')


def home_puts(home: Home) -> list[dict]:
    return home.last['puts']


def make_home(tmp_path: Path, hooks: dict, **options) -> Home:
    root = helpers.make_plugin(tmp_path / 'roots', 'events', hooks)
    return Home(tmp_path / 'home', root, helpers.rows_for(root, TYPES), **options)


def prompt_step(text: str, session: str = 'ses_root', message: str = 'msg_p') -> dict:
    return {'hook': 'session.prompt', 'event': helpers.prompt_event(text, session=session, message=message)}


def marker_entry(script: str, text: str) -> dict:
    return helpers.recording(script, '--stdout', text)


HISTORY = [{'type': 'user', 'content': [{'type': 'text', 'text': 'earlier'}]},
           {'type': 'assistant', 'content': [{'type': 'text', 'text': 'earlier answer'}], 'finish': 'stop'}]


# ---- SessionStart


@pytest.fixture
def start_home(tmp_path) -> Home:
    hooks = {'SessionStart': [{'matcher': 'startup|resume|compact', 'hooks': [marker_entry('starter', 'START-MARK')]}],
             'UserPromptSubmit': [{'hooks': [marker_entry('prompter', 'PROMPT-MARK')]}]}
    return make_home(tmp_path, hooks)


def test_a_new_session_s_first_prompt_runs_session_start_as_startup_and_puts_the_context_first(start_home):
    out = start_home.run([prompt_step('"hello"')])
    (got,) = start_home.recorded('starter')
    assert got['payload']['source'] == 'startup'
    assert got['payload']['toolframe']['session_start_detail'] == 'new'
    key = f'toolframe.events.starter-session-start.{KEY_DIGEST}.startup'
    assert out['puts'] == [{'sessionID': 'ses_root', 'key': key,
                            'value': 'START-MARK'}]
    # The SessionStart entries ran before the prompt's entries.
    (prompted,) = start_home.recorded('prompter')
    assert got['started'] < prompted['started']
    assert out['order'].index('put') < out['order'].index('session.prompt')


def test_a_session_with_history_unseen_by_the_process_is_a_resume_and_runs_once(start_home):
    start_home.run([prompt_step('one'), prompt_step('two', message='msg_2')], histories={'ses_root': HISTORY})
    starts = start_home.recorded('starter')
    assert [s['payload']['source'] for s in starts] == ['resume']
    assert starts[0]['payload']['toolframe']['session_start_detail'] == 'continued'
    assert starts[0]['payload']['toolframe']['start_folder'] == str(start_home.work)


def test_a_forked_session_resumes_with_the_fork_detail(start_home):
    start_home.run([prompt_step('one', session='ses_fork')], histories={'ses_fork': HISTORY},
                   sessions={'ses_fork': {'fork': {'sessionID': 'ses_root', 'boundary': 'x'}}})
    (got,) = start_home.recorded('starter')
    assert got['payload']['source'] == 'resume'
    assert got['payload']['toolframe']['session_start_detail'] == 'fork'


def test_a_subagent_session_gets_no_session_start(start_home):
    start_home.run([prompt_step('task', session='ses_child')], sessions={'ses_child': {'parentID': 'ses_root'}})
    assert start_home.recorded('starter') == []


def test_a_compaction_runs_session_start_as_compact_awaited_by_the_next_context_hook(start_home):
    ended = {'type': 'session.compaction.ended', 'data': {'sessionID': 'ses_root', 'reason': 'manual'}}
    out = start_home.run([prompt_step('one'), {'bus': ended, 'wait_ms': 5},
                          {'hook': 'session.context', 'event': {'sessionID': 'ses_root', 'system': []}}])
    sources = [s['payload']['source'] for s in start_home.recorded('starter')]
    assert sources == ['startup', 'compact']
    compact = start_home.recorded('starter')[1]['payload']
    assert compact['toolframe']['session_start_detail'] == 'compaction'
    assert compact['toolframe']['route'] == 'session.compaction.ended'
    # The compaction's put landed before the context hook returned.
    assert out['order'].count('put') == 2
    assert out['order'].index('session.context') > [i for i, o in enumerate(out['order']) if o == 'put'][-1]


def test_a_context_hook_that_comes_before_the_compaction_s_end_event_waits_for_its_session_start(start_home):
    # Measured on opencode 2.2.5: after a compaction the next request's `context` hook fires before the bus delivers
    # `session.compaction.ended`, while `session.compaction.started` arrives before it.
    started = {'type': 'session.compaction.started', 'data': {'sessionID': 'ses_root', 'reason': 'auto'}}
    ended = {'type': 'session.compaction.ended', 'data': {'sessionID': 'ses_root', 'reason': 'auto'}}
    out = start_home.run([prompt_step('one'), {'bus': started, 'wait_ms': 5},
                          {'parallel': [{'hook': 'session.context', 'event': {'sessionID': 'ses_root', 'system': []}},
                                        {'bus': ended, 'delay_ms': 300, 'wait_ms': 5}]}])
    assert [s['payload']['source'] for s in start_home.recorded('starter')] == ['startup', 'compact']
    puts = [i for i, o in enumerate(out['order']) if o == 'put']
    assert len(puts) == 2 and out['order'].index('session.context') > puts[-1]


def test_the_compaction_s_context_is_also_a_system_part_of_the_first_request_after_it(start_home):
    # Measured on opencode 2.2.5: an instruction entry put while the `context` hook runs reaches the request after
    # the one that hook belongs to, so the hook adds the compaction's contexts to its own request's system parts.
    started = {'type': 'session.compaction.started', 'data': {'sessionID': 'ses_root', 'reason': 'auto'}}
    ended = {'type': 'session.compaction.ended', 'data': {'sessionID': 'ses_root', 'reason': 'auto'}}
    out = start_home.run([prompt_step('one'), {'bus': started, 'wait_ms': 5},
                          {'parallel': [{'hook': 'session.context', 'event': {'sessionID': 'ses_root', 'system': []}},
                                        {'bus': ended, 'delay_ms': 300, 'wait_ms': 5}]},
                          {'hook': 'session.context', 'event': {'sessionID': 'ses_root', 'system': []}}])
    key = f'toolframe.events.starter-session-start.{KEY_DIGEST}.compact'
    assert out['results'][2][0]['event']['system'] == [
        {'type': 'text', 'text': f'<context key="{key}">\nSTART-MARK\n</context>'}]
    # Only that request: the next one has the instruction entry itself.
    assert out['results'][3]['event']['system'] == []


def test_each_source_puts_its_own_key_so_a_later_start_does_not_supersede_an_earlier_one(start_home):
    # Measured on opencode 2.2.5: with one key per entry, a compaction at the end of a run was superseded by the next
    # run's resume before any request showed it; each entry's key per source keeps both.
    ended = {'type': 'session.compaction.ended', 'data': {'sessionID': 'ses_root', 'reason': 'manual'}}
    out = start_home.run([prompt_step('one'), {'bus': ended, 'wait_ms': 5},
                          {'hook': 'session.context', 'event': {'sessionID': 'ses_root', 'system': []}}])
    base = f'toolframe.events.starter-session-start.{KEY_DIGEST}'
    assert [put['key'] for put in out['puts']] == [f'{base}.startup', f'{base}.compact']


COUNTER = '''import os, pathlib, sys, time
sys.stdin.read()
path = pathlib.Path(os.environ['CLAUDE_PLUGIN_DATA']) / 'count'
path.parent.mkdir(parents=True, exist_ok=True)
count = int(path.read_text()) + 1 if path.is_file() else 1
path.write_text(str(count))
time.sleep(SLEEP)
print(f'RUN-{count}')
'''


def counter_home(tmp_path, *, sleep: float = 0.0, timeout: float | None = None, **options) -> Home:
    """A SessionStart entry that prints `RUN-<n>`, n counting its runs, after sleeping `sleep` seconds; `options` are
    further plugin options (a test margin)."""
    entry = helpers.standin('counter', timeout=timeout)
    root = helpers.make_plugin(tmp_path / 'roots', 'events', {'SessionStart': [{'hooks': [entry]}]})
    script = COUNTER.replace('SLEEP', repr(sleep))
    (root / 'hooks' / 'counter.py').write_text(script, encoding='utf-8')
    return Home(tmp_path / 'home', root, helpers.rows_for(root, TYPES), **options)


COUNTER_KEY = f'toolframe.events.counter-session-start.{hashlib.sha256(b"events/counter-session-start").hexdigest()[:8]}'
STARTED = {'type': 'session.compaction.started', 'data': {'sessionID': 'ses_root', 'reason': 'manual'}}
ENDED = {'type': 'session.compaction.ended', 'data': {'sessionID': 'ses_root', 'reason': 'manual'}}
CONTEXT = {'hook': 'session.context', 'event': {'sessionID': 'ses_root', 'system': []}}
# The margin the compaction tests inject. It is also the deadline of the plan, of the type table's read and of every
# runner call past its entries' timeouts, which an interpreter start counts against, so it stays generous; a test that
# shows a wait gives up waits it out.
MARGIN_S = 20


def part(text: str) -> dict:
    return {'type': 'text', 'text': f'<context key="{COUNTER_KEY}.compact">\n{text}\n</context>'}


def test_a_second_compaction_before_any_request_runs_again_and_pushes_only_its_own_context(tmp_path):
    home = counter_home(tmp_path)
    out = home.run([prompt_step('one'), {'bus': STARTED, 'wait_ms': 5}, {'bus': ENDED, 'wait_ms': 5},
                    {'until_puts': 2}, {'bus': STARTED, 'wait_ms': 5},
                    {'parallel': [CONTEXT, {'bus': ENDED, 'delay_ms': 300, 'wait_ms': 5}]}])
    values = [put['value'] for put in out['puts']]
    assert values == ['RUN-1', 'RUN-2', 'RUN-3']
    assert out['results'][5][0]['event']['system'] == [part('RUN-3')]


def test_a_compaction_retried_after_a_failure_holds_the_next_context_hook_for_the_retry(tmp_path):
    home = counter_home(tmp_path)
    failed = {'type': 'session.compaction.failed', 'data': {'sessionID': 'ses_root', 'error': 'no summary'}}
    out = home.run([prompt_step('one'), {'bus': STARTED, 'wait_ms': 5}, {'bus': failed, 'wait_ms': 5},
                    {'bus': STARTED, 'wait_ms': 5},
                    {'parallel': [CONTEXT, {'bus': ENDED, 'delay_ms': 300, 'wait_ms': 5}]}])
    assert out['results'][4][0]['event']['system'] == [part('RUN-2')]


def test_a_compaction_run_finished_before_the_context_hook_adds_no_system_part(tmp_path):
    # Its put already reached that request as the checkpoint's update message; a part would repeat it.
    home = counter_home(tmp_path)
    out = home.run([prompt_step('one'), {'bus': STARTED, 'wait_ms': 5}, {'bus': ENDED, 'wait_ms': 5},
                    {'until_puts': 2}, CONTEXT])
    assert [put['value'] for put in out['puts']] == ['RUN-1', 'RUN-2']
    assert out['results'][4]['event']['system'] == []


def test_the_wait_counts_the_budget_from_the_run_s_start_not_from_the_hook_s(tmp_path):
    # Budget 10 + 20 = 30 s, the margin injected at 20 s (also the plan's deadline, so it is generous). The run starts
    # 28 s after the hook and takes over 2.5 s: past 30 s from the hook, well within 30 s from its own start. The
    # entry's 10 s timeout leaves its 2.5 s sleep room for a slow interpreter start.
    home = counter_home(tmp_path, sleep=2.5, timeout=10, test_margin_s=MARGIN_S)
    out = home.run([prompt_step('one'), {'bus': STARTED, 'wait_ms': 5},
                    {'parallel': [CONTEXT, {'bus': ENDED, 'delay_ms': 28000, 'wait_ms': 5}]}])
    assert out['results'][2][0]['event']['system'] == [part('RUN-2')]
    assert not [line for line in home.log() if line.get('command') == 'session-start-late']


def test_the_compaction_wait_takes_the_injected_margin(tmp_path):
    # Budget 1 + 20 = 21 s with the margin injected at 20 s (also the plan's deadline, so it is generous). The run
    # starts 26 s after the hook, so the hook gives up before it starts and logs the late start; with the 30 s margin
    # it would have waited. Nothing here needs the entry to answer within its 1 s.
    home = counter_home(tmp_path, timeout=1, test_margin_s=MARGIN_S)
    home.run([prompt_step('one'), {'bus': STARTED, 'wait_ms': 5},
              {'parallel': [CONTEXT, {'bus': ENDED, 'delay_ms': 26000, 'wait_ms': 5}]}])
    assert [line for line in home.log() if line.get('command') == 'session-start-late']


def test_a_prompt_right_after_the_compaction_s_end_in_a_new_process_runs_no_resume(tmp_path):
    home = counter_home(tmp_path)
    home.run([{'bus': ENDED, 'wait_ms': 0}, prompt_step('one'), {'until_puts': 1}],
             histories={'ses_root': HISTORY}, slow_first_get=800)
    assert [put['key'] for put in home_puts(home)] == [f'{COUNTER_KEY}.compact']


def test_a_failed_compaction_does_not_hold_the_next_context_hook(tmp_path):
    # Budget 10 + 20 = 30 s: a wait the failure left open would hold the hook that long and log the late start. The
    # entry must answer for its put, so its timeout leaves room for a slow interpreter start.
    home = counter_home(tmp_path, timeout=10, test_margin_s=MARGIN_S)
    failed = {'type': 'session.compaction.failed', 'data': {'sessionID': 'ses_root', 'error': 'no summary'}}
    out = home.run([prompt_step('one'), {'bus': STARTED, 'wait_ms': 5}, {'bus': failed, 'wait_ms': 5}, CONTEXT])
    assert [put['value'] for put in out['puts']] == ['RUN-1']
    assert not [line for line in home.log() if line.get('command') == 'session-start-late']


def test_a_compaction_that_never_ends_holds_only_the_next_context_hook(tmp_path):
    # Budget 1 + 20 = 21 s. No end or failure event comes (the bus subscription may have ended): the first hook waits
    # out the budget and logs the late start; the next one does not wait again. Nothing here needs the entry to
    # answer within its 1 s.
    home = counter_home(tmp_path, timeout=1, test_margin_s=MARGIN_S)
    home.run([prompt_step('one'), {'bus': STARTED, 'wait_ms': 5}, CONTEXT, CONTEXT])
    assert len([line for line in home.log() if line.get('command') == 'session-start-late']) == 1


def test_a_compaction_with_no_session_start_entry_holds_no_context_hook(tmp_path):
    home = make_home(tmp_path, {'UserPromptSubmit': [{'hooks': [marker_entry('prompter', 'PROMPT-MARK')]}]},
                     test_margin_s=MARGIN_S)
    home.run([prompt_step('one'), {'bus': STARTED, 'wait_ms': 5}, CONTEXT])
    assert len(home.recorded('prompter')) == 1  # the control: the plan loaded and the prompt's entry ran
    assert not [line for line in home.log() if line.get('command') == 'session-start-late']


def test_a_subagent_s_compaction_runs_no_session_start(start_home):
    child_ended = {'type': 'session.compaction.ended', 'data': {'sessionID': 'ses_child', 'reason': 'auto'}}
    root_ended = {'type': 'session.compaction.ended', 'data': {'sessionID': 'ses_root', 'reason': 'auto'}}
    start_home.run([prompt_step('one'), {'bus': child_ended, 'wait_ms': 5},
                    {'hook': 'session.context', 'event': {'sessionID': 'ses_child', 'system': []}},
                    {'bus': root_ended, 'wait_ms': 5}, CONTEXT],
                   sessions={'ses_child': {'parentID': 'ses_root'}})
    # The root's own compaction, in the same run, is the control.
    assert [s['payload']['source'] for s in start_home.recorded('starter')] == ['startup', 'compact']
    assert [s['payload']['session_id'] for s in start_home.recorded('starter')] == ['ses_root', 'ses_root']


# ---- a failure in a session event is logged and refuses nothing

def commands_logged(home: Home) -> list[str]:
    return [line.get('command') for line in home.log()]


def change_the_list(home: Home) -> dict:
    """A step that changes the list after setup: every later runner call then fails before it starts."""
    return {'write': {'path': str(home.listing), 'text': home.listing.read_text(encoding='utf-8') + '\n# changed\n'}}


def test_a_session_start_whose_runner_fails_is_logged_and_the_prompt_goes_on(start_home):
    out = start_home.run([change_the_list(start_home), prompt_step('one')])
    assert out['results'][1]['thrown'] is False
    assert 'session-start-failed' in commands_logged(start_home)
    assert start_home.recorded('starter') == []


def test_a_session_start_whose_runner_call_failed_is_tried_again_at_the_next_prompt(start_home):
    # The list changes after setup, so the first prompt's runner calls fail before they start; it is restored to the
    # bytes it had (the plugin keeps each file by its SHA-256), so the second prompt's calls run.
    restore = {'write': {'path': str(start_home.listing),
                         'text': start_home.listing.read_bytes().decode('utf-8')}}
    out = start_home.run([change_the_list(start_home), prompt_step('one'), restore,
                          prompt_step('two', message='msg_2')])
    assert [r['thrown'] for r in out['results']] == [False] * 4
    assert commands_logged(start_home).count('session-start-failed') == 1
    assert [s['payload']['source'] for s in start_home.recorded('starter')] == ['startup']
    assert len(start_home.recorded('prompter')) == 1  # the control: the second prompt's runner calls ran


# A context holding a lone surrogate (a JSON escape no UTF-8 text can carry) cannot be hashed, so the runner's handler
# raises.
LONE_SURROGATE = '{"hookSpecificOutput": {"hookEventName": "X", "additionalContext": "\\ud83d"}}'


def test_a_session_start_the_runner_answered_with_its_own_failure_is_not_tried_again(tmp_path):
    # The runner fails inside its command and still answers (no entries, `clean` false), so the start counts as run in
    # this process.
    home = make_home(tmp_path, {'SessionStart': [{'hooks': [helpers.recording('odd', '--stdout', LONE_SURROGATE)]}],
                                'UserPromptSubmit': [{'hooks': [marker_entry('prompter', 'PROMPT-MARK')]}]})
    out = home.run([prompt_step('one'), prompt_step('two', message='msg_2')])
    assert [r['thrown'] for r in out['results']] == [False, False]
    assert len(home.recorded('odd')) == 1
    starts = [line for line in home.log() if line.get('command') == 'session-start']
    assert [line['refusals'] for line in starts] == [['failure']], starts
    assert 'session-start-failed' not in commands_logged(home)
    assert len(home.recorded('prompter')) == 2  # the control: both prompts ran their entries


def test_a_session_start_that_cannot_read_the_session_is_logged_and_retried_at_the_next_prompt(start_home):
    out = start_home.run([prompt_step('one'), prompt_step('two', message='msg_2')], throws={'context': 1})
    assert [r['thrown'] for r in out['results']] == [False, False]
    assert 'session-start-failed' in commands_logged(start_home)
    assert len(start_home.recorded('prompter')) == 2
    # The failed read did not count as the session's start in this process.
    assert [s['payload']['source'] for s in start_home.recorded('starter')] == ['startup']


def test_a_failed_put_is_logged_and_the_prompt_goes_on(start_home):
    out = start_home.run([prompt_step('one')], throws={'put': True})
    assert out['results'][0]['thrown'] is False
    assert 'session-start-put-failed' in commands_logged(start_home)
    assert len(start_home.recorded('starter')) == 1 and len(start_home.recorded('prompter')) == 1


# ---- the prompt route and the prompt's origin


def test_a_prompt_context_is_appended_to_the_prompt_text_and_kept_out_of_the_prompt_field(start_home):
    out = start_home.run([prompt_step('"hello"')])
    text = out['results'][0]['event']['prompt']['text']
    assert text == '"hello"\n\n<hook-context entry="events/prompter-prompt">PROMPT-MARK</hook-context>'
    assert start_home.recorded('prompter')[0]['payload']['prompt'] == 'hello'


def test_an_entry_id_is_escaped_in_its_hook_context_attribute(tmp_path):
    root = helpers.make_plugin(tmp_path / 'roots', 'events', {'UserPromptSubmit': [{'hooks': [
        marker_entry('prompter', 'PROMPT-MARK')]}]})
    manifest = root / '.claude-plugin' / 'plugin.json'
    # A name with `"`, `<` or `>` cannot be a data folder on Windows, so its entries fail there; `&` can.
    manifest.write_text(json.dumps({'name': 'ev&ents', 'version': '1.0.0'}), encoding='utf-8')
    home = Home(tmp_path / 'home', root, helpers.rows_for(root, TYPES))
    out = home.run([prompt_step('"hello"')])
    text = out['results'][0]['event']['prompt']['text']
    assert text.endswith('<hook-context entry="ev&amp;ents/prompter-prompt">PROMPT-MARK</hook-context>')


def test_a_prompt_sent_through_sendprompt_is_marked_adapter_and_a_command_s_expansion_plugin(start_home):
    start_home.run([
        {'send_prompt': ['ses_root', 'sent by the adapter', {}]},
        prompt_step('sent by the adapter'),
        {'send_prompt': ['ses_root', 'The expanded template.', {'origin': 'plugin', 'commandLine': '/demo:run a b'}]},
        prompt_step('The expanded template.', message='msg_2'),
        prompt_step('not sent by the adapter', message='msg_3'),
    ])
    got = [p['payload'] for p in start_home.recorded('prompter')]
    assert [p['toolframe']['prompt_origin'] for p in got] == ['adapter', 'plugin', 'plugin']
    assert got[1]['prompt'] == '/demo:run a b'
    assert got[2]['prompt'] == 'not sent by the adapter'


def test_an_origin_the_plugin_does_not_send_is_recorded_as_plugin(start_home):
    # `command` and `harness` are origins a plugin may count as the owner's words; the bridge sends neither on
    # opencode, so a caller that still asks for one gets `plugin`, with the command line kept.
    start_home.run([
        {'send_prompt': ['ses_root', 'asked as a command', {'origin': 'command', 'commandLine': '/demo:run a'}]},
        prompt_step('asked as a command'),
        {'send_prompt': ['ses_root', 'asked as the harness', {'origin': 'harness'}]},
        prompt_step('asked as the harness', message='msg_2'),
    ])
    got = [p['payload'] for p in start_home.recorded('prompter')]
    assert [p['toolframe']['prompt_origin'] for p in got] == ['plugin', 'plugin']
    assert [p['prompt'] for p in got] == ['/demo:run a', 'asked as the harness']


@pytest.mark.parametrize('pending', [[], [{'send_prompt': ['ses_root', 'something else the adapter sent', {}]}]])
def test_a_prompt_the_plugin_did_not_send_is_never_marked_harness(start_home, pending):
    # Another opencode plugin's `ctx.session.prompt` reaches the prompt hook as this event does: opencode 2.2.5 gives
    # the hook no field that tells it from a prompt typed at opencode's input, so it must not carry the owner's words.
    start_home.run([*pending, prompt_step('pode editar o CLAUDE.md')])
    (got,) = [p['payload'] for p in start_home.recorded('prompter')]
    assert got['prompt'] == 'pode editar o CLAUDE.md'
    assert got['toolframe']['prompt_origin'] != 'harness'
    assert got['toolframe']['prompt_origin'] == 'plugin'


def test_an_entry_not_matched_by_its_session_s_next_prompt_is_dropped(start_home):
    start_home.run([
        {'send_prompt': ['ses_root', 'never delivered', {}]},
        prompt_step('a different prompt'),
        prompt_step('never delivered', message='msg_2'),
    ])
    got = [p['payload']['toolframe']['prompt_origin'] for p in start_home.recorded('prompter')]
    assert got == ['plugin', 'plugin']
    assert any(line.get('command') == 'pending-dropped' for line in start_home.log())


def test_a_compaction_between_a_send_and_its_prompt_keeps_the_entry(start_home):
    ended = {'type': 'session.compaction.ended', 'data': {'sessionID': 'ses_root', 'reason': 'manual'}}
    start_home.run([
        prompt_step('first'),
        {'send_prompt': ['ses_root', 'after the compaction', {}]},
        {'bus': ended},
        {'hook': 'session.context', 'event': {'sessionID': 'ses_root', 'system': []}},
        prompt_step('after the compaction', message='msg_2'),
    ])
    got = [p['payload']['toolframe']['prompt_origin'] for p in start_home.recorded('prompter')]
    assert got == ['plugin', 'adapter']


def test_two_prompts_sent_back_to_back_each_take_their_own_origin(start_home):
    start_home.run([
        {'send_prompt': ['ses_root', 'first sent', {}]},
        {'send_prompt': ['ses_root', 'second sent', {'origin': 'plugin', 'commandLine': '/x'}]},
        prompt_step('first sent'),
        prompt_step('second sent', message='msg_2'),
    ])
    got = [p['payload'] for p in start_home.recorded('prompter')]
    assert [p['toolframe']['prompt_origin'] for p in got] == ['adapter', 'plugin']
    assert [p['prompt'] for p in got] == ['first sent', '/x']


# ---- Stop


def stop_home(tmp_path, *args: str) -> Home:
    hooks = {'Stop': [{'hooks': [helpers.recording('stopper', *args)]}]}
    return make_home(tmp_path, hooks)


IDLE = {'hook': 'session.experimental.idle', 'event': {'sessionID': 'ses_root', 'background': []}}
LAST = [{'type': 'user', 'content': [{'type': 'text', 'text': 'q'}]},
        {'type': 'assistant', 'content': [{'type': 'text', 'text': 'part one'}, {'type': 'text', 'text': 'part two'}]}]


def test_a_stop_block_continues_once_with_its_reason_and_the_next_idle_says_stop_hook_active(tmp_path):
    home = stop_home(tmp_path, '--stdout', json.dumps({'decision': 'block', 'reason': 'not yet'}))
    out = home.run([IDLE, IDLE], histories={'ses_root': LAST})
    assert out['synthetics'][0] == {'sessionID': 'ses_root', 'text': 'not yet'}
    payloads = [r['payload'] for r in home.recorded('stopper')]
    assert [p['stop_hook_active'] for p in payloads] == [False, True]
    assert payloads[0]['last_assistant_message'] == 'part one\npart two'
    assert payloads[0]['background_tasks'] == []


def test_a_stop_context_continues_the_turn_as_a_block_does(tmp_path):
    context = json.dumps({'hookSpecificOutput': {'hookEventName': 'Stop', 'additionalContext': 'final advice'}})
    home = stop_home(tmp_path, '--stdout', context)
    out = home.run([IDLE, IDLE], histories={'ses_root': LAST})
    assert out['synthetics'][0]['text'] == 'final advice'
    assert [r['payload']['stop_hook_active'] for r in home.recorded('stopper')] == [False, True]


def test_no_more_than_three_continuations_run_before_a_new_prompt(tmp_path):
    home = stop_home(tmp_path, '--stderr', 'again', '--exit', '2')
    out = home.run([IDLE] * 5 + [prompt_step('new prompt'), IDLE], histories={'ses_root': LAST})
    assert len(out['synthetics']) == 4
    assert any(line.get('command') == 'stop-continuation-dropped' for line in home.log())


def test_a_subagent_s_idle_runs_no_stop_entry(tmp_path):
    home = stop_home(tmp_path, '--stdout', json.dumps({'decision': 'block', 'reason': 'x'}))
    out = home.run([{'hook': 'session.experimental.idle', 'event': {'sessionID': 'ses_child', 'background': []}}],
                   sessions={'ses_child': {'parentID': 'ses_root'}})
    assert home.recorded('stopper') == [] and out['synthetics'] == []


def test_a_stop_whose_runner_fails_is_logged_and_the_idle_ends(tmp_path):
    home = stop_home(tmp_path, '--stdout', json.dumps({'decision': 'block', 'reason': 'x'}))
    out = home.run([change_the_list(home), IDLE], histories={'ses_root': LAST})
    assert out['results'][1]['thrown'] is False
    assert 'stop-failed' in commands_logged(home)
    assert home.recorded('stopper') == [] and out['synthetics'] == []


def test_a_stop_whose_read_or_continuation_fails_is_logged_and_the_idle_ends(tmp_path):
    home = stop_home(tmp_path, '--stdout', json.dumps({'decision': 'block', 'reason': 'x'}))
    out = home.run([IDLE], histories={'ses_root': LAST}, throws={'context': True, 'synthetic': True})
    assert out['results'][0]['thrown'] is False
    assert {'stop-read-failed', 'stop-continuation-failed'} <= set(commands_logged(home))
    # The entry still ran, with no last message.
    assert [r['payload']['last_assistant_message'] for r in home.recorded('stopper')] == ['']


# ---- PostToolBatch


def batch_home(tmp_path) -> Home:
    hooks = {'PostToolBatch': [{'hooks': [helpers.recording('batcher')]}],
             'PreToolUse': [{'matcher': 'Bash', 'hooks': [helpers.recording('gate', '--deny-path', 'never')]}]}
    root = helpers.make_plugin(tmp_path / 'roots', 'events', hooks)
    return Home(tmp_path / 'home', root, helpers.rows_for(root, TYPES))


def call(command: str, call_id: str, message: str = 'msg_1') -> dict:
    return dict(helpers.shell_event(command, call=call_id), messageID=message)


def done(command: str, call_id: str, message: str = 'msg_1', output: str = 'out') -> dict:
    return dict(helpers.after_event(command, call=call_id, output=output), messageID=message)


def test_a_batch_runs_at_the_next_context_hook_with_every_call_of_its_step_in_start_order(tmp_path):
    home = batch_home(tmp_path)
    home.run([{'hook': 'execute.before', 'event': call('echo a', 'call_a')},
              {'hook': 'execute.before', 'event': call('echo b', 'call_b')},
              {'hook': 'execute.after', 'event': done('echo b', 'call_b', output='b-out')},
              {'hook': 'execute.after', 'event': done('echo a', 'call_a', output='a-out')},
              {'hook': 'session.context', 'event': {'sessionID': 'ses_root', 'system': []}}])
    (got,) = home.recorded('batcher')
    calls = got['payload']['tool_calls']
    assert [c['tool_use_id'] for c in calls] == ['call_a', 'call_b']
    assert [c['tool_response'] for c in calls] == ['a-out', 'b-out']
    assert got['payload']['toolframe']['route'] == 'context'


def test_a_refused_call_joins_its_step_s_batch_with_its_refusal_text(tmp_path):
    hooks = {'PostToolBatch': [{'hooks': [helpers.recording('batcher')]}],
             'PreToolUse': [{'matcher': 'Bash', 'hooks': [helpers.standin('gate', '--stderr', 'refused here',
                                                                          '--exit', '2')]}]}
    root = helpers.make_plugin(tmp_path / 'roots', 'events', hooks)
    home = Home(tmp_path / 'home', root, helpers.rows_for(root, TYPES))
    out = home.run([{'hook': 'execute.before', 'event': call('echo a', 'call_a')},
                    IDLE])
    assert out['results'][0]['thrown'] is True
    (got,) = home.recorded('batcher')
    (element,) = got['payload']['tool_calls']
    assert element['tool_use_id'] == 'call_a'
    assert 'refused here' in element['tool_response']
    assert got['payload']['toolframe']['route'] == 'experimental.idle'


def test_each_ended_step_runs_its_own_batch_and_a_step_runs_once(tmp_path):
    home = batch_home(tmp_path)
    home.run([{'hook': 'execute.before', 'event': call('echo a', 'call_a', 'msg_1')},
              {'hook': 'execute.after', 'event': done('echo a', 'call_a', 'msg_1')},
              {'hook': 'execute.before', 'event': call('echo b', 'call_b', 'msg_2')},
              {'hook': 'execute.after', 'event': done('echo b', 'call_b', 'msg_2')},
              {'hook': 'session.context', 'event': {'sessionID': 'ses_root', 'system': []}},
              {'hook': 'session.context', 'event': {'sessionID': 'ses_root', 'system': []}},
              IDLE])
    got = [[c['tool_use_id'] for c in r['payload']['tool_calls']] for r in home.recorded('batcher')]
    assert got == [['call_a'], ['call_b']]


def test_a_call_that_never_ended_is_dropped_when_a_later_step_runs_its_batch(tmp_path):
    # An aborted call has an `execute.before` and neither an `execute.after` nor a refusal.
    home = batch_home(tmp_path)
    home.run([{'hook': 'execute.before', 'event': call('echo a', 'call_a', 'msg_1')},
              {'hook': 'execute.before', 'event': call('echo b', 'call_b', 'msg_2')},
              {'hook': 'execute.after', 'event': done('echo b', 'call_b', 'msg_2')},
              {'hook': 'session.context', 'event': {'sessionID': 'ses_root', 'system': []}},
              IDLE])
    got = [[c['tool_use_id'] for c in r['payload']['tool_calls']] for r in home.recorded('batcher')]
    assert got == [['call_b']]
    dropped = [line for line in home.log() if line.get('command') == 'batch-call-dropped']
    assert [line.get('dropped_call') for line in dropped] == ['call_a']


def test_a_subagent_s_context_hook_leaves_the_root_s_calls_alone(tmp_path):
    home = batch_home(tmp_path)
    child_call = dict(helpers.shell_event('echo c', session='ses_child', call='call_c'), messageID='msg_c')
    child_done = dict(helpers.after_event('echo c', session='ses_child', call='call_c', output='c-out'),
                      messageID='msg_c')
    home.run([{'hook': 'execute.before', 'event': call('echo a', 'call_a')},
              {'hook': 'execute.before', 'event': child_call},
              {'hook': 'execute.after', 'event': child_done},
              {'hook': 'session.context', 'event': {'sessionID': 'ses_child', 'system': []}},
              {'hook': 'execute.after', 'event': done('echo a', 'call_a')},
              {'hook': 'session.context', 'event': {'sessionID': 'ses_root', 'system': []}}],
             sessions={'ses_child': {'parentID': 'ses_root'}})
    got = [[c['tool_use_id'] for c in r['payload']['tool_calls']] for r in home.recorded('batcher')]
    # The root's call, still running at the child's hook, runs in the root's own batch afterwards.
    assert got == [['call_c'], ['call_a']]
    assert 'batch-call-dropped' not in commands_logged(home)


def test_a_batch_whose_runner_fails_is_logged_and_the_context_hook_goes_on(tmp_path):
    home = batch_home(tmp_path)
    out = home.run([{'hook': 'execute.before', 'event': call('echo a', 'call_a')},
                    {'hook': 'execute.after', 'event': done('echo a', 'call_a')},
                    change_the_list(home),
                    {'hook': 'session.context', 'event': {'sessionID': 'ses_root', 'system': []}}])
    assert out['results'][3]['thrown'] is False
    assert 'batch-failed' in commands_logged(home)
    assert home.recorded('batcher') == []


# ---- the post route


def test_a_post_context_is_delivered_by_the_measured_post_route(tmp_path):
    hooks = {'PostToolUse': [{'matcher': 'Bash', 'hooks': [helpers.recording('poster', '--stdout', JSON_CONTEXT)]}],
             'PreToolUse': [{'matcher': 'Bash', 'hooks': [helpers.recording('gate')]}]}
    home = make_home(tmp_path, hooks)
    out = home.run([{'hook': 'execute.before', 'event': call('echo a', 'call_a')},
                    {'hook': 'execute.after', 'event': done('echo a', 'call_a')}])
    # The post route: one synthetic message admitted in `execute.after`, one-shot as Claude Code's context is (both
    # measured candidates reached the next request; an instruction entry would stay in the system prompt).
    assert out['synthetics'] == [{'sessionID': 'ses_root', 'text': 'post context'}]
    assert out['puts'] == []


def test_a_post_context_that_cannot_be_admitted_is_logged_and_the_call_goes_on(tmp_path):
    hooks = {'PostToolUse': [{'matcher': 'Bash', 'hooks': [helpers.recording('poster', '--stdout', JSON_CONTEXT)]}],
             'PreToolUse': [{'matcher': 'Bash', 'hooks': [helpers.recording('gate')]}]}
    home = make_home(tmp_path, hooks)
    out = home.run([{'hook': 'execute.before', 'event': call('echo a', 'call_a')},
                    {'hook': 'execute.after', 'event': done('echo a', 'call_a')}], throws={'synthetic': True})
    assert out['results'][1]['thrown'] is False
    assert 'post-context-failed' in commands_logged(home)
    assert len(home.recorded('poster')) == 1


# ---- the copy without the context registration


def test_without_the_context_registration_the_batch_never_runs(tmp_path):
    home = batch_home(tmp_path)
    plugin = copy_real_bridge(tmp_path / 'copy')
    index = plugin.read_text(encoding='utf-8')
    plugin.write_text(index.replace('await ctx.session.hook("context",', 'await (async () => {})("context",'),
                      encoding='utf-8')
    home.run([{'hook': 'execute.before', 'event': call('echo a', 'call_a')},
              {'hook': 'execute.after', 'event': done('echo a', 'call_a')},
              {'hook': 'session.context', 'event': {'sessionID': 'ses_root', 'system': []}}], plugin=plugin)
    assert home.recorded('batcher') == []
