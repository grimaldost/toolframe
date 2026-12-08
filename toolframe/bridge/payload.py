"""Claude Code-shaped payloads built from opencode's events, as the runner sends them to each hook entry.

The runner reads one envelope per call: the native event as opencode gave it, the agent's folder
(`ctx.location.directory`), the running opencode's version and where it was read, the inputs of the copied shell rule,
and the root session's id or the failed lookup. From it this module builds:

- common fields: `hook_event_name`, `session_id` (the root session's id; the call's own when the lookup failed) and
  `cwd` (for a call the table types `shell`, the folder the command runs in: the input's `workdir` resolved against
  the agent's folder when given, else the agent's folder; for anything else, the agent's folder);
- `PreToolUse`: `tool_name` and `tool_input` as opencode gave them, `tool_use_id` from the event's `id`, and, for a
  tool the table types `shell`, `tool_profile` `{"name": "shell", "input": {"command": ...}}`;
- `PostToolUse`: the same, with `tool_response` `{"stdout": <output text>}` for a call that completed with exit 0 and
  the output text as a string for any other ending (an errored call's text is its error message); and, when the
  event carries the exit code, the profile with its result, `{"output": ..., "exit_code": ...}`; an ending with no
  exit code gets no `tool_profile`, since the profile's exit code is a required integer;
- `UserPromptSubmit`: `prompt`, the text of the event's prompt, with the one pair of double quotes opencode adds
  around a prompt given on its command line removed on the versions where that was measured.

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

Standard library only; imported by the runner as a sibling module.
"""

from __future__ import annotations

import ntpath
import posixpath

HARNESS = 'opencode'
EXTENSION_FIELDS = ('harness', 'harness_version', 'shell', 'agent', 'native_session_id', 'root_lookup',
                    'agent_folder', 'adapter')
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


def extension(envelope: dict, *, shell: str | None, adapter: str | None) -> dict:
    event = _event(envelope)
    return {
        'harness': HARNESS,
        'harness_version': envelope.get('harness_version'),
        'shell': shell,
        'agent': event.get('agent'),
        'native_session_id': event.get('sessionID'),
        'root_lookup': root_lookup(envelope),
        'agent_folder': envelope.get('agent_folder'),
        'adapter': adapter,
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


def pre_tool_use(envelope: dict, *, typed: dict | None, shell: str | None, adapter: str | None) -> dict:
    payload = _tool_fields(envelope, 'PreToolUse', typed)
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


def post_tool_use(envelope: dict, *, typed: dict | None, shell: str | None, adapter: str | None) -> dict:
    event = _event(envelope)
    payload = _tool_fields(envelope, 'PostToolUse', typed)
    text = output_text(event)
    code = exit_code(event)
    completed = event.get('status') == 'completed'
    payload['tool_response'] = {'stdout': text} if completed and code == 0 else text
    command = _command(event, typed)
    if typed and isinstance(command, str) and code is not None:
        payload['tool_profile'] = {'name': typed['profile'], 'input': {'command': command},
                                   'result': {'output': text, 'exit_code': code}}
    payload['toolframe'] = extension(envelope, shell=shell, adapter=adapter)
    return payload


def user_prompt_submit(envelope: dict, *, adapter: str | None) -> dict:
    event = _event(envelope)
    prompt = event.get('prompt')
    text = prompt.get('text') if isinstance(prompt, dict) else prompt
    return {
        'hook_event_name': 'UserPromptSubmit',
        'session_id': session_id(envelope),
        'cwd': envelope.get('agent_folder'),
        'prompt': strip_quotes(text, envelope.get('harness_version')),
        'toolframe': extension(envelope, shell=None, adapter=adapter),
    }
