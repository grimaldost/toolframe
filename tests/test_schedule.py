"""The schedule mode of `probes/latency.py` on fixed files: what the runner does next from the sample logs, the floor
log and the schedule file (the round order with the floor cell first, the gap between rounds, the resume, the redo
block, the added rounds and the reported cells), the instrument readings, and the cell-record and difference commands
on fixed logs, among them a schedule with a reported entry and a schedule file inside the repository."""

from __future__ import annotations

import json
import os
import subprocess
import sys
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
            end=True, resident=False, pip_denied=True) -> float:
        """Write one run's lines (a quiet window of 10 s before `start`, sessions alternating arm, reference,
        reference, arm) and its env.json; the time after its run-end line."""
        harness = cell['harness']
        folder = noise.cell_folder(cell)
        arm = 'plugin' if 'plugin' in cell else cell['path']
        loaded = f'probes/plugins/{folder}' if 'plugin' in cell else f'probes/paths/{folder}.py'
        name = noise.log_name(cell)
        env_rel = f'{self.task}/latency/{run}-env.json'
        (self.records / env_rel).write_text(json.dumps({
            'run': run, 'toolframe_sha': self.sha, 'craft_collection_sha': CRAFT, 'harness': harness,
            'harness_version': VERSION[harness], 'binary_path': BIN[harness], 'hook_timeout_s': 30,
            'model': 'stub', 'interpreter': 'C:/Users/me/python/python.exe'}) + '\n', encoding='utf-8')
        base = {'run': run, 'toolframe_sha': self.sha, 'harness': harness, 'latency_cell': cell['latency_cell'],
                'arm': arm, 'loaded': loaded, 'round': round_, 'position': position}
        lines = [{**base, 'line': 'run-start', 'start': at(start), 'redo_of': redo_of, 'kind': kind, 'block': block,
                  'quiet': {'start': at(start - 10), 'end': at(start), 'cpu_busy': busy_before},
                  'ac_power': power, 'other_processes': 0, 'env': env_rel}]
        t = start + 1
        invocation = f'{BIN[harness]} -p "Run it." {record.permission_setting(harness)}'
        for k in range(2 * sessions):
            side = latency.SIDES[k % 4]
            session = f'{run}-s{k}'
            for i in range(8):
                ms = (arm_ms if side == 'arm' else ref_ms) + i + k
                call = f'call_{session}_{i}'
                line = {**base, 'start': at(t), 'ms': ms, 'cold': i == 0, 'reference': side == 'reference',
                        'session': session, 'excluded': False, 'excluded_why': None, 'session_cpu_busy': 0.1,
                        'call_id': call, 'cold_after_canary': False, 'invocation': invocation,
                        'session_start_ms': 900.0 if side == 'arm' else 800.0,
                        'pip_denied': pip_denied if side == 'arm' else False}
                if resident and side == 'arm':
                    line['resident_tool_use_id'] = call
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
    assert (step['do'], step['key'], step['round'], step['position'], step['redo_of'], step['kind'], step['block']) == (
        'run', ('cell', victim), 2, 1, f'r2-c{victim}', 'redo', 1)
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
            assert step['do'] == 'run' and step['kind'] == 'redo' and step['block'] == 1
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
                    'kind': 'reported', 'block': None, 'not_before': None}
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
