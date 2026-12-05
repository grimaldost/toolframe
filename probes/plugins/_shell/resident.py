"""The resident of the probe plugins' resident form, standard library only: one long-lived Python process per harness
session that decides every shell call of the session in memory.

The frame's shell root runs it as its translator copy in server mode (`toolframe_shell/translate.py` loads this file,
`toolframe_shell/resident.py`, by its path and hands it the translator's decision); the bridge's overlay holds it as
its script host (`hooks/script_host.py`), which runs engineering-discipline's `uv_enforce.py`, unchanged, in-process
for each call: the call's Claude Code-shaped payload on stdin, exit 2 with stderr a deny with that reason, exit 0 an
allow with no decision, any other end an error.

    <python> -I <host> --harness claude --start --config FILE
        The SessionStart starter. It reads the SessionStart payload on stdin, finds the harness process (the
        nearest ancestor whose image is the pinned binary, known by the file name or the path in the
        configuration, or by TOOLFRAME_CLAUDE_BIN), starts the resident detached and returns only when the
        resident reports ready on its stdout (exit 0), or when it fails or does not report within the starter's
        own wait (exit 1), which leaves no resident.
    <python> -I <host> --harness claude --serve --config FILE --session ID --parent PID
        The resident over HTTP on 127.0.0.1 at the configured port. It answers the session it was started for
        and no other (a status that is not 2xx), and exits when the harness process ends.
    <python> -I <host> --harness opencode --stdio --config FILE
        The resident over stdio, the opencode probe plugin's child: one JSON line per request, `{"id", "payload"}`,
        and one per answer, `{"id", "decision"[, "reason"]}` or `{"id", "error"}`. It exits when its stdin ends.

Every answered call appends one line to the trace (the file TOOLFRAME_RESIDENT_TRACE names, else the configured
one): the call's `tool_use_id`, the decision, the time and the resident's `pid`. Beside the trace, the starter
appends one line per resident it started (`resident-start.jsonl`), and a file `resident.stop` holding the
resident's process id asks it to exit (its own shutdown, which the runner uses for a resident that outlived its
session).

The configuration may arm a breakage that takes effect in the running resident, keyed to the requests it answers:
`arm` `{"row": 9 | 11 | 13, "after": N}` ends the resident right after its N-th answer (row 9), holds every later
answer `delay_s` seconds, past the hook timeout (row 11), or answers every later request with text that is not JSON
(row 13).
"""

from __future__ import annotations

import io
import json
import os
import runpy
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TAG = '[toolframe resident]'
TRACE_ENV = 'TOOLFRAME_RESIDENT_TRACE'
BINARY_ENV = 'TOOLFRAME_CLAUDE_BIN'
START = 'resident-start.jsonl'
STOP = 'resident.stop'
STDERR_LOG = 'resident-stderr.log'
NOT_JSON = 'this answer of the resident is not JSON'
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
SYNCHRONIZE = 0x00100000
QUERY_LIMITED = 0x1000


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def options(argv: list[str]) -> dict:
    found: dict = {}
    for index, item in enumerate(argv):
        if not item.startswith('--'):
            continue
        value = argv[index + 1] if index + 1 < len(argv) and not argv[index + 1].startswith('--') else True
        found[item[2:]] = value
    return found


def load_config(path) -> dict:
    return json.loads(Path(path).read_text(encoding='utf-8'))


def trace_path(config: dict) -> Path:
    return Path(os.environ.get(TRACE_ENV) or config['trace'])


# ---- processes (Windows API through ctypes)

if os.name == 'nt':
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL('kernel32', use_last_error=True)

    class _Entry(ctypes.Structure):
        _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('th32ProcessID', wintypes.DWORD),
                    ('th32DefaultHeapID', ctypes.c_void_p), ('th32ModuleID', wintypes.DWORD),
                    ('cntThreads', wintypes.DWORD), ('th32ParentProcessID', wintypes.DWORD),
                    ('pcPriClassBase', ctypes.c_long), ('dwFlags', wintypes.DWORD),
                    ('szExeFile', ctypes.c_wchar * 260)]

    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Entry)]
    _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Entry)]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _k32.WaitForSingleObject.restype = wintypes.DWORD
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
    _k32.GetCurrentProcess.restype = wintypes.HANDLE
    _k32.GetProcessTimes.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4]


