"""The replicate noise model on fixed data: the round order, the pooled estimator and its two-level bootstrap, the
voiding rule, the voids not redone and the added rounds, and the latency difference between the two paths."""

from __future__ import annotations

import math
import random

import pytest

from probes import noise


def nr(values, q):
    ordered = sorted(values)
    return ordered[max(1, math.ceil(round(q * len(ordered), 9))) - 1]


def make_run(name, arm, ref, round_=1, position=1, redo_of=None):
    """A run: arm and reference sessions, each the list of its warm samples (ms)."""
    return {'run': name, 'round': round_, 'position': position, 'redo_of': redo_of,
            'arm': [list(s) for s in arm], 'reference': [list(s) for s in ref]}


RUNS = [
    make_run('a', [[300, 310, 320], [305, 290]], [[100, 120], [110, 115, 130]], 1, 1),
    make_run('b', [[280, 400], [295, 300, 310]], [[90, 95], [100]], 2, 3),
    make_run('c', [[350], [330, 335]], [[105, 140, 101], [99]], 3, 2),
]


# ---- the round order


def test_the_round_order_is_the_seeded_sample_of_the_cells_in_file_order():
    cells = [{'harness': 'claude', 'latency_cell': 'rule-alone', 'plugin': f'p{i}'} for i in range(6)]
    for round_ in (1, 2, 7):
        want = random.Random(41 * 1000 + round_).sample(cells, len(cells))
        assert noise.round_order(41, round_, cells) == [cells.index(c) for c in want]


# ---- the estimator and its interval


def test_the_pooled_estimator_is_the_p95_of_all_arm_samples_minus_that_of_all_reference_samples():
    arm = [x for r in RUNS for s in r['arm'] for x in s]
    ref = [x for r in RUNS for s in r['reference'] for x in s]
    got = noise.pooled(RUNS)
    assert got['p95'] == nr(arm, 0.95) - nr(ref, 0.95)
    assert got['p50'] == nr(arm, 0.5) - nr(ref, 0.5)


def reference_interval(runs, seed, resamples):
    rng = random.Random(seed)
    stats = []
    for _ in range(resamples):
        arm, ref = [], []
        for run in rng.choices(runs, k=len(runs)):
            for session in rng.choices(run['arm'], k=len(run['arm'])):
                arm.extend(session)
            for session in rng.choices(run['reference'], k=len(run['reference'])):
                ref.extend(session)
        if arm and ref:
            stats.append(nr(arm, 0.95) - nr(ref, 0.95))
    return nr(stats, 0.025), nr(stats, 0.975)


def test_the_two_level_interval_resamples_runs_then_whole_sessions_arm_then_reference():
    assert noise.two_level_interval(RUNS, seed=7, resamples=500) == reference_interval(RUNS, 7, 500)
    low, high = noise.two_level_interval(RUNS, seed=7, resamples=500)
    assert low <= noise.pooled(RUNS)['p95'] <= high


def test_a_session_whose_samples_were_all_excluded_is_drawn_and_contributes_nothing():
    runs = [make_run('a', [[300, 310], []], [[100], [120]]), make_run('b', [[290]], [[95], [99]])]
    assert noise.two_level_interval(runs, seed=3, resamples=200) == reference_interval(runs, 3, 200)


def test_a_resample_that_draws_no_arm_or_no_reference_sample_is_left_out():
    runs = [make_run('a', [[300, 310], []], [[100], [120]])]
    assert noise.two_level_interval(runs, seed=3, resamples=200) == reference_interval(runs, 3, 200)
    assert noise.two_level_interval([make_run('a', [[]], [[100]])], seed=3, resamples=50) is None


