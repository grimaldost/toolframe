"""The schedule mode of `probes/latency.py` on fixed files: what the runner does next from the sample logs, the floor
log and the schedule file (the round order with the floor cell first, the gap between rounds, the resume, the redo
block, the added rounds and the reported cells), the instrument readings, and the cell-record and difference commands
on fixed logs, among them a schedule with a reported entry and a schedule file inside the repository."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from probes import latency, noise, record

REPO = Path(__file__).resolve().parents[1]
FIXTURE = REPO / 'tests' / 'fixtures' / 'latency_rounds.toml'
BIN = {'claude': 'C:/Users/me/bin/claude-2.1.316.exe', 'opencode': 'C:/Users/me/bin/opencode-2.2.5.exe'}
VERSION = {'claude': '2.1.316', 'opencode': '2.2.5'}
CRAFT = '833b568555de0e6e6e978bc2e436c1b90e061450'
T0 = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)


def head_sha() -> str:
    return subprocess.run(['git', '-C', str(REPO), 'rev-parse', 'HEAD'], capture_output=True, text=True,
                          check=True).stdout.strip()


def env_for(tmp_path: Path, task: str = 'pr08') -> dict:
    env = dict(os.environ)
    env.update({'TOOLFRAME_RECORDS': str(tmp_path / 'records'), 'TOOLFRAME_PROBE_ROOT': str(tmp_path / 'probe' / task),
                'TOOLFRAME_CRAFT_COLLECTION': str(tmp_path / 'craft'), 'TOOLFRAME_CLAUDE_BIN': BIN['claude'],
                'TOOLFRAME_OPENCODE_BIN': BIN['opencode'], 'TOOLFRAME_PYTHON': 'C:/Users/me/python/python.exe'})
    return env


def schedule_text(cells: list[dict], *, seed=5, rounds=2, sessions=2, gap=1, reported=(), entries=()) -> str:
    out = [f'seed = {seed}', 'threshold = 0.25', f'scheduled_rounds = {rounds}', f'sessions = {sessions}',
           f'gap_minutes = {gap}']
    if not reported:
        out.append('reported = []')
    for cell in cells:
        out += ['', '[[cells]]'] + [f'{k} = "{v}"' for k, v in cell.items()]
    for cell in reported:
        out += ['', '[[reported]]'] + [f'{k} = {json.dumps(v)}' for k, v in cell.items()]
    for entry in entries:
        out += ['', '[[rounds]]'] + [f'{k} = {json.dumps(v)}' for k, v in entry.items()]
    return '\n'.join(out) + '\n'


def at(seconds: float) -> str:
    return (T0 + timedelta(seconds=seconds)).isoformat()


class Folder:
    """A task's latency folder with fixed logs."""

    def __init__(self, records: Path, task: str = 'pr08', sha: str = 'a' * 40) -> None:
        self.records, self.task, self.sha = records, task, sha
        self.out = records / task
        self.folder = self.out / 'latency'
        self.folder.mkdir(parents=True, exist_ok=True)

    def append(self, name: str, lines: list[dict]) -> None:
        with open(self.folder / name, 'a', encoding='utf-8', newline='\n') as handle:
            handle.write(''.join(json.dumps(x) + '\n' for x in lines))

    def floor(self, round_: int, start: float, spawns: int = 60) -> float:
        self.append('floor.jsonl', [{'round': round_, 'spawn': i + 1, 'start': at(start + i * 0.05), 'ms': 20.0 + i % 7,
                                     'exit': 0} for i in range(spawns)])
        return start + spawns * 0.05

    def defender(self, windows: list[tuple[float, float | None, str]]) -> None:
        data = [{'start': {'at': at(a), 'words': 'fixture, not an owner attestation', 'state': 'on'},
                 'end': None if b is None else {'at': at(b), 'words': 'fixture end', 'state': state}}
                for a, b, state in windows]
        (self.out / 'defender.json').write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')

    def run(self, cell: dict, *, run: str, start: float, round_=None, position=None, redo_of=None, kind='scheduled',
            block=None, sessions=2, arm_ms=300.0, ref_ms=100.0, busy_before=0.05, busy_after=0.05, power='online',
            end=True, resident=False, pip_denied=True, pinned=False, spread=1.0, arm_extra=None) -> float:
        """Write one run's lines (a quiet window of 10 s before `start`, sessions alternating arm, reference,
        reference, arm) and its env.json; the time after its run-end line. With `pinned`, the run lines, the sample
        lines and the env.json carry the pinned fields only (no `kind`, no `block`, no invocation, no run facts)."""
        harness = cell['harness']
        folder = noise.cell_folder(cell)
        arm = 'plugin' if 'plugin' in cell else cell['path']
        loaded = f'probes/plugins/{folder}' if 'plugin' in cell else f'probes/paths/{folder}.py'
        name = noise.log_name(cell)
        env_rel = f'{self.task}/latency/{run}-env.json'
        environment = {'PATH': 'C:/Users/me/probe/shim', 'NO_PROXY': '127.0.0.1,localhost,::1'}
        facts = {} if pinned else {
            'run': run, 'toolframe_sha': self.sha, 'craft_collection_sha': CRAFT, 'harness': harness,
            'harness_version': VERSION[harness], 'binary_path': BIN[harness], 'hook_timeout_s': 30,
            'model': 'stub', 'interpreter': 'C:/Users/me/python/python.exe'}
        (self.records / env_rel).write_text(json.dumps({'env': environment, **facts}) + '\n', encoding='utf-8')
        base = {'run': run, 'toolframe_sha': self.sha, 'harness': harness, 'latency_cell': cell['latency_cell'],
                'arm': arm, 'loaded': loaded, 'round': round_, 'position': position}
        start_line = {**base, 'line': 'run-start', 'start': at(start), 'redo_of': redo_of,
                      'quiet': {'start': at(start - 10), 'end': at(start), 'cpu_busy': busy_before},
                      'ac_power': power, 'other_processes': 0, 'env': env_rel}
        if not pinned:
            start_line.update(kind=kind, block=block)
        lines = [start_line]
        t = start + 1
        invocation = f'{BIN[harness]} -p "Run it." {record.permission_setting(harness)}'
        for k in range(2 * sessions):
            side = latency.SIDES[k % 4]
            session = f'{run}-s{k}'
            for i in range(8):
                ms = (arm_ms if side == 'arm' else ref_ms) + (i + k) * spread
                call = f'call_{session}_{i}'
                line = {**base, 'start': at(t), 'ms': ms, 'cold': i == 0, 'reference': side == 'reference',
                        'session': session, 'excluded': False, 'excluded_why': None, 'session_cpu_busy': 0.1,
                        'call_id': call, 'cold_after_canary': False}
                if not pinned:
                    line.update(invocation=invocation, session_start_ms=900.0 if side == 'arm' else 800.0,
                                pip_denied=pip_denied if side == 'arm' else False)
                if arm_extra and side == 'arm':
                    line.update(arm_extra)
                if resident and side == 'arm':
                    line['resident_tool_use_id'] = call
                    if not pinned:
                        line['resident_port'] = 40001
                lines.append(line)
                t += 0.5
        if end:
            t += 10
            lines.append({**base, 'line': 'run-end', 'start': at(t), 'kept_shas': [self.sha],
                          'quiet': {'start': at(t - 10), 'end': at(t), 'cpu_busy': busy_after}, 'ac_power': power,
                          'other_processes': 0})
        self.append(name, lines)
        return t


