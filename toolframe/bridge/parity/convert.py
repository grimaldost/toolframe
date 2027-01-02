"""A Claude Code hook call as opencode 2.2.5 delivers it to a plugin: its class, and the hooks and events that carry it.

Classes (`classify`): `replay`, a skip class, or `unhandled` (a call in no class, which fails the run). Skipped, each
class counted on its own: a payload that is not a JSON object (`skip_unreadable`); one with no string `session_id`,
and a SessionStart whose id is empty or only dots, which no session has and the adapter's prompt hook refuses
(`skip_no_session`); a call to `Write`, `Edit` or `MultiEdit` while the adapter's type table does not type the opencode
tool it becomes (`skip_file_tool`); a call to `NotebookEdit`, which opencode has no counterpart for (`skip_notebook`);
a result carrying `backgroundTaskId` (`skip_background`); a call naming a tool other than Claude Code's shell and file
tools, a PostToolBatch of no call, which a unit test sends and no harness does, or a typed file call sent to an entry
whose matcher does not cover its tool (`skip_foreign_tool`: Claude Code would never send it to that entry, and the plan
lists the entry for no such type; the engine applies the second form, since it needs the entry, through the adapter's
own `entries.matcher_covers`, which the runner's plan uses too; a matcher that function cannot read is a problem of the
replay); a SessionStart of the `clear` source, which opencode has no counterpart for
(`skip_clear`); and a typed file call whose path is not a string, the class `unreadable-path`
(`skip_unreadable_path`): Claude Code's hooks read such a call as they read any malformed input, while the runner refuses
it before any entry runs, since no path can be judged.

The conversion (`to_actions`), one list of actions per call, run in order against one plugin instance:

- PreToolUse and PostToolUse: `execute.before` and `execute.after`. A shell call becomes a `shell` event whose input
  holds its `command` (and `workdir` when the call's folder is not the session's); `Write` becomes `write {path,
  content}`, `Edit` becomes `edit {path, oldString, newString, replaceAll}`, and `MultiEdit` a `patch` whose
  `patchText` holds one `*** Update File:` with a hunk per edit. A shell result given as a dict is a completed call
  with exit 0 and its `stdout` (an empty one written `(no output)`), and one given as text a completed call with exit
  1; a file tool's result given as text is a failed call whose error message is that text, and any other a completed
  call whose output is the one opencode gives that tool.
- UserPromptSubmit: the session's `prompt` hook, the text in the pair of double quotes opencode 2.2.5 adds to a
  prompt given on its command line.
- SessionStart: `startup` and `resume` start a new plugin process (`fresh`) whose session context is empty for
  `startup` and holds an earlier assistant message for `resume`, then the session's `prompt` hook; `compact` is the bus
  event `session.compaction.ended` followed by the session's `context` hook, which awaits the compaction's run. The
  session's own folder is the one a continued session's transcript says it started in, else the call's (`start_folder`):
  Claude Code names it through the transcript, opencode through the session's record.
- Stop: `experimental.idle`, with the session's context holding the last assistant message.
- PostToolBatch: one `execute.after` per element of `tool_calls`, sharing one `messageID`, in their order, then the
  session's `context` hook.

Actions: `{"op": "session", ...}` sets the stand-in context's state for a session (`messages`, `directory`);
`{"op": "hook", "hook", "event"}` runs a plugin hook; `{"op": "bus", "event"}` delivers a bus event to the plugin's
subscription; `{"op": "context", "sessionID"}` runs the session's `context` hook with a fresh system message.
"""

from __future__ import annotations

import json
import ntpath
import posixpath
from dataclasses import dataclass, field
from pathlib import Path

SHELL_TOOLS = ('Bash', 'PowerShell')
FILE_TOOLS = {'Write': 'write', 'Edit': 'edit', 'MultiEdit': 'patch'}
NOTEBOOK_TOOL = 'NotebookEdit'
SKIPS = ('skip_file_tool', 'skip_unreadable', 'skip_no_session', 'skip_background', 'skip_foreign_tool',
         'skip_notebook', 'skip_clear', 'skip_unreadable_path')