def test_one_run_reads_its_sessions_alone():
    runs = [RUNS[0]]
    rng = random.Random(5)
    stats = []
    for _ in range(300):
        drawn = rng.choices(runs, k=1)
        arm = [x for s in rng.choices(drawn[0]['arm'], k=2) for x in s]
        ref = [x for s in rng.choices(drawn[0]['reference'], k=2) for x in s]
        stats.append(nr(arm, 0.95) - nr(ref, 0.95))
    assert noise.two_level_interval(runs, seed=5, resamples=300) == (nr(stats, 0.025), nr(stats, 0.975))


# ---- voiding


def line(kind, at, busy=0.05, power='online', quiet_start=None, quiet_end=None):
    return {'line': kind, 'start': at, 'ac_power': power,
            'quiet': {'start': quiet_start or at, 'end': quiet_end or at, 'cpu_busy': busy}}


def run_lines(**changes):
    lines = {'start': line('run-start', '2026-12-05T10:00:10+00:00', quiet_start='2026-12-05T10:00:00+00:00'),
             'resumes': [],
             'end': line('run-end', '2026-12-05T10:05:00+00:00', quiet_start='2026-12-05T10:04:50+00:00',
                         quiet_end='2026-12-05T10:05:00+00:00')}
    lines.update(changes)
    return lines


DAY = [{'start': {'at': '2026-12-05T09:00:00+00:00', 'words': 'w', 'state': 'on'},
        'end': {'at': '2026-12-05T12:00:00+00:00', 'words': 'w', 'state': 'on'}}]


def test_a_quiet_run_in_a_closed_window_attested_on_is_valid():
    assert noise.void_reasons(run_lines(), windows=[], defender=DAY, threshold=0.25) == ([], False)


def test_a_run_that_overlaps_a_recorded_window_is_void():
    windows = [{'start': '2026-12-05T10:04:55+00:00', 'end': '2026-12-05T10:06:00+00:00'}]
    assert noise.void_reasons(run_lines(), windows=windows, defender=DAY, threshold=0.25)[0] == ['window']
    before = [{'start': '2026-12-05T09:00:00+00:00', 'end': '2026-12-05T09:59:59+00:00'}]
    assert noise.void_reasons(run_lines(), windows=before, defender=DAY, threshold=0.25)[0] == []


def test_a_run_on_battery_is_void():
    lines = run_lines(resumes=[line('run-resume', '2026-12-05T10:02:00+00:00', power='offline')])
    assert noise.void_reasons(lines, windows=[], defender=DAY, threshold=0.25)[0] == ['battery']


def test_a_busy_quiet_window_before_the_run_or_its_resumption_or_after_it_voids_the_run():
    busy_start = run_lines(start=line('run-start', '2026-12-05T10:00:10+00:00', busy=0.3))
    assert noise.void_reasons(busy_start, windows=[], defender=DAY, threshold=0.25)[0] == ['quiet-before']
    busy_resume = run_lines(resumes=[line('run-resume', '2026-12-05T10:02:00+00:00', busy=0.26)])
    assert noise.void_reasons(busy_resume, windows=[], defender=DAY, threshold=0.25)[0] == ['quiet-before']
    busy_end = run_lines(end=line('run-end', '2026-12-05T10:05:00+00:00', busy=0.9))
    assert noise.void_reasons(busy_end, windows=[], defender=DAY, threshold=0.25)[0] == ['quiet-after']
    assert noise.void_reasons(busy_end, windows=[], defender=DAY, threshold=0.95)[0] == []


def test_the_window_rule_voids_a_run_outside_any_window_or_in_one_closed_off():
    off = [dict(DAY[0], end=dict(DAY[0]['end'], state='off'))]
    assert noise.void_reasons(run_lines(), windows=[], defender=off, threshold=0.25) == (['defender'], False)
    late = [dict(DAY[0], start=dict(DAY[0]['start'], at='2026-12-05T10:01:00+00:00'))]
    assert noise.void_reasons(run_lines(), windows=[], defender=late, threshold=0.25) == (['defender'], False)
    assert noise.void_reasons(run_lines(), windows=[], defender=[], threshold=0.25) == (['defender'], False)


