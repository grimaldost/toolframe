"""`pre`: build the PreToolUse payload, apply the adapter's own rules (the canary's for `shell`; for `file.modify`, the
unreadable call and the `protected-folders` rule), check the listed plugins' digests again, run every listed entry
for the call's type at once, and answer one decision: deny when a rule or an entry denied, when an entry failed, when
a digest differs, or while the session's prompt mark stands; else none.

A typed call that no listed entry watches still gets an answer, none, and a log line; the plugin sends such calls
only under the guard option `real_guard`.

The `file.modify` rules apply when `file.modify` is a watched type or `real_guard` is true, before any entry runs:

- a call whose operations cannot be read (a patch text the patch reader cannot read, a `write` or `edit` with no
  path), or with a relative path while the agent folder is unknown, is refused, since the files it changes cannot
  be judged; otherwise such a call passes;
- `protected-folders`: a call any of whose paths lies in the adapter's data folder, the bridge folder or a plugin
  root is refused with `[toolframe bridge] the adapter's own folders are not writable by the model`; under
  `real_guard` the folders the option `forbidden_roots` names are protected too. Each path and each folder is
  canonicalised alike (`paths.py`), and a path in the MSYS form is judged both as the drive path it names and as the
  folder opencode reads at the root of the agent folder's drive. A path or a protected folder that cannot be
  canonicalised refuses the call, a UNC or device form among them, judged from its text.

The log line of a `file.modify` call names the operations it was judged by, and every log line names the plugin's
number of the call, `call_seq`, when the envelope carries one.
"""

from __future__ import annotations

import json
import ntpath
from pathlib import Path

import bridge_plan
import canary
import datafolder
import entries
import guard
import patch_text
import paths
import payload

from . import shared

TAG = shared.TAG
PROTECTED = f"{TAG} the adapter's own folders are not writable by the model"
NO_PATH = f"{TAG} the file call's path cannot be read, so the file it changes cannot be judged"


def shared_call_seq(line: dict, envelope: dict) -> None:
    """The plugin's number of the call, `call_seq` in the envelope, named in the log line when it is an integer."""
    seq = envelope.get('call_seq')
    if isinstance(seq, int) and not isinstance(seq, bool):
        line['call_seq'] = seq


def protected_folders(options: dict, cwd: str, real_guard: bool) -> tuple[list[str], str | None]:
    """The canonical folders the `protected-folders` rule protects, and the reason to refuse the call when one of
    them cannot be canonicalised (None when all can)."""
    named = [options.get('data_folder'), str(bridge_plan.HERE), *options.get('plugin_roots', [])]
    if real_guard and isinstance(options.get('forbidden_roots'), list):
        named += options['forbidden_roots']
    found = []
    for folder in named:
        answer = paths.canonical(folder, cwd=cwd)
        if not answer['path']:
            why = answer['refused'] or 'no local path'
            return [], (f'{TAG} the protected folder {folder!r} cannot be canonicalised ({why}), so no file call '
                        'can be judged against it and the call is refused')
        found.append(answer['path'])
    return found, None


def protected_refusal(options: dict, operations: list[dict], cwd: str, real_guard: bool) -> str | None:
    """The `protected-folders` rule's reason for refusing a call with these operations, or None. A path or a
    protected folder that cannot be canonicalised, a UNC or device form among them, refuses the call."""
    folders, failed = protected_folders(options, cwd, real_guard)
    if failed:
        return failed
    for operation in operations:
        for key in payload.OPERATION_PATHS:
            value = operation.get(key)
            if not isinstance(value, str):
                continue
            for reading in paths.file_tool_readings(value):
                answer = paths.canonical(reading, cwd=cwd)
                if answer['refused'] or not answer['path']:
                    why = answer['refused'] or 'no local path'
                    return (f'{TAG} the path {value} is {why}, which cannot be judged as a local path, so the call '
                            'is refused')
                if any(paths.inside(answer['path'], folder) for folder in folders):
                    return PROTECTED
    return None


def relative_without_folder(operations: list[dict]) -> str | None:
    """The first path of these operations that is relative while the agent folder is unknown, or None."""
    for operation in operations:
        for key in payload.OPERATION_PATHS:
            value = operation.get(key)
            if not isinstance(value, str) or paths.text_form(value)[1]:
                continue
            if not (ntpath.isabs(value) or paths.MSYS.match(value)):
                return value
    return None


def run(options: dict, envelope: dict, data: Path) -> dict:
    event = shared.event_of(envelope)
    plan = shared.plan_for(options, envelope)
    tool, call_id = event.get('tool'), event.get('id')
    kind = plan.type_of(tool)
    control = plan.tests.get('test_control', False)
    real_guard = options.get('real_guard') is True
    operations = None

    def finish(decision: str, reasons: list, endings: list, refusals: list) -> dict:
        line = shared.log_line(plan, 'pre', envelope, call_id=call_id, tool=tool, kind=kind, endings=endings,
                               decision=decision, refusals=refusals)
        if kind == 'file.modify':
            line['operations'] = operations
        shared_call_seq(line, envelope)
        datafolder.append_log(data, line)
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
    if kind == 'file.modify':
        guarded = kind in plan.watched or real_guard
        folder = envelope.get('agent_folder') if isinstance(envelope.get('agent_folder'), str) else ''
        operations = payload.file_operations(event, typed, folder or None)
        if operations is None:
            if not guarded:
                return finish('none', [], [], [])
            reason = patch_text.UNREADABLE if tool == payload.PATCH_TOOL else NO_PATH
            return finish('deny', [reason], [], ['failure'])
        relative = relative_without_folder(operations) if guarded and not folder else None
        if relative is not None:
            reason = (f"{TAG} the file call's path {relative} is relative and the agent folder is unknown, so the "
                      'file it changes cannot be judged')
            return finish('deny', [reason], [], ['failure'])
        refused = protected_refusal(options, operations, folder, real_guard) if guarded else None
        if refused:
            return finish('deny', [refused], [], ['protected-folders'])
        guarded_refusals = guard.file_refusals(options, operations, folder or None)
        if guarded_refusals:
            return finish('deny', [r for _, r in guarded_refusals], [], [n for n, _ in guarded_refusals])
    body = payload.pre_tool_use(envelope, typed=typed, shell=shared.shell_answer(envelope, kind),
                                adapter=datafolder.read_adapter(data))
    tool_input = event.get('input') if isinstance(event.get('input'), dict) else {}
    if kind == 'shell' and canary.denies(tool_input.get('command'), body.get('cwd')):
        return finish('deny', [canary.REASON], [], ['canary'])
    guarded_refusals = guard.shell_refusals(options, tool_input.get('command'), body.get('cwd'),
                                            shared.shell_answer(envelope, kind),
                                            version=envelope.get('harness_version')) if kind == 'shell' else []
    if guarded_refusals:
        return finish('deny', [r for _, r in guarded_refusals], [], [n for n, _ in guarded_refusals])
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
