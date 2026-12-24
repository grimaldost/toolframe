"""The plugin under Node, with a stand-in of the plugin context opencode hands a plugin, and one plugin instance per
opencode process.

The stand-in context captures what the plugin delivers, so that output parity reads it: the prompt text after the
`prompt` hook (where the prompt route appends its blocks), every `ctx.session.instructions.entry.put`, every
`ctx.session.synthetic` and `ctx.session.prompt`, and the system parts the `context` hook pushes. It answers
`ctx.session.get` (the session's parent, its own folder and a fork) and `ctx.session.context` (the session's messages,
empty for a new session) from the state the replay set, and delivers bus events through `ctx.event.subscribe`.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path

# Imports the plugin once and keeps plugin instances, each set up with its own stand-in context; reads one JSON
# request per line on stdin and answers one JSON line on stdout. `env` replaces the process environment before a
# setup or a call, so the runner the plugin starts, and the entries below it, run under the fixture's environment.
# `parents` (at setup, and added to at a call) maps a child session to its parent for the stand-in `ctx.session.get`.
DRIVER = r'''
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";
const plugin = (await import(pathToFileURL(process.argv[2]).href)).default;
const instances = new Map();
const setEnv = (env) => {
  for (const key of Object.keys(process.env)) delete process.env[key];
  Object.assign(process.env, env);
};
const settle = async () => {
  for (let i = 0; i < 5; i++) await new Promise((resolve) => setImmediate(resolve));
};
const newCapture = () => ({ prompts: [], instructions: [], synthetic: [], system: [], sent: [] });
const callHook = async (instance, hook, event) => {
  const fn = instance?.hooks[hook];
  const started = Date.now();
  if (!fn) return { thrown: true, message: `no hook ${hook}`, ms: 0 };
  try {
    await fn(event);
    return { thrown: false, message: null, ms: Date.now() - started };
  } catch (error) {
    return { thrown: true, message: String(error?.message ?? error), ms: Date.now() - started };
  }
};
const makeContext = (message, instance) => ({
  location: { directory: message.directory },
  options: message.options,
  app: { name: "cli", version: message.version, channel: "latest" },
  tool: { hook: async (name, fn) => { instance.hooks[name] = fn; } },
  session: {
    hook: async (name, fn) => { instance.hooks["session." + name] = fn; },
    get: async (arg) => {
      const id = arg?.sessionID;
      const state = instance.sessions[id] ?? {};
      const answer = { id, location: { directory: state.directory ?? message.directory } };
      if (instance.parents[id]) answer.parentID = instance.parents[id];
      if (state.fork) answer.fork = state.fork;
      return answer;
    },
    context: async (arg) => structuredClone(instance.sessions[arg?.sessionID]?.messages ?? []),
    instructions: {
      entry: {
        put: async (arg, value) => {
          const put = typeof arg === "object" && arg !== null
            ? { sessionID: arg.sessionID ?? null, key: arg.key, value: arg.value }
            : { sessionID: null, key: arg, value };
          instance.capture.instructions.push(put);
        },
      },
    },
    synthetic: async (arg) => {
      instance.capture.synthetic.push({ sessionID: arg?.sessionID ?? null, text: arg?.text });
    },
    prompt: async (arg) => { instance.capture.sent.push({ sessionID: arg?.sessionID ?? null, text: arg?.text }); },
  },
  event: {
    subscribe: (options) => ({
      [Symbol.asyncIterator]() {
        return {
          next: () => new Promise((resolve) => {
            if (instance.bus.length) resolve({ value: instance.bus.shift(), done: false });
            else instance.waiting.push(resolve);
          }),
          return: async () => ({ done: true }),
        };
      },
    }),
  },
});
const deliver = (instance, event) => {
  const waiter = instance.waiting.shift();
  if (waiter) waiter({ value: event, done: false });
  else instance.bus.push(event);
};
const act = async (instance, actions) => {
  instance.capture = newCapture();
  const outcomes = [];
  for (const action of actions) {
    if (action.op === "session") {
      const state = instance.sessions[action.sessionID] ?? {};
      if ("messages" in action) state.messages = action.messages;
      if ("directory" in action) state.directory = action.directory;
      if ("fork" in action) state.fork = action.fork;
      instance.sessions[action.sessionID] = state;
    } else if (action.op === "bus") {
      deliver(instance, action.event);
      await settle();
    } else if (action.op === "context") {
      const base = { type: "text", text: "the harness's own system message" };
      const event = { sessionID: action.sessionID, agent: "build",
        model: { id: "stub-model", providerID: "stub", variant: "default" }, system: [base] };
      const outcome = await callHook(instance, "session.context", event);
      const added = event.system.slice(1);
      instance.capture.system.push(...added.map((part) => (typeof part === "string" ? part : part?.text)));
      outcomes.push({ ...outcome, hook: "session.context" });
    } else if (action.op === "hook") {
      const event = structuredClone(action.event);
      const before = action.hook === "session.prompt" ? event?.prompt?.text : undefined;
      const outcome = await callHook(instance, action.hook, event);
      if (action.hook === "session.prompt") instance.capture.prompts.push({ before, after: event?.prompt?.text });
      outcomes.push({ ...outcome, hook: action.hook });
    } else {
      throw new Error(`unknown action ${action.op}`);
    }
  }
  await settle();
  return { outcomes, capture: instance.capture };
};
const handle = async (message) => {
  if (message.op === "setup") {
    setEnv(message.env);
    const instance = { hooks: {}, parents: { ...(message.parents ?? {}) }, sessions: {}, bus: [], waiting: [],
      capture: newCapture() };
    await plugin.setup(makeContext(message, instance));
    instances.set(message.key, instance);
    return { hooks: Object.keys(instance.hooks) };
  }
  if (message.op === "call") {
    setEnv(message.env);
    const instance = instances.get(message.key);
    if (instance && message.parents) Object.assign(instance.parents, message.parents);
    return callHook(instance, message.hook, message.event);
  }
  if (message.op === "act") {
    setEnv(message.env);
    const instance = instances.get(message.key);
    if (!instance) throw new Error(`no instance ${message.key}`);
    if (message.parents) Object.assign(instance.parents, message.parents);
    return act(instance, message.actions);
  }
  if (message.op === "batch") {
    setEnv(message.env);
    const instance = instances.get(message.key);
    const results = new Array(message.calls.length);
    let next = 0;
    const worker = async () => {
      while (next < message.calls.length) {
        const index = next++;
        results[index] = await callHook(instance, message.calls[index].hook, message.calls[index].event);
      }
    };
    await Promise.all(Array.from({ length: Math.max(1, message.concurrency) }, worker));
    return { results };
  }
  if (message.op === "drop") {
    const instance = instances.get(message.key);
    for (const waiter of instance?.waiting ?? []) waiter({ value: undefined, done: true });
    instances.delete(message.key);
    return {};
  }
  throw new Error(`unknown request ${message.op}`);
};
for await (const line of createInterface({ input: process.stdin })) {
  if (!line.trim()) continue;
  const message = JSON.parse(line);
  let answer;
  try {
    answer = { id: message.id, ok: true, ...(await handle(message)) };
  } catch (error) {
    answer = { id: message.id, ok: false, error: String(error?.stack ?? error) };
  }
  process.stdout.write(JSON.stringify(answer) + "\n");
}
'''

CONCURRENCY = 8
RUNNER_COMMANDS = {'PreToolUse': 'pre', 'PostToolUse': 'post', 'UserPromptSubmit': 'prompt',
                   'SessionStart': 'session-start', 'Stop': 'stop', 'PostToolBatch': 'batch'}


class RunError(Exception):
    """The replay could not run a corpus as it must: its entries' records fail with this problem."""


