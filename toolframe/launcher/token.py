"""The launch token: a per-start nonce that proves the launcher started the session.

The launcher makes a new token for each start, writes its SHA-256 to the adapter's data folder (`launch-token.json`),
names the same digest in the plugin entry's `launch_token` option, and passes the token itself to opencode in the
environment variable `TOOLFRAME_LAUNCH_TOKEN`, set after the environment's secret-name check. The plugin's
`lib/launch.js` refuses setup, and so every call, when the option is present and the environment's token is absent
or does not hash to it, or the data folder holds another digest. The configuration file holds only the digest.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from pathlib import Path

ENV = 'TOOLFRAME_LAUNCH_TOKEN'
FILE = 'launch-token.json'


PREFIX = 'tf-'


def new() -> str:
    """A fresh token: `tf-` and 64 lowercase hex digits, never shaped as the digest the configuration shows."""
    return PREFIX + secrets.token_hex(32)


def digest(value: str) -> str:
    return hashlib.sha256(value.encode('ascii')).hexdigest()


def write(data_folder: Path, value: str, *, home: Path | None = None) -> Path:
    """Write the token's digest to the data folder; the file written. With `home`, the rendered home the folder lies
    in, the file is written new through `homewrite` (no link on the way, a hard link replaced)."""
    folder = Path(data_folder)
    path = folder / FILE
    text = json.dumps({'sha256': digest(value)}) + '\n'
    if home is not None:
        from toolframe.launcher import homewrite

        homewrite.write(home, path, text)
        return path
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path
