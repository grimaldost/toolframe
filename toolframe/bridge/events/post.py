"""`post`: run the listed PostToolUse entries of the call's type and report their endings, since opencode cannot
block after a call.
"""

from __future__ import annotations

from pathlib import Path

import datafolder
import entries
import payload

from . import shared


def run(options: dict, envelope: dict, data: Path) -> dict:
    event = shared.event_of(envelope)
    plan = shared.plan_for(options, envelope)
    tool, call_id = event.get('tool'), event.get('id')
    kind = plan.type_of(tool)
    endings: list = []
    clean = plan.ok
    problem = shared.envelope_problem('post', envelope)
    if problem:
        datafolder.append_log(data, shared.log_line(plan, 'post', envelope, call_id=call_id, tool=tool, kind=kind,
                                                    refusals=['failure']))
        return {'entries': [], 'clean': False, 'reasons': [problem], 'refusals': ['failure']}
    if plan.ok and kind is not None:
        typed = plan.typed.get(tool)
        body = payload.post_tool_use(envelope, typed=typed, shell=shared.shell_answer(envelope, kind),
                                     adapter=datafolder.read_adapter(data))
        endings = entries.run_all(shared.jobs_for(plan, 'PostToolUse', kind, data, body,
                                                  envelope.get('agent_folder')))
        clean = all(e['exit_code'] == 0 for e in endings) and not shared.unrun_listed(plan, 'PostToolUse', kind)
    datafolder.append_log(data, shared.log_line(plan, 'post', envelope, call_id=call_id, tool=tool, kind=kind,
                                                endings=endings))
    return {'entries': endings, 'clean': clean}
