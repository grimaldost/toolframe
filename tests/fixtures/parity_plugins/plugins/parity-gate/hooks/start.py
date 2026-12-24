"""SessionStart: a context naming the source."""

import json
import sys

payload = json.loads(sys.stdin.read())
print(json.dumps({'hookSpecificOutput': {'hookEventName': 'SessionStart',
                                         'additionalContext': f'started by {payload.get("source")}'}}))