CELLS = [{'harness': 'claude', 'latency_cell': 'rule-alone', 'plugin': 'cc-frame-venv'},
         {'harness': 'opencode', 'latency_cell': 'rule-alone', 'plugin': 'oc-frame-venv'},
         {'harness': 'claude', 'latency_cell': 'rule-alone', 'plugin': 'cc-bridge-venv'}]


def make_schedule(tmp_path: Path, monkeypatch, **kw) -> tuple[latency.Schedule, Folder, Path]:
    for key, value in env_for(tmp_path).items():
        if key.startswith('TOOLFRAME_'):
            monkeypatch.setenv(key, value)
    folder = Folder(tmp_path / 'records')
    path = folder.out / 'latency_rounds.toml'
    path.write_text(schedule_text(kw.pop('cells', CELLS), **kw), encoding='utf-8')
    return latency.Schedule(path, matches=lambda sha: True), folder, path


def order(seed: int, round_: int, cells=CELLS) -> list[int]:
    return noise.round_order(seed, round_, cells)


def run_round(folder: Folder, round_: int, start: float, seed=5, cells=CELLS, **kw) -> float:
    t = folder.floor(round_, start)
    for position, index in enumerate(order(seed, round_, cells), 1):
        t = folder.run(cells[index], run=f'r{round_}-c{index}', start=t + 10, round_=round_, position=position, **kw)
    return t


# ---- the next step


def test_the_sides_alternate_arm_reference_reference_arm():
    assert latency.SIDES == ('arm', 'reference', 'reference', 'arm')


def test_a_new_schedule_starts_with_the_floor_cell_of_round_one(tmp_path, monkeypatch):
    schedule, _, _ = make_schedule(tmp_path, monkeypatch)
    step = schedule.plan(schedule.state())
    assert step == {'do': 'floor', 'round': 1, 'not_before': None}


def test_after_the_floor_the_cells_run_in_the_drawn_order(tmp_path, monkeypatch):
    schedule, folder, _ = make_schedule(tmp_path, monkeypatch)
    t = folder.floor(1, 0)
    first, second = order(5, 1)[:2]
    step = schedule.plan(schedule.state())
    assert (step['do'], step['key'], step['round'], step['position'], step['redo_of']) == ('run', ('cell', first), 1, 1, None)
    folder.run(CELLS[first], run='r1a', start=t + 10, round_=1, position=1)
    step = schedule.plan(schedule.state())
    assert (step['key'], step['position']) == (('cell', second), 2)


def test_a_run_without_its_end_line_is_resumed_first(tmp_path, monkeypatch):
    schedule, folder, _ = make_schedule(tmp_path, monkeypatch)
    t = folder.floor(1, 0)
    first = order(5, 1)[0]
    folder.run(CELLS[first], run='r1a', start=t + 10, round_=1, position=1, end=False)
    step = schedule.plan(schedule.state())
    assert step['do'] == 'resume' and step['key'] == ('cell', first) and step['run']['run'] == 'r1a'


def test_a_round_that_ended_gets_its_entry_and_the_next_waits_the_gap(tmp_path, monkeypatch):
    schedule, folder, path = make_schedule(tmp_path, monkeypatch)
    end = run_round(folder, 1, 0)
    step = schedule.plan(schedule.state())
    assert step == {'do': 'entry', 'entry': {'round': 1, 'kind': 'scheduled', 'start': at(0), 'end': at(end)}}
    schedule.append_entry(step['entry'])
    assert noise.load_schedule(path)['rounds'] == [step['entry']]
    step = schedule.plan(schedule.state())
    assert step['do'] == 'floor' and step['round'] == 2
    assert step['not_before'] == pytest.approx(noise.stamp(at(end)) + 60, abs=0.01)


def finish_rounds(schedule, folder, rounds=2, per_round=None):
    t = 0.0
    for round_ in range(1, rounds + 1):
        start = t + (100 if round_ > 1 else 0)
        end = run_round(folder, round_, start, **(per_round or {}).get(round_, {}))
        schedule.append_entry({'round': round_, 'kind': 'scheduled', 'start': at(start), 'end': at(end)})
        t = end
    return t


def test_after_the_last_round_each_void_slot_is_redone_once_in_a_redo_block(tmp_path, monkeypatch):
    schedule, folder, _ = make_schedule(tmp_path, monkeypatch)
    end = finish_rounds(schedule, folder, 2)
    folder.defender([(-60, end + 10_000, 'on')])
    # void the first run of round 2 by a busy quiet window before it
    victim = order(5, 2)[0]
    lines = noise.read_jsonl(folder.folder / noise.log_name(CELLS[victim]))
    for line in lines:
        if line.get('line') == 'run-start' and line['run'] == f'r2-c{victim}':
            line['quiet']['cpu_busy'] = 0.6
    (folder.folder / noise.log_name(CELLS[victim])).write_text(''.join(json.dumps(x) + '\n' for x in lines), encoding='utf-8')
    step = schedule.plan(schedule.state())
    assert (step['do'], step['key'], step['round'], step['position'], step['redo_of'], step['kind']) == (
        'run', ('cell', victim), 2, 1, f'r2-c{victim}', 'redo')
    assert step['not_before'] == pytest.approx(noise.stamp(at(end)) + 60, abs=0.01)
    redo_end = folder.run(CELLS[victim], run='redo1', start=end + 100, round_=2, position=1, redo_of=f'r2-c{victim}',
                          kind='redo', block=1)
    step = schedule.plan(schedule.state())
    assert step == {'do': 'entry', 'entry': {'round': 1, 'kind': 'redo-block', 'start': at(end + 100), 'end': at(redo_end)}}
    schedule.append_entry(step['entry'])
    assert schedule.plan(schedule.state()) == {'do': 'done'}