def node_env(env: dict) -> dict:
    """The environment of the Node process: the fixture's, with no `SHELL`, as opencode 2.2.5 ran with it unset."""
    return {key: value for key, value in env.items() if key.upper() != 'SHELL'}


class Node:
    """One Node process running the driver over the plugin of a bridge folder."""

    def __init__(self, plugin: Path, work: Path) -> None:
        found = shutil.which('node')
        if not found:
            raise RunError('node is not on PATH: the replay drives the opencode plugin under Node')
        driver = work / 'driver.mjs'
        driver.write_text(DRIVER, encoding='utf-8')
        self.stderr = open(work / f'node-{time.monotonic_ns()}.err', 'wb')  # noqa: SIM115 - closed in close()
        self.process = subprocess.Popen([found, str(driver), str(plugin)], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=self.stderr, env=node_env(dict(os.environ)),
                                        cwd=str(work))
        self.lines: queue.Queue = queue.Queue()
        self.last = 0
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def request(self, message: dict, timeout: float) -> dict:
        self.last += 1
        self.process.stdin.write((json.dumps({**message, 'id': self.last}) + '\n').encode('utf-8'))
        self.process.stdin.flush()
        deadline = time.monotonic() + timeout
        while True:
            try:
                line = self.lines.get(timeout=max(0.1, deadline - time.monotonic()))
            except queue.Empty:
                raise RunError(f'the Node driver gave no answer to {message["op"]} within {timeout:g} s') from None
            if line is None:
                raise RunError(f'the Node driver ended during {message["op"]}')
            try:
                answer = json.loads(line)
            except ValueError:
                continue
            if isinstance(answer, dict) and answer.get('id') == self.last:
                break
        if not answer.get('ok'):
            raise RunError(f'the Node driver failed on {message["op"]}: {answer.get("error")}')
        return answer

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.process.stdin.close()
        try:
            self.process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=20)
        self.stderr.close()


