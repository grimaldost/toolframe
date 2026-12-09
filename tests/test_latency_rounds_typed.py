"""The typed bridge's measurement schedule, `probes/latency_rounds_typed.toml`: the file the schedule runner
(`probes/latency.py --schedule`) runs and the cell-record command reads.

These tests pin its keys, its one gated cell, its reported entries and the expected range in its header. The
`rounds` tables are the runner's to write; the tests only check the shape of any it has written, so they hold before
the schedule runs and after its `rounds` are committed.
"""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from probes import latency, noise

REPO = Path(__file__).resolve().parents[1]
SCHEDULE = REPO / 'probes' / 'latency_rounds_typed.toml'


@pytest.fixture(scope='module')
def schedule() -> dict:
    return noise.load_schedule(SCHEDULE)


def header() -> list[str]:
    lines = []
    for line in SCHEDULE.read_text(encoding='utf-8').splitlines():
        if not line.startswith('#'):
            break
        lines.append(line)
    return lines


def test_the_schedule_runs_three_rounds_of_fifteen_sessions_per_side_thirty_minutes_apart(schedule):
    assert schedule['scheduled_rounds'] == 3
    assert schedule['sessions'] == 15
    assert schedule['gap_minutes'] == 30


def test_the_void_threshold_is_the_amended_quiet_window_fraction(schedule):
    assert isinstance(schedule['threshold'], float)
    assert schedule['threshold'] == 0.30


def test_the_seed_is_a_stored_integer(schedule):
    assert isinstance(schedule['seed'], int) and not isinstance(schedule['seed'], bool)


def test_the_one_gated_cell_is_opencode_s_all_plugins_cell_of_the_typed_path(schedule):
    assert [dict(c) for c in schedule['cells']] == [
        {'harness': 'opencode', 'latency_cell': 'all-plugins', 'path': 'typed'}]


def test_the_reported_cells_are_opencode_s_rule_alone_and_claude_code_s_all_plugins_cells_of_the_typed_path(
        schedule):
    found = [{k: v for k, v in e.items() if k not in ('warm', 'cold')} for e in schedule['reported']]
    assert found == [{'harness': 'opencode', 'latency_cell': 'rule-alone', 'path': 'typed'},
                     {'harness': 'claude', 'latency_cell': 'all-plugins', 'path': 'typed'}]


def test_each_reported_cell_runs_two_hundred_and_ten_warm_and_thirty_cold_samples_per_side(schedule):
    for entry in schedule['reported']:
        assert entry['warm'] == 210 and entry['cold'] == 30, entry


def test_the_header_states_the_expected_range_written_before_any_data():
    text = ' '.join(line.lstrip('# ') for line in header())
    assert re.search(r'300 to 700 ms', text), text
    assert 'warm added p95' in text
    assert '1,000 ms' in text


def test_the_runner_s_own_file_check_accepts_the_schedule(schedule):
    latency.Schedule.check_file(SimpleNamespace(path=SCHEDULE, cells=schedule['cells'],
                                                reported=schedule['reported']))


def test_each_entry_names_a_path_the_latency_harness_accepts(schedule):
    for entry in [*schedule['cells'], *schedule['reported']]:
        arm = latency.load_arm(path=entry['path'], plugin=None)
        assert arm.label == 'typed' and arm.loaded == 'probes/paths/typed.py'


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