def test_a_cell_with_more_than_one_void_not_redone_gets_added_rounds_numbered_after_the_last(tmp_path, monkeypatch):
    schedule, folder, _ = make_schedule(tmp_path, monkeypatch)
    end = finish_rounds(schedule, folder, 2, {1: {'power': 'offline'}, 2: {'power': 'offline'}})
    folder.defender([(-60, end + 10_000, 'on')])
    t = end
    block_start = None
    for round_ in (1, 2):
        for position, index in enumerate(order(5, round_), 1):
            step = schedule.plan(schedule.state())
            assert step['do'] == 'run' and step['kind'] == 'redo'
            block_start = block_start if block_start is not None else t + 100
            t = folder.run(CELLS[step['key'][1]], run=f'redo-{round_}-{index}', start=t + 100, round_=step['round'],
                           position=step['position'], redo_of=step['redo_of'], kind='redo', block=1, power='offline')
    step = schedule.plan(schedule.state())
    assert step['do'] == 'entry' and step['entry']['kind'] == 'redo-block'
    schedule.append_entry(step['entry'])
    step = schedule.plan(schedule.state())
    assert step == {'do': 'floor', 'round': 3, 'not_before': pytest.approx(noise.stamp(at(t)) + 60, abs=0.01)}
    t = folder.floor(3, t + 100)
    step = schedule.plan(schedule.state())
    assert (step['do'], step['key'], step['round'], step['position'], step['kind']) == ('run', ('cell', 0), 3, 1, 'added')
    t = folder.run(CELLS[0], run='added-3', start=t + 10, round_=3, position=1, kind='added')
    step = schedule.plan(schedule.state())
    assert step['do'] == 'entry' and step['entry'] == {'round': 3, 'kind': 'added', 'cell': 1,
                                                        'start': step['entry']['start'], 'end': at(t)}
    schedule.append_entry(step['entry'])
    step = schedule.plan(schedule.state())
    assert step['do'] == 'floor' and step['round'] == 4


def test_the_reported_cells_run_last_once_each_with_no_gap(tmp_path, monkeypatch):
    reported = [{'harness': 'claude', 'latency_cell': 'all-plugins', 'plugin': 'cc-frame-venv', 'warm': 200, 'cold': 30}]
    schedule, folder, _ = make_schedule(tmp_path, monkeypatch, reported=reported)
    end = finish_rounds(schedule, folder, 2)
    folder.defender([(-60, end + 10_000, 'on')])
    step = schedule.plan(schedule.state())
    assert step == {'do': 'run', 'key': ('reported', 0), 'round': None, 'position': None, 'redo_of': None,
                    'kind': 'reported', 'not_before': None}
    t = folder.run(reported[0], run='rep', start=end + 5, kind='reported')
    step = schedule.plan(schedule.state())
    assert step == {'do': 'entry', 'entry': {'kind': 'reported', 'cell': 1, 'start': at(end + 5), 'end': at(t)}}


def test_a_schedule_file_with_an_inline_rounds_key_is_refused(tmp_path, monkeypatch):
    schedule, _, path = make_schedule(tmp_path, monkeypatch)
    path.write_text(path.read_text(encoding='utf-8') + 'rounds = []\n', encoding='utf-8')
    with pytest.raises(latency.homes.SetupError):
        latency.Schedule(path, matches=lambda sha: True).check_file()


# ---- the instrument


def test_the_busy_fraction_is_one_minus_idle_over_kernel_plus_user():
    assert latency.busy_fraction((100, 1000, 500), (400, 2000, 1000)) == pytest.approx(1 - 300 / 1500)
    assert latency.busy_fraction((0, 0, 0), (0, 0, 0)) == 0.0


def test_the_readings_come_from_the_windows_api():
    times = latency.system_times()
    assert len(times) == 3 and all(isinstance(x, int) for x in times)
    assert latency.ac_power() in ('online', 'offline', 'unknown')


def test_other_processes_count_harness_and_python_processes_the_runner_did_not_start():
    table = {10: (1, 'python.exe'), 11: (10, 'claude-2.1.316.exe'), 12: (10, 'python.exe'), 20: (1, 'claude.exe'),
             21: (1, 'opencode-2.2.5.exe'), 22: (1, 'pythonw.exe'), 23: (1, 'py.exe'), 24: (1, 'notepad.exe'),
             25: (20, 'node.exe')}
    assert latency.other_processes(table=table, own=10) == 4


def test_the_floor_cell_spawns_the_native_executable(tmp_path):
    lines = latency.floor_run(3, spawns=3)
    assert [x['spawn'] for x in lines] == [1, 2, 3]
    assert all(x['round'] == 3 and x['exit'] == 0 and x['ms'] > 0 for x in lines)
    assert all(noise.stamp(x['start']) for x in lines)


# ---- the cell-record command and the difference command, on fixed logs


def run_command(tmp_path, *args, task='pr08') -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, '-B', *args], cwd=REPO, env=env_for(tmp_path, task), capture_output=True,
                          text=True, check=False)


def records_of(folder: Path) -> dict[str, dict]:
    return {p.name: json.loads(p.read_text(encoding='utf-8')) for p in folder.glob('*--*.json')}


def test_the_cell_record_command_waits_while_the_window_is_open(tmp_path, monkeypatch):
    schedule, folder, path = make_schedule(tmp_path, monkeypatch)
    folder.sha = head_sha()
    end = finish_rounds(schedule, folder, 2)
    folder.defender([(-60, None, 'on')])
    proc = run_command(tmp_path, 'probes/latency.py', '--cell-records', str(path))
    assert proc.returncode == 5, proc.stdout + proc.stderr
    assert 'open' in proc.stdout + proc.stderr
    assert not records_of(folder.out)


def test_the_cell_record_command_asks_for_runs_while_a_void_calls_for_them(tmp_path, monkeypatch):
    schedule, folder, path = make_schedule(tmp_path, monkeypatch)
    folder.sha = head_sha()
    end = finish_rounds(schedule, folder, 2, {2: {'busy_after': 0.9}})
    folder.defender([(-60, end + 10, 'on')])
    proc = run_command(tmp_path, 'probes/latency.py', '--cell-records', str(path))
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert not records_of(folder.out)


def test_a_window_closed_off_voids_every_run_in_it(tmp_path, monkeypatch):
    schedule, folder, path = make_schedule(tmp_path, monkeypatch)
    folder.sha = head_sha()
    end = finish_rounds(schedule, folder, 2)
    folder.defender([(-60, end + 10, 'off')])
    assert run_command(tmp_path, 'probes/latency.py', '--cell-records', str(path)).returncode == 4


