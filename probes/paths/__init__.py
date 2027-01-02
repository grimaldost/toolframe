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
# (relative to the test home: one line per answered call, with the resident's `pid`) and `port_free`; it may also
# report `resident_python` (the interpreter the resident runs) and `launched_at` and `ended_at` (the session's span,
# POSIX seconds). After the session the runner allows the resident `RESIDENT_ALLOWANCE_S` to exit. One that outlived
# its session is asked to end through its own shutdown (a file `resident.stop`, beside the trace, holding its process
# id); if it is still alive after that wait, the runner ends it by its recorded process id, only after checking that
# the process is the session's resident: its id is named by the session's trace or start lines, its image is the
# resident's interpreter (a Python interpreter when the facts name none), and it was created while the session ran
# (the span the facts report, else the span the runner measured around the launch), and the resident's start file
# holds no exit line of its own for that id (a live process with the id of a resident that recorded its exit reuses
# the id). A process that no span ties to the session is never ended, whatever interpreter it runs.

RESIDENT_ALLOWANCE_S = 10
RESIDENT_STOP_WAIT_S = 10
RESIDENT_STOP = 'resident.stop'
RESIDENT_START = 'resident-start.jsonl'
_SYNCHRONIZE = 0x00100000
_TERMINATE = 0x0001
_QUERY_LIMITED = 0x1000
_EPOCH_AS_FILETIME = 116444736000000000
_CREATED_SLACK_S = 2.0


def _kernel():
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel.QueryFullProcessImageNameW.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.LPWSTR,
                                                  ctypes.POINTER(wintypes.DWORD)]
    kernel.GetProcessTimes.argtypes = [ctypes.c_void_p, *[ctypes.POINTER(wintypes.FILETIME)] * 4]
    kernel.TerminateProcess.argtypes = [ctypes.c_void_p, wintypes.UINT]
    return kernel


def _wait(pid: int, milliseconds: int) -> bool:
    """Whether process `pid` is gone, waiting at most `milliseconds` for it."""
    kernel = _kernel()
    handle = kernel.OpenProcess(_SYNCHRONIZE, False, int(pid))
    if not handle:
        return True
    try:
        return kernel.WaitForSingleObject(handle, int(milliseconds)) == 0
    finally:
        kernel.CloseHandle(handle)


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


def _norm(path) -> str:
    """A path as it is compared: links followed, since the image the system reports for a process is the link's target."""
    import os

    return os.path.normcase(os.path.realpath(str(path)))


def interpreter_images(python) -> set[str]:
    """The images a process running `python` can have: `python` itself and, for a venv's interpreter (which starts
    its base interpreter as the process that runs the code), the base interpreter its `pyvenv.cfg` names."""
    python = Path(python)
    images = {_norm(python)}
    for folder in (python.parent, python.parent.parent):
        config = folder / 'pyvenv.cfg'
        if not config.is_file():
            continue
        values = {}
        for line in config.read_text(encoding='utf-8', errors='replace').splitlines():
            key, sep, value = line.partition('=')
            if sep:
                values[key.strip().lower()] = value.strip()
        if values.get('executable'):
            images.add(_norm(values['executable']))
        if values.get('home'):
            images.add(_norm(Path(values['home']) / python.name))
        break
    return images


