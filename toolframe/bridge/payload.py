"""Claude Code-shaped payloads built from opencode's events, as the runner sends them to each hook entry.

The runner reads one envelope per call: the native event as opencode gave it, the agent's folder
(`ctx.location.directory`), the running opencode's version and where it was read, the inputs of the copied shell rule,
and the root session's id or the failed lookup. From it this module builds:

- common fields: `hook_event_name`, `session_id` (the root session's id; the call's own when the lookup failed) and
  `cwd` (for a call the table types `shell`, the folder the command runs in: the input's `workdir` resolved against
  the agent's folder when given, else the agent's folder; for anything else, the agent's folder);
- `PreToolUse`: `tool_name` and `tool_input` as opencode gave them, `tool_use_id` from the event's `id`, and, for a
  tool the table types `shell`, `tool_profile` `{"name": "shell", "input": {"command": ...}}`; for a tool the table
  types `file.modify` (`write`, `edit`, `patch`), `tool_profile` `{"name": "file.modify", "input": {"operations":
  [...]}}`, one operation per file the call changes: `write` gives `{"kind": "write", "path": P}`, `edit` gives
  `{"kind": "edit", "path": P}`, and `patch` one operation per file header of its patch text (`patch_text.py`: an
  added file is a `write`, an updated one an `edit`, a moved one an `edit` and a `move` with `from` and `to`, a
  deleted one a `delete`). Every path is absolute: an absolute path is kept as given, and a relative one is joined
  to the agent's folder and normalised (`resolve_cwd`), never to the git root or a shell's folder. A call whose
  operations cannot be read gets no profile;
- `PostToolUse`: the same; for `shell`, `tool_response` `{"stdout": <output text>}` for a call that completed with
  exit 0 and the output text as a string for any other ending (an errored call's text is its error message); and,
  when the event carries the exit code, the profile with its result, `{"output": ..., "exit_code": ...}`; an ending
  with no exit code gets no `tool_profile`, since the profile's exit code is a required integer. For `file.modify`,
  `tool_response` is the result's `output` as opencode gave it for a completed call and the error's message for an
  errored one, and the profile carries the result `{}` for a completed call and `{"error": <message>}` for an errored
  one;
- `UserPromptSubmit`: `prompt`, the text of the event's prompt, with the one pair of double quotes opencode adds
  around a prompt given on its command line removed on the versions where that was measured; for a prompt the
  adapter sent as a command's expansion, the command line as it was run (the envelope's `command_line`),
  while the model still receives the expanded text;
- `SessionStart`: `source` (`startup`, `resume` or `compact`, as the envelope gives it); `cwd` is the agent's folder.
  Claude Code's per-source fields are not supplied, and neither is a transcript path;
- `Stop`: `stop_hook_active` (true when this idle ends a continuation the adapter started for the same session),
  `last_assistant_message` (the text parts of the session's last assistant message at idle) and `background_tasks`
  (the idle event's `background` list as opencode gave it, an empty list when it has none);
- `PostToolBatch`: `tool_calls`, one element per call of the model step in the order the calls started, a call the
  adapter refused included: `tool_name`, `tool_input` and `tool_use_id` as `PreToolUse` gives them,
  `tool_response`, the result's text as a string (a refused call's is its refusal text), and `tool_profile` for a
  typed tool (`PostToolUse`'s, with its result, for a call that ran; `PreToolUse`'s for a refused one).

Every payload carries the extension object `toolframe`. Its fields and their sources:

- harness: the adapter's own identification, the constant `opencode`.
- harness_version: the running opencode's version as the envelope gives it, which the plugin reads from its context
  (`ctx.app.version`) at setup; null when it could not be read.
- shell: the copied shell rule's answer for a call the table types `shell`, from the config key and `SHELL` the
  plugin read from opencode (a program's path, or `unknown`); null for any other call.
- agent: the event's `agent`, as opencode gave it; null when the event has none, as a prompt event has none.
- native_session_id: the event's own `sessionID`, as opencode gave it.
- root_lookup: `ok` when the envelope's root lookup is `ok` or `not-needed` (a root session needs none), `failed`
  when the plugin's walk of `parentID` through `ctx.session.get` failed.
- agent_folder: the agent's folder, `ctx.location.directory`, as the envelope gives it.
- adapter: toolframe's commit, read from the bridge folder's git files when the plan was made, and again when the
  kept commit was read for another bridge folder; null outside a repository, and when the bridge folder is not
  that repository's `toolframe/bridge`.
- route: the opencode point that carried the event, as the plugin names it in the envelope (`execute.before`,
  `execute.after`, `prompt`, `session.compaction.ended`, `context` or `experimental.idle`); when the envelope names
  none, the point that carries the payload's event (`execute.before` for PreToolUse, `execute.after` for
  PostToolUse, `prompt` for UserPromptSubmit and SessionStart, `experimental.idle` for Stop, `context` for
  PostToolBatch).
- prompt_origin: for a prompt, `adapter` for a prompt the adapter sent of its own accord, and `plugin` for its
  expansion of a command and for a prompt opencode's prompt hook delivered that the adapter did not send (typed by
  the person, or injected by another plugin or a client of opencode's server, which the event does not tell apart),
  as the plugin read it from its own list of the prompts it sent (the envelope's `prompt_origin`). Null when the
  envelope names none or names another value, `harness` and `command` included: a plugin may count those two as the
  owner's words, and on opencode neither can be shown (opencode 2.2.5's prompt event cannot show that the person
  typed a prompt, and any client of its server API can run a command), so the runner passes neither on, whoever
  wrote the envelope; null for any other payload.
- start_folder: for a session start, the folder the session started in, `location.directory` from the plugin's
  `ctx.session.get` of the session (the envelope's `start_folder`); null for any other payload.
- session_start_detail: for a session start, `new` (a session with no history), `continued` (a session with history
  this plugin process had not seen), `fork` (a session opencode shows as a fork) or `compaction` (after the
  session's compaction), as the plugin found it (the envelope's `session_start_detail`); null for any other payload.
- call_outcomes: for a PostToolBatch payload, one entry per element of `tool_calls`, in the same order, taken from
  the call's recorded state and never from its text: `refused` when the plugin kept a refusal text for the call (the
  call's `refused`), `ok` when its `execute.after` event has `status` `completed`, `error` when that status is
  `error` (opencode triggers `execute.after` with one of the two, the error's object in `error`), `interrupted` when
  the call has neither an `execute.after` event nor a refusal (it started and never ended), and `unknown` for any
  other state; a shell call's exit code does not change its outcome. Null for any other payload.

Standard library only; imported by the runner as a sibling module.
"""

