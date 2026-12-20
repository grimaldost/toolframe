"""`prompt`: run the listed UserPromptSubmit entries and report their endings. The session's mark is written before
the entries run and cleared only when every listed UserPromptSubmit entry ended 0; a malformed envelope leaves it.
"""

from __future__ import annotations

from pathlib import Path

import bridge_plan
import datafolder
import entries
import payload

from . import shared


def run(options: dict, envelope: dict, data: Path) -> dict:
    event = shared.event_of(envelope)
    root_id = payload.session_id(envelope)
    if datafolder.mark_path(data, root_id) is None:
        datafolder.append_log(data, shared.log_line(None, 'prompt', envelope, call_id=event.get('messageID'),
                                                    refusals=['failure'], tests=bridge_plan.test_options(options)))
        return {'entries': [], 'clean': False, 'reasons': [datafolder.NO_MARK], 'refusals': ['failure']}
    datafolder.write_mark(data, root_id, 'the prompt entries were running')
    plan = shared.plan_for(options, envelope)
    problem = shared.envelope_problem('prompt', envelope)
    if problem:
        datafolder.write_mark(data, root_id, problem)
        datafolder.append_log(data, shared.log_line(plan, 'prompt', envelope, call_id=event.get('messageID'),
                                                    refusals=['failure']))
        return {'entries': [], 'clean': False, 'reasons': [problem], 'refusals': ['failure']}
    endings: list = []
    clean = False
    cause = f'the plan failed: {plan.error}'
    if plan.ok:
        body = payload.user_prompt_submit(envelope, adapter=datafolder.read_adapter(data))
        endings = entries.run_all(shared.jobs_for(plan, 'UserPromptSubmit', None, data, body,
                                                  envelope.get('agent_folder')))
        unrun = shared.unrun_listed(plan, 'UserPromptSubmit', None)
        clean = all(e['exit_code'] == 0 for e in endings) and not unrun
        failed = [f'{e["entry"]} {e["reason"] or e["ending"]}' for e in endings if e['exit_code'] != 0]
        cause = '; '.join(failed + (['a listed plugin whose digest differs did not run'] if unrun else []))
    if clean:
        datafolder.mark_path(data, root_id).unlink(missing_ok=True)  # an id that names no mark returned above
    else:
        datafolder.write_mark(data, root_id, cause)
    datafolder.append_log(data, shared.log_line(plan, 'prompt', envelope, call_id=event.get('messageID'),
                                                endings=endings))
    return {'entries': endings, 'clean': clean}
