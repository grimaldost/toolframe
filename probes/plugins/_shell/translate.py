"""The frame probe's translator copy: `python -I translate.py --harness <claude|opencode> [--trace FILE] [--note TEXT]`.

A stand-in for the frame's translator, run by its path from a shell root, standard library only. It reads the
harness's native input on stdin, builds the contract's event (the hook event's common fields, the native
`tool_name` and `tool_input` kept as they came, the command in the `shell` tool profile, and the provenance of each
field), imports the dispatcher, which it reaches through the venv (or, in the `uv run` form, through the PYTHONPATH
of the shell root's env file) and never from its own folder, and hands it the event. The dispatcher's exit is its
exit. With `--trace` it appends one line naming its interpreter, its import path and the decision.
"""

from __future__ import annotations

import json
import sys
import time

SHELL_TOOLS = {'claude': ('Bash', 'PowerShell'), 'opencode': ('bash', 'shell')}


def arguments(argv: list[str]) -> dict[str, str]:
    found = {}
    for index, item in enumerate(argv):
        if item.startswith('--') and index + 1 < len(argv):
            found[item[2:]] = argv[index + 1]
    return found


def event_of(harness: str, raw: str) -> dict:
    """The contract's event from the harness's native input; a field the input does not give is marked unknown."""
    try:
        native = json.loads(raw)
    except ValueError:
        native = None
    if not isinstance(native, dict):
        return {'hook_event_name': 'PreToolUse', 'tool_profile': {'unknown': True}, 'provenance': {'all': 'unknown'}}
    if harness == 'opencode':
        call = native.get('event') if isinstance(native.get('event'), dict) else {}
        tool, tool_input = call.get('tool'), call.get('input') if isinstance(call.get('input'), dict) else {}
        cwd = native.get('directory')
        event = {'hook_event_name': 'PreToolUse', 'session_id': call.get('sessionID'), 'cwd': cwd,
                 'tool_use_id': call.get('id'), 'tool_name': tool, 'tool_input': tool_input}
        provenance = {'hook_event_name': 'derived', 'session_id': 'given', 'tool_use_id': 'given',
                      'cwd': 'derived' if cwd else 'unknown', 'tool_name': 'given', 'tool_input': 'given'}
    else:
        tool, tool_input = native.get('tool_name'), native.get('tool_input') if isinstance(native.get('tool_input'), dict) else {}
        event = {name: native.get(name) for name in ('hook_event_name', 'session_id', 'cwd', 'tool_use_id')}
        event.update(tool_name=tool, tool_input=tool_input)
        provenance = {name: ('given' if native.get(name) is not None else 'unknown') for name in event}
    if tool in SHELL_TOOLS[harness]:
        command = tool_input.get('command')
        event['tool_profile'] = {'shell': {'command': command}} if isinstance(command, str) else {'unknown': True}
    else:
        event['tool_profile'] = None
    event['provenance'] = provenance
    return event


def main(argv: list[str]) -> int:
    started = time.perf_counter()
    options = arguments(argv)
    harness = options.get('harness', 'claude')
    event = event_of(harness, sys.stdin.read())
    import toolframe_probe_dispatch

    code, decision = toolframe_probe_dispatch.main(event, harness)
    if options.get('trace'):
        profile = event.get('tool_profile') or {}
        line = {'executable': sys.executable, 'prefix': sys.prefix, 'path': sys.path, 'note': options.get('note'),
                'command': (profile.get('shell') or {}).get('command'), 'decision': decision, 'exit': code,
                'dispatcher': getattr(toolframe_probe_dispatch, '__file__', None), 'translator': __file__,
                'ms': round((time.perf_counter() - started) * 1000, 3)}
        with open(options['trace'], 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(line) + '\n')
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
