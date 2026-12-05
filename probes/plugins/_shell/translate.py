"""The frame probe's translator copy, run by its path from a shell root, standard library only.

    python -I translate.py --harness <claude|opencode> [--trace FILE] [--note TEXT]
    python -I translate.py --harness claude --start --config FILE      (resident form: the SessionStart starter)
    python -I translate.py --harness claude --serve --config FILE ...  (resident form: the resident, over HTTP)
    python -I translate.py --harness opencode --stdio --config FILE    (resident form: the resident, over stdio)

A stand-in for the frame's translator. It reads the harness's map, `map.toml` beside it, with tomllib, and loads the
contract-event module, `event.py` beside it, by its path (under `-I` neither the current folder nor its own folder
is on the import path, and nothing of the shell root is imported from the venv). From the harness's native input it
builds the contract's event (the hook event's common fields, the native `tool_name` and `tool_input` as they came,
the command in the `shell` tool profile, the provenance of each field), imports the dispatcher, which it reaches
through the venv (or, in the `uv run` form, through the PYTHONPATH of the shell root's env file) and never from its
own folder, and hands it the event.

Run once per call, the dispatcher's exit is its exit; with `--trace` it appends one line naming its interpreter, its
import path, the map and the event module it read, and the decision. In the resident form the same copy runs in
server mode (`resident.py` beside it, loaded by its path): it holds the map, the event module and the dispatcher in
memory and decides each call the resident receives.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import time
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAP = HERE / 'map.toml'
EVENT = HERE / 'event.py'
RESIDENT = HERE / 'resident.py'
RESIDENT_MODES = ('--start', '--serve', '--stdio')


def arguments(argv: list[str]) -> dict[str, str]:
    found = {}
    for index, item in enumerate(argv):
        if item.startswith('--') and index + 1 < len(argv) and not argv[index + 1].startswith('--'):
            found[item[2:]] = argv[index + 1]
    return found


def load_beside(path: Path, name: str):
    """A module of the shell root, loaded by its path."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f'cannot load {path}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_map() -> dict:
    with open(MAP, 'rb') as handle:
        return tomllib.load(handle)


class Translator:
    """The map, the event module and the dispatcher, loaded once."""

    def __init__(self, harness: str) -> None:
        self.harness = harness
        self.mapping = read_map()
        self.event = load_beside(EVENT, 'toolframe_shell_event')
        import toolframe_probe_dispatch

        self.dispatcher = toolframe_probe_dispatch

    def event_of(self, native) -> dict:
        return self.event.build(native, self.mapping)

    def decide(self, payload) -> tuple[str, str | None]:
        """The dispatcher's decision on one native input, for the resident."""
        return self.dispatcher.dispatch(self.event_of(payload))


def main(argv: list[str]) -> int:
    started = time.perf_counter()
    options = arguments(argv)
    harness = options.get('harness', 'claude')
    if any(mode in argv for mode in RESIDENT_MODES):
        resident = load_beside(RESIDENT, 'toolframe_shell_resident')
        return resident.main(argv, decide_factory=lambda: Translator(harness).decide)
    raw = sys.stdin.read()
    try:
        translator = Translator(harness)
    except OSError as error:
        sys.stderr.write(f'the translator copy could not read its map {MAP}: {error}\n')
        return 1
    try:
        native = json.loads(raw)
    except ValueError:
        native = None
    event = translator.event_of(native)
    code, decision = translator.dispatcher.main(event, harness)
    if options.get('trace'):
        profile = event.get('tool_profile') or {}
        line = {'executable': sys.executable, 'prefix': sys.prefix, 'path': sys.path, 'note': options.get('note'),
                'command': (profile.get('shell') or {}).get('command'), 'decision': decision, 'exit': code,
                'dispatcher': getattr(translator.dispatcher, '__file__', None), 'translator': __file__,
                'map': str(MAP), 'map_harness': translator.mapping.get('harness'),
                'event_module': getattr(translator.event, '__file__', None),
                'ms': round((time.perf_counter() - started) * 1000, 3)}
        with open(options['trace'], 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(line) + '\n')
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
