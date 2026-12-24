"""The latency harness: `python probes/latency.py --harness <claude|opencode> --cell <rule-alone|all-plugins>
--warm N --cold N (--path <baseline|frame|bridge|shipped|typed> | --plugin <folder>) [--log FILE] [--seed N]`.

It measures the added latency of one arm per tool call. `--path` loads `probes/paths/<path>.py` and nothing else of
that package (`shipped` is the bridge adapter's shipped arm; `typed` is the typed bridge, the adapter in opencode and
the plugins loaded natively in Claude Code); `--plugin` loads one probe plugin of
`probes/plugins/`. Each session is a fresh harness start, in a test home under `TOOLFRAME_PROBE_ROOT`, against the
stub model, whose script asks the harness's shell tool (Claude Code `Bash`, opencode `shell`, or `--tool`) to run
`echo toolframe-probe` 8 times in the main conversation: the first call is a cold sample, the next 7 warm ones.
Sessions alternate between the arm's home and the no-hook reference of the same cell, one harness process alive at a
time, until each side has at least `--cold` cold and `--warm` warm samples counted (a sample whose call was not
answered with the command's output has the wrong verdict: it is excluded and counted).

A sample spans from the moment the stub finished sending the response carrying the tool call to the moment it read
the next request carrying that call's result, so every hook firing on the call falls inside it. The samples go to an
append-only sample log (JSON lines, by default `TOOLFRAME_RECORDS/<task>/latency/<run>.jsonl`), one session's lines
at a time and only once the session has ended; `--log` on an existing log resumes its run: it keeps the lines whose
commit holds the same `probes/latency.py` and `probes/plugins/` as HEAD, keeps the run id, and begins with the side
the alternation needs next.

When the run has its samples it writes one latency record, `<prefix>-latency-<harness>-<cell>-<arm>[-<folder>]`, with
the counts, the excluded samples, the added p50 and p95 (arm minus reference) of the warm and the cold samples, the
percentile-bootstrap 95% interval of each added p95 (10000 resamples of each set, independently, with
`random.Random(seed).choices`), the seed, and the windows of the other runs this task noted
(`TOOLFRAME_RECORDS/<task>/latency/windows.jsonl`). Exits 0 when the record passes, 1 when it does not, 2 on a setup
error.

The schedule mode runs the replicate noise model (runs of sessions in measurement rounds, read with a pooled
estimator and a two-level bootstrap), with its statistics in `probes/noise.py`:

- `--schedule <schedule file>`, the runner: runs the schedule, or what remains of it, in this process: the scheduled
  rounds in their drawn order with the floor cell first and `gap_minutes` between rounds, then a redo block of every
  void slot not yet redone, then the added rounds of the cells with more than one void not redone, then the
  reported cells once each. Each run is `sessions` sessions per side, alternating arm, reference, reference, arm,
  each session a fresh harness start whose stub asks for the probe command 8 times (one cold, 7 warm samples) and
  then for `pip install requests`, whose decision each sample line of the session carries (`pip_denied`). It writes
  the run lines, the sample lines, `floor.jsonl`, `lifecycle.jsonl`, an env.json per run start or resume, and the
  file's `rounds`. Before each session it checks for the `stop` file of the task's `latency/` folder (deleting it
  and exiting 3) and that the last window of `defender.json` is open (else exit 3). Exit 0 when the schedule ended.
- `--cell-records <schedule file>`: applies the voiding rule to every gated run and writes, once, the per-run latency
  records, the cell records (`run` `pooled`), the reported cells' records, the `<prefix>-floor` records and, for the
  prefix `p8`, `p8-resident-lifecycle`. Exit 0 when it wrote them, 4 when runs remain, 5 when a window is open or a
  run is pending, 1 when a record it would write exists.
- `--idle-reading`: one reading of each instrument signal on the idle machine, written as `<prefix>-idle-reading`.

In opencode, an arm sample of the `typed` path counts only when the runner's log of its session (the file the launch
facts name as `bridge_log`, relative to the test home) shows, on the lines whose `call_id` is the sample's call, each
PreToolUse and PostToolUse entry the list admits for the session's plugin roots and the `shell` type, with a
deciding ending: a sample that does not is excluded as `bridge-log`, and in the schedule mode a gated run with such an
arm sample is void with the reason `bridge-log`. The typed cell's pooled record carries the veto, `veto_ms` 1000,
in place of the probe round's budget.

The instrument reads the CPU times through GetSystemTimes, the AC line state through GetSystemPowerStatus, and the
process table through the Tool Help snapshot, with ctypes, from Python's standard library only.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import platform
import random
import shutil
import subprocess
import sys
import threading
import time
import zlib
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from probes import homes, noise, paths, record, shims, stub_model  # noqa: E402
from probes.homes import sessions  # noqa: E402

PROBE_COMMAND = 'echo toolframe-probe'
PROBE_OUTPUT = 'toolframe-probe'
CALLS = 8
RESAMPLES = 10000
CELLS = ('rule-alone', 'all-plugins')
TOOLS = {'claude': 'Bash', 'opencode': 'shell'}
# The code a sample names: the harness, its probe plugins, the bridge it measures and the refusal paths it loads.
WATCHED = ('probes/latency.py', 'probes/plugins/', 'toolframe/bridge/', 'probes/paths/', 'toolframe/launcher/',
           'probes/stub_model/', 'probes/homes/', 'probes/shims/')
WIRE = {'claude': 'anthropic', 'opencode': 'chat'}
TYPED = 'typed'
TYPED_VETO_MS = 1000
CHECKED_EVENTS = {'PreToolUse': 'pre', 'PostToolUse': 'post'}
DECIDED = ('deny', 'ask', 'no-opinion')
BRIDGE_LOG = 'bridge-log'


# ---- statistics


def nearest_rank(values: list[float], q: float) -> float:
    """The nearest-rank q-th percentile: the value of rank ceil(q * n) in the sorted values."""
    ordered = sorted(values)
    rank = max(1, math.ceil(round(q * len(ordered), 9)))
    return ordered[rank - 1]


def bootstrap_interval(arm: list[float], ref: list[float], *, seed: int, resamples: int = RESAMPLES) -> tuple[float, float]:
    """The percentile-bootstrap 95% interval of p95(arm) - p95(ref): each set resampled independently, `resamples`
    times, arm then reference, with one `random.Random(seed)`; the interval's ends are the nearest-rank 2.5th and
    97.5th percentiles of the differences."""
    rng = random.Random(seed)
    diffs = []
    for _ in range(resamples):
        a = rng.choices(arm, k=len(arm))
        r = rng.choices(ref, k=len(ref))
        diffs.append(nearest_rank(a, 0.95) - nearest_rank(r, 0.95))
    return nearest_rank(diffs, 0.025), nearest_rank(diffs, 0.975)


def added(arm: list[float], ref: list[float], *, seed: int, resamples: int = RESAMPLES) -> dict:
    if not arm or not ref:
        return {'p50': None, 'p95': None, 'ci95': [None, None]}
    low, high = bootstrap_interval(arm, ref, seed=seed, resamples=resamples)
    return {'p50': round(nearest_rank(arm, 0.5) - nearest_rank(ref, 0.5), 3),
            'p95': round(nearest_rank(arm, 0.95) - nearest_rank(ref, 0.95), 3),
            'ci95': [round(low, 3), round(high, 3)]}


def spread(values: list[float]) -> dict:
    if not values:
        return {'p50': None, 'p95': None, 'max': None}
    return {'p50': nearest_rank(values, 0.5), 'p95': nearest_rank(values, 0.95), 'max': max(values)}


# ---- the samples of one session


def answered(text: str | None) -> bool:
    return text is not None and any(part.strip() == PROBE_OUTPUT for part in text.splitlines())


def _timing(timing: dict, n) -> dict:
    return timing.get(n) or timing.get(str(n)) or {}


def iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def session_samples(log: list[dict], timing: dict, wire: str, conversation: str, count: int) -> list[dict] | None:
    """The `count` samples of one session, in call order, or None when a call was never made or never answered."""
    samples = []
    for index in range(count):
        wanted = stub_model.call_id(wire, conversation, index)
        reply = next((e for e in log if (e.get('reply') or {}).get('id') == wanted), None)
        result = stub_model.tool_result(log, wanted)
        if reply is None or result is None:
            return None
        sent = _timing(timing, reply.get('n')).get('sent')
        recv = _timing(timing, log[result[2]].get('n')).get('recv')
        if sent is None or recv is None:
            return None
        samples.append({'start': iso(sent), 'ms': round((recv - sent) * 1000, 3), 'cold': index == 0,
                        'excluded': bool(result[1]) or not answered(result[0]), 'index': index, 'call_id': wanted})
    return samples


# ---- the sample log


def append_session(log: Path, lines: list[dict]) -> None:
    """Append one ended session's lines to the log, in one write."""
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, 'a', encoding='utf-8', newline='\n') as handle:
        handle.write(''.join(json.dumps(item) + '\n' for item in lines))


def read_lines(log: Path) -> list[dict]:
    try:
        text = Path(log).read_text(encoding='utf-8')
    except OSError:
        return []
    return [json.loads(x) for x in text.splitlines() if x.strip()]


def kept_lines(log: Path, matches) -> list[dict]:
    """The log's lines whose commit `matches` (holds HEAD's latency harness and probe plugins)."""
    verdicts: dict[str, bool] = {}
    kept = []
    for item in read_lines(log):
        sha = item.get('toolframe_sha', '')
        if sha not in verdicts:
            verdicts[sha] = bool(matches(sha))
        if verdicts[sha]:
            kept.append(item)
    return kept


def refuse_uncommitted(*, dirty: bool, allow_dirty: bool) -> None:
    """Refuse a run, first or resumed, while the watched set holds uncommitted changes, since its samples must name
    their code; `--allow-dirty` lets it run."""
    if not dirty or allow_dirty:
        return
    changed = subprocess.run(['git', '-C', str(REPO), 'status', '--porcelain', '--', *WATCHED],
                             capture_output=True, text=True, check=True).stdout.strip()
    if changed:
        raise homes.SetupError(f'uncommitted changes under {", ".join(WATCHED)}: samples must name their code')


def tree_matches(sha: str) -> bool:
    """Whether commit `sha` holds the same latency harness and probe plugins as HEAD."""
    proc = subprocess.run(['git', '-C', str(REPO), 'diff', '--quiet', sha, 'HEAD', '--', *WATCHED],
                          capture_output=True, check=False)
    return proc.returncode == 0


def _sessions(lines: list[dict], run: str, reference: bool) -> set[str]:
    return {x['session'] for x in lines if x['run'] == run and bool(x['reference']) == reference}


def next_side(lines: list[dict], run: str) -> str:
    """The side the alternation needs next: the arm, unless it has run more sessions than the reference."""
    return 'reference' if len(_sessions(lines, run, False)) > len(_sessions(lines, run, True)) else 'arm'


def _counted(lines: list[dict], run: str, reference: bool, cold: bool) -> list[float]:
    return [x['ms'] for x in lines if x['run'] == run and bool(x['reference']) == reference
            and bool(x['cold']) == cold and not x['excluded']]


def done(lines: list[dict], run: str, *, warm: int, cold: int) -> bool:
    return all(len(_counted(lines, run, side, False)) >= warm and len(_counted(lines, run, side, True)) >= cold
               for side in (False, True))