EVENTS = ('PreToolUse', 'PostToolUse', 'UserPromptSubmit', 'SessionStart', 'Stop', 'PostToolBatch')
HOOKS = {'PreToolUse': 'execute.before', 'PostToolUse': 'execute.after', 'UserPromptSubmit': 'session.prompt',
         'SessionStart': 'session.prompt', 'Stop': 'session.experimental.idle', 'PostToolBatch': 'session.context'}
SOURCES = ('startup', 'resume', 'compact')
# The prompt a SessionStart of `startup` or `resume` arrives with: opencode runs SessionStart in the prompt hook.
SESSION_START_PROMPT = 'session start'
EARLIER = {'type': 'assistant', 'content': [{'type': 'text', 'text': 'an earlier turn'}], 'finish': 'stop'}
MODEL = {'id': 'stub-model', 'providerID': 'stub', 'variant': 'default'}


def classify(data: bytes, typed: object = ()) -> str:
    """`replay`, a skip class, or `unhandled`. `typed` holds the opencode tools the adapter's type table types."""
    try:
        payload = json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, ValueError, AttributeError):
        return 'skip_unreadable'
    if not isinstance(payload, dict):
        return 'skip_unreadable'
    if not isinstance(payload.get('session_id'), str):
        return 'skip_no_session'
    event = payload.get('hook_event_name')
    if event == 'PostToolBatch' and not (isinstance(payload.get('tool_calls'), list) and payload['tool_calls']):
        return 'skip_foreign_tool'  # a batch of no call, which a unit test sends and no harness does
    if event in ('UserPromptSubmit', 'Stop', 'PostToolBatch'):
        return 'replay'
    if event == 'SessionStart':
        if not payload['session_id'].strip('.'):
            return 'skip_no_session'
        source = payload.get('source')
        if source == 'clear':
            return 'skip_clear'
        return 'replay' if source in SOURCES else 'unhandled'
    if event not in ('PreToolUse', 'PostToolUse'):
        return 'unhandled'
    tool = payload.get('tool_name')
    if tool == NOTEBOOK_TOOL:
        return 'skip_notebook'
    if isinstance(tool, str) and tool in FILE_TOOLS:
        if FILE_TOOLS[tool] not in set(typed or ()):
            return 'skip_file_tool'
        given = payload.get('tool_input')
        if not isinstance(given, dict) or not isinstance(given.get('file_path'), str):
            return 'skip_unreadable_path'
        return 'replay'
    if tool not in SHELL_TOOLS:
        return 'skip_foreign_tool'
    response = payload.get('tool_response')
    if event == 'PostToolUse' and isinstance(response, dict) and 'backgroundTaskId' in response:
        return 'skip_background'
    return 'replay'


def start_folder(payload: dict, cwd: str) -> str:
    """The folder the session of a SessionStart call started in: for a continued session, the first `cwd` its
    transcript's records name; `cwd` when it has no transcript that can be read or none names one. A relative path of a
    transcript is read from `cwd`, as the hook reads it."""
    path = payload.get('transcript_path')
    if payload.get('source') == 'startup' or not isinstance(path, str) or not path:
        return cwd
    try:
        lines = Path(cwd, path).read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return cwd
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        found = record.get('cwd') if isinstance(record, dict) else None
        if isinstance(found, str) and found:
            return found
    return cwd


# ---- tool inputs and results


def opencode_tool(tool: object) -> str:
    if tool in SHELL_TOOLS:
        return 'shell'
    if isinstance(tool, str) and tool in FILE_TOOLS:
        return FILE_TOOLS[tool]
    return tool.lower() if isinstance(tool, str) else str(tool)


def _windows(*paths: str) -> bool:
    return any(len(p) > 1 and (p[1] == ':' or '\\' in p) for p in paths if isinstance(p, str))


def absolute(path: object, folder: str) -> str:
    """A tool's path as opencode resolves it: kept when absolute, else joined to the agent folder and normalised."""
    path = str(path)
    if _windows(path, folder):
        if ntpath.isabs(path):
            return path
        return ntpath.normpath(ntpath.join(folder, path)).replace('\\', '/')
    return path if posixpath.isabs(path) else posixpath.normpath(posixpath.join(folder, path))


