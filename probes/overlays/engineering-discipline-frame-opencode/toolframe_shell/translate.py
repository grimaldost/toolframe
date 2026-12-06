"""The translator: one source, copied into each shell root as `toolframe_shell/translate.py`, with that harness's
map beside it as `toolframe_shell/map.toml`.

    python -I <shell root>/toolframe_shell/translate.py --handler <module> [--handler <module> ...] [--trace FILE]

Run by its path, it reads the harness's native input on stdin and its map (`map.toml` beside it, with tomllib),
builds the contract event (`toolframe/event.py` describes it), imports the dispatcher, the one thing it takes from
the venv, and hands it the event with the handler modules its arguments name. The dispatcher's answer is its
answer; anything the dispatcher call raises, a `SystemExit` included, is answered with the dispatcher's own deny. It uses the standard library otherwise, so under `-I` nothing of the shell root is imported from the venv
and no translator or map is read from anywhere but the shell root.

The map says, per field of the event, where the value comes from in the native input:

    harness = "claude" | "opencode"        # the harness whose answer the dispatcher gives

    [fields.<name>]
    from = "<dotted path in the native input>"     # the value is given, or derived when `provenance` says so
    provenance = "derived"                          # optional
    # or: value = "<fixed value>"                   # derived from the map

    [shell_profile]
    tools = ["<native tool name>", ...]             # the tools whose call carries the shell profile
    command = "<key of tool_input that holds the command string>"

A field the input does not give is null and marked unknown. A call of a shell tool whose input gives no command
string has no profile, marked unknown; a call of any other tool has no profile, marked derived. An input that does
not parse, is not an object or names no tool gets no profile and no profile mark: its event names no hook event or
no tool, which the contract refuses, so the dispatcher denies it with its own token, never with a rule's.

With `--trace FILE` it appends one line after the dispatcher answered: its own file, the map it read, its
interpreter, and the modules loaded (name and file) just before it called the dispatcher.
"""

from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAP = HERE / 'map.toml'
FIELDS = ('hook_event_name', 'session_id', 'cwd', 'tool_use_id', 'tool_name', 'tool_input')


def read_map(path: Path | None = None) -> dict:
    with open(path or MAP, 'rb') as handle:
        return tomllib.load(handle)


def lookup(native, dotted: str):
    node = native
    for part in dotted.split('.'):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def build_event(native, mapping: dict) -> dict:
    """The contract event of `native`, the harness's input, as `mapping` (a parsed map) reads it."""
    rules = mapping.get('fields', {})
    event: dict = {}
    marks: dict = {}
    for name in FIELDS:
        rule = rules.get(name, {})
        if 'value' in rule:
            event[name], marks[name] = rule['value'], 'derived'
            continue
        value = lookup(native, rule['from']) if 'from' in rule else None
        event[name] = value
        marks[name] = 'unknown' if value is None else rule.get('provenance', 'given')
    profile = mapping.get('shell_profile', {})
    if event['tool_name'] is None:
        pass  # no tool, no profile: the event breaks the contract, and the dispatcher denies it as an error
    elif event['tool_name'] in profile.get('tools', ()):
        tool_input = event['tool_input']
        command = tool_input.get(profile.get('command', 'command')) if isinstance(tool_input, dict) else None
        if isinstance(command, str):
            event['tool_profile'] = {'name': 'shell', 'input': {'command': command}}
            marks['tool_profile'] = 'derived'
        else:
            marks['tool_profile'] = 'unknown'
    else:
        marks['tool_profile'] = 'derived'
    event['provenance'] = marks
    return event


def arguments(argv: list[str]) -> tuple[list[str], str | None]:
    """The handler modules and the trace file the command line names."""
    handlers, trace = [], None
    for index, item in enumerate(argv):
        if index + 1 >= len(argv):
            break
        if item == '--handler':
            handlers.append(argv[index + 1])
        elif item == '--trace':
            trace = argv[index + 1]
    return handlers, trace


def loaded_modules() -> dict[str, str]:
    """The loaded modules that have a file, by name."""
    found = {}
    for name, module in list(sys.modules.items()):
        file = getattr(module, '__file__', None)
        if isinstance(file, str):
            found[name] = file
    return found


def main(argv: list[str] | None = None, *, stdin=None, stdout=None, stderr=None) -> int:
    handlers, trace = arguments(sys.argv[1:] if argv is None else argv)
    mapping = read_map()
    try:
        native = json.loads((stdin or sys.stdin).read())
    except ValueError:
        native = None
    event = build_event(native, mapping)
    import toolframe.dispatch as dispatch

    modules = loaded_modules()
    try:
        code = dispatch.main(event, harness=mapping['harness'], handlers=handlers, stdout=stdout, stderr=stderr)
    except BaseException as error:  # nothing raised below the dispatcher, a SystemExit included, leaves without a deny
        code = dispatch.answer(mapping['harness'], 'deny',
                               f'{dispatch.TAG} the dispatcher failed ({type(error).__name__}: {error}), '
                               'so the call is denied', stdout or sys.stdout, stderr or sys.stderr)
    if trace:
        line = {'translator': __file__, 'map': str(MAP), 'harness': mapping['harness'], 'executable': sys.executable,
                'prefix': sys.prefix, 'tool_use_id': event.get('tool_use_id'),
                'command': (event.get('tool_profile') or {}).get('input', {}).get('command'), 'exit': code,
                'modules': modules}
        with open(trace, 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(line) + '\n')
    return code


if __name__ == '__main__':
    sys.exit(main())