def test_the_cell_records_of_a_schedule_with_a_reported_entry(tmp_path, monkeypatch):
    reported = [{'harness': 'claude', 'latency_cell': 'all-plugins', 'plugin': 'cc-frame-venv', 'warm': 14, 'cold': 2}]
    schedule, folder, path = make_schedule(tmp_path, monkeypatch, reported=reported)
    folder.sha = head_sha()
    end = finish_rounds(schedule, folder, 2)
    t = folder.run(reported[0], run='rep', start=end + 5, kind='reported')
    schedule.append_entry({'kind': 'reported', 'cell': 1, 'start': at(end + 5), 'end': at(t)})
    folder.defender([(-60, t + 10, 'on')])
    (folder.folder / 'windows.jsonl').write_text('', encoding='utf-8')
    proc = run_command(tmp_path, 'probes/latency.py', '--cell-records', str(path))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    found = records_of(folder.out)
    for name, data in found.items():
        assert record.validate(data, records_root=folder.records) == [], name
    pooled = found['p8-latency-claude-rule-alone-plugin-cc-frame-venv-pooled--1.json']
    assert pooled['run'] == 'pooled' and pooled['noise_model'] is True
    assert pooled['form'] == 'venv-exec' and pooled['path'] == 'frame'
    assert [r['round'] for r in pooled['runs']] == [1, 2] and all(r['void'] is None for r in pooled['runs'])
    runs = [noise.as_run(r) for r in noise.runs_of(noise.read_jsonl(folder.folder / noise.log_name(CELLS[0]))).values()]
    want = noise.pooled(runs)
    assert pooled['added_ms']['warm']['p95'] == round(want['p95'], 3)
    assert pooled['added_ms']['warm']['ci95'] == [round(x, 3) for x in noise.two_level_interval(runs, seed=5)]
    assert pooled['no_verdict'] is False and pooled['outlived'] is None and pooled['session_start_added_ms'] is None
    lines = noise.read_jsonl(folder.folder / noise.log_name(CELLS[0]))
    assert pooled['max_cold_ms'] == max(x['ms'] for x in lines if 'line' not in x and x['cold'] and not x['reference'])
    assert pooled['evidence_paths']['sample_log'] == ['pr08/latency/claude-rule-alone-cc-frame-venv.jsonl']
    per_run = found['p8-latency-claude-rule-alone-plugin-cc-frame-venv--1.json']
    assert per_run['round'] == 1 and per_run['void'] is None and per_run['defender'][0]['start']['state'] == 'on'
    assert per_run['verdict'] == 'pass'
    rep = found['p8-latency-claude-all-plugins-plugin-cc-frame-venv--1.json']
    assert rep['round'] is None and rep['run'] == 'rep' and 'void' not in rep
    floors = sorted(n for n in found if n.startswith('p8-floor--'))
    assert floors == ['p8-floor--1.json', 'p8-floor--2.json']
    assert found['p8-floor--1.json']['spawns'] == 60 and found['p8-floor--1.json']['counts'] == {'ok': 60, 'failed': 0}
    again = run_command(tmp_path, 'probes/latency.py', '--cell-records', str(path))
    assert again.returncode == 1


DIFF_CELLS = [{'harness': 'claude', 'latency_cell': 'rule-alone', 'plugin': 'cc-frame-venv'},
              {'harness': 'opencode', 'latency_cell': 'rule-alone', 'plugin': 'oc-frame-venv'},
              {'harness': 'claude', 'latency_cell': 'rule-alone', 'plugin': 'cc-bridge-venv'},
              {'harness': 'opencode', 'latency_cell': 'rule-alone', 'plugin': 'oc-bridge-venv'}]


def test_the_schedule_file_inside_the_repository_and_the_difference_command(tmp_path):
    """The schedule file is `tests/fixtures/latency_rounds.toml`, with its `rounds` as a runner wrote them; the logs
    are written to the times it names."""
    schedule = noise.load_schedule(FIXTURE)
    assert [dict(c) for c in schedule['cells']] == DIFF_CELLS
    folder = Folder(tmp_path / 'records', task='pr07', sha=head_sha())
    entries = {e['round']: e for e in schedule['rounds']}
    for round_ in (1, 2):
        start = noise.stamp(entries[round_]['start']) - T0.timestamp()
        t = folder.floor(round_, start)
        for position, index in enumerate(noise.round_order(schedule['seed'], round_, schedule['cells']), 1):
            arm_ms = {0: 400, 1: 350, 2: 300, 3: 250}[index]
            t = folder.run(DIFF_CELLS[index], run=f'r{round_}-c{index}', start=t + 10, round_=round_,
                           position=position, sessions=schedule['sessions'], arm_ms=arm_ms)
        assert at(t) == entries[round_]['end'], 'the fixture rounds were written for these logs'
    folder.defender([(-60, 100_000, 'on')])
    proc = run_command(tmp_path, 'probes/latency.py', '--cell-records', str(FIXTURE), task='pr07')
    assert proc.returncode == 0, proc.stdout + proc.stderr
    proc = run_command(tmp_path, 'probes/noise.py', 'difference', str(FIXTURE), task='pr07')
    assert proc.returncode == 0, proc.stdout + proc.stderr
    found = records_of(folder.out)
    diff = found['p7-latency-difference--1.json']
    assert record.validate(diff, records_root=folder.records) == []
    assert diff['run'] == 'difference' and diff['latency_cell'] == 'rule-alone' and diff['harness'] == 'n/a'
    assert diff['eligible_rounds'] == [1, 2] and diff['rounds_left_out'] == 0
    assert set(diff['cells']) == {'frame-claude', 'frame-opencode', 'bridge-claude', 'bridge-opencode'}
    assert diff['difference_ms']['point'] == pytest.approx(100, abs=10)
    low, high = diff['difference_ms']['ci95']
    assert low <= diff['difference_ms']['point'] <= high


# ---- run order is slot order, and the commands read the pinned fields only


def test_the_cell_record_draws_the_runs_in_slot_order_with_a_redo_run_in_the_slot_it_replaces(tmp_path, monkeypatch):
    """A void round-1 run is redone after round 2's run: in time order the redo comes second, in slot order first."""
    from tests.test_noise import reference_interval

    cells = [CELLS[0]]
    schedule, folder, path = make_schedule(tmp_path, monkeypatch, cells=cells, seed=1)
    folder.sha = head_sha()
    t = folder.floor(1, 0)
    t = folder.run(cells[0], run='r1', start=t + 10, round_=1, position=1, busy_before=0.9)
    schedule.append_entry({'round': 1, 'kind': 'scheduled', 'start': at(0), 'end': at(t)})
    second = t + 100
    t = folder.floor(2, second)
    t = folder.run(cells[0], run='r2', start=t + 10, round_=2, position=1, arm_ms=300, ref_ms=100, spread=9, sessions=4)
    schedule.append_entry({'round': 2, 'kind': 'scheduled', 'start': at(second), 'end': at(t)})
    block = t + 100
    t = folder.run(cells[0], run='redo', start=block, round_=1, position=1, redo_of='r1', kind='redo', block=1,
                   arm_ms=420, ref_ms=90, spread=2, sessions=5)
    schedule.append_entry({'round': 1, 'kind': 'redo-block', 'start': at(block), 'end': at(t)})
    folder.defender([(-60, t + 10, 'on')])
    proc = run_command(tmp_path, 'probes/latency.py', '--cell-records', str(path))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    pooled = records_of(folder.out)['p8-latency-claude-rule-alone-plugin-cc-frame-venv-pooled--1.json']
    logged = noise.runs_of(noise.read_jsonl(folder.folder / noise.log_name(cells[0])))
    slot_order = [noise.as_run(logged['redo']), noise.as_run(logged['r2'])]
    time_order = [noise.as_run(logged['r2']), noise.as_run(logged['redo'])]
    want = reference_interval(slot_order, 1, noise.RESAMPLES)
    assert want != reference_interval(time_order, 1, noise.RESAMPLES), 'the fixture must tell the two orders apart'
    assert pooled['added_ms']['warm']['ci95'] == [round(x, 3) for x in want]
    assert [r['run'] for r in pooled['runs']] == ['r1', 'redo', 'r2']


