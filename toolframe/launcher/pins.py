"""The plugin pins `setup` installs, read from `pins.toml` beside this file: `source`, `commit` and `plugins` (each
plugin's name and the version its manifest holds at that commit), `python`, the interpreter version the policy names,
and `opencode` with `ripgrep_version` and `ripgrep_sha256`, the SHA-256 of the rg.exe that opencode version extracts
(the only copy of opencode's cache setup takes), and `relay`, the provider, the model, its prices and the ceilings
`setup` proposes (None when the file has no such table)."""

from __future__ import annotations

import tomllib
from pathlib import Path

TABLE = Path(__file__).resolve().parent / 'pins.toml'


def load(path: Path = TABLE) -> dict:
    data = tomllib.loads(Path(path).read_text(encoding='utf-8'))
    return {'source': data['source'], 'commit': data['commit'], 'python': data['python'],
            'opencode': data['opencode'], 'ripgrep_version': data['ripgrep_version'],
            'ripgrep_sha256': data['ripgrep_sha256'], 'plugins': dict(data['plugins']),
            'relay': dict(data['relay']) if 'relay' in data else None}
