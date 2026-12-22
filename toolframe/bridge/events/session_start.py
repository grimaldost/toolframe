"""`session-start`: run the SessionStart entries whose matcher takes the session start's source, and report their
endings with the context each hands on, which the plugin puts as the session's instruction entries.

The envelope names the source (`startup`, `resume` or `compact`), the plugin's `session_start_detail` (`new`,
`continued`, `fork` or `compaction`), the session's `start_folder` and the `route` that carried it (the prompt hook
or `session.compaction.ended`). Nothing is refused: a failed entry is logged and hands on nothing. The log line keeps
each context by its length and SHA-256.
"""

from __future__ import annotations

from pathlib import Path

import bridge_plan
import datafolder
import entries
import payload

from . import shared

EVENT = 'SessionStart'


def run(options: dict, envelope: dict, data: Path) -> dict:
    event = shared.event_of(envelope)
    plan = shared.plan_for(options, envelope)
    source = envelope.get('source')
    endings: list = []
    if plan.ok and source in payload.SOURCES:
        body = payload.session_start(envelope, adapter=datafolder.read_adapter(data))
        chosen = plan.chosen(EVENT, None, source)
        endings = entries.run_all(bridge_plan.jobs_of(chosen, data, body, envelope.get('agent_folder')))
    datafolder.append_log(data, shared.log_line(plan, 'session-start', envelope,
                                                call_id=event.get('messageID') or event.get('id'),
                                                endings=entries.logged(endings)))
    return {'entries': endings, 'clean': all(e['exit_code'] == 0 for e in endings)}
