"""Fixtures of the parity tests: the craft-collection clone the replay reads, and one whole replay of the committed
adapter, run once for the module that reads it."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
BRIDGE = REPO / 'toolframe' / 'bridge'
RECORD_NAMES = sorted([
    'engineering-discipline--ruff_format-post-tool-batch.json',
    'engineering-discipline--uv_enforce-pre.json',
    'humblepowers--inject_dispatch-prompt.json',
    'session-workflow--anchor_inject-post.json',
    'session-workflow--anchor_inject-session-start.json',
    'session-workflow--final_block_gate-prompt.json',
    'session-workflow--final_block_gate-stop.json',
    'session-workflow--governance_notice-prompt.json',
    'session-workflow--governance_notice-session-start.json',
    'session-workflow--series_guard-pre.json',
    'session-workflow--series_guard-post.json',
    'session-workflow--owner_acts_gate-pre.json',
    'session-workflow--owner_acts_gate-prompt.json',
])


# The header line a list written with `--wave N` carries (the replay's `wave_notice`).
DECLARED_WAVE = re.compile(r'^# Written by the parity replay with `--wave (\d+)`', re.MULTILINE)


def declared_wave(text: str) -> int | None:
    """The wave a list's header says it was written with, or None when it names none."""
    found = DECLARED_WAVE.search(text)
    return int(found.group(1)) if found else None


def replay_arguments(path: Path) -> list[str]:
    """The whole replay's wave arguments for the list at `path`: its declared wave, or none."""
    wave = declared_wave(Path(path).read_text(encoding='utf-8'))
    return ['--wave', str(wave)] if wave is not None else []


def listed_records() -> list[str]:
    """The parity record names of the committed list's rows."""
    import tomllib

    data = tomllib.loads((BRIDGE / 'allowed' / 'opencode.toml').read_text(encoding='utf-8'))
    return sorted(row['parity_record'] for row in data.get('row', []))


def craft_root() -> Path:
    value = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
    if not value:
        pytest.skip('TOOLFRAME_CRAFT_COLLECTION is not set: the parity replay runs the hook scripts of that clone')
    if not shutil.which('uv'):
        pytest.skip('uv is not on PATH: the published entries run `uv run`')
    if not shutil.which('node'):
        pytest.fail('node is not on PATH: the replay drives the opencode plugin under Node')
    return Path(value)


def parity_command(craft: Path, adapter: Path, out: Path, *extra: str, cache: bool = False) -> list[str]:
    """The replay's arguments after the interpreter's: `--no-cache` unless the test opts in to the cache, so a warm
    cache in the shared records folder never stands in for the fresh replay a test reads."""
    return ['--craft', str(craft), '--adapter', str(adapter), '--out', str(out), *([] if cache else ['--no-cache']),
            *extra]


def run_parity(craft: Path, adapter: Path, out: Path, *extra: str, timeout: float = 5400, cache: bool = False) -> dict:
    """Run the replay's entry point; its exit code, output, wall time and the records it wrote, by file name."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    started = time.monotonic()
    done = subprocess.run([sys.executable, '-B', '-m', 'toolframe.bridge.parity',
                           *parity_command(craft, adapter, out, *extra, cache=cache)],
                          cwd=REPO, capture_output=True, text=True, encoding='utf-8', env=env, timeout=timeout,
                          check=False)
    records = {path.name: json.loads(path.read_text(encoding='utf-8')) for path in sorted(out.glob('*.json'))}
    return {'code': done.returncode, 'stdout': done.stdout, 'stderr': done.stderr, 'records': records,
            'wall_s': time.monotonic() - started}


PATCHED_MAIN = '''
import sys
from toolframe.bridge import parity
{patch}
sys.exit(parity.main(sys.argv[1:]))
'''


def run_parity_patched(patch: str, craft: Path, adapter: Path, out: Path, *extra: str,
                       timeout: float = 5400, cache: bool = False) -> dict:
    """Run the replay's entry point with `patch` (Python source run after `parity` is imported) applied first, in a
    process of its own; the same result as `run_parity`."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
    started = time.monotonic()
    done = subprocess.run([sys.executable, '-B', '-c', PATCHED_MAIN.format(patch=patch),
                           *parity_command(craft, adapter, out, *extra, cache=cache)],
                          cwd=REPO, capture_output=True, text=True, encoding='utf-8', env=env, timeout=timeout,
                          check=False)
    records = {path.name: json.loads(path.read_text(encoding='utf-8')) for path in sorted(out.glob('*.json'))}
    return {'code': done.returncode, 'stdout': done.stdout, 'stderr': done.stderr, 'records': records,
            'wall_s': time.monotonic() - started}


@pytest.fixture(scope='session')
def craft() -> Path:
    return craft_root()


# The part of the whole replay this run of the tests makes (`--part`; `tools/suite_part.py` sets it), or none: all of it.
PART = os.environ.get('TOOLFRAME_REPLAY_PART')
UV = 'engineering-discipline--uv_enforce-pre.json'


def records_of(part: str | None) -> list[str]:
    """The names of the records a replay of `part` writes, of the committed list's."""
    if part is None:
        return listed_records()
    return [name for name in listed_records() if (name == UV) == (part != 'rest')]


@pytest.fixture(scope='session')
def replay(craft, tmp_path_factory) -> dict:
    """One whole replay of the committed adapter against the clone, or the part of it `PART` names, into a temporary
    folder, with the wave the committed list's header declares (none: no cap)."""
    return run_parity(craft, BRIDGE, tmp_path_factory.mktemp('parity-out'),
                      *replay_arguments(BRIDGE / 'allowed' / 'opencode.toml'), *(['--part', PART] if PART else []))
