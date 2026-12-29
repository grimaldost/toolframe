"""The committed list's rows against their parity records: `python -m toolframe.bridge.allowed --check` passes on the
committed bridge folder, and fails on a copy whose row names another plugin digest than its record, or whose
`payload.py` was edited after the records were written."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.parity.conftest import BRIDGE, REPO, RECORD_NAMES
from toolframe.bridge.parity import engine

pytestmark = pytest.mark.committed_list


def check_committed() -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, '-B', '-m', 'toolframe.bridge.allowed', '--check'], cwd=REPO,
                          capture_output=True, text=True, encoding='utf-8', timeout=120)


def check_copy(folder: Path) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, '-B', '-I', str(folder / 'allowed.py'), '--check'], capture_output=True,
                          text=True, encoding='utf-8', timeout=120)


def bridge_copy(tmp_path: Path) -> Path:
    copy = tmp_path / 'bridge'
    shutil.copytree(BRIDGE, copy, ignore=shutil.ignore_patterns('__pycache__'))
    return copy


def test_the_committed_list_checks_0_with_one_row_per_record():
    done = check_committed()
    assert done.returncode == 0, done.stdout + done.stderr
    assert f'ok: {len(RECORD_NAMES)} rows' in done.stdout, done.stdout


def test_a_record_and_the_list_are_written_with_line_feeds_alone(tmp_path):
    engine.write_record(tmp_path / 'record.json', {'verdict': 'pass', 'problems': []})
    engine.write_list(tmp_path / 'opencode.toml', engine.list_text([]))
    for name in ('record.json', 'opencode.toml'):
        written = (tmp_path / name).read_bytes()
        assert b'\n' in written and b'\r' not in written, name


def test_an_unchanged_copy_checks_0(tmp_path):
    done = check_copy(bridge_copy(tmp_path))
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_row_whose_plugin_digest_differs_from_its_record_s_fails_the_check(tmp_path):
    copy = bridge_copy(tmp_path)
    listed = copy / 'allowed' / 'opencode.toml'
    text = listed.read_text(encoding='utf-8')
    digests = re.findall(r'^hooks_digest = "([0-9a-f]{64})"$', text, re.MULTILINE)
    assert digests, text
    listed.write_text(text.replace(digests[0], '0' * 64, 1), encoding='utf-8')
    done = check_copy(copy)
    assert done.returncode != 0, done.stdout
    assert 'hooks_digest' in done.stdout, done.stdout


def test_an_edit_of_payload_py_after_the_records_fails_the_check(tmp_path):
    copy = bridge_copy(tmp_path)
    with open(copy / 'payload.py', 'a', encoding='utf-8') as handle:
        handle.write('# an edit after the parity records were written\n')
    done = check_copy(copy)
    assert done.returncode != 0, done.stdout
    assert 'adapter files hash to' in done.stdout, done.stdout
