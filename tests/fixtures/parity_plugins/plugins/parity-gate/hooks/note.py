"""PostToolUse: notes a completed `lock` or `unlock`; prints nothing."""

import json
import sys

import state

payload = json.loads(sys.stdin.read())
command = str((payload.get('tool_input') or {}).get('command', ''))
if command in ('lock', 'unlock'):
    data = state.read()
    data['locked'] = command == 'lock'
    state.write(data)