from __future__ import annotations

import ntpath
import posixpath

# A sibling module when the runner imports this one, a package module when the bridge package is imported.
if __package__:
    from . import patch_text, paths
else:
    import patch_text
    import paths

HARNESS = 'opencode'
EXTENSION_FIELDS = ('harness', 'harness_version', 'shell', 'agent', 'native_session_id', 'root_lookup',
                    'agent_folder', 'adapter', 'route', 'prompt_origin', 'start_folder', 'session_start_detail',
                    'call_outcomes')
# The point that carries each event when the envelope names none.
ROUTES = {'PreToolUse': 'execute.before', 'PostToolUse': 'execute.after', 'UserPromptSubmit': 'prompt',
          'SessionStart': 'prompt', 'Stop': 'experimental.idle', 'PostToolBatch': 'context'}
# The origins the runner passes on. `harness` and `command`, which a plugin may count as the owner's words, are not
# among them: an envelope that names either gives null, as any other value does.
ORIGINS = ('adapter', 'plugin')
SOURCES = ('startup', 'resume', 'compact', 'clear')
# Versions on which a prompt given to `opencode run` was measured to arrive wrapped in one pair of double quotes.
PROMPT_QUOTED = {'2.2.5': True}


def _windows(path: str) -> bool:
    return '\\' in path or (len(path) >= 2 and path[1] == ':')


def _absolute(path: str) -> bool:
    if path.startswith(('/', '\\')):
        return True
    return len(path) >= 3 and path[1] == ':' and path[2] in '/\\'


