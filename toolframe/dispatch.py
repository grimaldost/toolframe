"""The Python dispatcher, importable through the venv: it decides one contract event with the handlers it is given.

A translator copy builds the contract event from a harness's native input and hands it here with the names of the
handler modules (importable through the venv) and the harness whose answer it gives. Each handler module has
`decide(event) -> (decision, reason)`, the decision `allow` or `deny`, a deny with its reason; the first deny decides.

An event that breaks the contract, a handler that cannot be imported, one that fails and one that gives no decision
are block-policy errors: the call is denied with a reason that begins with `[toolframe dispatch]`, never with a
handler's own token. A handler fails by any exception, `BaseException` included: a `SystemExit` from a module that
calls `sys.exit`, or a `KeyboardInterrupt`, would otherwise end the process with its own code, and in Claude Code an
exit 0 is an allow.

The answer: in Claude Code a deny exits 2 with the reason on stderr, and an allow exits 0 with no output, so the
call goes on to the permission layer; to the opencode bridge every answer is one JSON object on stdout, an explicit
decision either way, and the process exits 0.
"""

from __future__ import annotations

import importlib
import json
import sys

from toolframe import event as contract

TAG = '[toolframe dispatch]'
HARNESSES = ('claude', 'opencode')


def dispatch(event, handlers) -> tuple[str, str | None]:
    """The decision on `event`: `('allow', None)` or `('deny', reason)`."""
    problems = contract.problems(event)
    if problems:
        return 'deny', f'{TAG} the event is not a contract event: {"; ".join(problems)}, so the call is denied'
    for name in handlers:
        try:
            handler = importlib.import_module(name)
        except BaseException as error:  # a handler that does not import, or exits while importing, blocks the call
            return 'deny', (f'{TAG} the handler {name} could not be imported ({type(error).__name__}: {error}), '
                            'so the call is denied')
        try:
            result = handler.decide(event)
        except BaseException as error:  # a handler that fails, exits or is interrupted blocks the call
            return 'deny', f'{TAG} the handler {name} failed ({type(error).__name__}: {error}), so the call is denied'
        if result == ('allow', None):
            continue
        if isinstance(result, tuple) and len(result) == 2 and result[0] == 'deny' and isinstance(result[1], str) \
                and result[1]:
            return result
        return 'deny', f'{TAG} the handler {name} gave no decision ({result!r}), so the call is denied'
    return 'allow', None


def answer(harness: str, decision: str, reason: str | None, stdout, stderr) -> int:
    """Write the decision as `harness` reads it; the exit code."""
    if harness == 'opencode':
        body = {'decision': decision} if decision == 'allow' else {'decision': decision, 'reason': reason}
        stdout.write(json.dumps(body) + '\n')
        return 0
    if harness == 'claude':
        if decision == 'deny':
            stderr.write(f'{reason}\n')
            return 2
        return 0
    raise ValueError(f'no answer for the harness {harness!r}; known: {", ".join(HARNESSES)}')


def main(event, *, harness: str, handlers, stdout=None, stderr=None) -> int:
    """Decide `event` and answer as `harness` reads it; the exit code."""
    if harness not in HARNESSES:
        raise ValueError(f'no answer for the harness {harness!r}; known: {", ".join(HARNESSES)}')
    decision, reason = dispatch(event, handlers)
    return answer(harness, decision, reason, stdout or sys.stdout, stderr or sys.stderr)