def test_a_run_with_a_line_in_the_open_window_is_pending():
    open_ = [dict(DAY[0], end=None)]
    assert noise.void_reasons(run_lines(), windows=[], defender=open_, threshold=0.25) == ([], True)


# ---- voids not redone and added rounds


def slot(void, redo=None):
    return {'void': void, 'redo': redo}


def test_voids_not_redone_count_the_slots_whose_redo_is_void_too_less_the_valid_added_runs():
    slots = [slot(['quiet-before'], redo={'void': ['battery']}), slot(['window'], redo={'void': None}),
             slot(None), slot(['window'], redo={'void': ['quiet-after']}), slot(['window'])]
    assert noise.voids_not_redone(slots, added=[]) == 3
    assert noise.voids_not_redone(slots, added=[{'void': None}, {'void': ['window']}]) == 2


def test_added_rounds_go_first_to_cells_without_one_then_to_cells_still_above_one():
    need = noise.next_added_cell({1: 2, 2: 3, 3: 1}, {1: 0, 2: 0, 3: 0})
    assert need == 1
    assert noise.next_added_cell({1: 2, 2: 3, 3: 1}, {1: 1, 2: 0, 3: 0}) == 2
    assert noise.next_added_cell({1: 2, 2: 2, 3: 1}, {1: 1, 2: 1, 3: 0}) == 1
    assert noise.next_added_cell({1: 2, 2: 2}, {1: 2, 2: 2}) is None
    assert noise.next_added_cell({1: 1, 2: 0}, {1: 0, 2: 0}) is None


def test_a_cell_still_above_one_after_two_added_rounds_reads_no_verdict():
    assert noise.no_verdict(2, added_rounds=2) is True
    assert noise.no_verdict(2, added_rounds=1) is False
    assert noise.no_verdict(1, added_rounds=2) is False


# ---- the latency difference


def diff_runs(base, rounds):
    return {r: make_run(f'{base}{r}', [[base + r, base + 2 * r], [base + 10]], [[100], [100 + r]], r, 1)
            for r in rounds}


def reference_difference(cells, eligible, seed, resamples):
    order = ('frame-claude', 'frame-opencode', 'bridge-claude', 'bridge-opencode')

    def statistic(drawn_rounds, rng):
        arm = {c: [] for c in order}
        ref = {c: [] for c in order}
        for r in drawn_rounds:
            for c in order:
                run = cells[c][r]
                for s in (rng.choices(run['arm'], k=len(run['arm'])) if rng else run['arm']):
                    arm[c].extend(s)
                for s in (rng.choices(run['reference'], k=len(run['reference'])) if rng else run['reference']):
                    ref[c].extend(s)
        added = {c: nr(arm[c], 0.95) - nr(ref[c], 0.95) for c in order}
        return max(added['frame-claude'], added['frame-opencode']) - max(added['bridge-claude'], added['bridge-opencode'])

    rng = random.Random(seed)
    stats = [statistic(rng.choices(eligible, k=len(eligible)), rng) for _ in range(resamples)]
    return statistic(eligible, None), (nr(stats, 0.025), nr(stats, 0.975))


def test_the_difference_resamples_the_eligible_rounds_jointly_and_takes_the_worse_harness_per_path():
    cells = {'frame-claude': diff_runs(300, [1, 2, 3, 4]), 'frame-opencode': diff_runs(250, [1, 2, 3, 4]),
             'bridge-claude': diff_runs(200, [1, 2, 4]), 'bridge-opencode': diff_runs(220, [1, 2, 3, 4, 7])}
    got = noise.difference(cells, all_rounds=[1, 2, 3, 4, 7], seed=11, resamples=400)
    assert got['eligible_rounds'] == [1, 2, 4]
    assert got['rounds_left_out'] == 2
    point, interval = reference_difference(cells, [1, 2, 4], 11, 400)
    assert got['point'] == point and tuple(got['ci95']) == interval