def process_table() -> dict[int, tuple[int, str]]:
    """Every process: its id, its parent's id and its image's file name."""
    snap = _k32.CreateToolhelp32Snapshot(2, 0)
    found = {}
    entry = _Entry()
    entry.dwSize = ctypes.sizeof(_Entry)
    ok = _k32.Process32FirstW(snap, ctypes.byref(entry))
    while ok:
        found[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
        ok = _k32.Process32NextW(snap, ctypes.byref(entry))
    _k32.CloseHandle(snap)
    return found


def image_of(pid: int) -> str | None:
    handle = _k32.OpenProcess(QUERY_LIMITED, False, pid)
    if not handle:
        return None
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(32768)
        return buffer.value if _k32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)) else None
    finally:
        _k32.CloseHandle(handle)


def alive(pid: int) -> bool:
    handle = _k32.OpenProcess(SYNCHRONIZE, False, pid)
    if not handle:
        return False
    try:
        return _k32.WaitForSingleObject(handle, 0) != 0
    finally:
        _k32.CloseHandle(handle)


def _same(a: str | None, b: str | None) -> bool:
    return bool(a and b) and os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def harness_ancestor(config: dict) -> int | None:
    """The nearest ancestor of this process whose image is the pinned binary: by its file name, by the path in the
    configuration or by TOOLFRAME_CLAUDE_BIN."""
    table = process_table()
    name = str(config.get('binary_name') or '').lower()
    paths = [config.get('binary_path'), os.environ.get(BINARY_ENV)]
    seen = {os.getpid()}
    pid = table.get(os.getpid(), (0, ''))[0]
    while pid in table and pid not in seen:
        seen.add(pid)
        parent, exe = table[pid]
        if exe.lower() == name:
            return pid
        image = image_of(pid)
        if any(_same(image, p) for p in paths):
            return pid
        pid = parent
    return None


# ---- answers


def http_answer(decision: str, reason: str | None) -> tuple[int, bytes]:
    """The 2xx JSON answer of a decision: a deny with its reason, or an allow with no decision, which is the http form of
    an exit 0 with no decision. Never an empty body, which Claude Code reads as an allow, and never an allow
    decision."""
    output: dict = {'hookEventName': 'PreToolUse'}
    if decision == 'deny':
        output.update(permissionDecision='deny', permissionDecisionReason=reason or f'{TAG} denied with no reason')
    return 200, json.dumps({'hookSpecificOutput': output}).encode('utf-8')


def http_error(message: str, status: int = 500) -> tuple[int, bytes]:
    return status, (message or f'{TAG} error').encode('utf-8')


class ScriptHost:
    """The bridge's script host: the hook script run in-process, as `python <script>` would run it, once per call."""

    def __init__(self, script) -> None:
        self.script = Path(script)
        self.lock = threading.Lock()

    def decide(self, payload) -> tuple[str, str | None]:
        stdin, stdout, stderr = io.StringIO(json.dumps(payload)), io.StringIO(), io.StringIO()
        with self.lock:
            saved = sys.stdin, sys.stdout, sys.stderr, sys.argv, list(sys.path)
            sys.stdin, sys.stdout, sys.stderr = stdin, stdout, stderr
            sys.argv = [str(self.script)]
            sys.path.insert(0, str(self.script.parent))
            try:
                runpy.run_path(str(self.script), run_name='__main__')
                code = 0
            except SystemExit as end:
                code = end.code if isinstance(end.code, int) else (0 if end.code is None else 1)
            finally:
                sys.stdin, sys.stdout, sys.stderr, sys.argv, sys.path[:] = saved
        text = stderr.getvalue().strip()
        if code == 2:
            return 'deny', text
        if code == 0:
            return 'allow', None
        raise RuntimeError(f'the script exited {code}: {text[:500]}')


class Resident:
    """The decisions of one resident, with its trace and its armed breakage."""

    def __init__(self, config: dict, decide) -> None:
        self.config = config
        self.decide = decide
        self.trace = trace_path(config)
        self.trace.parent.mkdir(parents=True, exist_ok=True)
        self.count = 0
        self.lock = threading.Lock()
        self.arm = config.get('arm') or {}

    def note(self, ident, decision: str, started: float) -> None:
        line = {'tool_use_id': ident, 'decision': decision, 'time': now(), 'pid': os.getpid(),
                'ms': round((time.perf_counter() - started) * 1000, 3)}
        with self.lock, open(self.trace, 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(line) + '\n')

    def respond(self, payload, ident) -> tuple[str, object]:
        """('decision', (decision, reason)), ('error', message) or ('not-json', text), and whether to end after."""
        started = time.perf_counter()
        with self.lock:
            self.count += 1
            n = self.count
        row, after = self.arm.get('row'), int(self.arm.get('after') or 0)
        broken = bool(row) and n > after
        if broken and row == 13:
            self.note(ident, 'not-json', started)
            return 'not-json', NOT_JSON
        if broken and row == 11:
            time.sleep(float(self.config.get('delay_s') or 60))
        try:
            decision, reason = self.decide(payload)
        except BaseException as error:  # noqa: BLE001 - any failure of the rule is an error answer
            self.note(ident, 'error', started)
            return 'error', f'{TAG} the call could not be decided ({type(error).__name__}: {error})'
        self.note(ident, decision, started)
        return 'decision', (decision, reason)

    def ends_after(self) -> bool:
        return self.arm.get('row') == 9 and self.count >= int(self.arm.get('after') or 0)