def resolve_cwd(agent_folder: str | None, workdir: object) -> str | None:
    """The folder a `shell` call's command runs in: `workdir` resolved against the agent's folder, else that folder."""
    if not isinstance(workdir, str) or not workdir:
        return agent_folder
    if _absolute(workdir) or not agent_folder:
        return workdir
    flavour = ntpath if _windows(agent_folder) or _windows(workdir) else posixpath
    return flavour.normpath(flavour.join(agent_folder, workdir))


def strip_quotes(text: object, version: object) -> object:
    if PROMPT_QUOTED.get(version) and isinstance(text, str) and len(text) >= 2 and text[0] == text[-1] == '"':
        return text[1:-1]
    return text


def _event(envelope: dict) -> dict:
    event = envelope.get('event')
    return event if isinstance(event, dict) else {}


def session_id(envelope: dict) -> object:
    root = envelope.get('root_session_id')
    return root if root is not None else _event(envelope).get('sessionID')


def root_lookup(envelope: dict) -> str:
    return 'ok' if envelope.get('root_lookup') in ('ok', 'not-needed') else 'failed'


def _text_or_none(value: object) -> str | None:
    return value if isinstance(value, str) else None


def prompt_origin(envelope: dict) -> str | None:
    """The envelope's origin when it is one of `ORIGINS`; None when it is missing or anything else, never a guess."""
    origin = envelope.get('prompt_origin')
    return origin if isinstance(origin, str) and origin in ORIGINS else None


def extension(envelope: dict, *, shell: str | None, adapter: str | None, event_name: str = 'PreToolUse') -> dict:
    event = _event(envelope)
    route = envelope.get('route')
    starting = event_name == 'SessionStart'
    return {
        'harness': HARNESS,
        'harness_version': envelope.get('harness_version'),
        'shell': shell,
        'agent': event.get('agent'),
        'native_session_id': event.get('sessionID'),
        'root_lookup': root_lookup(envelope),
        'agent_folder': envelope.get('agent_folder'),
        'adapter': adapter,
        'route': route if isinstance(route, str) and route else ROUTES.get(event_name),
        'prompt_origin': prompt_origin(envelope) if event_name == 'UserPromptSubmit' else None,
        'start_folder': _text_or_none(envelope.get('start_folder')) if starting else None,
        'session_start_detail': _text_or_none(envelope.get('session_start_detail')) if starting else None,
        'call_outcomes': None,
    }


def call_cwd(envelope: dict, typed: dict | None) -> object:
    agent_folder = envelope.get('agent_folder')
    if typed and typed.get('profile') == 'shell':
        tool_input = _event(envelope).get('input')
        workdir = tool_input.get('workdir') if isinstance(tool_input, dict) else None
        return resolve_cwd(agent_folder, workdir)
    return agent_folder


def _command(event: dict, typed: dict | None) -> object:
    tool_input = event.get('input')
    if not typed or not isinstance(tool_input, dict):
        return None
    return tool_input.get(typed.get('command_field', 'command'))


def _tool_fields(envelope: dict, event_name: str, typed: dict | None) -> dict:
    event = _event(envelope)
    return {
        'hook_event_name': event_name,
        'session_id': session_id(envelope),
        'cwd': call_cwd(envelope, typed),
        'tool_name': event.get('tool'),
        'tool_input': event.get('input'),
        'tool_use_id': event.get('id'),
    }


# The operation kind of each file tool that names one file by a path field.
PATH_KINDS = {'write': 'write', 'edit': 'edit'}
OPERATION_PATHS = ('path', 'from', 'to')
PATCH_TOOL = 'patch'


def operation_path(folder: str | None, value: str) -> str:
    """An operation's path made absolute: a `file:` URL is read as the path it names (with backslashes when that is a
    drive path), and a relative path is joined to the agent folder."""
    if value[:5].lower() == 'file:':
        value = paths.from_file_url(value)
        if ntpath.splitdrive(value)[0][1:] == ':':
            value = value.replace('/', '\\')
    return resolve_cwd(folder, value)


