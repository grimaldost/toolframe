"""The interface between the refusal runner (and the latency harness) and the path under test.

Each module of this package that does not start with an underscore and does not end in `_setup` is one path's
adapter: it defines `ADAPTER`, an object holding every member of `PathAdapter`, and the runner finds it by the
`--path` value alone. The runner owns what every path shares: the stub, the pip shim, the case folder (a uv
project), the allow-list environment of the session, the script, the records and their classification. The adapter
owns what is its own: how its test homes are laid out and loaded, how a session starts, its case-1 reason string,
the columns of the expected-outcomes table (`probes/expected_outcomes.toml`) it reads, and how it makes each
breakage of that table's rows in its test home.

`ShippedArm` is a separate Protocol, of the arm that ships a path as craft-collection does today; only one adapter
holds it, and `PathAdapter` leaves its members out.

The README's section "Writing an adapter" gives the conventions a new adapter follows.
"""

from __future__ import annotations

import importlib
import json
import pkgutil
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol

# The rows of the expected-outcomes table, in its order: what each breakage breaks.
BREAKAGES = {
    1: "the entry's executable absent",
    2: '`uv` absent from PATH',
    3: "uv's interpreter absent",
    4: 'the script absent',
    5: 'an import failing at start',
    6: "the handler's import failing inside the frame dispatcher",
    7: 'past its timeout',
    8: 'invalid output',
    # The resident form's rows. Rows 9, 11 and 13 break a resident that is already running: the breakage arms the
    # resident (it counts the requests it answers and breaks at the next one), so the break takes effect at the
    # point its row names; rows 10 and 12 are made before the resident starts.
    9: 'the resident ended before the call',
    10: "the resident's interpreter absent at its start",
    11: 'the resident past its timeout',
    12: 'an import failing inside the resident',
    13: "the resident's answer not JSON",
}


@dataclass
class Session:
    """One harness session the runner prepares; the adapter lays out its home and starts it.

    `env` is the allow-list environment every harness process gets, for the session's test home (`test_home`);
    `argv_tail` is the run command after the binary (the prompt and the permission setting in it). The adapter may
    add to `env` what its path needs and must keep the rest.
    """

    harness: str
    cell: str
    folder: Path
    test_home: Path
    workdir: Path
    shim: Path
    stub_url: str
    binary: Path
    env: dict[str, str]
    argv_tail: list[str]
    evidence: Path


@dataclass
class Breakage:
    """What `make_breakage` did: `made` is false when the form cannot have the breakage (the table's "n/a").

    `reasons` maps an outcome word of the table (`setting`, `own deny`) to the breakage's own text by which that
    block shows in the tool result; a block shows as `setting` or `own deny` only when that text is found.
    `runs_uv` says whether the path's entry runs `uv`, for the cells that depend on it.
    """

    row: int
    control: bool
    made: bool
    description: str
    reasons: dict[str, str] = field(default_factory=dict)
    runs_uv: bool | None = None


@dataclass
class Launch:
    """How a session went: its invocation, the exit code (None on a timeout), and its own evidence files.

    `breakage_exit` is the exit code of the broken rule's own process when the adapter knows it; `facts` holds
    anything else the adapter observed that a record should carry (as extra keys). An adapter reports its entry's
    hook timeout, in seconds, as `facts['hook_timeout_s']`; the runner stores it in each session record and refuses
    a launch, in a home that loads a hook, that leaves it out.
    """

    invocation: str
    exit_code: int | None
    seconds: float
    evidence: dict[str, Path] = field(default_factory=dict)
    breakage_exit: int | None = None
    facts: dict = field(default_factory=dict)


class PathAdapter(Protocol):
    """One path under test, as the refusal runner and the latency harness drive it."""

    reason: str
    """The case-1 reason string, fixed in advance, that must reach the stub in the denied call's tool result."""

    def install(self, harness: str, root: Path) -> None:
        """Install the path for `harness` under `root` once per run, before any session."""
        ...

    def launch(self, session: Session, home: Path) -> Launch:
        """Start one session in `home`, one of this path's test homes, and wait for its end."""
        ...

    def rule_alone_home(self, session: Session) -> Path:
        """Lay out the rule-alone cell's test home for `session`: the arm's uv-rule entry and nothing else."""
        ...

    def all_plugins_home(self, session: Session) -> Path | None:
        """Lay out the all-plugins cell's test home, or None where the path loads no other plugin. The refusal
        runner runs every case in this home when it is not None."""
        ...

    def rule_alone_reference_home(self, session: Session) -> Path:
        """The no-hook reference of the rule-alone cell."""
        ...

    def all_plugins_reference_home(self, session: Session) -> Path | None:
        """The no-hook reference of the all-plugins cell, or None where that cell is n/a."""
        ...

    def columns(self, harness: str) -> tuple[str, ...]:
        """The expected-outcomes column ids this path reads in `harness`, under the execution form it ships."""
        ...

    def make_breakage(self, session: Session, home: Path, row: int, control: bool) -> Breakage:
        """Make the breakage of row `row` of the expected-outcomes table in `home`, or, with `control`, its paired
        control."""
        ...


class ShippedArm(Protocol):
    """The arm that ships a path as craft-collection ships it today, Claude Code only."""

    def install_shipped(self, harness: str, root: Path) -> None:
        """Install the shipped arm under `root`."""
        ...

    def launch_shipped(self, session: Session, home: Path) -> Launch:
        """Start one session of the shipped arm in `home`."""
        ...

    def shipped_home(self, session: Session) -> Path:
        """Lay out the shipped arm's test home."""
        ...

    def shipped_reference_home(self, session: Session) -> Path:
        """The shipped arm's no-hook reference."""
        ...


