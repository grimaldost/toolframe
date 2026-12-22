"""`pre`: build the PreToolUse payload, apply the canary's rule, check the listed plugins' digests again, run every
listed entry for the call's type at once, and answer one decision: deny when an entry denied or failed, when a
digest differs, or while the session's prompt mark stands; else none.

A typed call that no listed entry watches still gets an answer, none, and a log line; the plugin sends such calls
only under the guard option `real_guard`.
"""

from __future__ import annotations

import json
from pathlib import Path

import canary
import datafolder
import entries
import payload

from . import shared

TAG = shared.TAG


def run(options: dict, envelope: dict, data: Path) -> dict:
    event = shared.event_of(envelope)
    plan = shared.plan_for(options, envelope)
    tool, call_id = event.get('tool'), event.get('id')
    kind = plan.type_of(tool)
    control = plan.tests.get('test_control', False)

    def finish(decision: str, reasons: list, endings: list, refusals: list) -> dict:
        datafolder.append_log(data, shared.log_line(plan, 'pre', envelope, call_id=call_id, tool=tool, kind=kind,
                                                    endings=endings, decision=decision, refusals=refusals))
        return {'decision': decision, 'reasons': reasons, 'entries': endings, 'refusals': refusals}

    problem = shared.envelope_problem('pre', envelope)
    if problem:
        return finish('deny', [problem], [], ['failure'])
    if not plan.ok:
        return finish('deny', [f'{TAG} the plan failed: {plan.error}'], [], ['failure'])
    if plan.row is None and plan.watched:
        return finish('deny', [f'{TAG} opencode {plan.version} has no row in the type table, so no known tool fills '
                               f'the watched types {", ".join(plan.watched)}'], [], ['failure'])
    typed = plan.typed.get(tool) if kind else None
    if kind == 'shell':
        # With no string command the payload would carry no profile, and the gates would find no call to judge.
        raw_input = event.get('input')
        field_name = (typed or {}).get('command_field', 'command')
        if not isinstance(raw_input, dict) or not isinstance(raw_input.get(field_name), str):
            return finish('deny', [f"{TAG} the shell call's command cannot be read"], [], ['failure'])
    body = payload.pre_tool_use(envelope, typed=typed, shell=shared.shell_answer(envelope, kind),
                                adapter=datafolder.read_adapter(data))
    tool_input = event.get('input') if isinstance(event.get('input'), dict) else {}
    if kind == 'shell' and canary.denies(tool_input.get('command'), body.get('cwd')):
        return finish('deny', [canary.REASON], [], ['canary'])
    if kind is None:
        return finish('none', [], [], [])
    differs = [r for r in plan.refusals if kind in r['types']]
    if differs and not control:
        reasons = [f'{TAG} {r["plugin"]} {r["version"]}: its hooks digest {r["digest"]} is not the listed '
                   f'{r["listed_digest"]}, so calls of the types its listed entries watch are refused until the '
                   'parity test admits it' for r in differs]
        return finish('deny', reasons, [], ['digest'])
    endings = entries.run_all(shared.jobs_for(plan, 'PreToolUse', kind, data, body, envelope.get('agent_folder')))
    reasons, refusals = [], []
    for ending in endings:
        if ending['ending'] in ('deny', 'ask'):
            reasons.append(ending['reason'])
        elif ending['ending'] == 'failure' and not control:
            reasons.append(f'{TAG} {ending["entry"]} {ending["reason"]}')
            if 'failure' not in refusals:
                refusals.append('failure')
    mark = datafolder.mark_path(data, payload.session_id(envelope))
    if kind in plan.watched and mark is None:
        reasons.append(datafolder.NO_MARK)
        if 'failure' not in refusals:
            refusals.append('failure')
    elif kind in plan.watched and mark.exists() and not control:
        try:
            cause = json.loads(mark.read_text(encoding='utf-8')).get('cause', '')
        except (OSError, ValueError, AttributeError):
            cause = 'the mark cannot be read'
        reasons.append(f'{TAG} prompt not recorded: the last prompt of this session did not run every listed '
                       f'UserPromptSubmit entry to exit 0 ({cause}), so calls of watched types are refused until a '
                       'later prompt is recorded')
        refusals.append('mark')
    return finish('deny' if reasons else 'none', reasons, endings, refusals)
