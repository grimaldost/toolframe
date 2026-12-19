"""The parity replay: each listed hook entry's calls, run as Claude Code runs the script and as opencode reaches it
through the bridge's plugin, with their decisions compared.

    python -m toolframe.bridge.parity --craft <craft-collection root> --adapter <a bridge folder> --out <folder>
        [--write] [--entry <entry id> ...]

For each entry below (`TARGETS`) the same calls run two ways:

- directly, with the payload Claude Code sends (`tool_name` `Bash` or `PowerShell`), as the script's own tests run
  it, from the craft-collection clone given in `--craft`;
- as opencode events driven through the plugin `<adapter>/opencode/index.js` under Node, with a stand-in of the plugin
  context opencode hands a plugin, so that the typing by the type table, the envelope, the root lookup,
  `execute.after` and the prompt hook are all on the path, with the adapter's runner and the entries' processes below
  them. A Claude Code shell call becomes a `shell` event whose input holds its `command` (and, when the call's
  folder is not the session's, `workdir` naming it, as opencode gives a call a folder other than the session's); the
  copied shell rule reads no shell key (opencode 2.2.5 lets a plugin read none, and the Node process has no
  `SHELL`), so the payload's `toolframe.shell` is `unknown` and the gates read the command in both dialects. A
  `PostToolUse` call becomes `execute.after`: a dict result's `stdout` is a completed call's output with exit 0 (an
  empty one written `(no output)`, as opencode writes it), and a result given as text is a completed call's output
  with exit 1. A `UserPromptSubmit` call becomes the prompt event, its text in the pair of double quotes opencode
  2.2.5 adds to a prompt given on its command line.

The calls:

- engineering-discipline's `uv_enforce` entry: every command its own tests pass to `verdict`, collected by running
  those tests with `verdict` wrapped by a recorder, in a folder holding `uv.lock`, in a folder whose
  `pyproject.toml` names `[tool.uv]` and in a plain folder, with `CLAUDE_ALLOW_PIP` unset and set to `1`; the same
  commands with the session's folder plain and `workdir` naming a uv folder inside it, given absolute and relative,
  and the reverse, against the direct side's `cwd` set to that working folder; and the probe round's recorded
  `execute.before` events of opencode, replayed in a uv folder as they were recorded there.
- session-workflow's `series_guard` and `owner_acts_gate` entries: their own test modules, run in this process with
  the fixture's runner (`Box.run`, `Sandbox.run`) replaced by a recorder that runs the call as the fixture does and
  then sends it through the plugin. Each fixture instance gets its own plugin instance, set up when its first call
  is replayed with that call's folder as the session's folder, and its own fresh data folder; each call runs, on both
  sides, under the environment the fixture gives it, the direct side keeping the fixture's own `CLAUDE_PLUGIN_DATA`.
  Every second `PreToolUse` and `PostToolUse` call of each fixture session, by its order in that session and
  starting with the second, comes on the opencode side from a child session of it (`<session>-child`, which the
  stand-in context gives the session as its parent), so the plugin's root lookup is on the compared path; Claude
  Code gives a subagent's call the main session's id, so the direct side is unchanged. Prompts stay on the root.

Every listed entry for the call's event and type runs on each opencode call. A `PreToolUse` entry's opencode decision
is its own ending in the runner's log line for the call, matched by the call's id; decisions compare as deny or no
opinion (`ask` reads as deny), and two denies compare by their channel too (exit 0 with a JSON deny, or exit 2). The
`PostToolUse` and `UserPromptSubmit` entries decide nothing: on both sides their own ending must be exit 0 with empty
stdout (on the opencode side, which logs no stdout, exit 0 with no opinion and no reason), and their record passes
only when at least one `PreToolUse` record of the same plugin was judged in the run and every such record passes,
since their state shows only in those later decisions. A failure on either side, a call with no log line, or a line
that lacks an entry the plan lists for the call's event and type, fails the entry's record. Every difference must be
one of `LISTED_ROWS` (the two-dialect reading of a command whose shell is not known), matched by its command, the tool
Claude Code read it in, and its direction; a difference not listed fails, and so does a listed row that no longer
differs.

The adapter's enforcing layer is compared too, on every replayed call. For a `PreToolUse` call the runner's log line
must decide deny exactly when one of its endings is a deny, an ask or a failure, or its refusals are not empty; the
plugin's `execute.before` must throw exactly when that decision is deny, and its message must hold each denying
entry's reason. A `PostToolUse` or `UserPromptSubmit` hook must not throw. A mismatch fails every record of the call's
plugin and event. The plan the plugin built must report the opencode version the replay drives, and the records take
their opencode version from it.

Skipped, each class counted on its own, and counted in every record of the test module that made the call: a call to
a file tool (`Edit`, `Write`, `MultiEdit`, `NotebookEdit`), which the type table does not type in this phase; a
payload that is not a JSON object; a payload with no string `session_id`; a result carrying `backgroundTaskId`, which
opencode has no counterpart for; and a call naming a tool other than Claude Code's shell and file tools, which no
listed entry's matcher names. Any other call that is not replayed fails the run.

The clone's two plugin folders must show no change before the run, and no new path after it, ignored files included.

The first passing run fixes each record's counts: a run whose counts differ from those of the record under
`<adapter>/allowed/parity/` for the same plugin version and hooks digest fails.

Each run writes one record per entry to `--out`, named `<plugin>--<script stem>-<pre|post|prompt>.json`, holding the
craft-collection commit, the plugin's version and hooks digest, the opencode version and its type table row (by its
version label), the adapter digest, the counts, the listed rows, the seconds the entry's calls took, and the verdict;
a failing record also holds its problems. It exits 0 only when every record passes. `--write`, on a passing run of
every entry, also writes the records to `<adapter>/allowed/parity/` and their rows to `<adapter>/allowed/opencode.toml`.
`--entry` replays only the named entries' calls, under a list of their rows alone, and writes nothing to the adapter.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import importlib.util
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
VERSION = '2.2.5'  # the opencode version the type table was measured on, and the one the replay drives
TARGETS = {
    'engineering-discipline/uv_enforce-pre': ['shell'],
    'session-workflow/series_guard-pre': ['shell'],
    'session-workflow/series_guard-post': ['shell'],
    'session-workflow/owner_acts_gate-pre': ['shell'],
    'session-workflow/owner_acts_gate-prompt': [],
}
SHELL_TOOLS = ('Bash', 'PowerShell')
FILE_TOOLS = ('Edit', 'Write', 'MultiEdit', 'NotebookEdit')
SKIPS = ('skip_file_tool', 'skip_unreadable', 'skip_no_session', 'skip_background', 'skip_foreign_tool')
COUNTS = ('calls', 'equal', 'listed', *SKIPS)
DIRECTIONS = ('opencode allows', 'opencode denies')
HOOKS = {'PreToolUse': 'execute.before', 'PostToolUse': 'execute.after', 'UserPromptSubmit': 'session.prompt'}
RUNNER_COMMANDS = {'PreToolUse': 'pre', 'PostToolUse': 'post', 'UserPromptSubmit': 'prompt'}
SUFFIXES = {'PreToolUse': 'pre', 'PostToolUse': 'post', 'UserPromptSubmit': 'prompt'}
CONCURRENCY = 8

# The differences the two-dialect reading makes: a call Claude Code reads in its tool's one dialect, read on opencode
# in both, since no rule read from opencode 2.2.5's event can tell the program. Each row: the entry, the command, the
# tool Claude Code read it in (its dialect), the direction (which side the opencode decision moved to) and why. A
# difference matches a row only by all three of command, tool and direction.
LISTED_ROWS: tuple[dict, ...] = (
    {
        'entry': 'session-workflow/series_guard-pre',
        'command': 'Set-Location ..\\or; gh pr create --fill',
        'tool': 'PowerShell',
        'direction': 'opencode allows',
        'reason': 'Claude Code reads this PowerShell call in PowerShell, which finds the create in the recorded '
                  'repository; the series gate denies on opencode only when both readings deny, and the bash '
                  'reading takes the backslash as an escape and resolves the folder to ..or under the starting '
                  'folder, which does not exist, so the repository lookup climbs to the enclosing repository, the '
                  'one the command runs from, which has no recorded pull request, and that reading allows.',
    },
    {
        'entry': 'session-workflow/owner_acts_gate-pre',
        'command': "cat > fix.ps1 <<'EOF'\nclaude plugin update x@y\nsetx FOO 1\n"
                   "[Environment]::SetEnvironmentVariable('BAR', '1', 'User')\n"
                   'git config --global user.name "A B"\nEOF',
        'tool': 'Bash',
        'direction': 'opencode denies',
        'reason': 'Claude Code reads this Bash call in bash, where a heredoc writes a script to a file; the owner '
                  'gate denies on opencode when either reading denies, and the PowerShell reading has no heredoc '
                  'and reads the body lines as commands, each opening with an owner act.',
    },
)


# ---- classing a recorded call


def classify(data: bytes) -> str:
    """`replay`, a skip class, or `unhandled` (a call in no class, which fails the run)."""
    try:
        payload = json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        return 'skip_unreadable'
    if not isinstance(payload, dict):
        return 'skip_unreadable'
    if not isinstance(payload.get('session_id'), str):
        return 'skip_no_session'
    event = payload.get('hook_event_name')
    if event == 'UserPromptSubmit':
        return 'replay'
    if event not in ('PreToolUse', 'PostToolUse'):
        return 'unhandled'
    tool = payload.get('tool_name')
    if tool in FILE_TOOLS:
        return 'skip_file_tool'
    if tool not in SHELL_TOOLS:
        return 'skip_foreign_tool'
    response = payload.get('tool_response')
    if event == 'PostToolUse' and isinstance(response, dict) and 'backgroundTaskId' in response:
        return 'skip_background'
    return 'replay'


# ---- reading each side's ending


def direct_decision(code: int | None, stdout: bytes) -> str:
    """A script's ending as Claude Code reads it: exit 2, or exit 0 with a deny, ask or block on stdout, is a deny;
    exit 0 otherwise is no opinion; anything else is a failure, which no comparison accepts."""
    if code == 2:
        return 'deny'
    if code != 0:
        return 'failure'
    try:
        answer = json.loads(stdout.decode('utf-8', 'replace')) if stdout.strip() else None
    except ValueError:
        return 'no-opinion'
    if not isinstance(answer, dict):
        return 'no-opinion'
    specific = answer.get('hookSpecificOutput')
    decision = specific.get('permissionDecision') if isinstance(specific, dict) else None
    if decision in ('deny', 'ask') or answer.get('decision') == 'block':
        return 'deny'
    return 'no-opinion'


def ending_decision(ending: dict) -> str:
    """An entry's ending in the runner's log as a decision: `ask` is decided as a deny there too."""
    kind = ending.get('ending') if isinstance(ending, dict) else None
    return {'deny': 'deny', 'ask': 'deny', 'no-opinion': 'no-opinion'}.get(kind, 'failure')


def direct_clean(code: int | None, stdout: bytes) -> bool:
    return code == 0 and stdout == b''


def ending_clean(ending: dict | None) -> bool:
    """The opencode side of exit 0 with empty stdout: the log keeps no stdout, so exit 0, no opinion, no reason (an
    entry that printed text that is not JSON gets a reason)."""
    return (isinstance(ending, dict) and ending.get('exit_code') == 0 and ending.get('ending') == 'no-opinion'
            and not ending.get('reason'))


DENYING = ('deny', 'ask', 'failure')


def _short(text: object) -> str:
    text = str(text)
    return repr(text if len(text) <= 200 else text[:197] + '...')


def enforcement_problems(event_name: str, line: dict | None, outcome: dict) -> list[str]:
    """What the adapter's enforcing layer did wrong on one replayed call, or nothing.

    For a `PreToolUse` call, `line` is the runner's log line for it and `outcome` the plugin hook's
    (`{thrown, message}`): the line's decision must be `deny` exactly when one of its endings is a deny, an ask or a
    failure or its refusals are not empty; the plugin must have thrown exactly when that decision is `deny`; and a
    thrown message must hold each denying entry's reason. For a `PostToolUse` or `UserPromptSubmit` call the plugin's
    hook must not have thrown."""
    thrown = not isinstance(outcome, dict) or bool(outcome.get('thrown'))
    message = str(outcome.get('message') or '') if isinstance(outcome, dict) else ''
    if event_name != 'PreToolUse':
        return [f'the plugin\'s {HOOKS[event_name]} hook threw ({_short(message)}), where it must not throw'] if thrown \
            else []
    if not isinstance(line, dict):
        return ['the runner wrote no log line for the call, so its decision and the plugin\'s throw cannot be compared']
    endings = [ending for ending in line.get('entries') or [] if isinstance(ending, dict)]
    denying = [ending for ending in endings if ending.get('ending') in DENYING]
    expected = 'deny' if denying or line.get('refusals') else 'none'
    decision = line.get('decision')
    problems = []
    if decision != expected:
        problems.append(f'the runner\'s decision is {decision!r}, where its endings and refusals make it {expected!r}')
    if decision == 'deny' and not thrown:
        problems.append('the runner\'s decision is deny, and the plugin\'s execute.before did not throw')
    elif decision != 'deny' and thrown:
        problems.append(f'the plugin\'s execute.before threw ({_short(message)}), and the runner\'s decision is '
                        f'{decision!r}, not deny')
    if thrown:
        for ending in denying:
            reason = str(ending.get('reason') or '')
            if reason not in message:
                problems.append(f'the plugin threw without the reason of {ending.get("entry")}: {_short(reason)}')
    return problems


# ---- a Claude Code call as opencode delivers it


def _output(response: object) -> tuple[str, int]:
    if isinstance(response, str):
        return response, 1
    stdout = response.get('stdout') if isinstance(response, dict) else None
    return (stdout if isinstance(stdout, str) and stdout else '(no output)'), 0


def to_event(payload: dict, *, call_id: str, agent_folder: str) -> tuple[str, dict]:
    """The plugin hook and the opencode event that carry a Claude Code call: `call_id` is the event's `id`, or a
    prompt's `messageID`."""
    event_name = payload.get('hook_event_name')
    session = payload.get('session_id')
    if event_name == 'UserPromptSubmit':
        text = payload.get('prompt')
        return HOOKS[event_name], {'sessionID': session, 'messageID': call_id,
                                   'prompt': {'text': f'"{text}"' if isinstance(text, str) else text, 'files': []},
                                   'delivery': 'steer'}
    tool_input = payload.get('tool_input')
    command = tool_input.get('command') if isinstance(tool_input, dict) else None
    data = {'command': command}
    cwd = payload.get('cwd')
    if isinstance(cwd, str) and cwd and cwd != agent_folder:
        data['workdir'] = cwd
    event = {'tool': 'shell', 'sessionID': session, 'agent': 'build', 'messageID': f'msg_{call_id}', 'id': call_id,
             'input': data}
    if event_name == 'PostToolUse':
        text, code = _output(payload.get('tool_response'))
        event.update(status='completed', result={
            'output': {'exit': code, 'truncated': False, 'output': text, 'status': 'completed'},
            'content': [{'type': 'text', 'text': text}],
            'metadata': {'status': 'completed', 'truncated': False, 'exit': code}})
    return HOOKS[event_name], event


