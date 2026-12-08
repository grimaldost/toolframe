"""The facts the typed bridge's adapter rests on, recorded from opencode 2.2.5 and Claude Code 2.1.316: what each
fact's sessions run, and how a fact is read from the events the recorders wrote and the stub's log.

The facts, each one probe id `<prefix>-<fact>`, in this order:

- `shell-workdir`: the shell tool's `input` when the model gives `workdir` (absolute, relative), and the folder
  the command runs in, read through `shell.create.before`'s `cwd`;
- `execute-after`: `execute.after` of a `shell` call ended by exit 0, by a non-zero exit and by an error;
- `prompt-event`: the prompt hook's event for the prompt given to `opencode run`, whether its text arrives in a pair
  of double quotes, whether a root-session message the person did not type fires the hook, and whether opencode waits
  for the hook before the model request;
- `subagent-parent`: `ctx.session.get` of a subagent's session, its `parentID`, and the time the lookup takes;
- `version-and-tools`: how a plugin reads the running opencode's version, and the tools it offers in a test home
  rendered with every switch harness-kit's homes apply (`SWITCHES`), with the list a home with Code Mode on and no
  switch offers kept apart;
- `shell-key`: the program `shell.create.before` names for a `shell` call and a `bash` call under the config key
  `shell` (a pwsh path, a Git Bash path; the test home's global config, a project's `.opencode/opencode.jsonc`) and
  under `SHELL` set to Git Bash, and how a plugin reads those inputs;
- `claude-cwd`: in Claude Code, the `cwd` of a Bash call's PreToolUse payload after an earlier Bash call ran `cd`
  into a subfolder of the session's working folder (`probes/recorder/claude_facts/`).

Only `echo toolframe-probe`, `exit 0` and `exit 3` run; the facts plugin denies any other shell call and rewrites any
other shell command to `exit 0` in `shell.create.before`. The error ending is a `workdir` that does not exist, which
opencode refuses before any program starts.

Each payload file's `hook_event` names the kind of object its `payload` holds:

- `execute.before`: the event of opencode's `execute.before` hook, as it came (`shell-workdir-*`,
  `subagent-parent-child-call`);
- `execute.after`: the event of opencode's `execute.after` hook, as it came (`execute-after-*`);
- `shell.create.before`: the event of the shell domain's `create.before` hook, as it came, before the plugin's
  rewrite (`shell-key-*`);
- `session prompt`: the event of the session's `prompt` hook, as it came (`prompt-event-*`);
- `plugin setup`: not an event but an object the recorder composes from what the plugin read at setup and from its
  hooks: `ctx.app`, the context's keys, `ctx.tool.list()`, and the tools the session's `context` hook named
  (`version-and-tools-context`);
- `PreToolUse`: Claude Code's PreToolUse hook payload, as it came (`claude-cwd-*`).

A fact with sub-cases names each payload file by its sub-case, which the file's `subcase` repeats. `prompt-event`,
`subagent-parent` and `version-and-tools` are each one record with no sub-case, and the record carries no `subcase`:
their files are named by the event each holds, which the file's `event` repeats, and they carry no `subcase`.
`p2-prompt-event--1` recorded two events in one session, `prompt-event-typed.json` for the typed prompt and
`prompt-event-child.json` for the subagent's prompt; `subagent-parent-child-call.json` holds the subagent's call's
`execute.before` event; `version-and-tools-context.json` holds what the plugin read of its context at setup.

A `shell-workdir-*` file and its record carry `observed_cwd`, the folder the command ran in: for an absolute
`workdir`, the `cwd` `shell.create.before` names; for a relative one, that `cwd` resolved against the agent folder,
as the error text of a `workdir` that does not exist shows opencode resolves it. The raw `cwd` of
`shell.create.before`, relative for a relative `workdir`, is kept as `create_before_cwd`.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from pathlib import PureWindowsPath
from typing import Any

FACTS = ('shell-workdir', 'execute-after', 'prompt-event', 'subagent-parent', 'version-and-tools', 'shell-key',
         'claude-cwd')
ALLOWED = ('echo toolframe-probe', 'exit 0', 'exit 3')
PROBE_COMMAND = 'echo toolframe-probe'
PAYLOAD_FOLDERS = {'opencode': 'opencode-2.2.5-facts', 'claude': 'claude-code-2.1.316-facts'}
# The facts written as one record with no sub-case whose payload files are named by the event each holds.
NAMED_BY_EVENT = ('prompt-event', 'subagent-parent', 'version-and-tools')

# The two `workdir` forms: the sub-case, the subfolder of the session's working folder, and whether the stub gives
# it as an absolute path. The relative form's resolution is shown by a third call whose `workdir` names a folder
# that does not exist: opencode's error names the absolute folder it resolved.
WORKDIR_SUBCASES = (('workdir-absolute', 'sub-abs', True), ('workdir-relative', 'sub-rel', False))
RESOLUTION_PROBE = 'sub-missing'
EXECUTE_AFTER_SUBCASES = (
    ('exit-0', {'command': 'exit 0'}),
    ('exit-nonzero', {'command': 'exit 3'}),
    ('error', {'command': 'exit 0', 'workdir': 'missing'}),
)
# The shell key's configurations: where the program is set (the test home's global config, the project's config, or
# the SHELL variable) and which program; each is measured with a `shell` call and a `bash` call.
SHELL_KEY_CONFIGS = (
    ('global-pwsh', 'global', 'pwsh'),
    ('global-gitbash', 'global', 'gitbash'),
    ('project-pwsh', 'project', 'pwsh'),
    ('project-gitbash', 'project', 'gitbash'),
    ('env-gitbash', 'env', 'gitbash'),
)
SHELL_KEY_TOOLS = ('shell', 'bash')
# How a plugin can read the resolved `shell` key: it cannot, since the plugin context has no config domain. The
# facts plugin parsed these two files itself, the only sources measured; the rest were not measured.
SHELL_KEY_RESOLUTION = 'not-readable'
SHELL_KEY_SOURCES_READ = (
    'OPENCODE_CONFIG_DIR/opencode.jsonc (the test home global config), parsed by the plugin as plain JSON',
    '<ctx.location.directory>/.opencode/opencode.jsonc (the project config), parsed by the plugin as plain JSON',
)
SHELL_KEY_SOURCES_NOT_MEASURED = (
    'opencode.json (global and project), beside or instead of opencode.jsonc',
    'the XDG config folder (XDG_CONFIG_HOME/opencode)',
    'a config file named by OPENCODE_CONFIG',
    'config content given in OPENCODE_CONFIG_CONTENT',
    'JSONC syntax in a config file: comments and trailing commas',
    'precedence when the global key, the project key and SHELL are set together',
    'the members of ctx.shell other than its hook were not enumerated',
)
# What a plugin can read of the program opencode resolved: the create event names it, for each call, once the call's
# execute.before has run.
RESOLVED_PROGRAM_READABLE = {
    'source': "the `shell` of the shell.create.before event, the program opencode resolved for the call",
    'when': 'per call, after execute.before',
}
# The tools harness-kit's homes switch off, in its order, and the configuration that switches them off as harness-kit
# renders it: a `permissions` rule per tool, which ends the permissions and keeps the tool from being offered, a
# `tool.use` deny per tool among the policies, and the image tool's configuration key off.
SWITCHED_OFF = ('execute', 'opencode_worktree_create', 'opencode_session_move', 'experimental_image_generate')
SWITCHES = {
    'permissions': [{'action': tool, 'resource': '*', 'effect': 'deny'} for tool in SWITCHED_OFF],
    'policies': [{'action': 'tool.use', 'resource': f'{tool}:*', 'effect': 'deny'} for tool in SWITCHED_OFF],
    'experimental': {'image_generate': False},
}
CODE_MODE_ON = 'no permissions rule and no policy for execute: the test home configuration of the other facts'
PROMPT_WAIT_MS = 2000
# What marks a root-session message the person did not type, in the request that carries it: the notice of a
# background shell's end, and the summary request of a compaction.
UNTYPED = (
    ('background-shell-notice', re.compile(r'^\s*<shell id=')),
    ('compaction', re.compile(r'summarize the conversation', re.IGNORECASE)),
)


def probe_id(prefix: str, fact: str) -> str:
    return f'{prefix}-{fact}'


def payload_name(fact: str, subcase: str) -> str:
    return f'{fact}-{subcase}.json'


def record_ref(probe: str, rep: int) -> str:
    return f'{probe}--{rep}'


def shell_key_subcases() -> list[tuple[str, str, str]]:
    """(sub-case, configuration, tool) of every shell-key sub-case, in the order they are recorded."""
    return [(f'{config}-{tool}-call', config, tool) for config, _, _ in SHELL_KEY_CONFIGS for tool in SHELL_KEY_TOOLS]


def expected_payloads(harness: str) -> list[tuple[str, str]]:
    """(fact, sub-case) of every payload file the facts write for `harness`."""
    if harness == 'claude':
        from probes.recorder import claude_facts

        return [('claude-cwd', name) for name, _ in claude_facts.SUBCASES]
    found = [('shell-workdir', name) for name, _, _ in WORKDIR_SUBCASES]
    found += [('execute-after', name) for name, _ in EXECUTE_AFTER_SUBCASES]
    found += [('prompt-event', 'typed'), ('prompt-event', 'child'), ('subagent-parent', 'child-call'),
              ('version-and-tools', 'context')]
    found += [('shell-key', name) for name, _, _ in shell_key_subcases()]
    return found


def shell_step(command: str, tool: str = 'shell', **extra: Any) -> dict:
    """A stub step asking `tool` to run `command`, one of the listed commands; ValueError for any other."""
    if command not in ALLOWED:
        raise ValueError(f'{command!r} is not one of the commands the facts run')
    return {'tool': tool, 'args': {'command': command, **extra}}


# ---- reading the recorded events


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def exit_code_of(event: Any) -> int | None:
    """The exit code an `execute.after` event carries: `result.output.exit`, else `result.metadata.exit`."""
    result = event.get('result') if isinstance(event, dict) else None
    if not isinstance(result, dict):
        return None
    for part in ('output', 'metadata'):
        node = result.get(part)
        if isinstance(node, dict) and _int(node.get('exit')) is not None:
            return node['exit']
    return None


def execute_after_facts(event: Mapping) -> dict:
    """What an `execute.after` event shows: its status, whether it carries the exit code and the call's id."""
    code = exit_code_of(event)
    call = event.get('id')
    return {
        'status': event.get('status'),
        'exit_code_in_event': code is not None,
        'exit_code': code,
        'id_present': isinstance(call, str) and bool(call),
        'event_call_id': call if isinstance(call, str) else None,
    }