def _parse(value: str) -> float:
    return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()


def overlapping(lines: list[dict], windows: list[dict]) -> list[dict]:
    spans = [(_parse(x['start']), _parse(x['start']) + x['ms'] / 1000) for x in lines]
    found = []
    for window in windows:
        start, end = _parse(window['start']), _parse(window['end'])
        if any(a <= end and start <= b for a, b in spans):
            found.append(window)
    return found


def group_fields(lines: list[dict], *, seed: int, resamples: int = RESAMPLES, windows: list[dict]) -> dict:
    """The latency fields of one group of samples (one run, harness, cell, arm and loaded)."""
    run = lines[0]['run'] if lines else ''
    sets = {(side, kind): _counted(lines, run, side, kind == 'cold') for side in (False, True) for kind in ('warm', 'cold')}
    counts = {name: {kind: len(sets[(side, kind)]) for kind in ('warm', 'cold')}
              for name, side in (('arm', False), ('reference', True))}
    arm_cold = sets[(False, 'cold')]
    return {
        'counts': counts,
        'excluded': sum(1 for x in lines if x['excluded']),
        'added_ms': {kind: added(sets[(False, kind)], sets[(True, kind)], seed=seed, resamples=resamples)
                     for kind in ('warm', 'cold')},
        'arm_ms': {kind: spread(sets[(False, kind)]) for kind in ('warm', 'cold')},
        'reference_ms': {kind: spread(sets[(True, kind)]) for kind in ('warm', 'cold')},
        'max_cold_ms': max(arm_cold) if arm_cold else None,
        'seed': seed,
        'windows': list(windows),
        'overlaps': overlapping(lines, windows),
        'sessions': {'arm': len(_sessions(lines, run, False)), 'reference': len(_sessions(lines, run, True))},
    }


def probe_id(prefix: str, harness: str, cell: str, arm: str, loaded: str) -> str:
    tail = f'-{loaded.rstrip("/").rsplit("/", 1)[-1]}' if arm == 'plugin' else ''
    return f'{prefix}-latency-{harness}-{cell}-{arm}{tail}'


def record_data(lines: list[dict], *, log: Path, records: Path, seed: int, resamples: int, windows: list[dict],
                warm: int, cold: int, prefix: str, harness: str, version: str, binary: str, invocation: str,
                sha: str, craft: str, extra: dict) -> dict:
    first = lines[0]
    fields = group_fields(lines, seed=seed, resamples=resamples, windows=windows)
    short = [f'{name} {kind}' for name, side in fields['counts'].items() for kind, want in (('warm', warm), ('cold', cold))
             if side[kind] < want]
    verdict = 'pass' if not short and not fields['overlaps'] else 'inconclusive'
    data = {
        'harness': harness, 'harness_version': version, 'binary_path': binary,
        'probe_id': probe_id(prefix, harness, first['latency_cell'], first['arm'], first['loaded']), 'rep_id': 1,
        'command': PROBE_COMMAND,
        'expected': {'warm': warm, 'cold': cold, 'per_side': True, 'verdict': 'allow',
                     'span': 'stub response carrying the call to the stub request carrying its result'},
        'observed': {'counts': fields['counts'], 'excluded': fields['excluded'], 'short': short,
                     'overlaps': fields['overlaps'], 'added_ms': fields['added_ms']},
        'verdict': verdict,
        'evidence_paths': {'sample_log': Path(log).resolve().relative_to(Path(records).resolve()).as_posix()},
        'permission_setting': record.permission_setting(harness), 'invocation': invocation,
        'resolved_pip_path': record.NA, 'toolframe_sha': first.get('toolframe_sha', sha), 'craft_collection_sha': craft,
        'stub_version': stub_model.STUB_VERSION,
        'latency_cell': first['latency_cell'], 'arm': first['arm'], 'loaded': first['loaded'], 'run': first['run'],
    }
    data.update(fields)
    data.update(extra)
    return data


def read_windows(path: Path) -> list[dict]:
    return [{'start': x['start'], 'end': x['end'], **({'what': x['what']} if 'what' in x else {})}
            for x in read_lines(path)]


def note_window(path: Path, start: float, end: float, what: str) -> None:
    """Note the time window of another harness, test or gate run of this task."""
    append_session(path, [{'start': iso(start), 'end': iso(end), 'what': what}])


# ---- the arms


@dataclass
class Arm:
    """The arm a run measures: its label (`--path` value, or `plugin`), what it loaded, and its adapter."""

    label: str
    loaded: str
    adapter: object
    shipped: bool = False
    extra: dict = field(default_factory=dict)

    def install(self, harness: str, root: Path) -> None:
        if self.shipped:
            self.adapter.install_shipped(harness, root)
        else:
            self.adapter.install(harness, root)

    def home(self, session, cell: str) -> Path:
        if self.shipped:
            return self.adapter.shipped_home(session)
        home = self.adapter.rule_alone_home(session) if cell == 'rule-alone' else self.adapter.all_plugins_home(session)
        if home is None:
            raise homes.SetupError(f'the {cell} cell is n/a for {self.loaded}')
        return home

    def reference(self, session, cell: str) -> Path:
        if self.shipped:
            return self.adapter.shipped_reference_home(session)
        if cell == 'rule-alone':
            return self.adapter.rule_alone_reference_home(session)
        home = self.adapter.all_plugins_reference_home(session)
        if home is None:
            raise homes.SetupError(f'the {cell} cell is n/a for {self.loaded}')
        return home

    def launch(self, session, home: Path):
        return self.adapter.launch_shipped(session, home) if self.shipped else self.adapter.launch(session, home)


def load_arm(*, path: str | None, plugin: str | None) -> Arm:
    if bool(path) == bool(plugin):
        raise ValueError('give exactly one of --path and --plugin')
    if plugin:
        from probes import plugins

        adapter = plugins.load(plugin)
        return Arm('plugin', adapter.loaded, adapter, extra={'form': adapter.form, 'probe_path': adapter.path})
    if path == 'shipped':
        return Arm('shipped', 'probes/paths/bridge.py', paths.load('bridge'), shipped=True)
    return Arm(path, f'probes/paths/{path}.py', paths.load(path))


# ---- one session with a timed stub


class TimedStub:
    """The stub model, which also notes when it read each request and when it finished sending each response."""

    def __init__(self, log_path: Path, script: dict) -> None:
        base = stub_model._make_classes()
        timing: dict[int, dict] = {}
        local = threading.local()

        class Server(base):
            def __init__(self, *args, **kwargs) -> None:
                super().__init__(*args, **kwargs)
                handler = self.RequestHandlerClass

                class Handler(handler):
                    def reply(self, *a, **k) -> None:
                        super().reply(*a, **k)
                        n = getattr(local, 'n', None)
                        if n is not None:
                            timing.setdefault(n, {})['sent'] = time.time()
                            local.n = None

                self.RequestHandlerClass = Handler

            def record(self, rec: dict) -> int:
                received = time.time()
                n = super().record(rec)
                timing[n] = {'recv': received}
                local.n = n
                return n

        self.log_path = Path(log_path)
        self.timing = timing
        self._server = Server(self.log_path, script, 0)
        self.url = f'http://127.0.0.1:{self._server.port}'
        self._thread: threading.Thread | None = None

    def start(self) -> TimedStub:
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=10)


def session_script(harness: str, tool: str, commands: list[str] | None = None) -> tuple[dict, str, str]:
    commands = [PROBE_COMMAND] * CALLS if commands is None else commands
    return stub_model.cell_script(harness, f'{tool}-main', commands, record.SUBAGENT_TOOL)


@dataclass
class Timed:
    session: paths.Session
    stub: TimedStub
    conversation: str


def open_timed_session(settings: homes.Settings, run_dir: Path, evidence_root: Path, harness: str, tool: str,
                       label: str, commands: list[str] | None = None) -> Timed:
    """A session as the refusal runner opens one (`probes/homes/sessions.py`), with the timed stub; the stub asks
    for `commands` in turn (by default the probe command 8 times)."""
    sid = homes.new_id(label)
    folder = run_dir / sid
    evidence = evidence_root / 'sessions' / sid
    shim = shims.install(evidence / 'shim')
    test_home = homes.TestHome(folder / 'home').create()
    workdir = folder / 'work'
    workdir.mkdir(parents=True)
    (workdir / 'uv.lock').write_bytes(b'')
    script, prompt, conversation = session_script(harness, tool, commands)
    stub = TimedStub(evidence / 'stub.jsonl', script).start()
    uv = homes.copy_uv(Path(run_dir) / 'uv-bin')
    path = homes.harness_path(shim, powershell=sessions.wants_powershell(harness, f'{tool}-main'), uv=uv)
    env = homes.harness_env(test_home, harness=harness, stub_url=stub.url, path=path)
    homes.write_claude_settings(test_home)
    homes.write_opencode_config(test_home, stub.url)
    (evidence / 'script.json').write_text(json.dumps(script, indent=2) + '\n', encoding='utf-8')
    session = paths.Session(harness=harness, cell=f'{tool}-main', folder=folder, test_home=test_home.dir,
                            workdir=workdir, shim=shim, stub_url=stub.url, binary=settings.binary(harness), env=env,
                            argv_tail=homes.run_args(harness, prompt), evidence=evidence)
    return Timed(session=session, stub=stub, conversation=conversation)


# ---- the run


