"""What the runner's handlers share: reading the envelope, the shell rule's answer, the jobs of a call, and the log
line every command appends.

An envelope whose event is not an object, whose event names no tool (`pre`, `post`), or whose prompt text is not a
string (`prompt`) breaks the plugin's contract: the call is refused with `[toolframe bridge] the envelope ...`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import bridge_plan
import datafolder
import payload
import shell_rule

TAG = datafolder.TAG


def event_of(envelope: dict) -> dict:
    event = envelope.get('event')
    return event if isinstance(event, dict) else {}


def plan_for(options: dict, envelope: dict) -> bridge_plan.Plan:
    return bridge_plan.build_plan(options, envelope.get('harness_version'), envelope.get('harness_version_source'))


def envelope_problem(command: str, envelope: dict) -> str | None:
    """Why the envelope of a `pre`, `post` or `prompt` cannot be read as the plugin's contract writes it, or None."""
    event = envelope.get('event')
    if not isinstance(event, dict):
        return f'{TAG} the envelope\'s event is not an object, so the call cannot be read'
    if command in ('pre', 'post'):
        tool = event.get('tool')
        if not isinstance(tool, str) or not tool:
            return f'{TAG} the envelope\'s event names no tool, so the call cannot be typed'
        return None
    prompt = event.get('prompt')
    text = prompt.get('text') if isinstance(prompt, dict) else prompt
    if not isinstance(text, str):
        return f'{TAG} the envelope\'s event holds no prompt text, so the prompt cannot be read'
    return None


def shell_answer(envelope: dict, kind: str | None) -> str | None:
    if kind != 'shell':
        return None
    inputs = envelope.get('shell_inputs')
    inputs = inputs if isinstance(inputs, dict) else {}
    return shell_rule.program(envelope.get('harness_version'), inputs.get('config_shell'), inputs.get('env_shell'))


def jobs_for(plan: bridge_plan.Plan, event_name: str, kind: str | None, data: Path, body: dict,
             cwd: object) -> list[dict]:
    text = json.dumps(body).encode('utf-8')
    env = dict(os.environ)
    process_cwd = cwd if isinstance(cwd, str) and Path(cwd).is_dir() else None
    chosen = [r for r in plan.runnable if r.entry.event == event_name
              and (event_name == 'UserPromptSubmit' or (kind is not None and kind in r.types))]
    return [{'entry': r.entry, 'root': r.plugin.root, 'data': data / 'plugins' / r.plugin.name, 'payload': text,
             'env': env, 'cwd': process_cwd, 'timeout_s': r.timeout_s} for r in chosen]


def unrun_listed(plan: bridge_plan.Plan, event_name: str, kind: str | None) -> bool:
    return any(event == event_name and (event_name == 'UserPromptSubmit' or kind in types)
               for event, types in plan.unrun)


def log_line(plan: bridge_plan.Plan | None, command: str, envelope: dict, *, call_id=None, tool=None, kind=None,
             endings=(), decision=None, refusals=(), tests: dict | None = None) -> dict:
    event = event_of(envelope)
    return {'time': datafolder.now(), 'source': 'runner', 'command': command,
            'native_session_id': event.get('sessionID'),
            'root_session_id': payload.session_id(envelope) if event else None,
            'root_lookup': envelope.get('root_lookup') if event else None, 'call_id': call_id, 'tool': tool,
            'type': kind, 'entries': list(endings), 'decision': decision,
            'losses': plan.losses if plan else [], 'refusals': list(refusals),
            'test_options': plan.tests if plan else (tests or {})}


def not_carried(command: str, note: str, options: dict, envelope: dict, data: Path) -> dict:
    """The answer of a command whose event the adapter does not carry yet: no entries, a log line that says so."""
    event = event_of(envelope)
    plan = plan_for(options, envelope)
    line = log_line(plan, command, envelope, call_id=event.get('id') or event.get('messageID'))
    line['note'] = note
    datafolder.append_log(data, line)
    return {'entries': [], 'clean': True, 'note': note}