def file_operations(event: dict, typed: dict | None, agent_folder: object) -> list[dict] | None:
    """The `file.modify` operations of a file call, with absolute paths; None when they cannot be read. The row's
    `command_field` names the input field read: the patch text for `patch`, the one file named for `write` and
    `edit`; a row without it makes the call unreadable."""
    tool_input = event.get('input')
    if not typed or typed.get('profile') != 'file.modify' or not isinstance(tool_input, dict):
        return None
    field = typed.get('command_field')
    if not isinstance(field, str):
        return None
    value = tool_input.get(field)
    if event.get('tool') == PATCH_TOOL:
        found = patch_text.operations(value)
    else:
        kind = PATH_KINDS.get(event.get('tool'))
        found = [{'kind': kind, 'path': value}] if kind and isinstance(value, str) and value else None
    if found is None:
        return None
    folder = agent_folder if isinstance(agent_folder, str) else None
    return [{key: (operation_path(folder, value) if key in OPERATION_PATHS else value) for key, value in op.items()}
            for op in found]


def pre_tool_use(envelope: dict, *, typed: dict | None, shell: str | None, adapter: str | None) -> dict:
    payload = _tool_fields(envelope, 'PreToolUse', typed)
    if typed and typed.get('profile') == 'file.modify':
        found = file_operations(_event(envelope), typed, envelope.get('agent_folder'))
        if found is not None:
            payload['tool_profile'] = {'name': 'file.modify', 'input': {'operations': found}}
        payload['toolframe'] = extension(envelope, shell=shell, adapter=adapter)
        return payload
    command = _command(_event(envelope), typed)
    if typed and isinstance(command, str):
        payload['tool_profile'] = {'name': typed['profile'], 'input': {'command': command}}
    payload['toolframe'] = extension(envelope, shell=shell, adapter=adapter)
    return payload


def exit_code(event: dict) -> int | None:
    result = event.get('result')
    if not isinstance(result, dict):
        return None
    for holder in (result.get('output'), result.get('metadata')):
        if isinstance(holder, dict):
            code = holder.get('exit')
            if isinstance(code, int) and not isinstance(code, bool):
                return code
    return None


def output_text(event: dict) -> str:
    result = event.get('result')
    if isinstance(result, dict):
        output = result.get('output')
        if isinstance(output, dict) and isinstance(output.get('output'), str):
            return output['output']
        if isinstance(output, str):
            return output
    error = event.get('error')
    if isinstance(error, dict) and isinstance(error.get('message'), str):
        return error['message']
    if isinstance(error, str):
        return error
    return ''


def _file_post(envelope: dict, payload: dict, typed: dict) -> None:
    event = _event(envelope)
    result, error = event.get('result'), event.get('error')
    message = error.get('message') if isinstance(error, dict) else error
    status = event.get('status')
    if status == 'completed':
        payload['tool_response'] = result.get('output') if isinstance(result, dict) else None
        outcome = {}
    else:
        payload['tool_response'] = message if isinstance(message, str) else output_text(event)
        outcome = {'error': message} if status == 'error' and isinstance(message, str) else None
    found = file_operations(event, typed, envelope.get('agent_folder'))
    if found is not None and outcome is not None:
        payload['tool_profile'] = {'name': 'file.modify', 'input': {'operations': found}, 'result': outcome}


def post_tool_use(envelope: dict, *, typed: dict | None, shell: str | None, adapter: str | None) -> dict:
    event = _event(envelope)
    payload = _tool_fields(envelope, 'PostToolUse', typed)
    if typed and typed.get('profile') == 'file.modify':
        _file_post(envelope, payload, typed)
        payload['toolframe'] = extension(envelope, shell=shell, adapter=adapter, event_name='PostToolUse')
        return payload
    text = output_text(event)
    code = exit_code(event)
    completed = event.get('status') == 'completed'
    payload['tool_response'] = {'stdout': text} if completed and code == 0 else text
    command = _command(event, typed)
    if typed and isinstance(command, str) and code is not None:
        payload['tool_profile'] = {'name': typed['profile'], 'input': {'command': command},
                                   'result': {'output': text, 'exit_code': code}}
    payload['toolframe'] = extension(envelope, shell=shell, adapter=adapter, event_name='PostToolUse')
    return payload