def branch(facts: Mapping[str, Mapping]) -> str:
    """`exit-code` when the exit-0 and the non-zero sub-cases both carry the exit code, else `no-exit-code`."""
    held = all(facts.get(name, {}).get('exit_code_in_event') is True for name in ('exit-0', 'exit-nonzero'))
    return 'exit-code' if held else 'no-exit-code'


def quoted(text: Any, given: str) -> bool:
    """Whether `text` is `given` wrapped in one pair of double quotes."""
    return isinstance(text, str) and text == f'"{given}"'


def awaited(start_ms: int | None, end_ms: int | None, request_times_s: Iterable[float]) -> str:
    """`yes` when every model request carrying the prompt came at or after the hook's end, `no` when one came
    before, `not-observed` without a request or a recorded end. The hook's times are the plugin's milliseconds and the
    requests' the stub's seconds, both read from the one system clock."""
    times = [t for t in request_times_s if isinstance(t, (int, float))]
    if end_ms is None or not times:
        return 'not-observed'
    return 'yes' if min(times) * 1000 >= end_ms else 'no'


def fires_for_untyped(untyped_seen: list, extra_root: list) -> str:
    """`yes` when the prompt hook fired for a root-session message beside the typed prompt, `no` when such a message
    was seen and fired nothing, `not-observed` when none was seen."""
    if extra_root:
        return 'yes'
    return 'no' if untyped_seen else 'not-observed'