def leave(folder: Path, why: str) -> None:
    """Note this resident's exit beside its trace, then exit."""
    try:
        with open(folder / START, 'a', encoding='utf-8') as handle:
            handle.write(json.dumps({'event': 'exit', 'pid': os.getpid(), 'at': now(), 'why': why}) + '\n')
    finally:
        os._exit(0)


def watch(stop: Path, harness_pid: int | None) -> None:
    """End this process when the harness process ends, or when the stop file names it."""
    handle = _k32.OpenProcess(SYNCHRONIZE, False, harness_pid) if harness_pid else None
    if harness_pid and not handle:
        leave(stop.parent, 'the harness process was gone at start')
    me = str(os.getpid())
    while True:
        if handle and _k32.WaitForSingleObject(handle, 250) == 0:
            leave(stop.parent, 'the harness process ended')
        if not handle:
            time.sleep(0.25)
        try:
            if stop.read_text(encoding='utf-8').strip() == me:
                leave(stop.parent, 'the stop file named this resident')
        except OSError:
            pass


def created_at() -> float | None:
    """This process's creation time, POSIX seconds, from GetProcessTimes; None when it cannot be read."""
    if os.name != 'nt':
        return None
    times = [wintypes.FILETIME() for _ in range(4)]
    if not _k32.GetProcessTimes(_k32.GetCurrentProcess(), *[ctypes.byref(t) for t in times]):
        return None
    return (((times[0].dwHighDateTime << 32) | times[0].dwLowDateTime) - 116444736000000000) / 1e7


def note_start(folder: Path, harness: str) -> None:
    """Note, beside the trace, a resident that a plugin started lazily (opencode, at the first shell call): its
    process id and its own start time, from its process's creation to ready, which falls in that call's sample."""
    created = created_at()
    line = {'event': 'ready', 'harness': harness, 'pid': os.getpid(), 'at': now(),
            'start_ms': None if created is None else round((time.time() - created) * 1000, 3)}
    try:
        with open(folder / START, 'a', encoding='utf-8') as handle:
            handle.write(json.dumps(line) + '\n')
    except OSError:
        pass


def ready(line: dict) -> None:
    sys.stdout.write(json.dumps(line) + '\n')
    sys.stdout.flush()


def serve_http(config: dict, decide_factory, session: str, harness_pid: int) -> int:
    port = int(config['port'])

    class Server(ThreadingHTTPServer):
        allow_reuse_address = False
        daemon_threads = True

        def server_bind(self) -> None:
            import socket

            if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()

    holder: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def send(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()

        def do_POST(self) -> None:
            resident = holder['resident']
            raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            try:
                payload = json.loads(raw)
            except ValueError:
                return self.send(*http_error(f'{TAG} the request is not JSON', 400), 'text/plain')
            if not isinstance(payload, dict) or payload.get('session_id') != session:
                other = payload.get('session_id') if isinstance(payload, dict) else None
                return self.send(*http_error(f'{TAG} this resident serves session {session}, not {other}', 409),
                                 'text/plain')
            kind, value = resident.respond(payload, payload.get('tool_use_id'))
            if kind == 'not-json':
                self.send(200, str(value).encode('utf-8'), 'application/json')
            elif kind == 'error':
                self.send(*http_error(str(value)), 'text/plain')
            else:
                self.send(*http_answer(*value), 'application/json')
            if resident.ends_after():
                threading.Timer(0.2, os._exit, args=(0,)).start()

    try:
        server = Server(('127.0.0.1', port), Handler)
    except OSError as error:
        ready({'ready': False, 'error': f'{TAG} the port {port} could not be bound: {error}'})
        return 1
    try:
        holder['resident'] = Resident(config, decide_factory())
    except BaseException as error:  # noqa: BLE001 - a resident that cannot load its rule does not start
        ready({'ready': False, 'error': f'{TAG} the rule could not be loaded ({type(error).__name__}: {error})'})
        return 1
    threading.Thread(target=watch, args=(trace_path(config).parent / STOP, harness_pid), daemon=True).start()
    ready({'ready': True, 'pid': os.getpid(), 'port': port, 'session_id': session})
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 1)
    sys.stdout = open(os.devnull, 'w', encoding='utf-8')
    server.serve_forever()
    return 0