def user_prompt_submit(envelope: dict, *, adapter: str | None) -> dict:
    event = _event(envelope)
    prompt = event.get('prompt')
    text = prompt.get('text') if isinstance(prompt, dict) else prompt
    command_line = envelope.get('command_line')
    if prompt_origin(envelope) == 'plugin' and isinstance(command_line, str):
        shown = command_line
    else:
        shown = strip_quotes(text, envelope.get('harness_version'))
    return {
        'hook_event_name': 'UserPromptSubmit',
        'session_id': session_id(envelope),
        'cwd': envelope.get('agent_folder'),
        'prompt': shown,
        'toolframe': extension(envelope, shell=None, adapter=adapter, event_name='UserPromptSubmit'),
    }


def session_start(envelope: dict, *, adapter: str | None) -> dict:
    return {
        'hook_event_name': 'SessionStart',
        'session_id': session_id(envelope),
        'cwd': envelope.get('agent_folder'),
        'source': envelope.get('source'),
        'toolframe': extension(envelope, shell=None, adapter=adapter, event_name='SessionStart'),
    }


def stop(envelope: dict, *, adapter: str | None) -> dict:
    background = _event(envelope).get('background')
    last = envelope.get('last_assistant_message')
    return {
        'hook_event_name': 'Stop',
        'session_id': session_id(envelope),
        'cwd': envelope.get('agent_folder'),
        'stop_hook_active': envelope.get('stop_hook_active') is True,
        'last_assistant_message': last if isinstance(last, str) else '',
        'background_tasks': background if isinstance(background, list) else [],
        'toolframe': extension(envelope, shell=None, adapter=adapter, event_name='Stop'),
    }


def batch_call(envelope: dict, call: dict, typed: dict | None) -> dict:
    """One element of `tool_calls`: a call's `execute.before` event, its `execute.after` event (None for a refused
    call) and its refusal text (None for a call that ran)."""
    before = call.get('before') if isinstance(call.get('before'), dict) else {}
    after = call.get('after') if isinstance(call.get('after'), dict) else None
    refused = call.get('refused')
    event = after or before
    inner = dict(envelope, event=event)
    element = {
        'tool_name': event.get('tool'),
        'tool_input': event.get('input') if 'input' in event else before.get('input'),
        'tool_use_id': event.get('id'),
    }
    if isinstance(refused, str) or after is None:
        element['tool_response'] = refused if isinstance(refused, str) else ''
        profile = pre_tool_use(dict(envelope, event=before), typed=typed, shell=None, adapter=None).get('tool_profile')
    else:
        element['tool_response'] = output_text(after)
        profile = post_tool_use(inner, typed=typed, shell=None, adapter=None).get('tool_profile')
    if typed and profile is not None:
        element['tool_profile'] = profile
    return element


def call_outcome(call: dict) -> str:
    """A batch call's outcome, from its recorded state alone: its refusal, its `execute.after` event and that event's
    `status`; no text is read."""
    after = call.get('after')
    if isinstance(call.get('refused'), str):
        return 'refused'
    if after is None:
        return 'interrupted'
    status = after.get('status') if isinstance(after, dict) else None
    if status == 'completed':
        return 'ok'
    if status == 'error':
        return 'error'
    return 'unknown'


def post_tool_batch(envelope: dict, *, typed_of, adapter: str | None) -> dict:
    """The PostToolBatch payload of one model step; `typed_of(tool)` is the type table's row for a tool, or None."""
    calls = envelope.get('calls') if isinstance(envelope.get('calls'), list) else []
    elements, outcomes = [], []
    for call in calls:
        if not isinstance(call, dict):
            continue
        before = call.get('before') if isinstance(call.get('before'), dict) else {}
        after = call.get('after') if isinstance(call.get('after'), dict) else {}
        elements.append(batch_call(envelope, call, typed_of(after.get('tool') or before.get('tool'))))
        outcomes.append(call_outcome(call))
    toolframe = extension(envelope, shell=None, adapter=adapter, event_name='PostToolBatch')
    toolframe['call_outcomes'] = outcomes
    return {
        'hook_event_name': 'PostToolBatch',
        'session_id': session_id(envelope),
        'cwd': envelope.get('agent_folder'),
        'tool_calls': elements,
        'toolframe': toolframe,
    }