def terminate_verified(pid: int, *, recorded: set[int] | None, python=None,
                       window: tuple[float, float] | None = None) -> str:
    """End process `pid` only when it is tied to the session: `recorded` (the process ids the session's trace and
    start lines name) holds it, its image is one of `python`'s (`interpreter_images`; a Python interpreter's file
    name when `python` is None), and it was created within `window` (the session's span, with a small slack before
    its start and none after its end, since a resident is never created after its session ends). With
    no `window` it is refused whatever `python` says: an interpreter may be shared with other processes of the
    machine, so only the creation time ties a process to the session. Returns `terminated`, `alive` (it did not end),
    or `refused: <why>`; the checks and the end use one handle."""
    import ctypes
    from ctypes import wintypes

    if not recorded or int(pid) not in recorded:
        return "refused: the session's trace and start lines do not name this process"
    if window is None:
        return 'refused: no session span ties this process to the session'
    kernel = _kernel()
    handle = kernel.OpenProcess(_TERMINATE | _QUERY_LIMITED | _SYNCHRONIZE, False, int(pid))
    if not handle:
        return 'refused: the process could not be opened'
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(32768)
        image = buffer.value if kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)) else ''
        if python is not None:
            if not image or _norm(image) not in interpreter_images(python):
                return f"refused: its image {image!r} is not the resident's interpreter"
        elif not Path(image).name.lower().startswith('python'):
            return f'refused: its image {image!r} is not a Python interpreter'
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
            return 'refused: its creation time could not be read'
        created = (((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime) - _EPOCH_AS_FILETIME) / 1e7
        if not window[0] - _CREATED_SLACK_S <= created <= window[1]:
            return 'refused: it was created outside the session'
        if not kernel.TerminateProcess(handle, 1):
            return 'alive'
        return 'terminated' if kernel.WaitForSingleObject(handle, 10000) == 0 else 'alive'
    finally:
        kernel.CloseHandle(handle)


def end_resident(folder: Path, pid: int, allowance_s: float = RESIDENT_ALLOWANCE_S, *,
                 stop_wait_s: float = RESIDENT_STOP_WAIT_S, recorded: set[int] | None = None, python=None,
                 window: tuple[float, float] | None = None) -> dict:
    """Allow the resident `pid` `allowance_s` to exit. One that outlived that is asked to end through its own
    shutdown (the stop file in `folder`, the folder of its trace), and, if it is still alive after `stop_wait_s`,
    ended by its process id once `terminate_verified` ties it to the session, unless the resident's start file in
    `folder` records its own exit under that id (refused: the live process reuses the id). `ended` says how it ended:
    `exited`, `stop-file`, `terminated`, `alive` or `refused: <why>`."""
    gone_at = wait_gone(pid, allowance_s)
    if gone_at is not None:
        return {'outlived': False, 'gone': True, 'gone_at': gone_at, 'ended': 'exited'}
    stop = Path(folder) / RESIDENT_STOP
    stop.write_text(str(pid), encoding='utf-8')
    try:
        gone_at = wait_gone(pid, stop_wait_s)
    finally:
        stop.unlink(missing_ok=True)
    if gone_at is not None:
        return {'outlived': True, 'gone': True, 'gone_at': gone_at, 'ended': 'stop-file'}
    if _recorded_exit(Path(folder) / RESIDENT_START, pid):
        # The resident wrote its own exit: a live process with that id now is another one that reuses it.
        return {'outlived': True, 'gone': False, 'gone_at': None,
                'ended': 'refused: the resident recorded its own exit'}
    ended = terminate_verified(pid, recorded=recorded, python=python, window=window)
    gone_at = time.time() if ended == 'terminated' else None
    return {'outlived': True, 'gone': gone_at is not None, 'gone_at': gone_at, 'ended': ended}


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


def _recorded_exit(start_file: Path, pid: int) -> bool:
    """Whether the resident's start file holds an `exit` line for process `pid`."""
    for line in _jsonl(start_file):
        if line.get('event') != 'exit':
            continue
        try:
            if int(line.get('pid')) == int(pid):
                return True
        except (TypeError, ValueError):
            continue
    return False


def _stamp(value: str) -> float:
    return datetime.fromisoformat(value.replace('Z', '+00:00')).timestamp()


def settle_resident(test_home: Path, facts: dict, allowance_s: float = RESIDENT_ALLOWANCE_S, *,
                    stop_wait_s: float = RESIDENT_STOP_WAIT_S,
                    span: tuple[float, float] | None = None) -> dict | None:
    """After a session of a resident form: end every resident of the session that outlived it, and the session's
    lifecycle reading: `port_free`, `alive_after_sessionstart` and `gone_within_s` (Claude Code; None in opencode),
    `outlived` (0 or 1), how the residents ended (`ended`), the signed time from the session's end to the resident's
    exit (`gone_signed_s`, of which `gone_within_s` is the value clamped at 0), the resident's own exit stamp
    (`exit_at`) and the residents' process ids. None for a session that loads no resident.

    `span` is the session's span as the caller measured it (POSIX seconds, from just before the launch to after it
    returned); it stands for the launch facts' `launched_at` and `ended_at` when the facts do not carry them, so the
    creation-time check applies to every arm, whatever its launch reports."""
    if not facts.get('resident_trace'):
        return None
    trace = Path(test_home) / facts['resident_trace']
    lines = _jsonl(trace)
    start_lines = _jsonl(trace.parent / RESIDENT_START)
    started = [x for x in start_lines if x.get('event') == 'ready']
    recorded = {int(x['pid']) for x in [*lines, *started] if x.get('pid')}
    pids = [facts['resident_pid']] if facts.get('resident_pid') else []
    pids += sorted({x['pid'] for x in lines if x.get('pid')} - set(pids))
    launched_at = facts.get('launched_at') or (span[0] if span else None)
    ended_at = facts.get('ended_at') or (span[1] if span else None) or time.time()
    window = (launched_at, ended_at) if launched_at else None
    outlived, gone_within, gone_signed, exit_at, hows = 0, None, None, None, []
    for pid in pids:
        ended = end_resident(trace.parent, pid, max(0.0, allowance_s - (time.time() - ended_at)),
                             stop_wait_s=stop_wait_s, recorded=recorded, python=facts.get('resident_python'),
                             window=window)
        outlived += int(ended['outlived'])
        hows.append(ended['ended'])
        if pid == facts.get('resident_pid') and ended['gone_at'] is not None:
            exits = [x['at'] for x in _jsonl(trace.parent / RESIDENT_START)
                     if x.get('event') == 'exit' and x.get('pid') == pid and x.get('at')]
            exit_at = min(exits, key=_stamp) if exits else None
            gone = min([ended['gone_at'], *(_stamp(x) for x in exits)])
            gone_signed = round(gone - ended_at, 3)
            gone_within = round(max(0.0, gone_signed), 3)
    claude = facts.get('resident_port') is not None
    alive_after = None
    if claude:
        ready = started[-1] if started else {}
        returned = _stamp(ready['returned_at']) if ready.get('returned_at') else None
        alive_after = bool(ready.get('alive_at_return')) and returned is not None and any(
            x.get('pid') == ready.get('pid') and _stamp(x['time']) >= returned for x in lines if x.get('time'))
    return {'port_free': facts.get('port_free'), 'alive_after_sessionstart': alive_after,
            'gone_within_s': gone_within if claude else None, 'outlived': min(outlived, 1), 'pids': pids,
            'ended': ', '.join(dict.fromkeys(hows)) or None,
            'gone_signed_s': gone_signed if claude else None, 'exit_at': exit_at if claude else None}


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
