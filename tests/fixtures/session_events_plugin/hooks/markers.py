"""The fixture's hook script: prints a fresh marker for the event named by its first argument and appends what it
received and what it printed to `${CLAUDE_PLUGIN_DATA}/markers.jsonl`.

- `start`: plain stdout `EVSTART-<source>-<hex>`.
- `prompt`: plain stdout `EVPROMPT-<hex>`.
- `post-plain`: plain stdout `EVPOSTPLAIN-<hex>`, which is not a context for PostToolUse.
- `post-json`: a JSON `additionalContext` `EVPOSTJSON-<hex>`.
- `pre`: exit 2 with stderr `EVREFUSED-<hex>` for a shell command holding `ev-refuse`, else nothing.
- `batch`: nothing.
- `stop`: by the first line of `stop-mode.txt` in the plugin root: `block` asks once to continue with a block reason
  `EVSTOP-<hex>` (nothing while `stop_hook_active`); `context` hands on `EVSTOPCTX-<hex>` once the same way;
  `always` asks to continue every time, by exit 2 with stderr `EVSTOPALWAYS-<hex>`; anything else does nothing.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
from pathlib import Path


def context(event: str, text: str) -> str:
    return json.dumps({'hookSpecificOutput': {'hookEventName': event, 'additionalContext': text}})


def main() -> int:
    kind = sys.argv[1]
    raw = sys.stdin.buffer.read().decode('utf-8')
    payload = json.loads(raw) if raw.strip() else {}
    hex_ = secrets.token_hex(6)
    stdout, stderr, code, marker = '', '', 0, None
    if kind == 'start':
        marker = f'EVSTART-{payload.get("source")}-{hex_}'
        stdout = marker + '\n'
    elif kind == 'prompt':
        marker = f'EVPROMPT-{hex_}'
        stdout = marker + '\n'
    elif kind == 'post-plain':
        marker = f'EVPOSTPLAIN-{hex_}'
        stdout = marker + '\n'
    elif kind == 'post-json':
        marker = f'EVPOSTJSON-{hex_}'
        stdout = context('PostToolUse', marker)
    elif kind == 'pre':
        command = str((payload.get('tool_input') or {}).get('command') or '')
        if 'ev-refuse' in command:
            marker = f'EVREFUSED-{hex_}'
            stderr, code = marker, 2
    elif kind == 'stop':
        mode_file = Path(os.environ['CLAUDE_PLUGIN_ROOT']) / 'stop-mode.txt'
        mode = mode_file.read_text(encoding='utf-8').strip() if mode_file.is_file() else ''
        active = payload.get('stop_hook_active') is True
        if mode == 'block' and not active:
            marker = f'EVSTOP-{hex_}'
            stdout = json.dumps({'decision': 'block', 'reason': marker})
        elif mode == 'context' and not active:
            marker = f'EVSTOPCTX-{hex_}'
            stdout = context('Stop', marker)
        elif mode == 'always':
            marker = f'EVSTOPALWAYS-{hex_}'
            stderr, code = marker, 2
    data = Path(os.environ['CLAUDE_PLUGIN_DATA'])
    data.mkdir(parents=True, exist_ok=True)
    # One write call per line, in append mode, so entries that run at once never interleave their lines.
    line = (json.dumps({'kind': kind, 'marker': marker, 'exit': code, 'payload': payload}) + '\n').encode('utf-8')
    handle = os.open(data / 'markers.jsonl', os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, 'O_BINARY', 0))
    try:
        os.write(handle, line)
    finally:
        os.close(handle)
    sys.stdout.write(stdout)
    sys.stderr.write(stderr)
    return code


if __name__ == '__main__':
    sys.exit(main())
