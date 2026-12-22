"""`batch`: the PostToolBatch event of one model step: run the PostToolBatch entries with every call of the step,
in the order the calls started, a call the adapter refused included, and report their endings. Nothing an entry
gives is honoured and nothing is refused; the log line names the step's message id as its `call_id`.

The envelope's `event` names the step (`sessionID`, `messageID`), and its `calls` hold each call's `execute.before`
event, its `execute.after` event (null for a refused call) and its refusal text (null for a call that ran).
"""

from __future__ import annotations

from pathlib import Path

import bridge_plan
import datafolder
import entries
import payload

from . import shared

EVENT = 'PostToolBatch'


def run(options: dict, envelope: dict, data: Path) -> dict:
    event = shared.event_of(envelope)
    plan = shared.plan_for(options, envelope)
    endings: list = []
    if plan.ok:
        body = payload.post_tool_batch(envelope, typed_of=lambda tool: plan.typed.get(tool) if plan.type_of(tool)
                                       else None, adapter=datafolder.read_adapter(data))
        endings = entries.run_all(bridge_plan.jobs_of(plan.chosen(EVENT, None), data, body,
                                                      envelope.get('agent_folder')))
    datafolder.append_log(data, shared.log_line(plan, 'batch', envelope, call_id=event.get('messageID'),
                                                endings=entries.logged(endings)))
    return {'entries': endings, 'clean': all(e['exit_code'] == 0 for e in endings)}