def serve_stdio(config: dict, decide_factory) -> int:
    try:
        resident = Resident(config, decide_factory())
    except BaseException as error:  # noqa: BLE001 - a resident that cannot load its rule does not start
        ready({'ready': False, 'error': f'{TAG} the rule could not be loaded ({type(error).__name__}: {error})'})
        return 1
    threading.Thread(target=watch, args=(trace_path(config).parent / STOP, None), daemon=True).start()
    note_start(trace_path(config).parent, 'opencode')
    ready({'ready': True, 'pid': os.getpid()})
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            request = json.loads(line)
            ident, payload = request.get('id'), request.get('payload')
        except (ValueError, AttributeError):
            ready({'id': None, 'error': f'{TAG} the request is not JSON'})
            continue
        kind, value = resident.respond(payload, ident)
        if kind == 'not-json':
            sys.stdout.write(f'{value}\n')
            sys.stdout.flush()
        elif kind == 'error':
            ready({'id': ident, 'error': value})
        else:
            decision, reason = value
            ready({'id': ident, 'decision': decision} | ({'reason': reason} if decision == 'deny' else {}))
        if resident.ends_after():
            os._exit(0)
    return 0


def start(config_path: str, harness: str) -> int:
    """The SessionStart starter: start the resident, and return once it is ready."""
    config = load_config(config_path)
    try:
        payload = json.loads(sys.stdin.read() or '{}')
    except ValueError:
        payload = {}
    session = payload.get('session_id') if isinstance(payload, dict) else None
    if not session:
        sys.stderr.write(f'{TAG} the SessionStart payload names no session_id\n')
        return 1
    harness_pid = harness_ancestor(config)
    if harness_pid is None:
        sys.stderr.write(f'{TAG} no ancestor of the starter is the pinned binary {config.get("binary_name")}\n')
        return 1
    trace = trace_path(config)
    trace.parent.mkdir(parents=True, exist_ok=True)
    argv = [str(config['python']), '-I', os.path.abspath(sys.argv[0]), '--harness', harness, '--serve', '--config',
            str(config_path), '--session', session, '--parent', str(harness_pid)]
    log = open(trace.parent / STDERR_LOG, 'ab')
    base = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        try:
            child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log,
                                     creationflags=base | CREATE_BREAKAWAY_FROM_JOB, close_fds=True)
        except PermissionError:
            child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log,
                                     creationflags=base, close_fds=True)
    except OSError as error:
        sys.stderr.write(f'{TAG} the resident did not start: {error}\n')
        return 1
    finally:
        log.close()
    got: dict = {}
    reader = threading.Thread(target=lambda: got.update(line=child.stdout.readline()), daemon=True)
    reader.start()
    reader.join(float(config.get('start_wait_s') or 20))
    try:
        answer = json.loads(got.get('line') or b'{}')
    except ValueError:
        answer = {}
    if not answer.get('ready'):
        sys.stderr.write(f'{TAG} the resident did not report ready: {answer.get("error") or "no answer in time"}\n')
        return 1
    pid = int(answer['pid'])
    line = {'event': 'ready', 'pid': pid, 'port': answer.get('port'), 'session_id': session,
            'harness_pid': harness_pid, 'starter_pid': os.getpid(), 'alive_at_return': alive(pid),
            'returned_at': now()}
    with open(trace.parent / START, 'a', encoding='utf-8') as handle:
        handle.write(json.dumps(line) + '\n')
    return 0


def main(argv: list[str], decide_factory=None) -> int:
    found = options(argv)
    config_path = found.get('config')
    if not isinstance(config_path, str):
        sys.stderr.write(f'{TAG} --config is required\n')
        return 2
    harness = found.get('harness') if isinstance(found.get('harness'), str) else 'claude'
    if decide_factory is None:
        script = load_config(config_path)['script']
        decide_factory = lambda: ScriptHost(script).decide  # noqa: E731
    if found.get('start'):
        return start(config_path, harness)
    config = load_config(config_path)
    if found.get('serve'):
        return serve_http(config, decide_factory, str(found.get('session')), int(found.get('parent') or 0) or None)
    if found.get('stdio'):
        return serve_stdio(config, decide_factory)
    sys.stderr.write(f'{TAG} give one of --start, --serve and --stdio\n')
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
