"""`stop`: run the Stop entries at a root session's idle and report their endings: a `decision` `block` with its
reason, or exit 2 with its stderr, asks the plugin to continue the turn with that text (`continue`); a JSON
`additionalContext` is a context the plugin continues with as well. The plugin bounds the continuations. Nothing is
refused; the log line keeps each text by its length and SHA-256.
"""

from __future__ import annotations

from pathlib import Path

import bridge_plan
import datafolder
import entries
import payload

from . import shared

EVENT = 'Stop'


def run(options: dict, envelope: dict, data: Path) -> dict:
    event = shared.event_of(envelope)
    plan = shared.plan_for(options, envelope)
    endings: list = []
    if plan.ok:
        body = payload.stop(envelope, adapter=datafolder.read_adapter(data))
        endings = entries.run_all(bridge_plan.jobs_of(plan.chosen(EVENT, None), data, body,
                                                      envelope.get('agent_folder')))
    datafolder.append_log(data, shared.log_line(plan, 'stop', envelope, call_id=event.get('messageID'),
                                                endings=entries.logged(endings)))
    return {'entries': endings, 'clean': all(e['exit_code'] == 0 for e in endings)}
