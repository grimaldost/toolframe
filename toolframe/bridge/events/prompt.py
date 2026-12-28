"""`prompt`: run the listed UserPromptSubmit entries and report their endings, with the context each hands on, which
the plugin appends to the prompt's text. The session's mark is written before the entries run and cleared only when
every listed entry whose row carries `marks_session` ended 0 (an entry whose recorded state a listed PreToolUse entry
reads); any other entry's failure is logged and refuses nothing. A malformed envelope leaves the mark.

The envelope may name the prompt's origin (`prompt_origin`: `adapter` or `plugin`, as the plugin read it from the
prompts it sent; `harness` and `command`, which a plugin may count as the owner's words, come through as null, as any
other value does) and, for a command's expansion, the command line as it was run (`command_line`), which the
payload's `prompt` carries in place of the expanded text when the origin is `plugin`. The log line keeps each context by its length and
SHA-256.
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
        chosen = plan.chosen('UserPromptSubmit', None)
        endings = entries.run_all(bridge_plan.jobs_of(chosen, data, body, envelope.get('agent_folder')))
        marking = {r.entry.id for r in chosen if r.marks_session}
        unrun = [row for row in plan.unrun_for('UserPromptSubmit', None) if row.get('marks_session') is True]
        failed = [f'{e["entry"]} {e["reason"] or e["ending"]}' for e in endings
                  if e['exit_code'] != 0 and e['entry'] in marking]
        clean = not failed and not unrun
        cause = '; '.join(failed + (['a listed plugin whose digest differs did not run'] if unrun else []))
    if clean:
        datafolder.mark_path(data, root_id).unlink(missing_ok=True)  # an id that names no mark returned above
    else:
        datafolder.write_mark(data, root_id, cause)
    datafolder.append_log(data, shared.log_line(plan, 'prompt', envelope, call_id=event.get('messageID'),
                                                endings=entries.logged(endings)))
    return {'entries': endings, 'clean': clean}