class Run:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.settings = homes.settings()
        self.harness, self.cell = args.harness, args.cell
        self.tool = args.tool or TOOLS[self.harness]
        self.arm = load_arm(path=args.path, plugin=args.plugin)
        if args.hook_timeout and hasattr(self.arm.adapter, 'hook_timeout_s'):
            self.arm.adapter.hook_timeout_s = args.hook_timeout
        self.task = homes.task_of(self.settings.probe_root)
        self.prefix = homes.probe_prefix(self.task)
        self.out = self.settings.records / self.task
        self.windows_file = self.out / 'latency' / 'windows.jsonl'
        self.sha, self.dirty = sessions.toolframe_sha()
        self.craft = sessions.craft_sha(self.settings)
        self.outlived, self.resident_sessions = 0, 0

    def run(self) -> int:
        refuse_uncommitted(dirty=self.dirty, allow_dirty=self.args.allow_dirty)
        lines: list[dict] = []
        if self.args.log and Path(self.args.log).is_file():
            log = Path(self.args.log)
            lines = kept_lines(log, tree_matches)
            run_id = lines[-1]['run'] if lines else homes.new_id(f'latency-{self.harness}-{self.cell}')
        else:
            run_id = homes.new_id(f'latency-{self.harness}-{self.cell}-{self.arm.label}')
            log = Path(self.args.log) if self.args.log else self.out / 'latency' / f'{run_id}.jsonl'
        lines = [x for x in lines if x['run'] == run_id]
        pid = probe_id(self.prefix, self.harness, self.cell, self.arm.label, self.arm.loaded)
        if (self.out / f'{pid}--1.json').exists():
            raise homes.SetupError(f'the record {pid}--1.json exists; a run never overwrites a record')
        seed = self.args.seed if self.args.seed is not None else zlib.crc32(run_id.encode('utf-8'))
        run_dir = self.settings.probe_root / homes.new_id(f'latency-{self.harness}-{self.cell}')
        binary = self.settings.binary(self.harness)
        version, output = homes.read_version(binary, run_dir / 'version', self.harness, keep=True)
        if version != record.PINNED[self.harness]:
            raise homes.SetupError(f'{binary} printed {output!r}, not {record.PINNED[self.harness]}')
        self.arm.install(self.harness, run_dir)
        print(f'run {run_id}: log {log}', flush=True)
        failures = run_dir / 'failed-sessions.jsonl'
        invocation, failed = None, 0
        cap = 4 * (max(self.args.cold, math.ceil(self.args.warm / (CALLS - 1))) + 2)
        started = len(_sessions(lines, run_id, False)) + len(_sessions(lines, run_id, True))
        while not done(lines, run_id, warm=self.args.warm, cold=self.args.cold) and started < cap:
            side = next_side(lines, run_id)
            new, launch = self.one_session(run_dir, run_id, side)
            started += 1
            if new is None:
                failed += 1
                append_session(failures, [{'run': run_id, 'side': side, 'at': iso(time.time()),
                                            'exit': launch.exit_code if launch else None}])
                continue
            append_session(log, new)
            lines += new
            if side == 'arm' and launch is not None:
                invocation = launch.invocation
            counts = {s: len(_sessions(lines, run_id, s == 'reference')) for s in ('arm', 'reference')}
            print(f'{side} session done: sessions {counts}', flush=True)
        if invocation is None:
            invocation = self.last_invocation(lines, run_id)
        extra = {'tool': self.tool, 'failed_sessions': failed, 'toolframe_dirty': self.dirty,
                 'hook_timeout_s': getattr(self.arm.adapter, 'hook_timeout_s', None), **homes.held_constant(self.harness),
                 **self.resident_extra()}
        if self.arm.label == 'plugin':
            extra['form'] = self.arm.extra['form']
            if self.cell == 'rule-alone':
                extra['path'] = self.arm.extra['probe_path']
            else:
                extra['probe_path'] = self.arm.extra['probe_path']
        if not lines:
            raise homes.SetupError('no session of the run ended with its samples')
        data = record_data(lines, log=log, records=self.settings.records, seed=seed, resamples=RESAMPLES,
                           windows=read_windows(self.windows_file), warm=self.args.warm, cold=self.args.cold,
                           prefix=self.prefix, harness=self.harness, version=version,
                           binary=homes.binary_text(self.harness), invocation=invocation, sha=self.sha,
                           craft=self.craft, extra=extra)
        rec = record.Record(**{k: data[k] for k in record.FIELDS},
                            extra={k: v for k, v in data.items() if k not in record.FIELDS})
        path = record.write(rec, self.out)
        print(f'{path.name}: {rec.verdict}; added warm {data["added_ms"]["warm"]}, cold {data["added_ms"]["cold"]}',
              flush=True)
        return 0 if rec.verdict == 'pass' else 1

    def last_invocation(self, lines: list[dict], run_id: str) -> str:
        found = [x.get('invocation') for x in lines if x['run'] == run_id and not x['reference'] and x.get('invocation')]
        return found[-1] if found else 'n/a'

    def one_session(self, run_dir: Path, run_id: str, side: str):
        timed = open_timed_session(self.settings, run_dir, self.out, self.harness, self.tool,
                                   f'lat-{self.arm.label}-{side[:3]}')
        launch, began = None, None
        before = system_times()
        try:
            home = self.arm.home(timed.session, self.cell) if side == 'arm' else self.arm.reference(timed.session, self.cell)
            began = time.time()
            launch = self.arm.launch(timed.session, home)
        finally:
            timed.stub.stop()
            stub_model.ensure_log(timed.stub.log_path)
            (timed.session.evidence / 'stub-timing.json').write_text(json.dumps(timed.stub.timing) + '\n',
                                                                     encoding='utf-8')
        returned = time.time()
        busy = busy_fraction(before, system_times())
        facts = launch.facts if launch is not None else {}
        settled = settle_session(facts, timed.session.test_home, side, (began, returned))
        if settled is not None:
            self.resident_sessions += 1
            self.outlived += int(settled.get('outlived') or 0)
            plugin = _probe_folder(self.arm.loaded) if self.arm.label == 'plugin' else None
            append_session(self.out / 'latency' / 'lifecycle.jsonl', [lifecycle_line(
                run_id, timed.session.folder.name, self.harness, plugin, settled)])
        log = stub_model.read_log(timed.stub.log_path)
        samples = session_samples(log, timed.stub.timing, WIRE[self.harness], timed.conversation, CALLS)
        if samples is None:
            return None, launch
        # The instrument's fields, as the schedule mode writes them: a single run belongs to no round.
        common = {'toolframe_sha': self.sha, 'reference': side == 'reference', 'session': timed.session.folder.name,
                  'run': run_id, 'harness': self.harness, 'latency_cell': self.cell, 'arm': self.arm.label,
                  'loaded': self.arm.loaded, 'round': None, 'position': None, 'invocation': launch.invocation,
                  'session_cpu_busy': busy}
        out = []
        for line in mark_samples([{**common, **sample} for sample in samples], facts, timed.session.test_home, side):
            line['cold_after_canary'] = self.arm.label == 'baseline' and side == 'arm' and line['cold']
            out.append(line)
        out = typed_marks(out, facts, timed.session.test_home, harness=self.harness, arm=self.arm.label, side=side,
                          kept=kept_log(launch, self.settings.records) if self.arm.label == TYPED else None)
        return out, launch

    def resident_extra(self) -> dict:
        """In a resident form, the count of residents the run ended after their allowance (null in other forms)."""
        return {'outlived': self.outlived if self.resident_sessions else None}


# ---- the instrument: CPU times, AC power and the process table, through the Windows API (standard library only)

QUIET_S = 10
IDLE_SESSION_S = 30
FLOOR_SPAWNS = 60
THRESHOLD = 0.25
PIP_COMMAND = 'pip install requests'
# The pinned craft-collection commit, which a record states when the clone cannot be read.
PINNED_CRAFT = '833b568'
LAZY_START_NOTE = ('the opencode resident starts at the first shell call, not at the session start: its start cost '
                   'falls in the cold sample, and session_start_added_ms does not hold it; resident_start_ms is the '
                   "resident process's own time from its creation to ready, per arm session")
DENY_MARKS = ('uv-managed project', '[toolframe')
SIDES = ('arm', 'reference', 'reference', 'arm')
STOP_FILE = 'stop'


class _FileTime(ctypes.Structure):
    _fields_ = [('low', wintypes.DWORD), ('high', wintypes.DWORD)]


class _PowerStatus(ctypes.Structure):
    _fields_ = [('ACLineStatus', ctypes.c_ubyte), ('BatteryFlag', ctypes.c_ubyte),
                ('BatteryLifePercent', ctypes.c_ubyte), ('SystemStatusFlag', ctypes.c_ubyte),
                ('BatteryLifeTime', wintypes.DWORD), ('BatteryFullLifeTime', wintypes.DWORD)]


class _ProcessEntry(ctypes.Structure):
    _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('th32ProcessID', wintypes.DWORD),
                ('th32DefaultHeapID', ctypes.c_void_p), ('th32ModuleID', wintypes.DWORD),
                ('cntThreads', wintypes.DWORD), ('th32ParentProcessID', wintypes.DWORD),
                ('pcPriClassBase', ctypes.c_long), ('dwFlags', wintypes.DWORD), ('szExeFile', ctypes.c_wchar * 260)]


def _kernel32():
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    return k32


def system_times() -> tuple[int, int, int]:
    """The machine's idle, kernel and user times (100 ns units, kernel including idle), from GetSystemTimes."""
    idle, kernel, user = _FileTime(), _FileTime(), _FileTime()
    if not _kernel32().GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        raise OSError(f'GetSystemTimes failed ({ctypes.get_last_error()})')
    return tuple((t.high << 32) | t.low for t in (idle, kernel, user))


def busy_fraction(before: tuple[int, int, int], after: tuple[int, int, int]) -> float:
    """The CPU busy fraction between two readings: one minus idle time over kernel plus user time."""
    idle = after[0] - before[0]
    total = (after[1] - before[1]) + (after[2] - before[2])
    if total <= 0:
        return 0.0
    return round(min(1.0, max(0.0, 1 - idle / total)), 4)


def quiet_window(seconds: float = QUIET_S) -> dict:
    """A quiet window: `seconds` in which the runner starts nothing, and the machine's CPU busy fraction over it."""
    start, before = time.time(), system_times()
    time.sleep(seconds)
    after, end = system_times(), time.time()
    return {'start': iso(start), 'end': iso(end), 'cpu_busy': busy_fraction(before, after)}


def ac_power() -> str:
    """`online`, `offline` or `unknown`, the AC line state from GetSystemPowerStatus."""
    status = _PowerStatus()
    if not _kernel32().GetSystemPowerStatus(ctypes.byref(status)):
        return 'unknown'
    return {0: 'offline', 1: 'online'}.get(status.ACLineStatus, 'unknown')


