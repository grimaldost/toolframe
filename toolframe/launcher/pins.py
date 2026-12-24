"""The plugin pins `setup` installs, read from `pins.toml` beside this file: `source`, `commit` and `plugins` (each
plugin's name and the version its manifest holds at that commit), and `python`, the interpreter version
the policy names."""

from __future__ import annotations

import tomllib
from pathlib import Path

TABLE = Path(__file__).resolve().parent / 'pins.toml'


def load(path: Path = TABLE) -> dict:
    data = tomllib.loads(Path(path).read_text(encoding='utf-8'))
    return {'source': data['source'], 'commit': data['commit'], 'python': data['python'],
            'plugins': dict(data['plugins'])}
