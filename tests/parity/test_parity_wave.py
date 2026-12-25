"""The replay's `--wave N`: it caps the wave the replay chooses entries from, and only narrows.

Against the stand-in adapter (whose plan runs SessionStart, Stop and PostToolBatch entries, so it is an adapter of
wave 2) and a copy of the fixture plugins whose three session-event entries are marked wave 2:
- a cap above the adapter's own wave is refused, naming both waves;
- a write with the cap never removes a row: when the current list holds an entry of a later wave, the replay refuses
  before it runs or writes anything, and names the entry;
- a named entry of a later wave than the cap is refused;
- a write with the cap writes the list without the later wave's entries, names each entry it left out on a line of
  its own (not the line of an entry the adapter does not carry), and the list's header says which wave it was
  written with.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

from tests.parity.test_parity_classes import (
    FIXTURE,
    explain,
    needs_tools,
    records_folder,
    run_parity,
    standin,
)
from toolframe.bridge.parity import engine

LATER = ('parity-gate/start-session-start', 'parity-gate/stop-stop', 'parity-gate/batch-post-tool-batch')
FIRST = ('parity-gate/decide-pre', 'parity-gate/note-post', 'parity-gate/hint-prompt')
NOT_CARRIED = 'not replayed, since this adapter does not carry it'


def fixture_with_waves(folder: Path) -> Path:
    """A copy of the fixture plugins whose session-event entries are entries of wave 2."""
    craft = folder / 'fixture'
    shutil.copytree(FIXTURE, craft)
    path = craft / engine.CASES
    data = json.loads(path.read_text(encoding='utf-8'))
    for entry in LATER:
        data['entries'][entry]['wave'] = 2
    path.write_text(json.dumps(data, indent=1) + '\n', encoding='utf-8')
    return craft


def list_with(adapter: Path, entries: tuple[str, ...]) -> bytes:
    """Write the adapter's current list with one row per entry; its bytes."""
    rows = [{'entry': entry, 'plugin': 'parity-gate', 'plugin_version': '1.0.0', 'hooks_digest': '0' * 64,
             'event': 'Stop', 'matcher': '', 'command': 'uv', 'args': [], 'types': [],
             'parity_record': engine.record_name(entry), 'parity_classes': ['output'], 'marks_session': False}
            for entry in entries]
    path = adapter / 'allowed' / 'opencode.toml'
    path.write_text(engine.list_text(rows), encoding='utf-8')
    return path.read_bytes()


def test_a_wave_above_the_adapter_s_own_wave_is_refused_naming_both_waves(tmp_path):
    needs_tools()
    adapter = standin(tmp_path)
    before = (adapter / 'allowed' / 'opencode.toml').read_bytes()
    result = run_parity(fixture_with_waves(tmp_path), adapter, tmp_path / 'out', records_folder(tmp_path),
                        '--no-cache', '--write', '--wave', '3')
    assert result['code'] == 2, explain(result)
    assert "--wave 3 is above this adapter's wave 2" in result['stderr'], explain(result)
    assert result['records'] == {}
    assert (adapter / 'allowed' / 'opencode.toml').read_bytes() == before


def test_a_write_with_a_wave_refuses_when_the_current_list_holds_an_entry_of_a_later_wave(tmp_path):
    needs_tools()
    adapter = standin(tmp_path)
    before = list_with(adapter, ('parity-gate/decide-pre', 'parity-gate/stop-stop'))
    result = run_parity(fixture_with_waves(tmp_path), adapter, tmp_path / 'out', records_folder(tmp_path),
                        '--no-cache', '--write', '--wave', '1')
    assert result['code'] == 2, explain(result)
    assert 'parity-gate/stop-stop (an entry of wave 2)' in result['stderr'], explain(result)
    assert 'parity-gate/decide-pre' not in result['stderr'], explain(result)
    assert result['records'] == {}
    assert (adapter / 'allowed' / 'opencode.toml').read_bytes() == before


def test_a_named_entry_of_a_later_wave_than_the_cap_is_refused(tmp_path):
    needs_tools()
    adapter = standin(tmp_path)
    result = run_parity(fixture_with_waves(tmp_path), adapter, tmp_path / 'out', records_folder(tmp_path),
                        '--no-cache', '--wave', '1', '--entry', 'parity-gate/stop-stop')
    assert result['code'] == 2, explain(result)
    assert 'parity-gate/stop-stop (an entry of wave 2)' in result['stderr'], explain(result)
    assert result['records'] == {}


def test_a_write_with_a_wave_leaves_the_later_entries_off_the_list_names_each_and_says_so_in_the_header(tmp_path):
    needs_tools()
    adapter = standin(tmp_path)
    records = records_folder(tmp_path)
    result = run_parity(fixture_with_waves(tmp_path), adapter, tmp_path / 'out', records, '--no-cache', '--write',
                        '--wave', '1')
    assert result['code'] == 0, explain(result)
    assert sorted(result['records']) == sorted(engine.record_name(entry) for entry in FIRST)
    lines = result['stdout'].splitlines()
    for entry in LATER:
        own = [line for line in lines if line.startswith(f'{entry}: ')]
        assert own == [f'{entry}: left out by --wave 1 (an entry of wave 2, which this adapter carries)'], lines
    assert NOT_CARRIED not in result['stdout']
    text = (adapter / 'allowed' / 'opencode.toml').read_text(encoding='utf-8')
    assert sorted(row['entry'] for row in tomllib.loads(text)['row']) == sorted(FIRST)
    header = [line for line in text.splitlines() if line.startswith('#')]
    assert any('--wave 1' in line for line in header), header
    env = dict(os.environ, TOOLFRAME_RECORDS=str(records))
    done = subprocess.run([sys.executable, '-B', '-I', str(adapter / 'allowed.py'), '--check'], capture_output=True,
                          text=True, encoding='utf-8', env=env, timeout=120, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    assert 'ok: 3 rows' in done.stdout


def test_the_adapter_s_wave_is_read_from_a_list_of_every_target_when_entries_are_named(craft, tmp_path):
    """Against the clone: an adapter's wave comes from its plan given every target, so naming a first-wave entry whose
    corpus drives no session event does not make the second-wave adapter read as a first-wave one."""
    from tests.parity.conftest import BRIDGE
    from tests.parity.conftest import run_parity as run_on_clone

    result = run_on_clone(craft, BRIDGE, tmp_path / 'out', '--wave', '3', '--entry',
                          'session-workflow/series_guard-post')
    assert result['code'] == 2, (result['stdout'][-3000:], result['stderr'][-3000:])
    assert "--wave 3 is above this adapter's wave 2" in result['stderr'], result['stderr']
    assert result['records'] == {}