def one_cell(tmp_path, monkeypatch, **kw):
    cells = [CELLS[0]]
    schedule, folder, path = make_schedule(tmp_path, monkeypatch, cells=cells, **kw)
    folder.sha = head_sha()
    return cells[0], schedule, folder, path


def pinned_rounds(schedule, folder, cell, voids=()) -> float:
    """Rounds 1 and 2 of a one-cell schedule, pinned fields only, the rounds in `voids` on battery (void)."""
    t = 0.0
    for round_ in (1, 2):
        start = t + (100 if round_ > 1 else 0)
        t = folder.floor(round_, start)
        t = folder.run(cell, run=f'r{round_}', start=t + 10, round_=round_, position=1, pinned=True,
                       power='offline' if round_ in voids else 'online')
        schedule.append_entry({'round': round_, 'kind': 'scheduled', 'start': at(start), 'end': at(t)})
    return t


def pinned_redo_block(schedule, folder, cell, slots, t, *, void) -> float:
    """One redo block, as its `rounds` entry and its runs' times give it: no `block` or `kind` on the run lines."""
    start = t + 100
    for i, round_ in enumerate(slots):
        t = folder.run(cell, run=f'redo{round_}', start=start if i == 0 else t + 10, round_=round_, position=1,
                       redo_of=f'r{round_}', pinned=True, power='offline' if void else 'online')
    schedule.append_entry({'round': 1, 'kind': 'redo-block', 'start': at(start), 'end': at(t)})
    return t


def pinned_added_round(schedule, folder, cell, round_, t, *, void) -> float:
    start = t + 100
    t = folder.floor(round_, start)
    t = folder.run(cell, run=f'a{round_}', start=t + 10, round_=round_, position=1, pinned=True,
                   power='offline' if void else 'online')
    schedule.append_entry({'round': round_, 'kind': 'added', 'cell': 1, 'start': at(start), 'end': at(t)})
    return t


def test_pinned_fields_only_a_void_slot_with_a_valid_redo_and_a_reported_cell_write_their_records(tmp_path,
                                                                                                   monkeypatch):
    reported = [{'harness': 'claude', 'latency_cell': 'all-plugins', 'plugin': 'cc-frame-venv', 'warm': 14, 'cold': 2}]
    cell, schedule, folder, path = one_cell(tmp_path, monkeypatch, reported=reported)
    t = pinned_rounds(schedule, folder, cell, voids=(2,))
    t = pinned_redo_block(schedule, folder, cell, [2], t, void=False)
    start = t + 5
    t = folder.run(reported[0], run='rep', start=start, pinned=True)
    schedule.append_entry({'kind': 'reported', 'cell': 1, 'start': at(start), 'end': at(t)})
    folder.defender([(-60, t + 10, 'on')])
    proc = run_command(tmp_path, 'probes/latency.py', '--cell-records', str(path))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    found = records_of(folder.out)
    for name, data in found.items():
        assert record.validate(data, records_root=folder.records) == [], name
    pooled = found['p8-latency-claude-rule-alone-plugin-cc-frame-venv-pooled--1.json']
    assert [(r['run'], r['void']) for r in pooled['runs']] == [('r1', None), ('r2', ['battery']), ('redo2', None)]
    assert pooled['no_verdict'] is False
    assert 'p8-latency-claude-all-plugins-plugin-cc-frame-venv--1.json' in found


@pytest.mark.parametrize('added_voids, no_verdict', [((False,), False), ((True, True), True)])
def test_pinned_fields_only_two_void_slots_with_void_redos_and_their_added_rounds_write_their_records(
        tmp_path, monkeypatch, added_voids, no_verdict):
    cell, schedule, folder, path = one_cell(tmp_path, monkeypatch)
    t = pinned_rounds(schedule, folder, cell, voids=(1, 2))
    t = pinned_redo_block(schedule, folder, cell, [1, 2], t, void=True)
    for i, void in enumerate(added_voids):
        t = pinned_added_round(schedule, folder, cell, 3 + i, t, void=void)
    folder.defender([(-60, t + 10, 'on')])
    assert schedule.plan(schedule.state()) == {'do': 'done'}
    proc = run_command(tmp_path, 'probes/latency.py', '--cell-records', str(path))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    pooled = records_of(folder.out)['p8-latency-claude-rule-alone-plugin-cc-frame-venv-pooled--1.json']
    assert pooled['no_verdict'] is no_verdict and pooled['added_rounds'] == len(added_voids)


def test_pinned_fields_only_the_commands_keep_exit_five_while_a_window_is_open_and_four_while_runs_remain(
        tmp_path, monkeypatch):
    cell, schedule, folder, path = one_cell(tmp_path, monkeypatch)
    t = pinned_rounds(schedule, folder, cell, voids=(2,))
    folder.defender([(-60, None, 'on')])
    assert run_command(tmp_path, 'probes/latency.py', '--cell-records', str(path)).returncode == 5
    folder.defender([(-60, t + 10, 'on')])
    proc = run_command(tmp_path, 'probes/latency.py', '--cell-records', str(path))
    assert proc.returncode == 4 and 'redo run' in proc.stdout
    assert not records_of(folder.out)


def test_a_redo_run_outside_every_closed_block_belongs_to_the_next_block(tmp_path, monkeypatch):
    cell, schedule, folder, path = one_cell(tmp_path, monkeypatch)
    t = pinned_rounds(schedule, folder, cell, voids=(1, 2))
    folder.defender([(-60, t + 10_000, 'on')])
    step = schedule.plan(schedule.state())
    assert (step['do'], step['round'], step['redo_of']) == ('run', 1, 'r1')
    assert step['not_before'] == pytest.approx(noise.stamp(at(t)) + 60, abs=0.01)
    first = folder.run(cell, run='redo1', start=t + 100, round_=1, position=1, redo_of='r1', pinned=True)
    step = schedule.plan(schedule.state())
    assert (step['do'], step['round'], step['redo_of'], step['not_before']) == ('run', 2, 'r2', None)
    end = folder.run(cell, run='redo2', start=first + 10, round_=2, position=1, redo_of='r2', pinned=True)
    step = schedule.plan(schedule.state())
    assert step == {'do': 'entry', 'entry': {'round': 1, 'kind': 'redo-block', 'start': at(t + 100), 'end': at(end)}}