# ---- judging a record


def _label(call: dict) -> str:
    text = str(call.get('command'))
    return repr(text if len(text) <= 120 else text[:117] + '...')


def judge(entry: str, calls: list[dict], skips: dict, *, listed_rows: list[dict], pinned: dict | None,
          pre_passed: bool | None) -> dict:
    """The counts, listed rows, verdict and problems of one entry's record.

    `calls` holds one `{command, tool, direct, opencode, direct_exit, opencode_exit}` per replayed call: for a
    PreToolUse entry each side is `deny`, `no-opinion` or `failure`; for the others `clean` or `unclean`; the opencode
    side is `missing` when its log line is absent or lacks a listed entry (with the details in `note`). `tool` is the
    tool Claude Code read the call in, and the exits are each side's exit code, which tell a deny's channel (exit 0
    with a JSON deny, or exit 2). `pre_passed` is whether the PreToolUse records of the entry's plugin judged in the
    same run all passed, and None when none was judged."""
    deciding = entry.endswith('-pre')
    rows = [row for row in listed_rows if row['entry'] == entry]
    seen = [0] * len(rows)
    problems: list[str] = []
    counts = dict.fromkeys(COUNTS, 0)
    counts.update({name: int(skips.get(name, 0)) for name in SKIPS})
    for call in calls:
        counts['calls'] += 1
        direct, opencode = call['direct'], call['opencode']
        if opencode == 'missing':
            problems.append(f'{_label(call)}: the opencode side has no log line for the call, or its line lacks an '
                            f'entry the plan lists ({call.get("note", "")})')
            continue
        if not deciding:
            if direct == opencode == 'clean':
                counts['equal'] += 1
            else:
                problems.append(f'{_label(call)}: Claude Code {direct}, opencode {opencode}; this entry must end '
                                'with exit 0 and empty stdout on both sides')
            continue
        if 'failure' in (direct, opencode):
            problems.append(f'{_label(call)}: Claude Code {direct}, opencode {opencode}; a failure decides nothing')
            continue
        if direct == opencode:
            if direct == 'deny' and call.get('direct_exit') != call.get('opencode_exit'):
                problems.append(f'{_label(call)}: both sides deny, on another channel (Claude Code exit '
                                f'{call.get("direct_exit")}, opencode exit {call.get("opencode_exit")}), a difference '
                                'not listed')
                continue
            counts['equal'] += 1
            continue
        direction = DIRECTIONS[1] if opencode == 'deny' else DIRECTIONS[0]
        match = next((i for i, row in enumerate(rows)
                      if row['command'] == call['command'] and row['tool'] == call.get('tool')
                      and row['direction'] == direction), None)
        if match is None:
            problems.append(f'{_label(call)}: Claude Code {direct}, opencode {opencode} ({direction}), a difference '
                            'not listed')
            continue
        seen[match] += 1
        counts['listed'] += 1
    for row, hits in zip(rows, seen):
        if not hits:
            problems.append(f'listed row {_label(row)} ({row["direction"]}) no longer differs')
    if counts['calls'] == 0:
        problems.append('no call was replayed for this entry')
    if not deciding and pre_passed is None:
        problems.append('no PreToolUse record of the plugin judged this entry\'s state in this run, and that state '
                        'shows only in those decisions')
    elif not deciding and not pre_passed:
        problems.append('a PreToolUse record of the same plugin did not pass, and this entry\'s state shows only in '
                        'those decisions')
    if pinned is not None and dict(pinned) != counts:
        problems.append(f'the counts {counts} differ from the first passing run\'s {dict(pinned)}')
    return {'counts': counts, 'listed_rows': [{k: row[k] for k in ('command', 'direction', 'reason')} for row in rows],
            'verdict': 'fail' if problems else 'pass', 'problems': problems}