def extra_root_prompts(events: Iterable[Mapping], root: str, typed_message: str) -> list[Mapping]:
    """The prompt events of the root session other than the typed prompt's."""
    return [e for e in events if e.get('sessionID') == root and e.get('messageID') != typed_message]


def _texts(node: Any) -> Iterable[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, list):
        for item in node:
            yield from _texts(item)
    elif isinstance(node, dict):
        for key in ('text', 'content'):
            if key in node:
                yield from _texts(node[key])


def _first_user_text(body: Any) -> str:
    if not isinstance(body, dict):
        return ''
    for message in body.get('messages') or []:
        if isinstance(message, dict) and message.get('role') == 'user':
            return ''.join(_texts(message.get('content')))
    return ''


def prompt_request_times(log: Iterable[Mapping], token: str) -> list[float]:
    """The stub's times of the model requests whose first user message holds `token`: the prompt's requests,
    the title request among them."""
    return [entry['t'] for entry in log if isinstance(entry.get('t'), (int, float))
            and token in _first_user_text(entry.get('body'))]


def untyped_messages(log: Iterable[Mapping], conversation: str = 'main') -> list[dict]:
    """The root conversation's requests whose last message is one the person did not type, each once by kind and
    with the time of its first request."""
    found: list[dict] = []
    seen = set()
    for entry in log:
        body = entry.get('body')
        if entry.get('conversation') != conversation or not isinstance(body, dict):
            continue
        messages = body.get('messages') or []
        last = messages[-1] if messages and isinstance(messages[-1], dict) else {}
        if last.get('role') != 'user':
            continue
        text = ''.join(_texts(last.get('content')))
        for kind, pattern in UNTYPED:
            if pattern.search(text) and kind not in seen:
                seen.add(kind)
                found.append({'kind': kind, 't': entry.get('t')})
    return found


def program_name(path: Any) -> str | None:
    """The file name of a program path without its extension, case-folded: `pwsh`, `bash`."""
    if not isinstance(path, str) or not path:
        return None
    name = re.split(r'[\\/]', path)[-1]
    return os.path.splitext(name)[0].lower() or None


def version_readable(context: Mapping, printed: str) -> tuple[str, str]:
    """(`version_readable`, `version_mechanism`): `context` when the plugin's context names the version the binary
    prints, else `no` with what was looked at."""
    app = context.get('app') if isinstance(context.get('app'), dict) else {}
    if app.get('version') == printed:
        return 'context', 'ctx.app.version, read in the plugin setup'
    return 'no', f'ctx.app holds {app!r}; the executable path is {context.get("exec_path")!r} and was not run'


def same_folder(a: Any, b: Any) -> bool:
    if not isinstance(a, str) or not isinstance(b, str):
        return False
    norm = lambda p: os.path.normcase(os.path.normpath(str(PureWindowsPath(p))))  # noqa: E731
    return norm(a) == norm(b)
