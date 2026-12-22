"""PostToolBatch: notes the step's tool names; prints nothing."""

import json
import sys

import state

payload = json.loads(sys.stdin.read())
data = state.read()
data.setdefault('steps', []).append([call.get('tool_name') for call in payload.get('tool_calls') or []])
state.write(data)
