"""The frame probe's dispatcher, installed in the venv (a `.pth` entry names its folder).

It imports the handler and hands it the event. A handler that cannot be imported, or that fails, is a block-policy
error: the call is denied with a reason that says so. In Claude Code a deny exits 2 with the reason on stderr and an
allow exits 0 with no output; to the opencode plugin it answers with one JSON object on stdout, an explicit decision
either way.
"""

from __future__ import annotations

import json
import sys

TAG = '[toolframe-probe dispatch]'


def dispatch(event: dict) -> tuple[str, str | None]:
    try:
        import toolframe_probe_handler as handler
    except Exception as error:  # a handler that does not import blocks the call
        return 'deny', f'{TAG} the handler could not be imported ({type(error).__name__}: {error}), so the call is denied'
    try:
        return handler.decide(event)
    except Exception as error:  # a handler that fails blocks the call
        return 'deny', f'{TAG} the handler failed ({type(error).__name__}: {error}), so the call is denied'


def main(event: dict, harness: str) -> tuple[int, str]:
    """Decide `event` and answer as `harness` reads it; (exit code, decision)."""
    decision, reason = dispatch(event)
    if harness == 'opencode':
        answer = {'decision': decision} if decision == 'allow' else {'decision': decision, 'reason': reason}
        sys.stdout.write(json.dumps(answer) + '\n')
        return 0, decision
    if decision == 'deny':
        sys.stderr.write(f'{reason}\n')
        return 2, decision
    return 0, decision
