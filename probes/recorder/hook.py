"""The recorder's Claude Code hook: `python -I hook.py <folder>`, standard library only.

It writes the hook's stdin, byte for byte, as one file in `<folder>`, named by the time it was written and the
event's `hook_event_name`. On a pre-execution event (PreToolUse) it then denies the call: exit 2, with
`DENY_TEXT` on stderr, so no recorded command runs. The one command it lets through is `POST_COMMAND`, the
harmless command whose post-execution event (PostToolUse) is recorded; a post-execution event is never blocked.
Anything it cannot read is recorded as it came and denied.
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

DENY_TEXT = (
    'toolframe recorder: the payload of this call was recorded, and the recorder denies every call it records, '
    'so the command did not run.'
)
POST_COMMAND = 'echo toolframe-probe'
PRE_EVENT = 'PreToolUse'


def event_of(raw: bytes) -> dict | None:
    try:
        data = json.loads(raw.decode('utf-8'))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def decide(event: dict | None) -> int:
    """0 to let the call through, 2 to deny it."""
    if event is None:
        return 2
    if event.get('hook_event_name') != PRE_EVENT:
        return 0
    command = (event.get('tool_input') or {}).get('command') if isinstance(event.get('tool_input'), dict) else None
    return 0 if command == POST_COMMAND else 2


def main(argv: list[str]) -> int:
    raw = sys.stdin.buffer.read()
    event = event_of(raw)
    name = re.sub(r'[^A-Za-z]', '', str(event.get('hook_event_name'))) if event else 'unreadable'
    folder = Path(argv[1])
    try:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f'{time.time_ns()}-{name}.json').write_bytes(raw)
    except OSError:
        pass
    code = decide(event)
    if code == 2:
        sys.stderr.write(DENY_TEXT + '\n')
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv))