PATH_CELLS = [{'harness': 'claude', 'latency_cell': 'rule-alone', 'path': 'frame'},
              {'harness': 'opencode', 'latency_cell': 'rule-alone', 'path': 'frame'},
              {'harness': 'claude', 'latency_cell': 'rule-alone', 'path': 'bridge'},
              {'harness': 'opencode', 'latency_cell': 'rule-alone', 'path': 'bridge'}]


def path_arm_layout(tmp_path, monkeypatch, *, resident=False):
    """A finished two-round schedule of the four path-arm cells, pinned fields only, under task pr07."""
    for key, value in env_for(tmp_path, 'pr07').items():
        if key.startswith('TOOLFRAME_'):
            monkeypatch.setenv(key, value)
    folder = Folder(tmp_path / 'records', task='pr07', sha=head_sha())
    path = folder.out / 'latency_rounds.toml'
    path.write_text(schedule_text(PATH_CELLS, seed=11), encoding='utf-8')
    schedule = latency.Schedule(path, matches=lambda sha: True)
    t = 0.0
    for round_ in (1, 2):
        start = t + (100 if round_ > 1 else 0)
        t = folder.floor(round_, start)
        for position, index in enumerate(noise.round_order(11, round_, PATH_CELLS), 1):
            t = folder.run(PATH_CELLS[index], run=f'r{round_}-c{index}', start=t + 10, round_=round_,
                           position=position, pinned=True, resident=resident,
                           arm_ms={0: 400, 1: 350, 2: 300, 3: 250}[index])
        schedule.append_entry({'round': round_, 'kind': 'scheduled', 'start': at(start), 'end': at(t)})
    folder.defender([(-60, t + 10, 'on')])
    return schedule, folder, path


def test_the_commands_read_a_path_arm_layout_without_loading_an_adapter(tmp_path, monkeypatch):
    schedule, folder, path = path_arm_layout(tmp_path, monkeypatch)
    proc = run_command(tmp_path, 'probes/latency.py', '--cell-records', str(path), task='pr07')
    assert proc.returncode == 0, proc.stdout + proc.stderr
    proc = run_command(tmp_path, 'probes/noise.py', 'difference', str(path), task='pr07')
    assert proc.returncode == 0, proc.stdout + proc.stderr
    found = records_of(folder.out)
    for name, data in found.items():
        assert record.validate(data, records_root=folder.records) == [], name
    pooled = found['p7-latency-claude-rule-alone-frame-pooled--1.json']
    assert pooled['arm'] == 'frame' and pooled['loaded'] == 'probes/paths/frame.py'
    assert pooled['outlived'] is None and pooled['session_start_added_ms'] is None
    diff = found['p7-latency-difference--1.json']
    assert diff['eligible_rounds'] == [1, 2] and diff['difference_ms']['point'] == pytest.approx(100, abs=10)


def test_the_cell_record_command_loads_no_path_adapter(tmp_path, monkeypatch):
    schedule, folder, path = path_arm_layout(tmp_path, monkeypatch, resident=True)

    def refuse(name):
        raise AssertionError(f'the adapter {name!r} was loaded')

    monkeypatch.setattr(latency.paths, 'load', refuse)
    assert schedule.cell_records() == 0
    pooled = records_of(folder.out)['p7-latency-claude-rule-alone-frame-pooled--1.json']
    assert pooled['outlived'] == 0 and pooled['hook_timeout_s'] is None


# ---- a run's env.json and its failed sessions, through the runner's own loop with stand-in sessions


class StandInAdapter:
    hook_timeout_s = 7
    form = 'venv-exec'


def runner(tmp_path, monkeypatch, *, quiet=None):
    """A schedule of one cell whose arm and sessions are stand-ins: `session(...)` notes the environment it was
    handed, as the real one does once it has launched the harness, and returns eight sample lines or None."""
    schedule, folder, path = make_schedule(tmp_path, monkeypatch, cells=[CELLS[0]], sessions=1)
    monkeypatch.setattr(latency, 'quiet_window', quiet or (lambda seconds=10: {'start': at(0), 'end': at(10),
                                                                                'cpu_busy': 0.0}))
    arm = latency.Arm('plugin', 'probes/plugins/cc-frame-venv', StandInAdapter(),
                      extra={'form': 'venv-exec', 'probe_path': 'frame'})
    monkeypatch.setattr(schedule, 'arm', lambda key: arm)
    schedule.sha, schedule.dirty, schedule.craft = 'a' * 40, False, CRAFT
    schedule._versions['claude'] = '2.1.316'
    folder.defender([(-60, None, 'on')])
    return schedule, folder


def stand_in_sessions(schedule, envs: list[dict], fail=()):
    calls: list[str] = []

    def session(key, arm, run_id, base, side):
        n = len(calls)
        calls.append(side)
        schedule._last_session = f's{n}'
        schedule.note_env(envs[n] if n < len(envs) else {'SESSION': str(n)})
        if n in fail:
            return None
        return [{**base, 'reference': side == 'reference', 'session': f's{n}', 'start': at(100 + n), 'ms': 5.0,
                 'cold': i == 0, 'excluded': False, 'excluded_why': None, 'call_id': f'c{n}-{i}'} for i in range(8)]

    return session, calls


RUN_STEP = {'do': 'run', 'key': ('cell', 0), 'round': 1, 'position': 1, 'redo_of': None, 'kind': 'scheduled',
            'not_before': None}


def test_a_run_s_env_json_holds_the_environment_its_first_session_was_handed(tmp_path, monkeypatch):
    schedule, folder = runner(tmp_path, monkeypatch)
    first = {'PATH': 'C:/Users/me/probe/shim', 'HTTP_PROXY': 'http://127.0.0.1:5000', 'UV_OFFLINE': 1}
    session, calls = stand_in_sessions(schedule, [first, {'PATH': 'second session'}])
    monkeypatch.setattr(schedule, 'session', session)
    assert schedule.execute(dict(RUN_STEP)) == 0
    lines = noise.read_jsonl(folder.folder / noise.log_name(CELLS[0]))
    start = next(x for x in lines if x.get('line') == 'run-start')
    data = json.loads((folder.records / start['env']).read_text(encoding='utf-8'))
    assert data['env'] == {'PATH': 'C:/Users/me/probe/shim', 'HTTP_PROXY': 'http://127.0.0.1:5000', 'UV_OFFLINE': '1'}
    assert data['hook_timeout_s'] == 7 and data['form'] == 'venv-exec'
    assert start['form'] == 'venv-exec' and start['kind'] == 'scheduled' and 'block' not in start