class Instance:
    """One plugin instance, standing for one opencode process's plugin: its options, data folder and runner log.

    `data` names the data folder; a new process of the same session (a SessionStart of startup or resume) reuses its
    predecessor's. The replay starts no session through the launcher, so the options carry `test_no_launcher`."""

    def __init__(self, run, key: str, agent_folder: str, env: dict, parents: dict | None = None,
                 data: Path | None = None, version: str | None = None) -> None:
        self.run, self.key, self.agent_folder = run, key, agent_folder
        self.data = data or run.work / 'opencode' / key / 'data'
        options = {'plugin_roots': [str(root) for root in run.roots], 'data_folder': str(self.data),
                   'python': run.python, 'allowed_list': str(run.candidate_list), 'test_no_launcher': True}
        run.node.request({'op': 'setup', 'key': key, 'directory': agent_folder, 'options': options,
                          'version': version or run.version, 'parents': parents or {}, 'env': node_env(env)},
                         timeout=120)
        try:
            self.plan = json.loads((self.data / 'last-plan.json').read_text(encoding='utf-8'))
        except (OSError, ValueError) as error:
            raise RunError(f'the plugin set up with no plan from the runner: {error}') from error
        found = self.plan.get('harness_version')
        if run.plan_version is None:
            run.plan_version = found
        if found != run.version:
            raise RunError(f'the plugin\'s plan reports opencode {found!r}, not the replayed {run.version}')
        if self.plan.get('ok') is not True:
            raise RunError(f'the plugin\'s plan failed: {self.plan.get("error")}')
        self.offset = 0
        self.lines: dict[tuple[str, str], dict] = {}
        self.ordered: list[dict] = []
        path = self.data / 'bridge-log.jsonl'
        if path.is_file():
            # A new process of the same session: its predecessor's lines are not this instance's.
            self.offset = path.stat().st_size

    def call(self, hook: str, event: dict, env: dict, parents: dict | None = None) -> dict:
        """Run one hook of the plugin on one event; its outcome, `{thrown, message, ms}`. `parents` adds child
        sessions to the stand-in context's map first."""
        return self.run.node.request({'op': 'call', 'key': self.key, 'hook': hook, 'event': event,
                                      'env': node_env(env), 'parents': parents or {}}, timeout=300)

    def act(self, actions: list[dict], env: dict, parents: dict | None = None) -> dict:
        """Run a list of actions (`convert.to_actions`); the hooks' outcomes, the capture, and the runner's log lines
        written meanwhile."""
        self._read_lines()
        start = len(self.ordered)
        answer = self.run.node.request({'op': 'act', 'key': self.key, 'actions': actions, 'env': node_env(env),
                                        'parents': parents or {}}, timeout=120 + 120 * len(actions))
        self._read_lines()
        return {'outcomes': answer.get('outcomes') or [], 'capture': answer.get('capture') or {},
                'lines': self.ordered[start:]}

    def batch(self, calls: list[dict], env: dict) -> list[dict]:
        return self.run.node.request({'op': 'batch', 'key': self.key, 'calls': calls, 'env': node_env(env),
                                      'concurrency': CONCURRENCY}, timeout=120 + 20 * len(calls))['results']

    def drop(self) -> None:
        self.run.node.request({'op': 'drop', 'key': self.key}, timeout=30)

    def planned(self, event_name: str, kind: str | None) -> list[str]:
        """The plan's entries for an event, and for a tool event the ones covering the call's type."""
        tool_event = event_name in ('PreToolUse', 'PostToolUse')
        return [e['entry'] for e in self.plan.get('entries', [])
                if e.get('event') == event_name and (not tool_event or kind in e.get('types', []))]

    def _read_lines(self) -> None:
        path = self.data / 'bridge-log.jsonl'
        if not path.is_file():
            return
        with open(path, 'rb') as handle:
            handle.seek(self.offset)
            chunk = handle.read()
        whole = chunk[:chunk.rfind(b'\n') + 1]
        self.offset += len(whole)
        for raw in whole.splitlines():
            with contextlib.suppress(ValueError):
                line = json.loads(raw)
                if isinstance(line, dict) and line.get('source') == 'runner':
                    self.lines[(line.get('command'), line.get('call_id'))] = line
                    self.ordered.append(line)

    def line(self, command: str, call_id: str) -> dict | None:
        if (command, call_id) not in self.lines:
            self._read_lines()
        return self.lines.get((command, call_id))

    def ending(self, event_name: str, entry: str, kind: str | None, *, call_id: str | None = None,
               lines: list[dict] | None = None) -> tuple[dict | None, str]:
        """The entry's ending in the runner's log line for one call, and a note when it is missing. The line is the
        one of the event's runner command whose call id is `call_id`, else, among `lines` (the lines written during
        the call), the first of that command."""
        command = RUNNER_COMMANDS[event_name]
        line = self.line(command, call_id) if call_id is not None else None
        if line is None and lines is not None:
            line = next((item for item in lines if item.get('command') == command and item.get('call_id') == call_id),
                        None) or next((item for item in lines if item.get('command') == command), None)
        if line is None:
            return None, 'no log line'
        endings = {e.get('entry'): e for e in line.get('entries', []) if isinstance(e, dict)}
        lacking = [name for name in self.planned(event_name, kind) if name not in endings]
        if lacking or entry not in endings:
            return None, f'its log line lacks {", ".join(lacking or [entry])}'
        return endings[entry], ''
