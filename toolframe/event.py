"""The contract event: the Agent Plugins 1.1 hook events, whose event and field names are Claude Code's.

A `PreToolUse` event carries the common fields (`hook_event_name`, `session_id`, `cwd`), the call's `tool_use_id`,
and `tool_name` and `tool_input` in the harness's native form; the portable meaning of the call is in
`tool_profile`, whose `shell` profile carries the command string (`{"name": "shell", "input": {"command": ...}}`).
A profile is a closed object: its keys are exactly `name` and `input`.
A call with no profile has none: it is outside any rule that reads the shell profile.

The declared extension is `provenance`, an object that maps each field the event carries to its mark: `given` when
the harness's native input holds the value, `derived` when the translator fills it from the harness's documented
context or from the map, and `unknown` when neither supplies it (the value is then null). A field marked unknown is
never filled with a guess. Two fields are never unknown: every event names its `hook_event_name`, and every
`PreToolUse` event its `tool_name`; an event without them is not a contract event, and the dispatcher denies it as a
contract error.

Standard library only: the dispatcher imports this module to check each event it is handed.
"""

from __future__ import annotations

COMMON = ('hook_event_name', 'session_id', 'cwd')
PRE_TOOL_USE = ('tool_use_id', 'tool_name', 'tool_input')
PROFILE = 'tool_profile'
PROVENANCE = 'provenance'
MARKS = ('given', 'derived', 'unknown')
SHELL = 'shell'
# Fields no contract event leaves unknown: an input that does not give them is no event to decide.
NAMED = {'hook_event_name': 'every contract event names its hook event',
         'tool_name': 'every PreToolUse event names its tool'}


def shell_profile(command: str) -> dict:
    """The `shell` tool profile of a call whose command string is `command`."""
    return {'name': SHELL, 'input': {'command': command}}


def shell_command(event) -> str | None:
    """The command of the event's `shell` profile; None when the event has no shell profile."""
    profile = event.get(PROFILE) if isinstance(event, dict) else None
    if not isinstance(profile, dict) or profile.get('name') != SHELL:
        return None
    command = (profile.get('input') or {}).get('command')
    return command if isinstance(command, str) else None


def problems(event) -> list[str]:
    """What keeps `event` from being a contract event; [] when it is one."""
    if not isinstance(event, dict):
        return ['the event is not an object']
    marks = event.get(PROVENANCE)
    if not isinstance(marks, dict):
        return [f'{PROVENANCE}: an object mapping each field to its mark is required']
    found = []
    fields = [*COMMON, *(PRE_TOOL_USE if event.get('hook_event_name') == 'PreToolUse' else ()),
              *((PROFILE,) if PROFILE in event else ())]
    for name in fields:
        mark = marks.get(name)
        if mark is None:
            found.append(f'{PROVENANCE}: no mark for {name}')
        elif mark not in MARKS:
            found.append(f'{PROVENANCE}: {name} is marked {mark!r}, not given, derived or unknown')
        elif mark != 'unknown' and name != PROFILE and event.get(name) in (None, ''):
            found.append(f'{name}: empty, but marked {mark}')
        elif name in NAMED and event.get(name) in (None, ''):
            found.append(f'{name}: unknown, but {NAMED[name]}')
    profile = event.get(PROFILE)
    if profile is not None:
        if not isinstance(profile, dict) or not isinstance(profile.get('name'), str) \
                or not isinstance(profile.get('input'), dict):
            found.append(f'{PROFILE}: an object with a name and an input object is required')
        elif set(profile) != {'name', 'input'}:
            extra = ', '.join(repr(key) for key in sorted(set(profile) - {'name', 'input'}))
            found.append(f'{PROFILE}: an object with exactly a name and an input is required (also: {extra})')
        elif profile['name'] == SHELL and (set(profile['input']) != {'command'}
                                           or not isinstance(profile['input']['command'], str)):
            found.append(f'{PROFILE}: the shell profile carries exactly one string command')
    return found