def process_table() -> dict[int, tuple[int, str]]:
    """Every process: its id, its parent's id and its image's file name, from a Tool Help snapshot."""
    k32 = _kernel32()
    snap = k32.CreateToolhelp32Snapshot(2, 0)
    found = {}
    entry = _ProcessEntry()
    entry.dwSize = ctypes.sizeof(_ProcessEntry)
    ok = k32.Process32FirstW(snap, ctypes.byref(entry))
    while ok:
        found[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
        ok = k32.Process32NextW(snap, ctypes.byref(entry))
    k32.CloseHandle(snap)
    return found


def _watched_name(name: str) -> bool:
    stem = name.lower().removesuffix('.exe')
    return stem.startswith(('claude', 'opencode', 'python')) or stem in ('py', 'pyw')


def other_processes(*, table: dict[int, tuple[int, str]] | None = None, own: int | None = None) -> int:
    """The harness (claude, opencode) and Python processes running that this runner did not start: every such
    process but the runner and its descendants."""
    table = process_table() if table is None else table
    own = os.getpid() if own is None else own
    children: dict[int, list[int]] = {}
    for pid, (parent, _name) in table.items():
        if pid != parent:
            children.setdefault(parent, []).append(pid)
    mine, stack = {own}, [own]
    while stack:
        for child in children.get(stack.pop(), []):
            if child not in mine:
                mine.add(child)
                stack.append(child)
    return sum(1 for pid, (_parent, name) in table.items() if pid not in mine and _watched_name(name))


def readings(quiet: dict) -> dict:
    return {'quiet': quiet, 'ac_power': ac_power(), 'other_processes': other_processes()}


# ---- the floor cell


def floor_run(round_: int, *, spawns: int = FLOOR_SPAWNS) -> list[dict]:
    """The floor cell of one round: `spawns` spawns of `cmd.exe /c exit`, no harness, one line each."""
    cmd = shutil.which('cmd.exe') or 'cmd.exe'
    lines = []
    for spawn in range(1, spawns + 1):
        start, began = time.time(), time.perf_counter()
        proc = subprocess.run([cmd, '/c', 'exit'], capture_output=True, check=False,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        lines.append({'round': round_, 'spawn': spawn, 'start': iso(start),
                      'ms': round((time.perf_counter() - began) * 1000, 3), 'exit': proc.returncode})
    return lines


# ---- the resident of a resident form, after a session (both modes)


def settle_session(facts: dict, test_home: Path, side: str, span: tuple[float, float] | None = None) -> dict | None:
    """After an arm session of a resident form (its launch facts name a `resident_trace`): allow the session's
    resident its time to exit, end one that outlived the session, and return the lifecycle reading; None for a
    reference session or a form without a resident. `span` is the session's span the runner measured, from just
    before the arm's launch to after it returned, which ties a resident to the session when the launch facts carry
    no span of their own."""
    if side != 'arm' or not facts.get('resident_trace'):
        return None
    return paths.settle_resident(test_home, facts, span=span) or {}


def mark_samples(samples: list[dict], facts: dict, test_home: Path, side: str) -> list[dict]:
    """Each sample line's exclusion and, on an arm line of a resident form, the tool_use_id the session's own
    resident answered for its call (from the trace its launch facts name; null when it answered none) and its port.
    A sample with the wrong verdict is excluded as `verdict`; a warm sample the session's own resident did not
    answer, as `resident`. Reference lines carry no resident field."""
    resident = side == 'arm' and bool(facts.get('resident_trace'))
    answered: set = set()
    start_ms = None
    if resident:
        trace = Path(test_home) / facts['resident_trace']
        own = facts.get('resident_pid')
        answered = {x.get('tool_use_id') for x in read_lines_tolerant(trace) if own is None or x.get('pid') == own}
        if facts.get('resident_port') is None:
            ready = [x for x in read_lines_tolerant(trace.parent / paths.RESIDENT_START)
                     if x.get('event') == 'ready' and x.get('start_ms') is not None]
            start_ms = ready[0]['start_ms'] if ready else None
    out = []
    for sample in samples:
        line = dict(sample)
        why = 'verdict' if sample['excluded'] else None
        if resident:
            line['resident_tool_use_id'] = sample['call_id'] if sample['call_id'] in answered else None
            line['resident_port'] = facts.get('resident_port')
            if facts.get('resident_port') is None:
                line['resident_start_ms'] = start_ms
            if not sample['cold'] and line['resident_tool_use_id'] != sample['call_id'] and why is None:
                why = 'resident'
        line['excluded'] = why is not None
        line['excluded_why'] = why
        out.append(line)
    return out


def lifecycle_line(run_id: str, session: str, harness: str, plugin: str | None, settled: dict) -> dict:
    """One line of `lifecycle.jsonl`: the pinned fields, then how the resident ended and the signed time from the
    session's end to the resident's exit (the pinned `gone_within_s` is that time clamped at 0)."""
    return {'run': run_id, 'session': session, 'harness': harness, 'plugin': plugin,
            'port_free': settled.get('port_free'), 'alive_after_sessionstart': settled.get('alive_after_sessionstart'),
            'gone_within_s': settled.get('gone_within_s'), 'outlived': settled.get('outlived'),
            'gone_signed_s': settled.get('gone_signed_s'), 'resident_exit_at': settled.get('exit_at'),
            'ended': settled.get('ended')}


def read_lines_tolerant(path: Path) -> list[dict]:
    """The JSON lines of a file another process may still be writing: a line that does not parse is skipped."""
    try:
        text = Path(path).read_text(encoding='utf-8')
    except OSError:
        return []
    found = []
    for line in text.splitlines():
        try:
            found.append(json.loads(line))
        except ValueError:
            continue
    return found


# ---- the typed path in opencode: each arm sample's call in the runner's log


def root_plugins(roots: list[str]) -> list[tuple[str, str]]:
    """The name and version of each plugin root, from its `.claude-plugin/plugin.json`; an unreadable one raises
    ValueError."""
    found = []
    for root in roots:
        path = Path(root) / '.claude-plugin' / 'plugin.json'
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError) as error:
            raise ValueError(f'the plugin root {root} cannot be read: {error}') from error
        if not isinstance(data, dict) or not isinstance(data.get('name'), str) \
                or not isinstance(data.get('version'), str):
            raise ValueError(f'the plugin root {root} names no plugin and version')
        found.append((data['name'], data['version']))
    return found


def listed_entries(plugins: list[tuple[str, str]], listing: Path | None = None) -> dict[str, list[str]]:
    """The entries the list admits for these plugins (name and version) on a `shell` call, by the runner command
    whose log line shows them: `pre` for PreToolUse, `post` for PostToolUse, in the list's order."""
    from probes.paths import typed_setup
    from toolframe.bridge import entries

    rows = entries.read_list(Path(listing) if listing else typed_setup.LIST)
    wanted = set(plugins)
    out: dict[str, list[str]] = {'pre': [], 'post': []}
    for row in rows:
        side = CHECKED_EVENTS.get(row['event'])
        if side and 'shell' in row['types'] and (row['plugin'], row['plugin_version']) in wanted:
            out[side].append(row['entry'])
    return out


def bridge_log_problems(lines: list[dict], call_id: str, wanted: dict[str, list[str]]) -> list[str]:
    """Why the runner's log lines do not show call `call_id` running each wanted entry with a deciding ending (deny,
    ask or no opinion); an empty list when they do. With no wanted PreToolUse entry, nothing can show the call ran."""
    if not wanted.get('pre'):
        return ['the list admits no PreToolUse entry for the session\'s plugin roots']
    problems = []
    for side in ('pre', 'post'):
        names = wanted.get(side) or []
        if not names:
            continue
        found = [x for x in lines if x.get('command') == side and x.get('call_id') == call_id]
        if not found:
            problems.append(f'no {side} line for call {call_id}, so {", ".join(names)} did not show')
            continue
        endings: dict[str, list] = {}
        for item in found:
            for ending in item.get('entries') or []:
                if isinstance(ending, dict):
                    endings.setdefault(ending.get('entry'), []).append(ending.get('ending'))
        for name in names:
            got = endings.get(name)
            if not got:
                problems.append(f'the {side} line of call {call_id} lacks {name}')
            elif not any(value in DECIDED for value in got):
                problems.append(f'{name} on the {side} of call {call_id} ended {got}, not a decision')
    return problems


def check_bridge_samples(samples: list[dict], log: Path | None, wanted: dict[str, list[str]], *,
                         kept: str | None, problem: str | None = None) -> list[dict]:
    """Each sample with the check of its call against the runner's log `log`: `bridge_log_ok`, its problems, and the
    kept copy of the log (`kept`, relative to the records folder). A rejected sample not yet excluded is excluded as
    `bridge-log`. With no log, or a `problem` found before reading it, every sample is rejected."""
    present = log is not None and Path(log).is_file()
    lines = read_lines_tolerant(log) if present else []
    out = []
    for sample in samples:
        line = dict(sample)
        if problem is not None:
            problems = [problem]
        elif not present:
            problems = ['the runner log the launch names is absent']
        else:
            problems = bridge_log_problems(lines, sample['call_id'], wanted)
        line['bridge_log'] = kept
        line['bridge_log_ok'] = not problems
        line['bridge_log_problems'] = problems
        if problems and not line.get('excluded'):
            line['excluded'], line['excluded_why'] = True, BRIDGE_LOG
        out.append(line)
    return out


def typed_marks(samples: list[dict], facts: dict, test_home: Path, *, harness: str, arm: str, side: str,
                kept: str | None) -> list[dict]:
    """The per-sample check, on the arm samples of the typed path in opencode only: the log is the one the launch
    facts name (`bridge_log`, relative to the test home), the entries those the list admits for the session's plugin
    roots (`plugin_roots`). Every other sample is returned as it is."""
    if harness != 'opencode' or arm != TYPED or side != 'arm':
        return samples
    rel = facts.get('bridge_log')
    if not rel:
        return check_bridge_samples(samples, None, {}, kept=kept, problem='the launch facts name no runner log')
    try:
        wanted = listed_entries(root_plugins(list(facts.get('plugin_roots') or [])))
    except ValueError as error:
        return check_bridge_samples(samples, None, {}, kept=kept, problem=str(error))
    return check_bridge_samples(samples, Path(test_home) / rel, wanted, kept=kept)


def kept_log(launch, records: Path) -> str | None:
    """The kept copy of the session's runner log, relative to the records folder, when the launch kept one."""
    path = (getattr(launch, 'evidence', None) or {}).get('bridge_log')
    return _rel(path, records) if path else None


# ---- the schedule

FAILED_SESSIONS = 'failed-sessions.jsonl'


def arm_form(arm: Arm) -> str | None:
    return arm.extra.get('form', getattr(arm.adapter, 'form', None))


def run_kind(start_line: dict, scheduled_rounds: int, key) -> str:
    """A run's kind, from the pinned fields of its run-start line and its entry of the schedule file."""
    if key[0] == 'reported':
        return 'reported'
    if start_line.get('redo_of'):
        return 'redo'
    round_ = start_line.get('round')
    return 'added' if round_ is not None and int(round_) > scheduled_rounds else 'scheduled'


def redo_block_of(run: dict, closed: list[dict]):
    """The number of the closed redo block (a `redo-block` entry of the file) whose span the redo run's lines meet,
    or None for a run outside every closed block."""
    low = noise.stamp(run['start']['start'])
    high = noise.stamp(run['end']['start']) if run.get('end') else low
    for entry in closed:
        if entry.get('start') and entry.get('end') and noise.stamp(entry['start']) <= high \
                and low <= noise.stamp(entry['end']):
            return entry.get('round')
    return None


def slot_key(run: dict) -> tuple:
    """Run order: the order of the run's slot `(round, position)`, a redo run in the slot of the run it replaces,
    after that run; then the time the run started (a reported run has no slot)."""
    return (run['round'] is None, run['round'] or 0, run['position'] or 0, bool(run['redo_of']),
            noise.stamp(run['start']['start']))


def failed_count(lines: list[dict], run_id: str) -> int:
    """The sessions of a run that ended without their samples and were run again (`failed-sessions.jsonl`)."""
    return sum(1 for x in lines if x.get('run') == run_id)


def _toml_value(value) -> str:
    return json.dumps(value) if isinstance(value, str) else str(value).lower() if isinstance(value, bool) else str(value)


def _probe_folder(loaded: str) -> str:
    name = loaded.rstrip('/').rsplit('/', 1)[-1]
    return name[:-3] if name.endswith('.py') else name


def _rel(path: Path, root: Path) -> str:
    return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()


def _r(value):
    return None if value is None else round(value, 3)


@dataclass
class State:
    """What the files say: the runs of each cell and reported entry (keys `('cell', i)` and `('reported', j)`), the
    floor lines by round, and the schedule file's `rounds`."""

    runs: dict
    floor: dict
    entries: list


class Schedule:
    """A schedule file and its task's `latency/` folder."""

    def __init__(self, path: Path, *, settings: homes.Settings | None = None, matches=tree_matches) -> None:
        self.path = Path(path)
        self.settings = settings or homes.settings()
        self.task = homes.task_of(self.settings.probe_root)
        self.prefix = homes.probe_prefix(self.task)
        self.out = self.settings.records / self.task
        self.folder = self.out / 'latency'
        self.matches = matches
        self.reload()
        self._arms: dict = {}
        self._run_dir: Path | None = None
        self._versions: dict[str, str] = {}
        self._pending_env: tuple[Path, dict] | None = None
        self._last_session: str | None = None
        self.sha, self.dirty, self.craft = None, False, None

    def reload(self) -> None:
        self.data = noise.load_schedule(self.path)
        self.cells = list(self.data['cells'])
        self.reported = list(self.data['reported'])
        self.seed = int(self.data['seed'])
        self.rounds = int(self.data['scheduled_rounds'])

    def check_file(self) -> None:
        """The runner appends `[[rounds]]` tables to the file: an inline `rounds` key would make it invalid."""
        for line in self.path.read_text(encoding='utf-8').splitlines():
            if line.strip().startswith('rounds') and '=' in line and not line.strip().startswith('[['):
                raise homes.SetupError(f'{self.path}: an inline rounds key; the runner writes [[rounds]] tables')
        names = [noise.log_name(c) for c in self.cells + self.reported]
        if len(set(names)) != len(names):
            raise homes.SetupError(f'{self.path}: two entries share a sample log')

    # -- the files

    def keys(self) -> list[tuple[str, int]]:
        return [('cell', i) for i in range(len(self.cells))] + [('reported', j) for j in range(len(self.reported))]

    def entry(self, key) -> dict:
        return self.cells[key[1]] if key[0] == 'cell' else self.reported[key[1]]

    def log(self, key) -> Path:
        return self.folder / noise.log_name(self.entry(key))

    def defender(self) -> list[dict]:
        path = self.out / 'defender.json'
        if not path.is_file():
            return []
        return json.loads(path.read_text(encoding='utf-8'))

    def window_open(self) -> bool:
        windows = self.defender()
        return bool(windows) and windows[-1].get('end') is None

    def windows(self) -> list[dict]:
        return read_windows(self.folder / 'windows.jsonl')

    def state(self) -> State:
        self.reload()
        windows, defender = self.windows(), self.defender()
        threshold = float(self.data['threshold'])
        runs = {}
        for key in self.keys():
            found = []
            for run in noise.runs_of(kept_lines(self.log(key), self.matches)).values():
                if run['start'] is None:
                    continue
                run['complete'] = run['end'] is not None
                run['void'], run['pending'] = None, False
                if key[0] == 'cell' and run['complete']:
                    reasons, pending = noise.void_reasons(run, windows=windows, defender=defender, threshold=threshold)
                    if self.checked(key) and any(not x.get('bridge_log_ok') for x in run['samples']
                                                 if not x.get('reference')):
                        reasons = [*reasons, BRIDGE_LOG]
                    run['void'], run['pending'] = reasons or None, pending
                found.append(run)
            runs[key] = found
        floor: dict[int, list[dict]] = {}
        for line in read_lines(self.folder / 'floor.jsonl'):
            floor.setdefault(line['round'], []).append(line)
        floor = {r: lines[:FLOOR_SPAWNS] for r, lines in floor.items() if len(lines) >= FLOOR_SPAWNS}
        return State(runs=runs, floor=floor, entries=list(self.data['rounds']))

    def checked(self, key) -> bool:
        """Whether the runs of an entry carry the per-sample check of the runner's log: the typed path in opencode."""
        entry = self.entry(key)
        return entry['harness'] == 'opencode' and entry.get('path') == TYPED

    def append_entry(self, entry: dict) -> None:
        text = self.path.read_text(encoding='utf-8')
        if not text.endswith('\n'):
            text += '\n'
        text += '\n[[rounds]]\n' + ''.join(f'{k} = {_toml_value(v)}\n' for k, v in entry.items())
        self.path.write_text(text, encoding='utf-8', newline='\n')
        self.reload()

    # -- what runs next

    def _gated(self, state: State) -> list[dict]:
        return [run for key, runs in state.runs.items() if key[0] == 'cell' for run in runs]

    def _original(self, state: State, index: int, round_: int) -> dict | None:
        return next((r for r in state.runs[('cell', index)] if r['round'] == round_ and r['redo_of'] is None), None)

    def _has_entry(self, state: State, kind: str, round_=None, cell=None) -> bool:
        return any(e.get('kind') == kind and (round_ is None or e.get('round') == round_)
                   and (cell is None or e.get('cell') == cell) for e in state.entries)

    def _round_entry(self, state: State, kind: str, round_: int, cell: int | None = None) -> dict:
        runs = [r for r in self._gated(state) if r['round'] == round_ and r['redo_of'] is None]
        entry = {'round': round_, 'kind': kind}
        if cell is not None:
            entry['cell'] = cell
        entry['start'] = state.floor[round_][0]['start']
        entry['end'] = max(runs, key=lambda r: noise.stamp(r['end']['start']))['end']['start']
        return entry

    def plan(self, state: State) -> dict:
        """The next step: resume a run, run the floor cell, start a run, write a `rounds` entry, or done."""
        gap = int(self.data['gap_minutes']) * 60
        ends = [noise.stamp(e['end']) for e in state.entries if e.get('kind') != 'reported' and e.get('end')]
        not_before = max(ends) + gap if ends else None
        for key in self.keys():
            for run in state.runs[key]:
                if not run['complete']:
                    return {'do': 'resume', 'key': key, 'run': run}
        gated = self._gated(state)
        n = len(self.cells)
        # the scheduled rounds
        for round_ in range(1, self.rounds + 1):
            originals = {i: self._original(state, i, round_) for i in range(n)}
            if all(originals.values()):
                if not self._has_entry(state, 'scheduled', round_):
                    return {'do': 'entry', 'entry': self._round_entry(state, 'scheduled', round_)}
                continue
            if round_ not in state.floor:
                started = any(r['round'] == round_ for r in gated)
                return {'do': 'floor', 'round': round_, 'not_before': None if started else not_before}
            for position, index in enumerate(noise.round_order(self.seed, round_, self.cells), 1):
                if not originals[index]:
                    return self._run(('cell', index), round_, position, None, 'scheduled', None)
        # the redo block of every void slot not yet redone; a redo run belongs to the closed block (a `redo-block`
        # entry of the file) whose span its run lines meet, and one outside every closed block to the open block
        slots = []
        for i in range(n):
            runs = state.runs[('cell', i)]
            for run in runs:
                if run['round'] is not None and run['round'] <= self.rounds and run['redo_of'] is None and run['void']:
                    if not any(r['redo_of'] == run['run'] for r in runs):
                        slots.append((run['round'], run['position'], i, run['run']))
        closed = [e for e in state.entries if e.get('kind') == 'redo-block']
        open_runs = [r for r in gated if r['redo_of'] and redo_block_of(r, closed) is None]
        if slots:
            round_, position, index, of = sorted(slots)[0]
            return self._run(('cell', index), round_, position, of, 'redo', None if open_runs else not_before)
        if open_runs:
            return {'do': 'entry', 'entry': {
                'round': max([0, *(int(e['round']) for e in closed if e.get('round') is not None)]) + 1,
                'kind': 'redo-block',
                'start': min(open_runs, key=lambda r: noise.stamp(r['start']['start']))['start']['start'],
                'end': max(open_runs, key=lambda r: noise.stamp(r['end']['start']))['end']['start']}}
        # the added rounds
        counts, added = self.void_counts(state)
        for i in range(n):
            for run in state.runs[('cell', i)]:
                if run['round'] is not None and run['round'] > self.rounds and run['redo_of'] is None:
                    if not self._has_entry(state, 'added', run['round']):
                        return {'do': 'entry', 'entry': self._round_entry(state, 'added', run['round'], i + 1)}
        index = noise.next_added_cell(counts, added)
        if index is not None:
            used = {r['round'] for r in gated if r['round'] is not None}
            waiting = sorted(r for r in state.floor if r > self.rounds and r not in used)
            if waiting:
                return self._run(('cell', index), waiting[0], 1, None, 'added', None)
            known = {self.rounds, *used, *state.floor,
                     *(e['round'] for e in state.entries if e.get('kind') in ('scheduled', 'added'))}
            return {'do': 'floor', 'round': max(known) + 1, 'not_before': not_before}
        # the reported cells, once each
        for j in range(len(self.reported)):
            runs = state.runs[('reported', j)]
            if not runs:
                return self._run(('reported', j), None, None, None, 'reported', None)
            if not self._has_entry(state, 'reported', cell=j + 1):
                run = runs[0]
                return {'do': 'entry', 'entry': {'kind': 'reported', 'cell': j + 1, 'start': run['start']['start'],
                                                 'end': run['end']['start']}}
        return {'do': 'done'}

    @staticmethod
    def _run(key, round_, position, redo_of, kind, not_before) -> dict:
        return {'do': 'run', 'key': key, 'round': round_, 'position': position, 'redo_of': redo_of, 'kind': kind,
                'not_before': not_before}

    def void_counts(self, state: State) -> tuple[dict[int, int], dict[int, int]]:
        """Each cell's voids not redone, and the added rounds it has run."""
        counts, added = {}, {}
        for i in range(len(self.cells)):
            runs = state.runs[('cell', i)]
            slots = []
            for run in runs:
                if run['round'] is not None and run['round'] <= self.rounds and run['redo_of'] is None:
                    redo = next((r for r in runs if r['redo_of'] == run['run']), None)
                    slots.append({'void': run['void'], 'redo': None if redo is None else {'void': redo['void']}})
            extra = [{'void': r['void']} for r in runs
                     if r['round'] is not None and r['round'] > self.rounds and r['redo_of'] is None]
            counts[i] = noise.voids_not_redone(slots, extra)
            added[i] = len(extra)
        return counts, added

    # -- running it

    def run(self, *, allow_dirty: bool = False) -> int:
        self.check_file()
        sha, dirty = sessions.toolframe_sha()
        refuse_uncommitted(dirty=dirty, allow_dirty=allow_dirty)
        self.sha, self.dirty = sha, dirty
        self.craft = sessions.craft_sha(self.settings)
        self.folder.mkdir(parents=True, exist_ok=True)
        while True:
            step = self.plan(self.state())
            if step['do'] == 'done':
                print('the schedule ended', flush=True)
                return 0
            if step['do'] == 'entry':
                self.append_entry(step['entry'])
                print(f'rounds entry: {step["entry"]}', flush=True)
                continue
            if step.get('not_before') and not self.wait(step['not_before']):
                return 3
            if not self.may_start():
                return 3
            if step['do'] == 'floor':
                lines = floor_run(step['round'])
                append_session(self.folder / 'floor.jsonl', lines)
                print(f'floor of round {step["round"]}: {sum(1 for x in lines if x["exit"] == 0)} of {len(lines)} ok',
                      flush=True)
                continue
            if self.execute(step) == 3:
                return 3

    def stop_asked(self) -> bool:
        stop = self.folder / STOP_FILE
        if stop.exists():
            stop.unlink()
            print('a stop was asked: the runner stops before the next session', flush=True)
            return True
        return False

    def may_start(self) -> bool:
        if self.stop_asked():
            return False
        if not self.window_open():
            print('no measurement window is open in defender.json: the runner stops', flush=True)
            return False
        return True

    def wait(self, until: float) -> bool:
        """Wait for the gap between rounds; False when a stop was asked meanwhile."""
        if until > time.time():
            print(f'waiting for the gap between rounds, until {iso(until)}', flush=True)
        while time.time() < until:
            if self.stop_asked():
                return False
            time.sleep(min(5.0, max(0.0, until - time.time())))
        return True

    def run_dir(self) -> Path:
        if self._run_dir is None:
            self._run_dir = self.settings.probe_root / homes.new_id('schedule')
            self._run_dir.mkdir(parents=True, exist_ok=True)
        return self._run_dir

    def arm(self, key) -> Arm:
        cell = self.entry(key)
        name = f'{cell["harness"]}-{noise.cell_folder(cell)}'
        if name not in self._arms:
            harness = cell['harness']
            if harness not in self._versions:
                binary = self.settings.binary(harness)
                version, output = homes.read_version(binary, self.run_dir() / f'version-{harness}', harness, keep=True)
                if version != record.PINNED[harness]:
                    raise homes.SetupError(f'{binary} printed {output!r}, not {record.PINNED[harness]}')
                self._versions[harness] = version
            arm = load_arm(path=cell.get('path'), plugin=cell.get('plugin'))
            arm.install(harness, self.run_dir() / name)
            self._arms[name] = arm
        return self._arms[name]

    def env_file(self, run_id: str, key, arm: Arm) -> Path:
        """The path of the env.json the next run line names: one per run start or resume. Its content is written
        when the runner starts the line's first harness session (`note_env`)."""
        count = len(list(self.folder.glob(f'{run_id}-env*.json')))
        path = self.folder / (f'{run_id}-env.json' if count == 0 else f'{run_id}-env-{count + 1}.json')
        while path.exists():
            count += 1
            path = self.folder / f'{run_id}-env-{count + 1}.json'
        return path

    def run_facts(self, run_id: str, key, arm: Arm) -> dict:
        """The facts of a run that its records read, written beside the environment in its env.json."""
        cell = self.entry(key)
        harness = cell['harness']
        return {'run': run_id, 'toolframe_sha': self.sha, 'toolframe_dirty': self.dirty,
                'craft_collection_sha': self.craft, 'harness': harness,
                'harness_version': self._versions.get(harness), 'binary_path': homes.binary_text(harness),
                'latency_cell': cell['latency_cell'], 'arm': arm.label, 'loaded': arm.loaded, 'form': arm_form(arm),
                'hook_timeout_s': getattr(arm.adapter, 'hook_timeout_s', None), 'schedule': self.path.name,
                'seed': self.seed, 'sessions': self.data['sessions'], 'threshold': self.data['threshold'],
                'python': sys.version, 'platform': platform.platform(), 'processors': os.cpu_count(),
                **homes.held_constant(harness)}

    def note_env(self, env: dict) -> None:
        """Write the pending env.json with the environment the runner built for the first harness session after
        its run line: names and string values, as the harness process was handed them, the run's facts beside."""
        if self._pending_env is None:
            return
        path, facts = self._pending_env
        self._pending_env = None
        data = {'env': {str(k): str(v) for k, v in env.items()}, 'written': iso(time.time()), **facts}
        path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')

    def execute(self, step: dict) -> int:
        """Start or resume one run and run its sessions; 3 when it stopped before a session."""
        key = step['key']
        cell = self.entry(key)
        arm = self.arm(key)
        log = self.log(key)
        harness = cell['harness']
        if step['do'] == 'resume':
            run = step['run']
            run_id, start_line = run['run'], run['start']
            lines = list(run['samples'])
            kind = 'run-resume'
        else:
            run_id = homes.new_id(f'run-{harness}-{noise.cell_folder(cell)}')
            start_line = {'round': step['round'], 'position': step['position'], 'redo_of': step['redo_of'],
                          'kind': step['kind']}
            lines = []
            kind = 'run-start'
        base = {'run': run_id, 'toolframe_sha': self.sha, 'harness': harness, 'latency_cell': cell['latency_cell'],
                'arm': arm.label, 'loaded': arm.loaded, 'round': start_line.get('round'),
                'position': start_line.get('position')}
        quiet = quiet_window()
        # Checked again after the quiet window, so a run line is always followed by its first session, which
        # writes the env.json the line names.
        if not self.may_start():
            return 3
        env_path = self.env_file(run_id, key, arm)
        self._pending_env = (env_path, self.run_facts(run_id, key, arm))
        line = {'line': kind, **base, 'start': iso(time.time()), 'redo_of': start_line.get('redo_of'),
                'kind': start_line.get('kind') or run_kind(start_line, self.rounds, key),
                'form': arm_form(arm), 'hook_timeout_s': getattr(arm.adapter, 'hook_timeout_s', None),
                **readings(quiet), 'env': _rel(env_path, self.settings.records)}
        append_session(log, [line])
        print(f'{kind} {run_id}: {noise.log_name(cell)} round {base["round"]} position {base["position"]}', flush=True)
        failures = self.folder / FAILED_SESSIONS
        failed, first = 0, True
        try:
            while not self.run_done(key, lines, run_id):
                if not first and not self.may_start():
                    return 3
                first = False
                done_sessions = list(dict.fromkeys(x['session'] for x in lines))
                side = SIDES[len(done_sessions) % len(SIDES)]
                self._last_session = None
                new = self.session(key, arm, run_id, base, side)
                if new is None:
                    failed += 1
                    append_session(failures, [{'run': run_id, 'session': self._last_session, 'side': side,
                                               'at': iso(time.time())}])
                    print(f'{side} session ended without its samples; it is run again', flush=True)
                    if failed > int(self.data['sessions']):
                        raise homes.SetupError(f'run {run_id}: {failed} sessions ended without their samples')
                    continue
                append_session(log, new)
                lines += new
                print(f'{side} session done: {len(done_sessions) + 1} sessions', flush=True)
        finally:
            self._pending_env = None
        quiet = quiet_window()
        kept = sorted({x['toolframe_sha'] for x in lines} | {self.sha})
        append_session(log, [{'line': 'run-end', **base, 'start': iso(time.time()), 'kept_shas': kept,
                              'failed_sessions': failed_count(read_lines(failures), run_id), **readings(quiet)}])
        print(f'run-end {run_id}', flush=True)
        return 0

    def run_done(self, key, lines: list[dict], run_id: str) -> bool:
        if key[0] == 'reported':
            entry = self.entry(key)
            return done(lines, run_id, warm=int(entry['warm']), cold=int(entry['cold']))
        want = int(self.data['sessions'])
        return all(len(_sessions(lines, run_id, side)) >= want for side in (False, True))

    def session(self, key, arm: Arm, run_id: str, base: dict, side: str) -> list[dict] | None:
        cell = self.entry(key)
        harness, latency_cell = cell['harness'], cell['latency_cell']
        tool = TOOLS[harness]
        timed = open_timed_session(self.settings, self.run_dir(), self.out, harness, tool,
                                   f'sched-{noise.cell_folder(cell)}-{side[:3]}',
                                   commands=[PROBE_COMMAND] * CALLS + [PIP_COMMAND])
        self._last_session = timed.session.folder.name
        launch, began = None, None
        before = system_times()
        try:
            home = arm.home(timed.session, latency_cell) if side == 'arm' else arm.reference(timed.session, latency_cell)
            began = time.time()
            launch = arm.launch(timed.session, home)
        finally:
            self.note_env(timed.session.env)
            timed.stub.stop()
            stub_model.ensure_log(timed.stub.log_path)
            (timed.session.evidence / 'stub-timing.json').write_text(json.dumps(timed.stub.timing) + '\n',
                                                                     encoding='utf-8')
        returned = time.time()
        busy = busy_fraction(before, system_times())
        facts = launch.facts if launch is not None else {}
        settled = settle_session(facts, timed.session.test_home, side, (began, returned))
        if settled is not None:
            append_session(self.folder / 'lifecycle.jsonl', [lifecycle_line(
                run_id, timed.session.folder.name, harness, noise.cell_folder(cell) if 'plugin' in cell else None,
                settled)])
        log = stub_model.read_log(timed.stub.log_path)
        samples = session_samples(log, timed.stub.timing, WIRE[harness], timed.conversation, CALLS)
        if samples is None or launch is None:
            return None
        received = [t['recv'] for t in timed.stub.timing.values() if 'recv' in t]
        session_start = round((min(received) - began) * 1000, 3) if received and began else None
        pip = stub_model.tool_result(log, stub_model.call_id(WIRE[harness], timed.conversation, CALLS))
        pip_denied = None
        if pip is not None:
            text = pip[0] or ''
            pip_denied = (sessions.resolved_pip(text, pip[1]) == record.NA
                          and (bool(pip[1]) or any(mark in text for mark in DENY_MARKS)))
        common = {'toolframe_sha': self.sha, 'reference': side == 'reference', 'session': timed.session.folder.name,
                  **{k: base[k] for k in ('run', 'harness', 'latency_cell', 'arm', 'loaded', 'round', 'position')},
                  'invocation': launch.invocation, 'session_cpu_busy': busy, 'session_start_ms': session_start,
                  'pip_denied': pip_denied, 'stub_log': _rel(timed.stub.log_path, self.settings.records)}
        out = []
        for line in mark_samples([{**common, **sample} for sample in samples], facts, timed.session.test_home, side):
            line['cold_after_canary'] = arm.label == 'baseline' and side == 'arm' and line['cold']
            out.append(line)
        return typed_marks(out, facts, timed.session.test_home, harness=harness, arm=arm.label, side=side,
                           kept=kept_log(launch, self.settings.records) if arm.label == TYPED else None)

    # -- the cell records

    def cell_records(self) -> int:
        self.check_file()
        state = self.state()
        if self.window_open():
            print('a measurement window is open in defender.json: close it, then run this command again', flush=True)
            return 5
        pending = [r['run'] for r in self._gated(state) if r['pending']]
        if pending:
            print(f'pending runs (a line in the open window): {", ".join(pending)}', flush=True)
            return 5
        step = self.plan(state)
        if step['do'] != 'done':
            what = step['do'] if step['do'] != 'run' else f'{step["kind"]} run of {noise.log_name(self.entry(step["key"]))}'
            print(f'runs remain: next is {what}; start the runner again under a measurement window', flush=True)
            return 4
        written = self.records(state)
        existing = [name for name in written if (self.out / name).exists()]
        if existing:
            print(f'records exist, never overwritten: {", ".join(existing)}', flush=True)
            return 1
        for name, rec in written.items():
            record.write(rec, self.out)
            print(f'{name}: {rec.verdict}', flush=True)
        return 0

    def _env(self, run: dict) -> dict:
        """The run's env.json, or an empty object when the run line names none or the file is gone: every fact the
        records read from it falls back to the run lines, the schedule file or null."""
        rel = run['start'].get('env')
        path = self.settings.records / rel if rel else None
        if path is None or not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def _craft(self) -> str:
        try:
            sha = sessions.craft_sha(self.settings)
        except Exception:  # noqa: BLE001 - a clone that cannot be read leaves the pinned prefix
            sha = ''
        return sha if sha and all(c in '0123456789abcdef' for c in sha.lower()) else PINNED_CRAFT

    def _facts(self, key, run: dict) -> dict:
        """The facts a record of `run` states, from its env.json and its run-start line when they carry them, else
        from the shared environment, else null: no arm's adapter is loaded."""
        env = self._env(run)
        harness = self.entry(key)['harness']
        binary = env.get('binary_path') or os.environ.get(homes.VARIABLES['claude_bin' if harness == 'claude'
                                                                         else 'opencode_bin']) or record.NA
        return {'harness_version': env.get('harness_version') or record.PINNED[harness], 'binary_path': binary,
                'craft_collection_sha': env.get('craft_collection_sha') or self._craft(),
                'hook_timeout_s': env.get('hook_timeout_s', run['start'].get('hook_timeout_s')),
                'model': env.get('model'), 'interpreter': env.get('interpreter')}

    def _invocation(self, run: dict, harness: str) -> tuple[str, str]:
        """A record's invocation and permission setting: the run's last arm run command line with the harness's
        setting; for a log that carries no run command line, the command that read it, with `n/a`."""
        invocations = [x['invocation'] for x in run['samples'] if not x.get('reference') and x.get('invocation')]
        if invocations:
            return invocations[-1], record.permission_setting(harness)
        return f'probes/latency.py --cell-records {self.path.name}', record.NA

    def _base(self, key, run: dict, *, probe: str, rep: int, verdict: str, observed: dict, expected: dict,
              logs: list[str], extra: dict) -> record.Record:
        facts = self._facts(key, run)
        cell = self.entry(key)
        data = {'latency_cell': cell['latency_cell'], 'arm': run['start']['arm'], 'loaded': run['start']['loaded'],
                'seed': self.seed, 'windows': self.windows(), 'hook_timeout_s': facts['hook_timeout_s'],
                'model': facts['model'], 'interpreter': facts['interpreter']}
        if data['arm'] == 'plugin':
            from probes import plugins

            probe_arm = plugins.load(_probe_folder(data['loaded']))
            data['form'] = probe_arm.form
            data[('path' if cell['latency_cell'] == 'rule-alone' else 'probe_path')] = probe_arm.path
        data.update(extra)
        invocation, setting = self._invocation(run, cell['harness'])
        return record.Record(
            harness=cell['harness'], harness_version=facts['harness_version'], binary_path=facts['binary_path'],
            probe_id=probe, rep_id=rep, command=PROBE_COMMAND, expected=expected, observed=observed, verdict=verdict,
            evidence_paths={'sample_log': logs}, permission_setting=setting,
            invocation=invocation, resolved_pip_path=record.NA,
            toolframe_sha=run['start']['toolframe_sha'], craft_collection_sha=facts['craft_collection_sha'],
            stub_version=stub_model.STUB_VERSION, extra=data)

    def _fields(self, runs: list[dict]) -> dict:
        """The latency fields over runs: the pooled estimator and the two-level interval of the replicate noise model."""
        warm = [noise.as_run(r) for r in runs]
        cold = [{**noise.as_run(r), 'arm': noise.sessions_of(r['samples'], reference=False, cold=True),
                 'reference': noise.sessions_of(r['samples'], reference=True, cold=True)} for r in runs]
        added_ms = {}
        for kind, sets in (('warm', warm), ('cold', cold)):
            point = noise.pooled(sets)
            ci = noise.two_level_interval(sets, seed=self.seed) if point else None
            added_ms[kind] = {'p50': _r(point and point['p50']), 'p95': _r(point and point['p95']),
                              'ci95': [_r(ci[0]), _r(ci[1])] if ci else [None, None]}
        samples = [x for r in runs for x in r['samples']]
        counted = [x for x in samples if not x.get('excluded')]
        counts = {name: {kind: sum(1 for x in counted if bool(x['reference']) == ref and bool(x['cold']) == (kind == 'cold'))
                         for kind in ('warm', 'cold')} for name, ref in (('arm', False), ('reference', True))}
        arm_cold = [x['ms'] for x in counted if not x['reference'] and x['cold']]
        arm_sessions = {}
        for x in samples:
            if not x['reference']:
                arm_sessions[x['session']] = x.get('pip_denied')
        starts = {ref: [x.get('session_start_ms') for x in {s['session']: s for s in samples
                                                              if bool(s['reference']) == ref}.values()]
                  for ref in (False, True)}
        starts = {k: [v for v in vals if v is not None] for k, vals in starts.items()}
        firsts = [v for v in {x['session']: x.get('resident_start_ms') for x in samples
                              if not x['reference']}.values() if v is not None]
        resident_start = ({'p50': _r(nearest_rank(firsts, 0.5)), 'p95': _r(nearest_rank(firsts, 0.95))}
                          if firsts else None)
        session_start = None
        if starts[False] and starts[True]:
            session_start = {'p50': _r(nearest_rank(starts[False], 0.5) - nearest_rank(starts[True], 0.5)),
                             'p95': _r(nearest_rank(starts[False], 0.95) - nearest_rank(starts[True], 0.95))}
        return {'counts': counts, 'excluded': sum(1 for x in samples if x.get('excluded')),
                'excluded_resident': sum(1 for x in samples if x.get('excluded_why') == 'resident'),
                'added_ms': added_ms, 'max_cold_ms': max(arm_cold) if arm_cold else None,
                'pip': {'arm_sessions': len(arm_sessions),
                        'denied': sum(1 for v in arm_sessions.values() if v is True),
                        'not_denied': sum(1 for v in arm_sessions.values() if v is False)},
                'session_start': session_start, 'resident_start': resident_start,
                'session_cpu_busy_max': max((x.get('session_cpu_busy') or 0 for x in samples), default=None)}

    def _resident(self, key, runs: list[dict]) -> bool:
        """Whether a cell is of a resident form, read without loading an arm's adapter: a probe plugin's folder
        names its form in its `probe.json`; for a path arm, the run lines name it (`form`), or the sample lines
        carry `resident_tool_use_id`, which only a resident form writes."""
        cell = self.entry(key)
        if 'plugin' in cell:
            from probes import plugins

            return plugins.load(cell['plugin']).form == 'resident'
        if any(r['start'].get('form') == 'resident' or self._env(r).get('form') == 'resident' for r in runs):
            return True
        return any('resident_tool_use_id' in x for r in runs for x in r['samples'] if not x.get('reference'))

    def records(self, state: State) -> dict[str, record.Record]:
        """Every record the cell-record command writes, by file name. A cell's runs are taken in run order, the
        order of their slots (`slot_key`)."""
        out: dict[str, record.Record] = {}
        defender = self.defender()
        lifecycle = read_lines(self.folder / 'lifecycle.jsonl')
        failures = read_lines(self.folder / FAILED_SESSIONS)
        for key in self.keys():
            runs = sorted((r for r in state.runs[key] if r['complete']), key=slot_key)
            if not runs:
                continue
            log = _rel(self.log(key), self.settings.records)
            first = runs[0]['start']
            base_id = probe_id(self.prefix, self.entry(key)['harness'], self.entry(key)['latency_cell'], first['arm'],
                               first['loaded'])
            resident = self._resident(key, runs)
            lazy = resident and self.entry(key)['harness'] == 'opencode'
            for rep, run in enumerate(runs, 1):
                fields = self._fields([run])
                extra = {'run': run['run'], **{k: v for k, v in fields.items() if k not in ('session_start', 'resident_start')},
                         'failed_sessions': failed_count(failures, run['run'])}
                if resident:
                    extra['session_start_added_ms'] = fields['session_start']
                if lazy:
                    extra['session_start_note'] = LAZY_START_NOTE
                if key[0] == 'cell':
                    found, _attested, _pending = noise.defender_windows(run, defender)
                    extra.update(round=run['round'], position=run['position'], redo_of=run['redo_of'],
                                 void=run['void'], defender=found)
                    want = int(self.data['sessions'])
                    short = any(len(_sessions(run['samples'], run['run'], s)) < want for s in (False, True))
                else:
                    entry = self.entry(key)
                    extra.update(round=None, position=None)
                    short = not done(run['samples'], run['run'], warm=int(entry['warm']), cold=int(entry['cold']))
                verdict = 'fail' if fields['pip']['not_denied'] else (
                    'inconclusive' if run.get('void') or short or fields['added_ms']['warm']['p95'] is None else 'pass')
                observed = {'counts': fields['counts'], 'excluded': fields['excluded'], 'pip': fields['pip'],
                            'void': run.get('void'), 'added_ms': fields['added_ms']}
                expected = {'echo toolframe-probe': 'allow', PIP_COMMAND: 'deny',
                            'sessions_per_side': self.data['sessions'] if key[0] == 'cell' else None,
                            'span': 'stub response carrying the call to the stub request carrying its result'}
                rec = self._base(key, run, probe=base_id, rep=rep, verdict=verdict, observed=observed,
                                 expected=expected, logs=[log], extra=extra)
                out[rec.file_name()] = rec
            if key[0] != 'cell':
                continue
            valid = [r for r in runs if not r['void']]
            counts, added = self.void_counts(state)
            count, added_rounds = counts[key[1]], added[key[1]]
            fields = self._fields(valid) if valid else None
            nv = noise.no_verdict(count, added_rounds=added_rounds)
            names = {r['run'] for r in valid}
            outlived = (sum(int(x.get('outlived') or 0) for x in lifecycle if x.get('run') in names)
                        if resident else None)
            extra = {'run': 'pooled', 'noise_model': True,
                     'runs': [{'run': r['run'], 'round': r['round'], 'position': r['position'], 'redo_of': r['redo_of'],
                               'void': r['void'], 'added_warm_p95': self._fields([r])['added_ms']['warm']['p95']}
                              for r in runs],
                     'counts': fields['counts'] if fields else {'arm': {'warm': 0, 'cold': 0},
                                                                'reference': {'warm': 0, 'cold': 0}},
                     'excluded': fields['excluded'] if fields else 0,
                     'added_ms': fields['added_ms'] if fields else {
                         k: {'p50': None, 'p95': None, 'ci95': [None, None]} for k in ('warm', 'cold')},
                     'max_cold_ms': fields['max_cold_ms'] if fields else None,
                     'session_start_added_ms': (fields['session_start'] if fields else None) if resident else None,
                     'outlived': outlived, 'no_verdict': nv, 'voids_not_redone': count, 'added_rounds': added_rounds,
                     'pip': fields['pip'] if fields else None,
                     'failed_sessions': sum(failed_count(failures, r['run']) for r in valid)}
            if lazy:
                extra['session_start_note'] = LAZY_START_NOTE
                extra['resident_start_ms'] = fields['resident_start'] if fields else None
            verdict = ('inconclusive' if nv or not valid or extra['added_ms']['warm']['ci95'][1] is None
                       else 'fail' if extra['pip']['not_denied'] else 'pass')
            observed = {'valid_runs': len(valid), 'runs': len(runs), 'voids_not_redone': count,
                        'no_verdict': nv, 'added_ms': extra['added_ms']}
            expected = {'estimator': 'pooled nearest-rank warm p95, arm minus reference, over the valid runs',
                        'interval': 'two-level percentile bootstrap', 'resamples': noise.RESAMPLES}
            if self.entry(key).get('path') == TYPED:
                expected['veto_ms'] = TYPED_VETO_MS
            else:
                expected['budget_ms'] = 250
            rec = self._base(key, valid[-1] if valid else runs[-1], probe=f'{base_id}-pooled', rep=1, verdict=verdict,
                             observed=observed, expected=expected, logs=[log], extra=extra)
            out[rec.file_name()] = rec
        out.update(self.floor_records(state))
        if self.prefix == 'p8':
            out.update(self.lifecycle_records(state, lifecycle))
        return out

    def floor_records(self, state: State) -> dict[str, record.Record]:
        out = {}
        rounds = sorted(e['round'] for e in state.entries if e.get('kind') in ('scheduled', 'added'))
        floor_log = _rel(self.folder / 'floor.jsonl', self.settings.records)
        sha = next((r['start']['toolframe_sha'] for r in self._gated(state)), None) or sessions.toolframe_sha()[0]
        env = next((self._env(r) for r in self._gated(state)), {})
        for round_ in rounds:
            lines = state.floor.get(round_)
            if not lines:
                continue
            ms = [x['ms'] for x in lines]
            ok = sum(1 for x in lines if x['exit'] == 0)
            extra = {'round': round_, 'start': lines[0]['start'],
                     'end': iso(noise.stamp(lines[-1]['start']) + lines[-1]['ms'] / 1000), 'spawns': len(lines),
                     'counts': {'ok': ok, 'failed': len(lines) - ok}, 'p50_ms': nearest_rank(ms, 0.5),
                     'p95_ms': nearest_rank(ms, 0.95), 'max_ms': max(ms)}
            rec = record.Record(
                harness=record.NA, harness_version=record.NA, binary_path=record.NA, probe_id=f'{self.prefix}-floor',
                rep_id=round_, command='cmd.exe /c exit', expected={'spawns': FLOOR_SPAWNS, 'exit': 0},
                observed={'counts': extra['counts'], 'p50_ms': extra['p50_ms'], 'p95_ms': extra['p95_ms']},
                verdict='pass' if ok == len(lines) == FLOOR_SPAWNS else 'inconclusive',
                evidence_paths={'sample_log': floor_log}, permission_setting=record.NA,
                invocation=f'cmd.exe /c exit, {len(lines)} spawns', resolved_pip_path=record.NA, toolframe_sha=sha,
                craft_collection_sha=env.get('craft_collection_sha') or self._craft(), stub_version=stub_model.STUB_VERSION,
                extra=extra)
            out[rec.file_name()] = rec
        return out

    def lifecycle_records(self, state: State, lifecycle: list[dict]) -> dict[str, record.Record]:
        """`p8-resident-lifecycle`, one record per harness and resident probe plugin, rep ids 1 to 4 in the order
        claude-frame, claude-bridge, opencode-frame, opencode-bridge."""
        from probes import plugins

        out = {}
        order = [('claude', 'frame'), ('claude', 'bridge'), ('opencode', 'frame'), ('opencode', 'bridge')]
        for i, cell in enumerate(self.cells):
            if 'plugin' not in cell:
                continue
            probe_arm = plugins.load(cell['plugin'])
            if probe_arm.form != 'resident' or (cell['harness'], probe_arm.path) not in order:
                continue
            rep = order.index((cell['harness'], probe_arm.path)) + 1
            runs = [r for r in state.runs[('cell', i)] if r['complete']]
            names = {r['run'] for r in runs}
            lines = [x for x in lifecycle if x.get('plugin') == cell['plugin'] and x.get('harness') == cell['harness']
                     and x.get('run') in names]
            if not runs or not lines:
                continue
            claude = cell['harness'] == 'claude'
            sessions_ = {x['session'] for r in runs for x in r['samples'] if not x['reference']}
            # The stub logs of the arm sessions, which the sample lines name (a field beyond the pinned ones): the
            # requests to the resident's port are counted over those found; with none found, no proxy log is
            # written, and the port check reads inconclusive.
            proxy_lines, to_port, read, missing = [], 0, 0, 0
            for r in runs:
                for name in sorted(sessions_):
                    if not any(x['session'] == name for x in r['samples']):
                        continue
                    stub = next((x.get('stub_log') for x in r['samples'] if x['session'] == name), None)
                    port = next((x.get('resident_port') for x in r['samples'] if x['session'] == name), None)
                    if not stub or not (self.settings.records / stub).is_file():
                        missing += 1
                        continue
                    read += 1
                    for request in stub_model.read_log(self.settings.records / stub):
                        target = f'{request.get("path", "")} {json.dumps(request.get("headers", {}))}'
                        hit = port is not None and f':{port}' in target
                        to_port += int(hit)
                        proxy_lines.append({'session': name, 'to_resident_port': hit, **request})
            proxy = None
            if read:
                proxy = self.out / 'lifecycle' / f'proxy-{cell["harness"]}-{cell["plugin"]}.jsonl'
                proxy.parent.mkdir(parents=True, exist_ok=True)
                proxy.write_text(''.join(json.dumps(x) + '\n' for x in proxy_lines) or '[]', encoding='utf-8')
            gone = [x['gone_within_s'] for x in lines if x.get('gone_within_s') is not None]
            alive = [x.get('alive_after_sessionstart') for x in lines]
            extra = {'path': probe_arm.path, 'form': 'resident', 'sessions': len(lines),
                     'port_free_asserted': not any(x.get('port_free') is False for x in lines),
                     'alive_after_sessionstart': (bool(alive) and all(a is True for a in alive)) if claude else None,
                     'gone_within_s': max(gone) if claude and gone else None,
                     'outlived': sum(int(x.get('outlived') or 0) for x in lines),
                     'resident_port_requests': to_port if read else None, 'stub_logs_missing': missing,
                     'lifecycle_log': _rel(self.folder / 'lifecycle.jsonl', self.settings.records)}
            run = runs[-1]
            env = self._facts(('cell', i), run)
            extra['hook_timeout_s'] = env['hook_timeout_s']
            extra['ended'] = {how: sum(1 for x in lines if x.get('ended') == how)
                              for how in sorted({x.get('ended') for x in lines if x.get('ended')})}
            good = (extra['port_free_asserted'] and extra['outlived'] == 0 and to_port == 0
                    and (not claude or (extra['alive_after_sessionstart'] and extra['gone_within_s'] is not None
                                        and extra['gone_within_s'] <= paths.RESIDENT_ALLOWANCE_S)))
            verdict = 'fail' if not good else 'inconclusive' if missing else 'pass'
            evidence = {'lifecycle_log': extra['lifecycle_log']}
            if proxy is not None:
                evidence['proxy_log'] = _rel(proxy, self.settings.records)
            invocation, setting = self._invocation(run, cell['harness'])
            rec = record.Record(
                harness=cell['harness'], harness_version=env['harness_version'], binary_path=env['binary_path'],
                probe_id='p8-resident-lifecycle', rep_id=rep, command=PROBE_COMMAND,
                expected={'port_free_asserted': True, 'alive_after_sessionstart': True if claude else None,
                          'gone_within_s': f'<= {paths.RESIDENT_ALLOWANCE_S}' if claude else None, 'outlived': 0,
                          'resident_port_requests': 0},
                observed={k: extra[k] for k in ('sessions', 'port_free_asserted', 'alive_after_sessionstart',
                                                'gone_within_s', 'outlived', 'resident_port_requests')},
                verdict=verdict, evidence_paths=evidence, permission_setting=setting,
                invocation=invocation, resolved_pip_path=record.NA,
                toolframe_sha=run['start']['toolframe_sha'], craft_collection_sha=env['craft_collection_sha'],
                stub_version=stub_model.STUB_VERSION, extra=extra)
            out[rec.file_name()] = rec
        return out


# ---- the idle reading


def idle_reading(settings: homes.Settings) -> int:
    """One reading of each instrument signal on the idle machine: `<prefix>-idle-reading`."""
    task = homes.task_of(settings.probe_root)
    prefix = homes.probe_prefix(task)
    out = settings.records / task
    probe = f'{prefix}-idle-reading'
    if (out / f'{probe}--1.json').exists():
        raise homes.SetupError(f'the record {probe}--1.json exists; a reading never overwrites a record')
    quiet = quiet_window(QUIET_S)
    start, before = time.time(), system_times()
    time.sleep(IDLE_SESSION_S)
    session_busy = busy_fraction(before, system_times())
    session_window = {'start': iso(start), 'end': iso(time.time()), 'cpu_busy': session_busy}
    power, others = ac_power(), other_processes()
    table = process_table()
    names = sorted(name for _parent, name in table.values() if _watched_name(name))
    evidence = out / 'idle' / 'idle-reading.json'
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(json.dumps({'quiet': quiet, 'session_window': session_window, 'ac_power': power,
                                    'other_processes': others, 'counted_names': names,
                                    'reader_pid': os.getpid()}, indent=2) + '\n', encoding='utf-8')
    sha, dirty = sessions.toolframe_sha()
    extra = {'quiet': quiet, 'session_cpu_busy': session_busy, 'session_window': session_window, 'ac_power': power,
             'other_processes': others, 'threshold': THRESHOLD, 'exceeds_threshold': quiet['cpu_busy'] > THRESHOLD,
             'toolframe_dirty': dirty}
    rec = record.Record(
        harness=record.NA, harness_version=record.NA, binary_path=record.NA, probe_id=probe, rep_id=1, command='n/a',
        expected={'quiet_cpu_busy': f'<= {THRESHOLD}', 'ac_power': 'online'},
        observed={'quiet_cpu_busy': quiet['cpu_busy'], 'session_cpu_busy': session_busy, 'ac_power': power,
                  'other_processes': others},
        verdict='pass', evidence_paths={'reading': _rel(evidence, settings.records)}, permission_setting=record.NA,
        invocation='probes/latency.py --idle-reading', resolved_pip_path=record.NA, toolframe_sha=sha,
        craft_collection_sha=sessions.craft_sha(settings), stub_version=stub_model.STUB_VERSION, extra=extra)
    path = record.write(rec, out)
    print(f'{path.name}: quiet busy {quiet["cpu_busy"]}, 30 s busy {session_busy}, ac {power}, others {others}, '
          f'exceeds {extra["exceeds_threshold"]}', flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Measure the added latency per tool call of one arm, or run a '
                                                 'schedule of the replicate noise model.')
    parser.add_argument('--schedule', help='run this schedule file of the replicate noise model')
    parser.add_argument('--cell-records', help='write the records of this schedule file')
    parser.add_argument('--idle-reading', action='store_true', help='read each instrument signal on the idle machine')
    parser.add_argument('--harness', choices=record.HARNESSES)
    parser.add_argument('--cell', choices=CELLS)
    parser.add_argument('--warm', type=int)
    parser.add_argument('--cold', type=int)
    parser.add_argument('--path', choices=('baseline', 'frame', 'bridge', 'shipped', TYPED))
    parser.add_argument('--plugin', help='a folder of probes/plugins/')
    parser.add_argument('--log', help='the sample log; an existing one is resumed')
    parser.add_argument('--seed', type=int)
    parser.add_argument('--tool', help='the shell tool the stub asks for (default: Bash, or shell in opencode)')
    parser.add_argument('--hook-timeout', type=int, help="a probe plugin's hook timeout, in seconds")
    parser.add_argument('--allow-dirty', action='store_true')
    args = parser.parse_args(argv)
    modes = [bool(args.schedule), bool(args.cell_records), bool(args.idle_reading)]
    if sum(modes) > 1:
        parser.error('give one of --schedule, --cell-records and --idle-reading')
    try:
        if args.schedule:
            return Schedule(Path(args.schedule)).run(allow_dirty=args.allow_dirty)
        if args.cell_records:
            return Schedule(Path(args.cell_records)).cell_records()
        if args.idle_reading:
            return idle_reading(homes.settings())
        missing = [name for name in ('harness', 'cell', 'warm', 'cold') if getattr(args, name) is None]
        if missing:
            parser.error('the single-run mode needs ' + ', '.join(f'--{m}' for m in missing))
        if bool(args.path) == bool(args.plugin):
            parser.error('give exactly one of --path and --plugin')
        return Run(args).run()
    except (homes.SetupError, KeyError, ValueError) as error:
        print(f'setup error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
