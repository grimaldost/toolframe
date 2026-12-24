"""PreToolUse: denies `rm -rf`, and any command once a completed `lock` was noted (a state the post entry keeps)."""

import json
import sys

import state

payload = json.loads(sys.stdin.read())
command = str((payload.get('tool_input') or {}).get('command', ''))
if 'rm -rf' in command:
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                             'permissionDecisionReason': 'the fixture refuses rm -rf'}}))
elif state.read().get('locked') and command != 'unlock':
    sys.stderr.write('the fixture is locked\n')
    sys.exit(2)