def patch_text(path: str, edits: object) -> str:
    lines = ['*** Begin Patch', f'*** Update File: {path}']
    for edit in edits if isinstance(edits, list) else []:
        edit = edit if isinstance(edit, dict) else {}
        lines.append('@@')
        lines += ['-' + line for line in str(edit.get('old_string', '')).split('\n')]
        lines += ['+' + line for line in str(edit.get('new_string', '')).split('\n')]
    lines.append('*** End Patch')
    return '\n'.join(lines)


def tool_input(tool: object, given: object, cwd: object, agent_folder: str) -> dict:
    given = given if isinstance(given, dict) else {}
    if tool in SHELL_TOOLS:
        data = {'command': given.get('command')}
        if isinstance(cwd, str) and cwd and cwd != agent_folder:
            data['workdir'] = cwd
        return data
    if tool == 'Write':
        return {'path': given.get('file_path'), 'content': given.get('content')}
    if tool == 'Edit':
        data = {'path': given.get('file_path'), 'oldString': given.get('old_string'),
                'newString': given.get('new_string')}
        if 'replace_all' in given:
            data['replaceAll'] = bool(given.get('replace_all'))
        return data
    if tool == 'MultiEdit':
        return {'patchText': patch_text(str(given.get('file_path')), given.get('edits'))}
    return dict(given)


def _shell_output(response: object) -> tuple[str, int]:
    if isinstance(response, str):
        return response, 1
    stdout = response.get('stdout') if isinstance(response, dict) else None
    return (stdout if isinstance(stdout, str) and stdout else '(no output)'), 0


def _relative(path: str, folder: str) -> str:
    module = ntpath if _windows(path, folder) else posixpath
    try:
        return module.relpath(path, folder).replace('\\', '/')
    except ValueError:
        return path


def result_fields(tool: object, given: object, response: object, agent_folder: str, *, batch: bool = False) -> dict:
    """The `status` and `result` (or `error`) fields of the `execute.after` of a completed call. In a batch, Claude
    Code gives every result as its text, so a text there is a completed call's output, not a failure."""
    if tool in SHELL_TOOLS:
        text, code = (response or '(no output)', 0) if batch and isinstance(response, str) else _shell_output(response)
        return {'status': 'completed', 'result': {
            'output': {'exit': code, 'truncated': False, 'output': text, 'status': 'completed'},
            'content': [{'type': 'text', 'text': text}],
            'metadata': {'status': 'completed', 'truncated': False, 'exit': code}}}
    if tool in FILE_TOOLS:
        if isinstance(response, str) and not batch:
            return {'status': 'error', 'error': {'_tag': 'Tool.Error', 'message': response}}
        given = given if isinstance(given, dict) else {}
        target = absolute(given.get('file_path'), agent_folder)
        resource = _relative(target, agent_folder)
        if tool == 'Write':
            output = {'operation': 'write', 'target': target, 'resource': resource, 'existed': False}
            text = f'Created file successfully: {resource}'
        elif tool == 'Edit':
            output = {'files': [{'file': resource, 'patch': '', 'additions': 0, 'deletions': 0,
                                 'status': 'modified'}], 'replacements': 1}
            text = f'Edited {resource} (1 replacement)'
        else:
            output = {'applied': [{'target': target, 'resource': resource}]}
            text = f'Applied the patch to {resource}'
        return {'status': 'completed', 'result': {'output': output, 'content': [{'type': 'text', 'text': text}]}}
    text = response if isinstance(response, str) else json.dumps(response)
    return {'status': 'completed', 'result': {'output': text, 'content': [{'type': 'text', 'text': text}]}}


# ---- the conversion


@dataclass
class Converted:
    actions: list[dict] = field(default_factory=list)
    fresh: bool = False  # the call starts a new plugin process (a SessionStart of startup or resume)


