"""The facts recorder's Claude Code hook: `python -I hook.py <folder> <subfolder>`, standard library only.

A variant of the payload recorder's hook. It writes the hook's stdin, byte for byte, as one file in `<folder>`, named
by the time it was written and the event's `hook_event_name`. On a pre-execution event (PreToolUse) it lets through
`echo toolframe-probe`, `cd <subfolder>` and `cd <subfolder> && echo toolframe-probe`, `<subfolder>` being a plain
folder name inside the session's working folder, and denies every other call: exit 2, with `DENY_TEXT` on stderr. A
post-execution event is never blocked. Anything it cannot read is recorded as it came and denied.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

DENY_TEXT = (
    'toolframe facts recorder: the payload of this call was recorded, and the recorder denies every call but the '
    'listed ones, so the command did not run.'
)
PROBE_COMMAND = 'echo toolframe-probe'
PRE_EVENT = 'PreToolUse'
PLAIN_NAME = re.compile(r'^[A-Za-z0-9_-]+$')


def allowed_commands(subfolder: str) -> tuple[str, ...]:
    if not PLAIN_NAME.match(subfolder or ''):
        return (PROBE_COMMAND,)
    return (PROBE_COMMAND, f'cd {subfolder}', f'cd {subfolder} && {PROBE_COMMAND}')


def event_of(raw: bytes) -> dict | None:
    try:
        data = json.loads(raw.decode('utf-8'))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def decide(event: dict | None, subfolder: str) -> int:
    """0 to let the call through, 2 to deny it."""
    if event is None:
        return 2
    if event.get('hook_event_name') != PRE_EVENT:
        return 0
    tool_input = event.get('tool_input')
    command = tool_input.get('command') if isinstance(tool_input, dict) else None
    return 0 if command in allowed_commands(subfolder) else 2


def main(argv: list[str]) -> int:
    raw = sys.stdin.buffer.read()
    event = event_of(raw)
    name = re.sub(r'[^A-Za-z]', '', str(event.get('hook_event_name'))) if event else 'unreadable'
    folder = Path(argv[1])
    subfolder = argv[2] if len(argv) > 2 else ''
    try:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f'{time.time_ns()}-{name}.json').write_bytes(raw)
    except OSError:
        pass
    code = decide(event, subfolder)
    if code == 2:
        sys.stderr.write(DENY_TEXT + '\n')
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv))
