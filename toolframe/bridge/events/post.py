"""`post`: run the listed PostToolUse entries of the call's type and report their endings, since opencode cannot
block after a call. Each ending carries the context it hands on (a JSON `additionalContext`, or a `decision`
`block`'s reason; plain stdout is not context here), which the plugin delivers by its post route. The log line of a
`file.modify` call names its operations, keeps each context by its length and SHA-256, and names the plugin's number
of the call, `call_seq`, when the envelope carries one.
"""

from __future__ import annotations

from pathlib import Path

import datafolder
import entries
import payload

from . import shared
from .pre import shared_call_seq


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
    line = shared.log_line(plan, 'post', envelope, call_id=call_id, tool=tool, kind=kind,
                           endings=entries.logged(endings))
    if kind == 'file.modify':
        line['operations'] = payload.file_operations(event, plan.typed.get(tool), envelope.get('agent_folder'))
    shared_call_seq(line, envelope)
    datafolder.append_log(data, line)
    return {'entries': endings, 'clean': clean}
