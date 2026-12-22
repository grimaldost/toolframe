"""UserPromptSubmit: a JSON context for a prompt naming `hint`, plain text for one naming `plain`, nothing else."""

import json
import sys

payload = json.loads(sys.stdin.read())
prompt = str(payload.get('prompt', ''))
if 'hint' in prompt:
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit',
                                             'additionalContext': f'hint for: {prompt}'}}))
elif 'plain' in prompt:
    print(f'plain context for: {prompt}')