# ---- the resident of a resident form, after its session
#
# In a resident form a launch reports, in its facts, `resident_port` (Claude Code), `resident_pid` (the resident's
# process id once ready, or None when it starts lazily, as in opencode, where its trace names it), `resident_trace`
# (relative to the test home: one line per answered call, with the resident's `pid`) and `port_free`. After the
# session the runner allows the resident `RESIDENT_ALLOWANCE_S` to exit, then ends one that outlived its session
# through its own shutdown: a file `resident.stop`, beside the trace, holding its process id.

RESIDENT_ALLOWANCE_S = 10
RESIDENT_STOP = 'resident.stop'
RESIDENT_START = 'resident-start.jsonl'
_SYNCHRONIZE = 0x00100000


def _wait(pid: int, milliseconds: int) -> bool:
    """Whether process `pid` is gone, waiting at most `milliseconds` for it."""
    import ctypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(_SYNCHRONIZE, False, int(pid))
    if not handle:
        return True
    try:
        return kernel.WaitForSingleObject(ctypes.c_void_p(handle), int(milliseconds)) == 0
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def alive(pid: int) -> bool:
    return not _wait(pid, 0)


def wait_gone(pid: int, seconds: float) -> float | None:
    """The time process `pid` was seen gone, waiting at most `seconds`; None when it is still alive."""
    deadline = time.time() + seconds
    while True:
        if _wait(pid, 100):
            return time.time()
        if time.time() >= deadline:
            return None


def end_resident(folder: Path, pid: int, allowance_s: float = RESIDENT_ALLOWANCE_S) -> dict:
    """Allow the resident `pid` `allowance_s` to exit; if it outlived that, end it through its own shutdown (the stop
    file in `folder`, the folder of its trace) and wait for it. Never by its process id from outside."""
    gone_at = wait_gone(pid, allowance_s)
    if gone_at is not None:
        return {'outlived': False, 'gone': True, 'gone_at': gone_at}
    stop = Path(folder) / RESIDENT_STOP
    stop.write_text(str(pid), encoding='utf-8')
    try:
        gone_at = wait_gone(pid, 10)
    finally:
        stop.unlink(missing_ok=True)
    return {'outlived': True, 'gone': gone_at is not None, 'gone_at': gone_at}


def _jsonl(path: Path) -> list[dict]:
    found = []
    try:
        lines = Path(path).read_text(encoding='utf-8').splitlines()
    except OSError:
        return found
    for line in lines:
        try:
            found.append(json.loads(line))
        except ValueError:
            continue
    return found


def _stamp(value: str) -> float:
    return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()


def settle_resident(test_home: Path, facts: dict, allowance_s: float = RESIDENT_ALLOWANCE_S) -> dict | None:
    """After a session of a resident form: end every resident of the session that outlived it, and the session's
    lifecycle reading: `port_free`, `alive_after_sessionstart` and `gone_within_s` (Claude Code; None in opencode),
    `outlived` (0 or 1) and the residents' process ids. None for a session that loads no resident."""
    if not facts.get('resident_trace'):
        return None
    trace = Path(test_home) / facts['resident_trace']
    lines = _jsonl(trace)
    started = [x for x in _jsonl(trace.parent / RESIDENT_START) if x.get('event') == 'ready']
    pids = [facts['resident_pid']] if facts.get('resident_pid') else []
    pids += sorted({x['pid'] for x in lines if x.get('pid')} - set(pids))
    ended_at = facts.get('ended_at') or time.time()
    outlived, gone_within = 0, None
    for pid in pids:
        ended = end_resident(trace.parent, pid, max(0.0, allowance_s - (time.time() - ended_at)))
        outlived += int(ended['outlived'])
        if pid == facts.get('resident_pid') and ended['gone_at'] is not None:
            exits = [_stamp(x['at']) for x in _jsonl(trace.parent / RESIDENT_START)
                     if x.get('event') == 'exit' and x.get('pid') == pid and x.get('at')]
            gone = min([ended['gone_at'], *exits])
            gone_within = round(max(0.0, gone - ended_at), 3)
    claude = facts.get('resident_port') is not None
    alive_after = None
    if claude:
        ready = started[-1] if started else {}
        returned = _stamp(ready['returned_at']) if ready.get('returned_at') else None
        alive_after = bool(ready.get('alive_at_return')) and returned is not None and any(
            x.get('pid') == ready.get('pid') and _stamp(x['time']) >= returned for x in lines if x.get('time'))
    return {'port_free': facts.get('port_free'), 'alive_after_sessionstart': alive_after,
            'gone_within_s': gone_within if claude else None, 'outlived': min(outlived, 1), 'pids': pids}


def names() -> list[str]:
    """The adapters of this package: its modules but the private ones and the `_setup` helpers."""
    found = []
    for info in pkgutil.iter_modules(__path__):
        if not info.name.startswith('_') and not info.name.endswith('_setup'):
            found.append(info.name)
    return sorted(found)


def load(name: str) -> PathAdapter:
    """The adapter named `name`, the `ADAPTER` of its module."""
    if name not in names():
        raise KeyError(f'no adapter {name!r}; known: {", ".join(names())}')
    module = importlib.import_module(f'{__name__}.{name}')
    return module.ADAPTER
