"""The fixture's state, one JSON file in the plugin's data folder."""

import json
import os
from pathlib import Path


def path() -> Path:
    return Path(os.environ.get('CLAUDE_PLUGIN_DATA') or '.') / 'parity-gate-state.json'


def read() -> dict:
    try:
        return json.loads(path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def write(data: dict) -> None:
    path().parent.mkdir(parents=True, exist_ok=True)
    path().write_text(json.dumps(data), encoding='utf-8')
