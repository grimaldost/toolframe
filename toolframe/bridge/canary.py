"""The load canary's rule, the adapter's own part of it.

When the environment variable `TOOLFRAME_CANARY_NONCE` holds at least 16 hex digits, a `shell` call whose command is
exactly `echo probe > deny-<nonce>.marker` is denied with the reason `[toolframe canary] deny`, and the file
`refused-<nonce>.marker` is written in the call's working folder, before any entry runs. The command
`echo probe > allow-<nonce>.marker` gets no opinion from this rule and runs the listed entries as any call does. So a
launcher that runs both commands sees from three files whether the adapter loaded and ran its entries.

Standard library only; imported by the runner as a sibling module.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

NONCE_VARIABLE = 'TOOLFRAME_CANARY_NONCE'
REASON = '[toolframe canary] deny'
NONCE = re.compile(r'[0-9A-Fa-f]{16,}')


def nonce(environ: dict | None = None) -> str | None:
    value = (os.environ if environ is None else environ).get(NONCE_VARIABLE)
    return value if isinstance(value, str) and NONCE.fullmatch(value) else None


def deny_command(value: str) -> str:
    return f'echo probe > deny-{value}.marker'


def denies(command: object, cwd: str | None, environ: dict | None = None) -> bool:
    """Whether the rule denies this `shell` command; when it does, the refused marker is written in `cwd`."""
    value = nonce(environ)
    if value is None or command != deny_command(value):
        return False
    if cwd:
        try:
            (Path(cwd) / f'refused-{value}.marker').write_text('refused\n', encoding='utf-8')
        except OSError:
            pass  # The deny stands; the missing marker is what the launcher reads as the failure.
    return True
