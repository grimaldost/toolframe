"""Stop: blocks, asking to continue, when the last assistant message holds `ASK` and no continuation is running."""

import json
import sys

payload = json.loads(sys.stdin.read())
if 'ASK' in str(payload.get('last_assistant_message', '')) and not payload.get('stop_hook_active'):
    print(json.dumps({'decision': 'block', 'reason': 'answer the question before you stop'}))
