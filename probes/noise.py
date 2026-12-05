"""The replicate noise model's statistics and rules, and the latency difference between the frame and the bridge.

`python probes/noise.py difference <schedule file>` builds the latency difference of the frame and the bridge from the
cell records of a schedule that `probes/latency.py --cell-records` wrote, and writes `<prefix>-latency-difference`.
Exits 0 when it wrote the record, 1 when it could not (no four cells, a record missing, a record that exists), 2 on
a setup error.

The rest is read by `probes/latency.py`, whose schedule mode runs a schedule and writes its cell records:

- a run is `{run, round, position, redo_of, arm, reference}`, `arm` and `reference` the lists of its sessions in
  session order, each the list of that session's non-excluded warm samples in ms;
- the pooled estimator: the nearest-rank p95 of all arm warm samples of the runs minus that of all their reference
  warm samples;
- the two-level percentile bootstrap: `resamples` resamples with one `random.Random(seed)`, each drawing the runs
  with `choices(runs, k=len(runs))`, then for each drawn run in turn its arm sessions with `choices` and then its
  reference sessions the same way, each session whole; a resample that draws no arm sample or no reference sample
  has no statistic and is left out; the interval's ends are the nearest-rank 2.5th and 97.5th percentiles;
- the round order: `random.Random(seed * 1000 + round).sample(cells, len(cells))`, as indices into the cells;
- the voiding rule, from the run lines, the recorded windows, the Defender attestation windows and the threshold;
- the voids not redone of a cell, its added rounds and "no verdict for this form".
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
import tomllib
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

RESAMPLES = 10000
DIFFERENCE_CELLS = ('frame-claude', 'frame-opencode', 'bridge-claude', 'bridge-opencode')
QUIET_REASONS = ('window', 'battery', 'quiet-before', 'quiet-after', 'defender')


# ---- percentiles and the estimator


def nearest_rank(values: list[float], q: float) -> float:
    """The nearest-rank q-th percentile: the value of rank ceil(q * n) in the sorted values."""
    ordered = sorted(values)
    rank = max(1, math.ceil(round(q * len(ordered), 9)))
    return ordered[rank - 1]


def _flat(sessions: list[list[float]]) -> list[float]:
    return [x for session in sessions for x in session]


def pooled(runs: list[dict]) -> dict | None:
    """The warm added p50 and p95 of the runs pooled: arm statistic minus reference statistic. None when either side
    has no sample."""
    arm = [x for run in runs for x in _flat(run['arm'])]
    ref = [x for run in runs for x in _flat(run['reference'])]
    if not arm or not ref:
        return None
    return {'p50': nearest_rank(arm, 0.5) - nearest_rank(ref, 0.5),
            'p95': nearest_rank(arm, 0.95) - nearest_rank(ref, 0.95)}


def two_level_interval(runs: list[dict], *, seed: int, resamples: int = RESAMPLES) -> tuple[float, float] | None:
    """The two-level percentile-bootstrap 95% interval of the pooled warm added p95 (module docstring). None when no
    resample has a statistic."""
    if not runs:
        return None
    rng = random.Random(seed)
    stats = []
    for _ in range(resamples):
        arm: list[float] = []
        ref: list[float] = []
        for run in rng.choices(runs, k=len(runs)):
            for session in rng.choices(run['arm'], k=len(run['arm'])) if run['arm'] else []:
                arm.extend(session)
            for session in rng.choices(run['reference'], k=len(run['reference'])) if run['reference'] else []:
                ref.extend(session)
        if arm and ref:
            stats.append(nearest_rank(arm, 0.95) - nearest_rank(ref, 0.95))
    if not stats:
        return None
    return nearest_rank(stats, 0.025), nearest_rank(stats, 0.975)


# ---- the round order


def round_order(seed: int, round_: int, cells: list) -> list[int]:
    """The order of the cells (indices into `cells`, from 0) in round `round_`, drawn as
    `random.Random(seed * 1000 + round).sample(cells, len(cells))`."""
    drawn = random.Random(seed * 1000 + round_).sample(cells, len(cells))
    taken: set[int] = set()
    order = []
    for cell in drawn:
        index = next(i for i, c in enumerate(cells) if c is cell and i not in taken)
        taken.add(index)
        order.append(index)
    return order


# ---- the voiding rule


def stamp(value: str) -> float:
    """An ISO 8601 time, with a UTC offset or `Z`, as POSIX seconds."""
    return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()


def _lines(lines: dict) -> list[dict]:
    return [x for x in (lines.get('start'), *lines.get('resumes', []), lines.get('end')) if x]


def run_span(lines: dict) -> tuple[float, float]:
    """A run's span: from the start of the quiet window on its `run-start` line to the end of the quiet window on its
    `run-end` line, covering its `run-resume` lines' quiet windows; a run without its `run-end` line yet runs to its
    last line."""
    points = []
    for line in _lines(lines):
        quiet = line.get('quiet') or {}
        points += [stamp(t) for t in (quiet.get('start'), quiet.get('end')) if t]
        points.append(stamp(line['start']))
    return min(points), max(points)


def defender_windows(lines: dict, defender: list[dict]) -> tuple[list[dict], bool, bool]:
    """The Defender attestation windows the run's lines fall in, whether every line lies in a closed window whose end
    reads `on` (attested), and whether a line lies in the open window (pending)."""
    found: list[dict] = []
    attested, pending = True, False
    for line in _lines(lines):
        at = stamp(line['start'])
        window = None
        for entry in defender:
            start = stamp(entry['start']['at'])
            end = entry.get('end')
            if start <= at and (end is None or at <= stamp(end['at'])):
                window = entry
                break
        if window is None:
            attested = False
            continue
        if window not in found:
            found.append(window)
        if window.get('end') is None:
            pending = True
        elif window['end'].get('state') != 'on':
            attested = False
    return found, attested, pending


def void_reasons(lines: dict, *, windows: list[dict], defender: list[dict], threshold: float) -> tuple[list[str], bool]:
    """The void reasons of one gated run, in the order `window`, `battery`, `quiet-before`, `quiet-after`, `defender`,
    and whether the run is pending (a line in the open measurement window: the window rule cannot decide it yet).
    `lines` is `{start, resumes, end}`, the run's run lines; `windows` the recorded windows of other runs; `defender`
    the attestation windows of `defender.json`."""
    reasons = []
    low, high = run_span(lines)
    if any(stamp(w['start']) <= high and low <= stamp(w['end']) for w in windows):
        reasons.append('window')
    if any(line.get('ac_power') == 'offline' for line in _lines(lines)):
        reasons.append('battery')
    before = [lines.get('start'), *lines.get('resumes', [])]
    if any(line and (line.get('quiet') or {}).get('cpu_busy', 0) > threshold for line in before):
        reasons.append('quiet-before')
    end = lines.get('end')
    if end and (end.get('quiet') or {}).get('cpu_busy', 0) > threshold:
        reasons.append('quiet-after')
    _found, attested, pending = defender_windows(lines, defender)
    if not pending and not attested:
        reasons.append('defender')
    return reasons, pending


# ---- voids not redone, added rounds and no verdict


def _void(run: dict | None) -> bool:
    return bool(run and run.get('void'))


def voids_not_redone(slots: list[dict], added: list[dict]) -> int:
    """A cell's voids not redone: its round slots whose run is void and whose redo run, if any, is void too, less
    one for each valid run of its added rounds (never below 0). Each slot is `{void, redo}`, `redo` the redo run's
    `{void}` or None; each added run is `{void}`."""
    count = sum(1 for slot in slots if slot.get('void') and (slot.get('redo') is None or _void(slot['redo'])))
    made_up = sum(1 for run in added if not run.get('void'))
    return max(0, count - made_up)


def next_added_cell(counts: dict, added: dict):
    """The cell whose added round runs next: the first cell, in order, with more than one void not redone and no
    added round yet; else the first such cell with one added round; else None. `counts` maps each cell to its voids
    not redone, `added` to the added rounds it has run."""
    for so_far in (0, 1):
        for cell, count in counts.items():
            if count > 1 and added.get(cell, 0) == so_far:
                return cell
    return None


def no_verdict(count: int, *, added_rounds: int) -> bool:
    """A cell reads "no verdict for this form" when it still has more than one void not redone after its two added
    rounds."""
    return count > 1 and added_rounds >= 2


# ---- the latency difference


def difference(cells: dict, *, all_rounds: list[int], seed: int, resamples: int = RESAMPLES) -> dict:
    """The latency difference between the frame and the bridge: `cells` maps each of frame-claude, frame-opencode,
    bridge-claude and bridge-opencode to its valid runs by round (a run is the module's run). The eligible rounds are
    those in which all four cells have a valid run; the statistic is the worse harness's warm added p95 of the frame
    minus the bridge's."""
    eligible = sorted(set.intersection(*(set(cells[name]) for name in DIFFERENCE_CELLS)))
    left_out = len([r for r in set(all_rounds) | set().union(*(set(cells[n]) for n in DIFFERENCE_CELLS))
                    if r not in eligible])

    def statistic(rounds: list[int], rng: random.Random | None) -> float | None:
        arm = {name: [] for name in DIFFERENCE_CELLS}
        ref = {name: [] for name in DIFFERENCE_CELLS}
        for round_ in rounds:
            for name in DIFFERENCE_CELLS:
                run = cells[name][round_]
                for side, into in (('arm', arm), ('reference', ref)):
                    sessions = run[side]
                    drawn = (rng.choices(sessions, k=len(sessions)) if sessions else []) if rng else sessions
                    for session in drawn:
                        into[name].extend(session)
        if any(not arm[n] or not ref[n] for n in DIFFERENCE_CELLS):
            return None
        added = {n: nearest_rank(arm[n], 0.95) - nearest_rank(ref[n], 0.95) for n in DIFFERENCE_CELLS}
        return (max(added['frame-claude'], added['frame-opencode'])
                - max(added['bridge-claude'], added['bridge-opencode']))

    point = statistic(eligible, None) if eligible else None
    ci95 = [None, None]
    if eligible:
        rng = random.Random(seed)
        stats = []
        for _ in range(resamples):
            value = statistic(rng.choices(eligible, k=len(eligible)), rng)
            if value is not None:
                stats.append(value)
        if stats:
            ci95 = [nearest_rank(stats, 0.025), nearest_rank(stats, 0.975)]
    return {'eligible_rounds': eligible, 'rounds_left_out': left_out, 'point': point, 'ci95': ci95}


# ---- schedule files and sample logs


def load_schedule(path: Path) -> dict:
    with open(path, 'rb') as handle:
        data = tomllib.load(handle)
    for key in ('seed', 'threshold', 'scheduled_rounds', 'sessions', 'gap_minutes', 'cells'):
        if key not in data:
            raise ValueError(f'{path}: the schedule file has no {key!r}')
    data.setdefault('reported', [])
    data.setdefault('rounds', [])
    for cell in [*data['cells'], *data['reported']]:
        if ('path' in cell) == ('plugin' in cell):
            raise ValueError(f'{path}: a cell names exactly one of path and plugin: {cell}')
    return data


def cell_folder(cell: dict) -> str:
    """The path or plugin folder a cell names."""
    return cell.get('plugin') or cell['path']


def log_name(cell: dict) -> str:
    """The sample log of a cell or reported entry: `<harness>-<latency_cell>-<path or plugin folder>.jsonl`."""
    return f'{cell["harness"]}-{cell["latency_cell"]}-{cell_folder(cell)}.jsonl'


def read_jsonl(path: Path) -> list[dict]:
    try:
        text = Path(path).read_text(encoding='utf-8')
    except OSError:
        return []
    found = []
    for line in text.splitlines():
        if line.strip():
            try:
                found.append(json.loads(line))
            except ValueError:
                continue
    return found


def runs_of(lines: list[dict]) -> dict[str, dict]:
    """The runs of a sample log, in the order they started: each `{run, round, position, redo_of, start, resumes,
    end, samples}`, with its run lines and its sample lines."""
    runs: dict[str, dict] = {}
    for line in lines:
        name = line.get('run')
        if name is None:
            continue
        run = runs.setdefault(name, {'run': name, 'round': None, 'position': None, 'redo_of': None, 'start': None,
                                     'resumes': [], 'end': None, 'samples': []})
        kind = line.get('line')
        if kind == 'run-start':
            run.update(start=line, round=line.get('round'), position=line.get('position'), redo_of=line.get('redo_of'))
        elif kind == 'run-resume':
            run['resumes'].append(line)
        elif kind == 'run-end':
            run['end'] = line
        elif kind is None:
            run['samples'].append(line)
    return runs


def sessions_of(samples: list[dict], *, reference: bool, cold: bool = False) -> list[list[float]]:
    """The sessions of one side, in session order, each the list of its non-excluded samples (warm, or cold) in ms."""
    order: dict[str, list[float]] = {}
    for sample in samples:
        if bool(sample.get('reference')) != reference:
            continue
        bucket = order.setdefault(sample['session'], [])
        if bool(sample.get('cold')) == cold and not sample.get('excluded'):
            bucket.append(sample['ms'])
    return list(order.values())


def as_run(run: dict) -> dict:
    """A run of a sample log as the statistics read it."""
    return {'run': run['run'], 'round': run['round'], 'position': run['position'], 'redo_of': run['redo_of'],
            'arm': sessions_of(run['samples'], reference=False), 'reference': sessions_of(run['samples'], reference=True)}


# ---- the difference command


def _records(task: Path) -> list[tuple[Path, dict]]:
    found = []
    for path in sorted(task.glob('*--*.json')):
        try:
            found.append((path, json.loads(path.read_text(encoding='utf-8'))))
        except (OSError, ValueError):
            continue
    return found


def _cell_path(data: dict) -> str | None:
    return data.get('path') if data.get('arm') == 'plugin' else data.get('arm')


def difference_record(schedule_path: Path, *, records: Path, task: str, prefix: str) -> dict:
    """The fields of `<prefix>-latency-difference`, from the cell records of the schedule in `records/<task>/`."""
    schedule = load_schedule(schedule_path)
    folder = records / task
    wanted = {(c['harness'], c['latency_cell'], cell_folder(c)) for c in schedule['cells']}
    chosen: dict[str, tuple[Path, dict]] = {}
    for path, data in _records(folder):
        if data.get('run') != 'pooled' or not data.get('noise_model') or data.get('latency_cell') != 'rule-alone':
            continue
        loaded = data.get('loaded', '')
        name = loaded.rstrip('/').rsplit('/', 1)[-1]
        name = name[:-3] if name.endswith('.py') else name
        if (data.get('harness'), 'rule-alone', name) not in wanted:
            continue
        key = f'{_cell_path(data)}-{data.get("harness")}'
        if key not in DIFFERENCE_CELLS:
            continue
        if key in chosen:
            raise ValueError(f'two cell records for {key}: {chosen[key][0].name} and {path.name}')
        chosen[key] = (path, data)
    missing = [k for k in DIFFERENCE_CELLS if k not in chosen]
    if missing:
        raise ValueError(f'no cell record for {", ".join(missing)} in {folder}')
    cells, logs = {}, []
    for key in DIFFERENCE_CELLS:
        path, data = chosen[key]
        valid = {r['run'] for r in data.get('runs', []) if not r.get('void')}
        scheduled = {r['run'] for r in data.get('runs', []) if r.get('round') is not None
                     and r['round'] <= schedule['scheduled_rounds']}
        by_round = {}
        for log in data['evidence_paths']['sample_log'] if isinstance(data['evidence_paths']['sample_log'], list) \
                else [data['evidence_paths']['sample_log']]:
            if log not in logs:
                logs.append(log)
            for run in runs_of(read_jsonl(records / log)).values():
                if run['run'] in valid and run['run'] in scheduled:
                    by_round[run['round']] = as_run(run)
        cells[key] = by_round
    all_rounds = sorted({e['round'] for e in schedule['rounds'] if e.get('kind') in ('scheduled', 'added')}
                        | set(range(1, schedule['scheduled_rounds'] + 1)))
    seed = int(schedule['seed'])
    got = difference(cells, all_rounds=all_rounds, seed=seed)
    crafts = [v[1].get('craft_collection_sha') for v in chosen.values() if v[1].get('craft_collection_sha')]
    return {'chosen': {k: v[0] for k, v in chosen.items()}, 'logs': logs, 'seed': seed, 'crafts': crafts, **got}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The noise model's latency difference between the frame and the bridge.")
    sub = parser.add_subparsers(dest='command', required=True)
    diff = sub.add_parser('difference', help='write <prefix>-latency-difference from a schedule\'s cell records')
    diff.add_argument('schedule')
    args = parser.parse_args(argv)
    from probes import homes, record, stub_model
    from probes.homes import sessions

    try:
        settings = homes.settings()
        task = homes.task_of(settings.probe_root)
        prefix = homes.probe_prefix(task)
        out = settings.records / task
        got = difference_record(Path(args.schedule), records=settings.records, task=task, prefix=prefix)
        sha, dirty = sessions.toolframe_sha()
        craft = next(iter(got['crafts']), None) or sessions.craft_sha(settings)
    except (homes.SetupError, KeyError, OSError, tomllib.TOMLDecodeError) as error:
        print(f'setup error: {error}', file=sys.stderr)
        return 2
    except ValueError as error:
        print(f'no difference: {error}', file=sys.stderr)
        return 1
    probe = f'{prefix}-latency-difference'
    if (out / f'{probe}--1.json').exists():
        print(f'the record {probe}--1.json exists; the command never overwrites a record', file=sys.stderr)
        return 1
    windows = [{'start': x['start'], 'end': x['end']} for x in read_jsonl(out / 'latency' / 'windows.jsonl')]
    point, ci95 = got['point'], got['ci95']
    verdict = 'pass' if point is not None and None not in ci95 else 'inconclusive'
    rel = {k: Path(v).resolve().relative_to(settings.records.resolve()).as_posix() for k, v in got['chosen'].items()}
    extra = {'latency_cell': 'rule-alone', 'run': 'difference', 'seed': got['seed'], 'windows': windows,
             'cells': rel, 'eligible_rounds': got['eligible_rounds'], 'rounds_left_out': got['rounds_left_out'],
             'difference_ms': {'point': None if point is None else round(point, 3),
                               'ci95': [None if x is None else round(x, 3) for x in ci95]},
             'toolframe_dirty': dirty}
    rec = record.Record(
        harness=record.NA, harness_version=record.NA, binary_path=record.NA, probe_id=probe, rep_id=1,
        command='echo toolframe-probe',
        expected={'statistic': "worse harness's warm added p95, frame minus bridge", 'resamples': RESAMPLES},
        observed={'eligible_rounds': got['eligible_rounds'], 'rounds_left_out': got['rounds_left_out'],
                  'difference_ms': extra['difference_ms']},
        verdict=verdict, evidence_paths={'sample_log': got['logs']}, permission_setting=record.NA,
        invocation=f'probes/noise.py difference {Path(args.schedule).name}', resolved_pip_path=record.NA,
        toolframe_sha=sha, craft_collection_sha=craft, stub_version=stub_model.STUB_VERSION, extra=extra)
    path = record.write(rec, out)
    print(f'{path.name}: {verdict}; difference {extra["difference_ms"]}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
