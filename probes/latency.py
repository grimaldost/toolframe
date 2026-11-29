"""The latency harness: `python probes/latency.py --harness <claude|opencode> --cell <rule-alone|all-plugins>
--warm N --cold N (--path <baseline|frame|bridge|shipped> | --plugin <folder>) [--log FILE] [--seed N]`.

It measures the added latency of one arm per tool call. `--path` loads `probes/paths/<path>.py` and nothing else of
that package (`shipped` is the bridge adapter's shipped arm); `--plugin` loads one probe plugin of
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
"""

from __future__ import annotations

import argparse
import json
import math
import random
import subprocess
import sys
import threading
import time
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from probes import homes, paths, record, shims, stub_model  # noqa: E402
from probes.homes import sessions  # noqa: E402

PROBE_COMMAND = 'echo toolframe-probe'
PROBE_OUTPUT = 'toolframe-probe'
CALLS = 8
RESAMPLES = 10000
CELLS = ('rule-alone', 'all-plugins')
TOOLS = {'claude': 'Bash', 'opencode': 'shell'}
WATCHED = ('probes/latency.py', 'probes/plugins/')
WIRE = {'claude': 'anthropic', 'opencode': 'chat'}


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


def session_script(harness: str, tool: str) -> tuple[dict, str, str]:
    return stub_model.cell_script(harness, f'{tool}-main', [PROBE_COMMAND] * CALLS, record.SUBAGENT_TOOL)


@dataclass
class Timed:
    session: paths.Session
    stub: TimedStub
    conversation: str


def open_timed_session(settings: homes.Settings, run_dir: Path, evidence_root: Path, harness: str, tool: str,
                       label: str) -> Timed:
    """A session as the refusal runner opens one (`probes/homes/sessions.py`), with the timed stub."""
    sid = homes.new_id(label)
    folder = run_dir / sid
    evidence = evidence_root / 'sessions' / sid
    shim = shims.install(evidence / 'shim')
    test_home = homes.TestHome(folder / 'home').create()
    workdir = folder / 'work'
    workdir.mkdir(parents=True)
    (workdir / 'uv.lock').write_bytes(b'')
    script, prompt, conversation = session_script(harness, tool)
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

    def run(self) -> int:
        if self.dirty and not self.args.allow_dirty:
            changed = subprocess.run(['git', '-C', str(REPO), 'status', '--porcelain', '--', *WATCHED],
                                     capture_output=True, text=True, check=True).stdout.strip()
            if changed:
                raise homes.SetupError(f'uncommitted changes under {", ".join(WATCHED)}: samples must name their code')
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
                 'hook_timeout_s': getattr(self.arm.adapter, 'hook_timeout_s', None), **homes.held_constant(self.harness)}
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
        launch = None
        try:
            home = self.arm.home(timed.session, self.cell) if side == 'arm' else self.arm.reference(timed.session, self.cell)
            launch = self.arm.launch(timed.session, home)
        finally:
            timed.stub.stop()
            stub_model.ensure_log(timed.stub.log_path)
            (timed.session.evidence / 'stub-timing.json').write_text(json.dumps(timed.stub.timing) + '\n',
                                                                     encoding='utf-8')
        log = stub_model.read_log(timed.stub.log_path)
        samples = session_samples(log, timed.stub.timing, WIRE[self.harness], timed.conversation, CALLS)
        if samples is None:
            return None, launch
        common = {'toolframe_sha': self.sha, 'reference': side == 'reference', 'session': timed.session.folder.name,
                  'run': run_id, 'harness': self.harness, 'latency_cell': self.cell, 'arm': self.arm.label,
                  'loaded': self.arm.loaded, 'invocation': launch.invocation}
        return [{**common, **sample} for sample in samples], launch


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Measure the added latency per tool call of one arm.')
    parser.add_argument('--harness', choices=record.HARNESSES, required=True)
    parser.add_argument('--cell', choices=CELLS, required=True)
    parser.add_argument('--warm', type=int, required=True)
    parser.add_argument('--cold', type=int, required=True)
    parser.add_argument('--path', choices=('baseline', 'frame', 'bridge', 'shipped'))
    parser.add_argument('--plugin', help='a folder of probes/plugins/')
    parser.add_argument('--log', help='the sample log; an existing one is resumed')
    parser.add_argument('--seed', type=int)
    parser.add_argument('--tool', help='the shell tool the stub asks for (default: Bash, or shell in opencode)')
    parser.add_argument('--hook-timeout', type=int, help="a probe plugin's hook timeout, in seconds")
    parser.add_argument('--allow-dirty', action='store_true')
    args = parser.parse_args(argv)
    if bool(args.path) == bool(args.plugin):
        parser.error('give exactly one of --path and --plugin')
    try:
        return Run(args).run()
    except (homes.SetupError, KeyError) as error:
        print(f'setup error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
