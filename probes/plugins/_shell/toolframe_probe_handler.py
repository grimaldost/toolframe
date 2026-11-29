"""The frame probe's uv handler, installed in the venv beside the dispatcher.

It imports `uv_enforce` (a copy of engineering-discipline's hook folder at the pinned SHA, which the `.pth` entry
also names) and decides with its `verdict`, `blocked_match` and `cwd_is_uv_project`, reading the command only from
the event's `shell` tool profile. A call with no profile is outside the rule; a profile marked unknown, or a cwd
marked unknown, is denied with a reason that says why. Every reason begins with `[toolframe uv-rule]`.
"""

from __future__ import annotations

import os

import uv_enforce

PREFIX = '[toolframe uv-rule]'


def decide(event: dict) -> tuple[str, str | None]:
    profile = event.get('tool_profile')
    if profile is None:
        return 'allow', None
    shell = profile.get('shell') if isinstance(profile, dict) else None
    if not isinstance(shell, dict) or not isinstance(shell.get('command'), str):
        return 'deny', f'{PREFIX} the call is a shell call whose command is unknown, so it is denied'
    if (event.get('provenance') or {}).get('cwd') == 'unknown' or not event.get('cwd'):
        return 'deny', f'{PREFIX} the working folder of the call is unknown, so it is denied'
    command = shell['command']
    allow = os.environ.get('CLAUDE_ALLOW_PIP') == '1'
    if uv_enforce.verdict(command, uv_enforce.cwd_is_uv_project(event['cwd']), allow) == 'block':
        matched = uv_enforce.blocked_match(command)
        return 'deny', (f'{PREFIX} `{matched}` is blocked in a uv project: use `uv add <pkg>` for dependencies or '
                        '`uv venv` / `uv sync` for environments.')
    return 'allow', None
