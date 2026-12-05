"""The re-measurement schedule kept in the repository, `probes/latency_rounds.toml`: the file the schedule runner
(`probes/latency.py --schedule`) runs and the cell-record command reads.

These tests pin its keys and its cells. The `rounds` tables are the runner's to write; the tests only check the
shape of any it has written, so they hold before the schedule runs and after its `rounds` are committed.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from probes import latency, noise

REPO = Path(__file__).resolve().parents[1]
SCHEDULE = REPO / 'probes' / 'latency_rounds.toml'
PLUGINS = REPO / 'probes' / 'plugins'

HARNESSES = ('claude', 'opencode')
PATHS = ('frame', 'bridge')
FORMS = ('venv-exec', 'uv-run', 'resident')


@pytest.fixture(scope='module')
def schedule() -> dict:
    return noise.load_schedule(SCHEDULE)


def probe(cell: dict) -> dict:
    return json.loads((PLUGINS / cell['plugin'] / 'probe.json').read_text(encoding='utf-8'))


def test_the_schedule_runs_three_rounds_of_fifteen_sessions_per_side_thirty_minutes_apart(schedule):
    assert schedule['scheduled_rounds'] == 3
    assert schedule['sessions'] == 15
    assert schedule['gap_minutes'] == 30


def test_the_void_threshold_is_the_amended_quiet_window_fraction(schedule):
    assert isinstance(schedule['threshold'], float)
    assert schedule['threshold'] == 0.30


def test_the_seed_is_a_stored_integer(schedule):
    assert isinstance(schedule['seed'], int) and not isinstance(schedule['seed'], bool)


def test_the_cells_are_the_twelve_rule_alone_probe_plugins_of_both_paths_in_three_forms_and_both_harnesses(schedule):
    cells = schedule['cells']
    assert len(cells) == 12
    seen = set()
    for cell in cells:
        assert set(cell) == {'harness', 'latency_cell', 'plugin'}, cell
        assert cell['latency_cell'] == 'rule-alone'
        facts = probe(cell)
        assert facts['harness'] == cell['harness'], cell
        seen.add((facts['harness'], facts['path'], facts['form']))
    assert seen == {(h, p, f) for h in HARNESSES for p in PATHS for f in FORMS}


def test_no_cell_is_the_floor_or_a_path_arm(schedule):
    for cell in [*schedule['cells'], *schedule['reported']]:
        assert 'path' not in cell
        assert (PLUGINS / cell['plugin'] / 'probe.json').is_file(), cell


def test_the_reported_cells_are_claude_code_s_all_plugins_cells_of_the_venv_exec_and_uv_run_probe_plugins(schedule):
    reported = schedule['reported']
    assert len(reported) == 4
    seen = set()
    for entry in reported:
        assert set(entry) == {'harness', 'latency_cell', 'plugin', 'warm', 'cold'}, entry
        assert entry['harness'] == 'claude' and entry['latency_cell'] == 'all-plugins'
        facts = probe(entry)
        assert facts['harness'] == 'claude'
        seen.add((facts['path'], facts['form']))
    assert seen == {(p, f) for p in PATHS for f in ('venv-exec', 'uv-run')}


def test_each_reported_cell_runs_at_least_two_hundred_warm_and_thirty_cold_samples_per_side(schedule):
    for entry in schedule['reported']:
        assert isinstance(entry['warm'], int) and entry['warm'] >= 200
        assert isinstance(entry['cold'], int) and entry['cold'] >= 30


def test_the_runner_s_own_file_check_accepts_the_schedule(schedule):
    # The runner refuses an inline `rounds` key and two entries that would share a sample log.
    latency.Schedule.check_file(SimpleNamespace(path=SCHEDULE, cells=schedule['cells'],
                                                reported=schedule['reported']))


def test_every_scheduled_round_draws_all_twelve_cells_once(schedule):
    for round_ in range(1, schedule['scheduled_rounds'] + 1):
        order = noise.round_order(schedule['seed'], round_, schedule['cells'])
        assert sorted(order) == list(range(12))


def test_any_rounds_entry_the_runner_wrote_has_the_pinned_shape(schedule):
    kinds = {'scheduled', 'added', 'redo-block', 'reported'}
    for entry in schedule['rounds']:
        assert entry['kind'] in kinds, entry
        noise.stamp(entry['start']), noise.stamp(entry['end'])
        if entry['kind'] == 'reported':
            assert 'round' not in entry and 1 <= entry['cell'] <= len(schedule['reported'])
        else:
            assert isinstance(entry['round'], int)
        if entry['kind'] == 'added':
            assert entry['round'] > schedule['scheduled_rounds'] and 1 <= entry['cell'] <= len(schedule['cells'])