def test_a_resumed_run_s_env_json_holds_the_environment_of_its_first_session_after_the_resume(tmp_path, monkeypatch):
    schedule, folder = runner(tmp_path, monkeypatch)
    folder.run(CELLS[0], run='half', start=50, round_=1, position=1, sessions=1, end=False)
    lines = noise.read_jsonl(folder.folder / noise.log_name(CELLS[0]))
    kept = [x for x in lines if 'line' in x or x['session'] == 'half-s0']
    (folder.folder / noise.log_name(CELLS[0])).write_text(''.join(json.dumps(x) + '\n' for x in kept), encoding='utf-8')
    step = schedule.plan(schedule.state())
    assert step['do'] == 'resume'
    session, calls = stand_in_sessions(schedule, [{'PATH': 'after the resume'}])
    monkeypatch.setattr(schedule, 'session', session)
    assert schedule.execute(step) == 0 and calls == ['reference']
    resume = next(x for x in noise.read_jsonl(folder.folder / noise.log_name(CELLS[0])) if x.get('line') == 'run-resume')
    assert resume['env'].endswith('half-env-2.json')
    assert json.loads((folder.records / resume['env']).read_text(encoding='utf-8'))['env'] == {'PATH': 'after the resume'}


def test_a_stop_asked_during_the_quiet_window_writes_no_run_line(tmp_path, monkeypatch):
    def quiet(seconds=10):
        (folder.folder / latency.STOP_FILE).write_text('', encoding='utf-8')
        return {'start': at(0), 'end': at(10), 'cpu_busy': 0.0}

    schedule, folder = runner(tmp_path, monkeypatch, quiet=quiet)
    session, calls = stand_in_sessions(schedule, [])
    monkeypatch.setattr(schedule, 'session', session)
    assert schedule.execute(dict(RUN_STEP)) == 3
    assert calls == [] and not (folder.folder / noise.log_name(CELLS[0])).exists()


def test_a_session_that_ended_without_its_samples_is_logged_and_counted(tmp_path, monkeypatch):
    schedule, folder = runner(tmp_path, monkeypatch)
    session, calls = stand_in_sessions(schedule, [], fail=(1,))
    monkeypatch.setattr(schedule, 'session', session)
    assert schedule.execute(dict(RUN_STEP)) == 0
    assert calls == ['arm', 'reference', 'reference']
    failed = noise.read_jsonl(folder.folder / latency.FAILED_SESSIONS)
    assert [(x['session'], x['side']) for x in failed] == [('s1', 'reference')]
    end = next(x for x in noise.read_jsonl(folder.folder / noise.log_name(CELLS[0])) if x.get('line') == 'run-end')
    assert end['failed_sessions'] == 1


def test_the_records_report_each_run_s_failed_sessions(tmp_path, monkeypatch):
    cell, schedule, folder, path = one_cell(tmp_path, monkeypatch)
    t = pinned_rounds(schedule, folder, cell)
    folder.append(latency.FAILED_SESSIONS, [{'run': 'r1', 'session': 'x', 'side': 'arm', 'at': at(5)},
                                            {'run': 'r1', 'session': 'y', 'side': 'arm', 'at': at(6)}])
    folder.defender([(-60, t + 10, 'on')])
    proc = run_command(tmp_path, 'probes/latency.py', '--cell-records', str(path))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    found = records_of(folder.out)
    assert found['p8-latency-claude-rule-alone-plugin-cc-frame-venv--1.json']['failed_sessions'] == 2
    assert found['p8-latency-claude-rule-alone-plugin-cc-frame-venv--2.json']['failed_sessions'] == 0
    assert found['p8-latency-claude-rule-alone-plugin-cc-frame-venv-pooled--1.json']['failed_sessions'] == 2


def test_an_opencode_resident_cell_record_says_its_start_falls_in_the_cold_sample(tmp_path, monkeypatch):
    cells = [{'harness': 'opencode', 'latency_cell': 'rule-alone', 'plugin': 'oc-frame-res'},
             {'harness': 'claude', 'latency_cell': 'rule-alone', 'plugin': 'cc-frame-res'}]
    schedule, folder, path = make_schedule(tmp_path, monkeypatch, cells=cells)
    folder.sha = head_sha()
    t = 0.0
    for round_ in (1, 2):
        start = t + (100 if round_ > 1 else 0)
        t = folder.floor(round_, start)
        for position, index in enumerate(order(5, round_, cells), 1):
            t = folder.run(cells[index], run=f'r{round_}-c{index}', start=t + 10, round_=round_, position=position,
                           resident=True, arm_extra={'resident_start_ms': 100.0 + 10 * round_} if index == 0 else None)
        schedule.append_entry({'round': round_, 'kind': 'scheduled', 'start': at(start), 'end': at(t)})
    folder.defender([(-60, t + 10, 'on')])
    proc = run_command(tmp_path, 'probes/latency.py', '--cell-records', str(path))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    found = records_of(folder.out)
    oc = found['p8-latency-opencode-rule-alone-plugin-oc-frame-res-pooled--1.json']
    assert 'cold sample' in oc['session_start_note']
    assert oc['resident_start_ms'] == {'p50': 110.0, 'p95': 120.0}
    cc = found['p8-latency-claude-rule-alone-plugin-cc-frame-res-pooled--1.json']
    assert 'session_start_note' not in cc and 'resident_start_ms' not in cc


# ---- the resident-lifecycle records, from files that carry only the pinned fields and from the runner's own lines


LIFECYCLE_CELLS = [{'harness': 'claude', 'latency_cell': 'rule-alone', 'plugin': 'cc-frame-res'},
                   {'harness': 'opencode', 'latency_cell': 'rule-alone', 'plugin': 'oc-frame-res'}]