# ---- the plugin under Node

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
const handle = async (message) => {
  if (message.op === "setup") {
    setEnv(message.env);
    const hooks = {};
    const parents = { ...(message.parents ?? {}) };
    const ctx = {
      location: { directory: message.directory },
      options: message.options,
      app: { name: "cli", version: message.version, channel: "latest" },
      tool: { hook: async (name, fn) => { hooks[name] = fn; } },
      session: {
        hook: async (name, fn) => { hooks["session." + name] = fn; },
        get: async (arg) => {
          const id = arg?.sessionID;
          return parents[id] ? { id, parentID: parents[id] } : { id };
        },
      },
    };
    await plugin.setup(ctx);
    instances.set(message.key, { hooks, parents });
    return { hooks: Object.keys(hooks) };
  }
  if (message.op === "call") {
    setEnv(message.env);
    const instance = instances.get(message.key);
    if (instance && message.parents) Object.assign(instance.parents, message.parents);
    return callHook(instance, message.hook, message.event);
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
    """One plugin instance, standing for one opencode session's plugin: its options, data folder and runner log."""

    def __init__(self, run: Run, key: str, agent_folder: str, env: dict, parents: dict | None = None) -> None:
        self.run, self.key, self.agent_folder = run, key, agent_folder
        self.data = run.work / 'opencode' / key / 'data'
        options = {'plugin_roots': [str(root) for root in run.roots], 'data_folder': str(self.data),
                   'python': run.python, 'allowed_list': str(run.candidate_list)}
        run.node.request({'op': 'setup', 'key': key, 'directory': agent_folder, 'options': options,
                          'version': VERSION, 'parents': parents or {}, 'env': node_env(env)}, timeout=120)
        try:
            self.plan = json.loads((self.data / 'last-plan.json').read_text(encoding='utf-8'))
        except (OSError, ValueError) as error:
            raise RunError(f'the plugin set up with no plan from the runner: {error}') from error
        version = self.plan.get('harness_version')
        if run.plan_version is None:
            run.plan_version = version
        if version != VERSION:
            raise RunError(f'the plugin\'s plan reports opencode {version!r}, not the replayed {VERSION}')
        if self.plan.get('ok') is not True:
            raise RunError(f'the plugin\'s plan failed: {self.plan.get("error")}')
        self.offset = 0
        self.lines: dict[tuple[str, str], dict] = {}

    def call(self, hook: str, event: dict, env: dict, parents: dict | None = None) -> dict:
        """Run one hook of the plugin on one event; its outcome, `{thrown, message, ms}`. `parents` adds child
        sessions to the stand-in context's map first."""
        return self.run.node.request({'op': 'call', 'key': self.key, 'hook': hook, 'event': event,
                                      'env': node_env(env), 'parents': parents or {}}, timeout=300)

    def batch(self, calls: list[dict], env: dict) -> list[dict]:
        return self.run.node.request({'op': 'batch', 'key': self.key, 'calls': calls, 'env': node_env(env),
                                      'concurrency': CONCURRENCY}, timeout=120 + 20 * len(calls))['results']

    def drop(self) -> None:
        self.run.node.request({'op': 'drop', 'key': self.key}, timeout=30)

    def planned(self, event_name: str) -> list[str]:
        return [e['entry'] for e in self.plan.get('entries', [])
                if e.get('event') == event_name and (event_name == 'UserPromptSubmit' or 'shell' in e.get('types', []))]

    def _line(self, command: str, call_id: str) -> dict | None:
        path = self.data / 'bridge-log.jsonl'
        if (command, call_id) not in self.lines and path.is_file():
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
        return self.lines.get((command, call_id))

    def value(self, event_name: str, call_id: str, entry: str) -> tuple[str, str, int | None]:
        """The opencode side of one call for `entry`, read from the runner's log line: its decision, a note when
        missing, and the entry's exit code."""
        line = self._line(RUNNER_COMMANDS[event_name], call_id)
        if line is None:
            return 'missing', 'no log line', None
        endings = {e.get('entry'): e for e in line.get('entries', []) if isinstance(e, dict)}
        lacking = [name for name in self.planned(event_name) if name not in endings]
        if lacking or entry not in endings:
            return 'missing', f'its log line lacks {", ".join(lacking or [entry])}', None
        code = endings[entry].get('exit_code')
        if event_name == 'PreToolUse':
            return ending_decision(endings[entry]), '', code
        return ('clean' if ending_clean(endings[entry]) else 'unclean'), '', code

    def enforce(self, event_name: str, call_id: str, outcome: dict) -> list[str]:
        """The problems of the adapter's enforcing layer on one call (`enforcement_problems`)."""
        line = self._line(RUNNER_COMMANDS[event_name], call_id) if event_name == 'PreToolUse' else None
        return enforcement_problems(event_name, line, outcome)


# ---- the corpora


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _import_from(folder: Path, name: str):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
    return importlib.import_module(name)


def _run_tests(module) -> list[str]:
    """Run every `test_*` function of a test module; the failures, by name."""
    failed = []
    for name, fn in sorted(vars(module).items()):
        if name.startswith('test_') and callable(fn):
            try:
                fn()
            except Exception as error:  # noqa: BLE001 - a core test that fails is the corpus's problem
                failed.append(f'the core test {name} failed: {type(error).__name__}: {str(error)[:300]}')
    return failed


def _bytes(value: object) -> bytes:
    return value.encode('utf-8') if isinstance(value, str) else (value or b'')


class Run:
    """One replay: the adapter's plugin under Node, the clone's plugin roots, the candidate list, and the calls."""

    def __init__(self, craft: Path, adapter: Path, work: Path, selected: list[str]) -> None:
        self.craft, self.adapter, self.work, self.selected = craft, adapter, work, selected
        self.entries_module = _load(adapter / 'entries.py', f'_parity_bridge_entries_{abs(hash(str(adapter)))}')
        self.roots = [craft / 'plugins' / 'engineering-discipline', craft / 'plugins' / 'session-workflow']
        self.plugins = {}
        for root in self.roots:
            plugin = self.entries_module.read_plugin(root)
            self.plugins[plugin.name] = plugin
        self.python = os.environ.get('TOOLFRAME_PYTHON') or sys.executable
        self.rows = candidate_rows(self.plugins.values(), selected)
        self.candidate_list = work / 'candidate-list.toml'
        self.candidate_list.write_text(list_text(self.rows), encoding='utf-8')
        self.node = Node(adapter / 'opencode' / 'index.js', work)
        self.calls: dict[str, list[dict]] = {entry: [] for entry in selected}
        self.skips: dict[str, dict] = {}
        self.problems: dict[str, list[str]] = {}
        # The enforcing layer's problems, by the call's plugin and event: each is a problem of every record of both.
        self.enforcement: dict[tuple[str, str], list[str]] = {}
        self.elapsed: dict[str, float] = {}
        self.plan_version: str | None = None
        self.count = 0

    def next_id(self, prefix: str) -> str:
        self.count += 1
        return f'{prefix}_{self.count}'

    def close(self) -> None:
        self.node.close()

    def enforced(self, plugin: str, event_name: str, label: str, problems: list[str]) -> None:
        if problems:
            self.enforcement.setdefault((plugin, event_name), []).extend(f'{label}: {p}' for p in problems)

    # -- uv_enforce

    def replay_uv(self) -> None:
        entry = 'engineering-discipline/uv_enforce-pre'
        hooks = self.craft / 'plugins' / 'engineering-discipline' / 'hooks'
        tests = _import_from(hooks, 'test_uv_enforce')
        core = _import_from(hooks, 'uv_enforce')
        commands: list = []
        real = core.verdict

        def recorder(command, cwd_has_uv, allow_env):
            commands.append(command)
            return real(command, cwd_has_uv, allow_env)

        saved = tests.verdict
        tests.verdict = recorder
        try:
            failed = _run_tests(tests)
        finally:
            tests.verdict = saved
        self.problems.setdefault('uv', []).extend(failed)
        commands = [c for c in dict.fromkeys(commands) if isinstance(c, str)]
        folders = self.work / 'uv'
        lock, table, plain = folders / 'lock', folders / 'tool-uv', folders / 'plain'
        outer_plain, outer_uv = folders / 'outer-plain', folders / 'outer-uv'
        inner_uv, inner_plain = outer_plain / 'inner-uv', outer_uv / 'inner-plain'
        for folder in (lock, table, plain, inner_uv, inner_plain):
            folder.mkdir(parents=True, exist_ok=True)
        (lock / 'uv.lock').write_bytes(b'')
        (inner_uv / 'uv.lock').write_bytes(b'')
        (outer_uv / 'uv.lock').write_bytes(b'')
        (table / 'pyproject.toml').write_bytes(b'[project]\nname = "x"\n\n[tool.uv]\n')
        cleared = ('CLAUDE_ALLOW_PIP', 'ENGINEERING_DISCIPLINE_STATE_DIR')
        base = {key: value for key, value in os.environ.items() if key not in cleared}
        script = hooks / 'uv_enforce.py'
        for allow in (False, True):
            env = dict(base, CLAUDE_ALLOW_PIP='1') if allow else base
            scenarios = [(str(f), None, f) for f in (lock, table, plain)] + [
                (str(outer_plain), str(inner_uv), inner_uv), (str(outer_plain), 'inner-uv', inner_uv),
                (str(outer_uv), str(inner_plain), inner_plain), (str(outer_uv), 'inner-plain', inner_plain)]
            for agent, workdir, runs_in in scenarios:
                calls = []
                for command in commands:
                    call_id = self.next_id('call')
                    event = {'tool': 'shell', 'sessionID': 'ses_uv', 'agent': 'build', 'messageID': f'msg_{call_id}',
                             'id': call_id, 'input': {'command': command, **({'workdir': workdir} if workdir else {})}}
                    calls.append((command, call_id, event, str(runs_in), 'ses_uv'))
                self._uv_batch(entry, script, agent, env, calls)
        # The probe round's recorded execute.before events, in a uv folder, where each was recorded.
        recorded = sorted((HERE.parents[1] / 'probes' / 'payloads' / 'opencode-2.2.5').glob('*.json'))
        events = [json.loads(path.read_text(encoding='utf-8')) for path in recorded]
        events = [data for data in events if data.get('hook_event') == 'execute.before']
        roots = {data['payload']['sessionID'] for data in events if data.get('agent_kind') == 'main'}
        root = sorted(roots)[0] if roots else 'ses_main'
        parents = {data['payload']['sessionID']: root for data in events if data.get('agent_kind') == 'subagent'}
        calls = []
        for data in events:
            call_id = self.next_id('call')
            event = {**data['payload'], 'id': call_id}
            folder = lock if data.get('cwd_has_uv') else plain
            calls.append((event['input']['command'], call_id, event, str(folder), root))
        for folder in (lock, plain):
            chosen = [c for c in calls if c[3] == str(folder)]
            if chosen:
                self._uv_batch(entry, script, str(folder), base, chosen, parents)

    def _uv_batch(self, entry: str, script: Path, agent: str, env: dict, calls: list, parents=None) -> None:
        instance = Instance(self, self.next_id('uv'), agent, env, parents)
        direct_data = self.work / 'uv-direct' / instance.key
        direct_data.mkdir(parents=True, exist_ok=True)
        direct_env = dict(env, CLAUDE_PLUGIN_DATA=str(direct_data))

        def direct(call) -> tuple[str, int]:
            command, _, _, cwd, session = call
            body = {'session_id': session, 'hook_event_name': 'PreToolUse', 'cwd': cwd, 'tool_name': 'Bash',
                    'tool_input': {'command': command}}
            done = subprocess.run([sys.executable, str(script)], input=json.dumps(body).encode('utf-8'),
                                  capture_output=True, env=direct_env, timeout=120, check=False)
            return direct_decision(done.returncode, done.stdout), done.returncode

        with ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
            directs = list(pool.map(direct, calls))
        outcomes = instance.batch([{'hook': 'execute.before', 'event': call[2]} for call in calls], env)
        for call, (decided, code), outcome in zip(calls, directs, outcomes):
            opencode, note, opencode_code = instance.value('PreToolUse', call[1], entry)
            self.calls[entry].append({'command': call[0], 'tool': 'Bash', 'direct': decided, 'opencode': opencode,
                                      'note': note, 'direct_exit': code, 'opencode_exit': opencode_code})
            self.enforced('engineering-discipline', 'PreToolUse', _label({'command': call[0]}),
                          instance.enforce('PreToolUse', call[1], outcome))
        instance.drop()

    # -- the session-workflow gates

    def replay_module(self, corpus: str, module_name: str, fixture_name: str, script: str) -> None:
        hooks = self.craft / 'plugins' / 'session-workflow' / 'hooks'
        module = _import_from(hooks, module_name)
        fixture = getattr(module, fixture_name)
        real = fixture.run
        skips = self.skips.setdefault(corpus, dict.fromkeys(SKIPS, 0))
        problems = self.problems.setdefault(corpus, [])
        boxes: dict[int, tuple[object, Instance]] = {}
        sent: dict[tuple[int, str], int] = {}  # the PreToolUse and PostToolUse calls replayed per fixture session

        def replay(box, data: bytes, proc, env: dict) -> None:
            kind = classify(data)
            if kind in SKIPS:
                skips[kind] += 1
                return
            if kind != 'replay':
                problems.append(f'a call of the core tests is in no class: {data[:200]!r}')
                return
            payload = json.loads(data.decode('utf-8'))
            event_name = payload['hook_event_name']
            entry = f'session-workflow/{script}-{SUFFIXES[event_name]}'
            if entry not in TARGETS:
                problems.append(f'a {event_name} call of the core tests reaches no listed entry')
                return
            prefix = 'msg' if event_name == 'UserPromptSubmit' else 'call'
            call_id = self.next_id(prefix)
            label = payload.get('prompt') if event_name == 'UserPromptSubmit' else (
                (payload.get('tool_input') or {}).get('command') if isinstance(payload.get('tool_input'), dict)
                else None)
            try:
                if id(box) not in boxes:
                    cwd = payload.get('cwd')
                    if not (isinstance(cwd, str) and cwd):
                        own = self.work / 'agent' / str(len(boxes) + 1)
                        own.mkdir(parents=True, exist_ok=True)
                        cwd = str(own)
                    boxes[id(box)] = (box, Instance(self, f'{corpus}-{len(boxes) + 1}', cwd, env))
                instance = boxes[id(box)][1]
                hook, event = to_event(payload, call_id=call_id, agent_folder=instance.agent_folder)
                parents = None
                if event_name != 'UserPromptSubmit':
                    # Every second tool call of a fixture session comes from a child session of it, as a subagent's
                    # call does: the plugin must judge it under the root's id, which Claude Code's payload carries.
                    session = payload['session_id']
                    sent[(id(box), session)] = sent.get((id(box), session), 0) + 1
                    if sent[(id(box), session)] % 2 == 0:
                        event['sessionID'] = f'{session}-child'
                        parents = {event['sessionID']: session}
                outcome = instance.call(hook, event, env, parents)
                self.enforced('session-workflow', event_name, _label({'command': label}),
                              instance.enforce(event_name, call_id, outcome))
                opencode, note, opencode_code = (instance.value(event_name, call_id, entry) if entry in self.calls
                                                 else ('', '', None))
            except RunError as error:
                opencode, note, opencode_code = 'missing', str(error), None
            if entry not in self.calls:
                return
            code, stdout = proc.returncode, _bytes(proc.stdout)
            if event_name == 'PreToolUse':
                decided = direct_decision(code, stdout)
            else:
                decided = 'clean' if direct_clean(code, stdout) else 'unclean'
            self.calls[entry].append({'command': label, 'tool': payload.get('tool_name'), 'direct': decided,
                                      'opencode': opencode, 'note': note, 'direct_exit': code,
                                      'opencode_exit': opencode_code})

        if fixture_name == 'Box':
            def wrapped(box, flag, payload, mode=None, raw=None):
                data = raw if raw is not None else json.dumps(payload).encode('utf-8')
                proc = real(box, flag, payload, mode, raw)
                replay(box, data, proc, box.env(mode))
                return proc
        else:
            def wrapped(box, payload, flag):
                data = payload if isinstance(payload, bytes) else json.dumps(payload).encode('utf-8')
                proc = real(box, payload, flag)
                replay(box, data, proc, box.env())
                return proc

        fixture.run = wrapped
        try:
            problems.extend(_run_tests(module))
        finally:
            fixture.run = real
            for _, instance in boxes.values():
                with contextlib.suppress(RunError):
                    instance.drop()


CORPORA = (
    ('uv', ('engineering-discipline/uv_enforce-pre',), None),
    ('series', ('session-workflow/series_guard-pre', 'session-workflow/series_guard-post'),
     ('test_series_guard', 'Box', 'series_guard')),
    ('owner', ('session-workflow/owner_acts_gate-pre', 'session-workflow/owner_acts_gate-prompt'),
     ('test_owner_acts_gate', 'Sandbox', 'owner_acts_gate')),
)


# ---- rows, list and records


ROW_KEYS = ('entry', 'plugin', 'plugin_version', 'hooks_digest', 'event', 'matcher', 'command', 'args', 'types',
            'parity_record')
LIST_HEADER = (
    "# The hook entries the opencode adapter may run. Each `[[row]]` names one entry of a plugin's hooks file, the "
    'plugin\n'
    '# version and hooks digest the parity test admitted, the entry\'s event, matcher, command and arguments as the '
    'hooks\n'
    '# file writes them, the types it covers, and its parity record\'s file name under `parity/`. Rows are written '
    'only\n'
    '# from passing parity records; `python -m toolframe.bridge.allowed --check` holds them to those records.\n'
)


def record_name(entry: str) -> str:
    return entry.replace('/', '--') + '.json'


def candidate_rows(plugins, selected: list[str]) -> list[dict]:
    """The list rows of the selected entries, as the plugins' hooks files write them, in the order of `TARGETS`."""
    found = {}
    for plugin in plugins:
        for entry in plugin.entries:
            if entry.id in selected and entry.id not in found:
                found[entry.id] = {'entry': entry.id, 'plugin': plugin.name, 'plugin_version': plugin.version,
                                   'hooks_digest': plugin.digest, 'event': entry.event, 'matcher': entry.matcher,
                                   'command': entry.command, 'args': list(entry.args or []),
                                   'types': list(TARGETS[entry.id]), 'parity_record': record_name(entry.id)}
    missing = [entry for entry in selected if entry not in found]
    if missing:
        raise RunError(f'the hooks files hold no entry {", ".join(missing)}')
    return [found[entry] for entry in TARGETS if entry in found]


def _toml(value: object) -> str:
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return '[' + ', '.join(_toml(item) for item in value) + ']'
    raise TypeError(f'no TOML form for {value!r}')


def list_text(rows: list[dict]) -> str:
    lines = [LIST_HEADER.rstrip('\n'), 'schema = 1', 'harness = "opencode"']
    for row in rows:
        lines += ['', '[[row]]'] + [f'{key} = {_toml(row[key])}' for key in ROW_KEYS]
    return '\n'.join(lines) + '\n'


def craft_commit(craft: Path) -> str:
    done = subprocess.run(['git', '-C', str(craft), 'rev-parse', 'HEAD'], capture_output=True, text=True,
                          check=False)
    sha = done.stdout.strip()
    if done.returncode != 0 or len(sha) not in (40, 64):
        raise RunError(f'the craft-collection clone\'s commit cannot be read: {done.stderr.strip()}')
    return sha


def craft_status(craft: Path) -> list[str]:
    """`git status` of the two plugins' folders of the clone, one line per path, ignored files included and each
    untracked or ignored file named on its own (so a new file in a folder that was already ignored shows)."""
    done = subprocess.run(['git', '-C', str(craft), 'status', '--porcelain', '--ignored', '--untracked-files=all',
                           '--', 'plugins/engineering-discipline', 'plugins/session-workflow'],
                          capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise RunError(f'git status failed in the clone: {done.stderr.strip()}')
    return [line for line in done.stdout.splitlines() if line.strip()]


def pinned_counts(adapter: Path, name: str, plugin) -> dict | None:
    path = adapter / 'allowed' / 'parity' / name
    try:
        record = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if record.get('plugin_version') == plugin.version and record.get('hooks_digest') == plugin.digest:
        return record.get('counts')
    return None


class _Scrub:
    """Replaces the run's folders, the clone and the home folder in a problem's text by placeholders."""

    def __init__(self, pairs: list[tuple[Path, str]]) -> None:
        self.pairs = []
        for path, mark in pairs:
            posix = Path(path).as_posix()
            forms = {str(path), posix, json.dumps(str(path))[1:-1]}
            if len(posix) > 2 and posix[1] == ':':
                forms.add('/' + posix[0].lower() + posix[2:])  # the Git Bash spelling, /c/...
            for form in forms:
                self.pairs.append((form, mark))
        self.pairs.sort(key=lambda pair: -len(pair[0]))

    def __call__(self, text: str) -> str:
        for form, mark in self.pairs:
            text = text.replace(form, mark)
        return text


def write_record(path: Path, record: dict) -> None:
    path.write_text(json.dumps(record, indent=2, ensure_ascii=True) + '\n', encoding='utf-8')


# ---- the command line


def replay(craft: Path, adapter: Path, out: Path, selected: list[str]) -> tuple[list[dict], list[dict]]:
    """Run the replay; the records and their rows, in the order of `TARGETS`."""
    sha = craft_commit(craft)
    before = craft_status(craft)
    changed = [line for line in before if not line.startswith('!! ')]
    if changed:
        raise RunError('the clone\'s plugin folders have changes, so no commit describes what would run:\n'
                       + '\n'.join(changed))
    digest = _load(adapter / 'allowed.py', f'_parity_bridge_allowed_{abs(hash(str(adapter)))}').adapter_digest(adapter)
    if digest is None:
        raise RunError('the adapter digest of the bridge folder is unreadable: one of its files is absent')
    base = Path(tempfile.gettempdir())
    with tempfile.TemporaryDirectory(prefix='parity-', dir=base, ignore_cleanup_errors=True) as folder:
        work = Path(folder)
        scrub = _Scrub([(work, '<run>'), (craft, '<craft>'), (Path.home(), '<home>'), (base, '<tmp>')])
        run = Run(craft, adapter, work, selected)
        try:
            for corpus, entries, spec in CORPORA:
                if not any(entry in selected for entry in entries):
                    continue
                started = time.monotonic()
                try:
                    if spec is None:
                        run.replay_uv()
                    else:
                        run.replay_module(corpus, *spec)
                except RunError as error:
                    run.problems.setdefault(corpus, []).append(str(error))
                run.elapsed[corpus] = round(time.monotonic() - started, 1)
        finally:
            run.close()
        try:
            after = '\n'.join(line for line in craft_status(craft) if line not in set(before))
        except RunError as error:
            after = str(error)
        judged: dict[str, dict] = {}
        order = [e for e in TARGETS if e in selected and e.endswith('-pre')]
        order += [e for e in TARGETS if e in selected and not e.endswith('-pre')]
        records = {}
        for entry in order:
            corpus = next(name for name, entries, _ in CORPORA if entry in entries)
            plugin = run.plugins[entry.split('/')[0]]
            name = record_name(entry)
            pre_verdicts = [judged[e]['verdict'] for e in judged
                            if e.startswith(plugin.name + '/') and e.endswith('-pre')]
            pre_passed = all(verdict == 'pass' for verdict in pre_verdicts) if pre_verdicts else None
            result = judge(entry, run.calls[entry], run.skips.get(corpus, {}), listed_rows=list(LISTED_ROWS),
                           pinned=pinned_counts(adapter, name, plugin), pre_passed=pre_passed)
            event_name = next(event for event, suffix in SUFFIXES.items() if entry.endswith('-' + suffix))
            problems = [*run.problems.get(corpus, []), *run.enforcement.get((plugin.name, event_name), []),
                        *result['problems']]
            if after:
                problems.append(f'the clone\'s plugin folders changed during the run:\n{after}')
            judged[entry] = {'verdict': 'fail' if problems else 'pass'}
            record = {'craft_collection_sha': sha, 'plugin': plugin.name, 'plugin_version': plugin.version,
                      'hooks_digest': plugin.digest, 'opencode_version': run.plan_version,
                      'table_row': run.plan_version,
                      'adapter_digest': digest, 'counts': result['counts'], 'listed_rows': result['listed_rows'],
                      'elapsed_s': run.elapsed.get(corpus, 0.0), 'verdict': judged[entry]['verdict']}
            if problems:
                record['problems'] = [scrub(problem) for problem in problems]
            records[entry] = record
        rows = run.rows
    out.mkdir(parents=True, exist_ok=True)
    for entry, record in records.items():
        write_record(out / record_name(entry), record)
    return [records[entry] for entry in TARGETS if entry in records], rows


def write_adapter(adapter: Path, records: list[dict], rows: list[dict]) -> None:
    parity = adapter / 'allowed' / 'parity'
    parity.mkdir(parents=True, exist_ok=True)
    names = {row['parity_record'] for row in rows}
    for path in parity.glob('*.json'):
        if path.name not in names:
            path.unlink()
    for row, record in zip(rows, records):
        write_record(parity / row['parity_record'], record)
    (adapter / 'allowed' / 'opencode.toml').write_text(list_text(rows), encoding='utf-8')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='python -m toolframe.bridge.parity', description=__doc__.split('\n')[0])
    parser.add_argument('--craft', required=True, help='the craft-collection clone whose hook scripts run')
    parser.add_argument('--adapter', required=True, help='the bridge folder whose plugin and runner are replayed')
    parser.add_argument('--out', required=True, help='the folder the parity records are written to')
    parser.add_argument('--write', action='store_true',
                        help='on a passing run, also write the records and the list rows into the adapter folder')
    parser.add_argument('--entry', action='append', default=[], help='replay only this entry (repeatable)')
    args = parser.parse_args(argv)
    selected = args.entry or list(TARGETS)
    unknown = [entry for entry in selected if entry not in TARGETS]
    if unknown:
        print(f'not a listed entry: {", ".join(unknown)}', file=sys.stderr)
        return 2
    if args.write and args.entry:
        print('--write writes the whole list, so it replays every entry: leave --entry out', file=sys.stderr)
        return 2
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(encoding='utf-8', errors='replace')  # a problem may quote any text a test sends
    sys.dont_write_bytecode = True
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'  # no bytecode in the clone's hook folders, on either side
    craft, adapter = Path(args.craft).resolve(), Path(args.adapter).resolve()
    try:
        records, rows = replay(craft, adapter, Path(args.out), selected)
    except RunError as error:
        print(f'the parity replay cannot run: {error}', file=sys.stderr)
        return 2
    passed = all(record['verdict'] == 'pass' for record in records)
    for record, row in zip(records, rows):
        counts = ', '.join(f'{key} {value}' for key, value in record['counts'].items())
        print(f'{row["parity_record"]}: {record["verdict"]} ({counts}; {record["elapsed_s"]} s)')
        for problem in record.get('problems', []):
            print(f'  {problem}')
    if args.write and passed:
        write_adapter(adapter, records, rows)
        print(f'wrote {len(rows)} rows and their records into {adapter / "allowed"}')
    return 0 if passed else 1


if __name__ == '__main__':
    sys.exit(main())
