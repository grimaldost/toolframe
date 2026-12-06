"""The uv deny handler, a rule built on toolframe's contract event.

It decides with engineering-discipline's `uv_enforce` (`verdict`, `blocked_match`, `cwd_is_uv_project`), imported
from craft-collection's hook folder, which the venv names, and never re-implemented here. The command is read only
from the event's `shell` tool profile, never from the native `tool_input`; `CLAUDE_ALLOW_PIP` is read as
`uv_enforce.main` reads it.

- A call with no profile is outside the rule, unless the translator marked its profile unknown: a shell call whose
  command it could not find, which is denied with a reason.
- A call whose working folder the event marks unknown is denied with a reason that says so.
- Every reason begins with `[toolframe uv-rule]`, a token no other loaded hook writes.
"""

from __future__ import annotations

import os

import uv_enforce

PREFIX = '[toolframe uv-rule]'


def decide(event: dict) -> tuple[str, str | None]:
    provenance = event.get('provenance') or {}
    profile = event.get('tool_profile')
    if profile is None:
        if provenance.get('tool_profile') == 'unknown':
            return 'deny', f'{PREFIX} the call is a shell call whose command is unknown, so it is denied'
        return 'allow', None
    if not isinstance(profile, dict) or profile.get('name') != 'shell':
        return 'allow', None
    command = (profile.get('input') or {}).get('command')
    if not isinstance(command, str):
        return 'deny', f'{PREFIX} the call is a shell call whose command is unknown, so it is denied'
    cwd = event.get('cwd')
    if provenance.get('cwd') == 'unknown' or not isinstance(cwd, str) or not cwd:
        return 'deny', f'{PREFIX} the working folder of the call is unknown, so the rule cannot tell a uv project and denies it'
    allow = os.environ.get('CLAUDE_ALLOW_PIP') == '1'
    if uv_enforce.verdict(command, uv_enforce.cwd_is_uv_project(cwd), allow) == 'block':
        matched = uv_enforce.blocked_match(command)
        return 'deny', (f'{PREFIX} `{matched}` is blocked in a uv project: use `uv add <pkg>` for dependencies or '
                        '`uv venv` / `uv sync` for environments. Set CLAUDE_ALLOW_PIP=1 to override.')
    return 'allow', None