def lifecycle_layout(tmp_path, monkeypatch, *, pinned: bool, stub_log: str | None = None):
    """A finished two-round schedule of two resident cells, with one lifecycle line (its pinned fields) per arm
    session; with `stub_log`, every arm sample line names that stub log, as the runner's lines do."""
    cells = LIFECYCLE_CELLS
    schedule, folder, path = make_schedule(tmp_path, monkeypatch, cells=cells)
    folder.sha = head_sha()
    t = 0.0
    lifecycle = []
    for round_ in (1, 2):
        start = t + (100 if round_ > 1 else 0)
        t = folder.floor(round_, start)
        for position, index in enumerate(order(5, round_, cells), 1):
            run = f'r{round_}-c{index}'
            t = folder.run(cells[index], run=run, start=t + 10, round_=round_, position=position, pinned=pinned,
                           resident=True, arm_extra={'stub_log': stub_log} if stub_log else None)
            claude = cells[index]['harness'] == 'claude'
            for k in (0, 3):  # the arm sessions of a run of two sessions per side
                lifecycle.append({'run': run, 'session': f'{run}-s{k}', 'harness': cells[index]['harness'],
                                  'plugin': cells[index]['plugin'], 'port_free': True if claude else None,
                                  'alive_after_sessionstart': True if claude else None,
                                  'gone_within_s': 0.0 if claude else None, 'outlived': 0})
        schedule.append_entry({'round': round_, 'kind': 'scheduled', 'start': at(start), 'end': at(t)})
    folder.append('lifecycle.jsonl', lifecycle)
    folder.defender([(-60, t + 10, 'on')])
    return folder, path


def lifecycle_records_checked(tmp_path, folder, path) -> dict[str, dict]:
    """Run the cell-record command and the checker over every record it wrote; the lifecycle records."""
    proc = run_command(tmp_path, 'probes/latency.py', '--cell-records', str(path))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    found = records_of(folder.out)
    check = subprocess.run([sys.executable, '-B', 'tools/check_probe.py', '--no-binary-check',
                            *(str(folder.out / name) for name in sorted(found))],
                           cwd=REPO, env=env_for(tmp_path), capture_output=True, text=True, check=False)
    assert check.returncode == 0, check.stdout + check.stderr
    lifecycle = {name: data for name, data in found.items() if name.startswith('p8-resident-lifecycle--')}
    assert sorted(lifecycle) == ['p8-resident-lifecycle--1.json', 'p8-resident-lifecycle--3.json']
    for name, data in lifecycle.items():
        assert record.validate(data, records_root=folder.records) == [], name
        assert data['sessions'] == 4 and data['outlived'] == 0
    return lifecycle


def test_pinned_fields_only_the_lifecycle_records_name_the_cell_record_command_and_cite_no_empty_proxy_log(
        tmp_path, monkeypatch):
    """Sample lines without an invocation or a stub log, and lifecycle lines with the pinned fields only: each
    `p8-resident-lifecycle` record states `n/a` with the cell-record command as its invocation, cites the lifecycle
    log alone, reads its resident-port check as inconclusive, and passes the checker."""
    folder, path = lifecycle_layout(tmp_path, monkeypatch, pinned=True)
    for data in lifecycle_records_checked(tmp_path, folder, path).values():
        assert data['permission_setting'] == record.NA
        assert data['invocation'] == f'probes/latency.py --cell-records {path.name}'
        assert set(data['evidence_paths']) == {'lifecycle_log'}
        assert data['verdict'] == 'inconclusive' and data['resident_port_requests'] is None
    assert not (folder.out / 'lifecycle').exists()


def test_the_lifecycle_records_of_the_runner_s_lines_cite_the_proxy_log_and_keep_the_harness_s_setting(
        tmp_path, monkeypatch):
    """The runner's own lines name the run command line and each session's stub log: the records keep the
    harness's permission setting, cite the proxy log built from those stub logs, and pass."""
    stub = 'pr08/sessions/stub.jsonl'
    folder, path = lifecycle_layout(tmp_path, monkeypatch, pinned=False, stub_log=stub)
    (folder.records / stub).parent.mkdir(parents=True)
    (folder.records / stub).write_text(json.dumps({'kind': 'POST', 'path': '/v1/messages', 'body': {}}) + '\n',
                                       encoding='utf-8')
    for data in lifecycle_records_checked(tmp_path, folder, path).values():
        assert data['permission_setting'] == record.permission_setting(data['harness'])
        assert data['invocation'].startswith(BIN[data['harness']])
        assert set(data['evidence_paths']) == {'proxy_log', 'lifecycle_log'}
        assert data['verdict'] == 'pass' and data['resident_port_requests'] == 0


# ---- a schedule session hands the resident's settling the session span the runner measured


def test_a_schedule_session_hands_the_resident_s_settling_the_session_span_it_measured(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from probes import paths

    cells = [{'harness': 'claude', 'latency_cell': 'rule-alone', 'plugin': 'cc-frame-res'}]
    schedule, folder, path = make_schedule(tmp_path, monkeypatch, cells=cells, sessions=1)
    schedule.sha = 'a' * 40
    home = tmp_path / 'home'
    (home / 'resident').mkdir(parents=True)
    (home / 'resident' / 'trace.jsonl').write_text('', encoding='utf-8')
    evidence = tmp_path / 'evidence'
    evidence.mkdir()
    session = SimpleNamespace(folder=tmp_path / 'sched-session-1', test_home=home, evidence=evidence, env={})
    stub = SimpleNamespace(stop=lambda: None, log_path=folder.out / 'stub.jsonl', timing={})
    monkeypatch.setattr(latency, 'open_timed_session', lambda *a, **k: SimpleNamespace(session=session, stub=stub,
                                                                                         conversation='main'))
    monkeypatch.setattr(latency.stub_model, 'ensure_log', lambda p: None)
    monkeypatch.setattr(latency.stub_model, 'read_log', lambda p: [])
    monkeypatch.setattr(latency, 'session_samples', lambda *a: [
        {'start': at(i), 'ms': 10.0, 'cold': i == 0, 'excluded': False, 'index': i, 'call_id': f'c{i}'}
        for i in range(8)])
    seen = {'spans': [], 'launched': []}

    def settle(test_home, facts, allowance_s=paths.RESIDENT_ALLOWANCE_S, *, span=None):
        seen['spans'].append(span)
        return {'port_free': True, 'outlived': 0, 'ended': 'exited'}

    def launch(s, h):
        seen['launched'].append(time.time())
        return paths.Launch(invocation='claude -p x', exit_code=0, seconds=1.0,
                            facts={'hook_timeout_s': 5, 'resident_trace': 'resident/trace.jsonl',
                                   'resident_port': 24001, 'resident_pid': None, 'port_free': True})

    monkeypatch.setattr(paths, 'settle_resident', settle)
    arm = latency.Arm('plugin', 'probes/plugins/cc-frame-res', object(), extra={'form': 'resident',
                                                                                'probe_path': 'frame'})
    arm.home = lambda s, cell: home
    arm.launch = launch
    base = {'run': 'r1', 'harness': 'claude', 'latency_cell': 'rule-alone', 'arm': 'plugin',
            'loaded': 'probes/plugins/cc-frame-res', 'round': 1, 'position': 1}
    assert schedule.session(('cell', 0), arm, 'r1', base, 'arm') is not None
    (span,), (launched,) = seen['spans'], seen['launched']
    assert span is not None and span[0] <= launched <= span[1]