def tool_event(payload: dict, *, call_id: str, agent_folder: str, message_id: str | None = None) -> dict:
    tool = payload.get('tool_name')
    event = {'tool': opencode_tool(tool), 'sessionID': payload.get('session_id'), 'agent': 'build',
             'messageID': message_id or f'msg_{call_id}', 'id': call_id,
             'input': tool_input(tool, payload.get('tool_input'), payload.get('cwd'), agent_folder)}
    if payload.get('hook_event_name') in ('PostToolUse', 'PostToolBatch'):
        event.update(result_fields(tool, payload.get('tool_input'), payload.get('tool_response'), agent_folder,
                                   batch=payload.get('hook_event_name') == 'PostToolBatch'))
    return event


def prompt_event(session: object, text: object, call_id: str) -> dict:
    return {'sessionID': session, 'messageID': call_id,
            'prompt': {'text': f'"{text}"' if isinstance(text, str) else text, 'files': []}, 'delivery': 'steer'}


def to_event(payload: dict, *, call_id: str, agent_folder: str) -> tuple[str, dict]:
    """The plugin hook and the opencode event that carry a PreToolUse, PostToolUse or UserPromptSubmit call:
    `call_id` is the event's `id`, or a prompt's `messageID`."""
    event_name = payload.get('hook_event_name')
    if event_name == 'UserPromptSubmit':
        return HOOKS[event_name], prompt_event(payload.get('session_id'), payload.get('prompt'), call_id)
    return HOOKS[event_name], tool_event(payload, call_id=call_id, agent_folder=agent_folder)


def to_actions(payload: dict, *, call_id: str, agent_folder: str) -> Converted:
    """The actions that carry one replayed Claude Code call (`classify` answered `replay`)."""
    event_name = payload.get('hook_event_name')
    session = payload.get('session_id')
    cwd = payload.get('cwd') if isinstance(payload.get('cwd'), str) and payload.get('cwd') else agent_folder
    if event_name in ('PreToolUse', 'PostToolUse', 'UserPromptSubmit'):
        hook, event = to_event(payload, call_id=call_id, agent_folder=agent_folder)
        return Converted([{'op': 'hook', 'hook': hook, 'event': event}])
    if event_name == 'SessionStart':
        source = payload.get('source')
        started_in = start_folder(payload, cwd)
        if source == 'compact':
            bus = {'id': f'evt_{call_id}', 'type': 'session.compaction.ended',
                   'data': {'sessionID': session, 'reason': 'manual', 'model': MODEL, 'text': 'a summary'}}
            named = [{'op': 'session', 'sessionID': session, 'directory': started_in}] if 'transcript_path' in payload \
                else []
            return Converted([*named, {'op': 'bus', 'event': bus}, {'op': 'context', 'sessionID': session}])
        messages = [] if source == 'startup' else [EARLIER]
        return Converted([{'op': 'session', 'sessionID': session, 'messages': messages, 'directory': started_in},
                          {'op': 'hook', 'hook': 'session.prompt',
                           'event': prompt_event(session, SESSION_START_PROMPT, call_id)}], fresh=True)
    if event_name == 'Stop':
        last = payload.get('last_assistant_message')
        message = {'type': 'assistant', 'content': [{'type': 'text', 'text': last if isinstance(last, str) else ''}],
                   'finish': 'stop'}
        background = payload.get('background_tasks')
        return Converted([{'op': 'session', 'sessionID': session, 'messages': [EARLIER, message], 'directory': cwd},
                          {'op': 'hook', 'hook': 'session.experimental.idle',
                           'event': {'sessionID': session,
                                     'background': background if isinstance(background, list) else []}}])
    if event_name == 'PostToolBatch':
        actions = []
        calls = payload.get('tool_calls')
        for index, call in enumerate(calls if isinstance(calls, list) else []):
            call = call if isinstance(call, dict) else {}
            one = {'hook_event_name': 'PostToolBatch', 'session_id': session, 'cwd': payload.get('cwd'),
                   'tool_name': call.get('tool_name'), 'tool_input': call.get('tool_input'),
                   'tool_response': call.get('tool_response')}
            actions.append({'op': 'hook', 'hook': 'execute.after',
                            'event': tool_event(one, call_id=f'{call_id}_{index + 1}', agent_folder=agent_folder,
                                                message_id=f'msg_{call_id}')})
        actions.append({'op': 'context', 'sessionID': session})
        return Converted(actions)
    raise ValueError(f'no conversion for the event {event_name!r}')
