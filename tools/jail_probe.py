"""What a session confined by bubblewrap can do on this machine: a probe for the design, not a part of the launcher.

It answers three questions: whether `bwrap` starts for an ordinary user with every option the design wants, whether a
virtual environment installed by copy works inside, and whether opencode answers inside, with a fake model that it
reaches only through a Unix socket.
"""

from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
ETC = ('ld.so.cache', 'ld.so.conf', 'ld.so.conf.d', 'ssl', 'ca-certificates', 'alternatives', 'localtime',
       'nsswitch.conf')

INSIDE = '''
import os, socket, subprocess, sys, threading
path, port = sys.argv[1], int(sys.argv[2])
def pump(a, b):
    try:
        while data := a.recv(65536): b.sendall(data)
    except OSError: pass
    for s in (a, b):
        try: s.shutdown(socket.SHUT_RDWR)
        except OSError: pass
def serve(s):
    while True:
        c, _ = s.accept(); u = socket.socket(socket.AF_UNIX); u.connect(path)
        threading.Thread(target=pump, args=(c, u), daemon=True).start()
        threading.Thread(target=pump, args=(u, c), daemon=True).start()
s = socket.socket(); s.bind(('127.0.0.1', port)); s.listen(64)
threading.Thread(target=serve, args=(s,), daemon=True).start()
sys.exit(subprocess.run(sys.argv[3:]).returncode)
'''


def seccomp() -> bytes:
    """A filter that refuses AF_VSOCK sockets, the kernel's keyring and the x32 calls, answers that there is no io_uring, and
    allows the rest (x86_64)."""
    def op(code: int, k: int, jt: int = 0, jf: int = 0) -> bytes:
        return struct.pack('HBBI', code, jt, jf, k)
    load, equal, above, give = 0x20, 0x15, 0x35, 0x06
    allow, refuse, absent = 0x7FFF0000, 0x00050001, 0x00050026
    return b''.join([op(load, 4), op(equal, 0xC000003E, 1, 0), op(give, refuse),
                     op(load, 0), op(above, 0x40000000, 9, 0),
                     op(equal, 248, 8, 0), op(equal, 249, 7, 0), op(equal, 250, 6, 0),
                     op(equal, 425, 6, 0), op(equal, 426, 5, 0), op(equal, 427, 4, 0),
                     op(equal, 41, 0, 4), op(load, 16), op(equal, 40, 0, 2),
                     op(give, refuse), op(give, absent), op(give, allow)])


def jail(rw: list[Path], ro: list[Path], env: dict[str, str], cwd: Path, command: list[str], stdin: bytes = b'',
         timeout: float = 120) -> subprocess.CompletedProcess:
    args = ['bwrap', '--unshare-all', '--unshare-user', '--disable-userns', '--cap-drop', 'ALL', '--die-with-parent',
            '--new-session', '--clearenv', '--ro-bind', '/usr', '/usr']
    for name in ('bin', 'sbin', 'lib', 'lib64'):
        if os.path.islink(f'/{name}'):
            args += ['--symlink', os.readlink(f'/{name}'), f'/{name}']
    for name in ETC:
        args += ['--ro-bind-try', f'/etc/{name}', f'/etc/{name}']
    args += ['--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp']
    for folder in ro:
        args += ['--ro-bind', str(folder), str(folder)]
    for folder in rw:
        args += ['--bind', str(folder), str(folder)]
    for name, value in env.items():
        args += ['--setenv', name, value]
    read, write = os.pipe()
    os.write(write, seccomp())
    os.close(write)
    try:
        return subprocess.run([*args, '--seccomp', str(read), '--remount-ro', '/', '--chdir', str(cwd), '--', *command], input=stdin,
                              capture_output=True, timeout=timeout, pass_fds=(read,), env={'PATH': '/usr/bin:/bin'})
    finally:
        os.close(read)


def say(name: str, found: object) -> None:
    print(f'{name:<32} {found}', flush=True)


def shown(done: subprocess.CompletedProcess) -> str:
    return f'exit {done.returncode} out {done.stdout[-300:]!r} err {done.stderr[-500:]!r}'


def pump(a: socket.socket, b: socket.socket) -> None:
    try:
        while data := a.recv(65536):
            b.sendall(data)
    except OSError:
        pass
    for side in (a, b):
        try:
            side.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


# A plugin that writes down what opencode gives each hook the adapter uses.
PLUGIN = '''
import { appendFileSync } from "node:fs";
const shape = (v, d = 0) => v === null || typeof v !== "object" ? typeof v : Array.isArray(v) ? [v.length ? shape(v[0], d + 1) : ""]
  : d > 3 ? "object" : Object.fromEntries(Object.keys(v).sort().map((k) => [k, shape(v[k], d + 1)]));
export default { id: "shape-probe", setup: async (ctx) => {
  const note = (name, value) => appendFileSync(ctx.options.log, JSON.stringify({ name, value }) + "\\n");
  note("ctx", Object.fromEntries(Object.keys(ctx).sort().map((k) => [k, ctx[k] && typeof ctx[k] === "object" ? Object.keys(ctx[k]).sort() : typeof ctx[k]])));
  note("version", ctx.app?.version ?? null);
  for (const [area, hook] of [["tool", "execute.before"], ["tool", "execute.after"], ["session", "prompt"], ["session", "context"],
    ["session", "experimental.idle"], ["shell", "create.before"]]) {
    try { await ctx[area].hook(hook, (event) => { note(`${area}:${hook}`, shape(event)); }); }
    catch (error) { note(`${area}:${hook} refused`, String(error)); }
  }
} };
'''


def main() -> int:
    opencode = Path(sys.argv[1]).resolve()
    say('bwrap', subprocess.run(['bwrap', '--version'], capture_output=True, text=True).stdout.strip())
    limit = Path('/proc/sys/kernel/apparmor_restrict_unprivileged_userns')
    say('apparmor restricts userns', limit.read_text().strip() if limit.exists() else 'no such setting')
    # Not under /tmp, which is a folder of its own inside.
    top = Path(tempfile.mkdtemp(prefix='jail-', dir=Path.home()))
    work, home, wire = top / 'work', top / 'home', top / 'wire'
    for folder in (work, home, wire):
        folder.mkdir()
    path = {'PATH': '/usr/bin:/bin', 'HOME': str(home), 'LANG': 'C.UTF-8'}
    began = time.monotonic()
    done = jail([work], [], path, work, ['/usr/bin/true'])
    say('starts', f'{shown(done)} in {time.monotonic() - began:.3f}s')
    if done.returncode:
        return 1
    tries = {
        'vsock': 'import socket; socket.socket(40, 1)',
        'keyring': 'import ctypes; c = ctypes.CDLL(None, use_errno=True); assert c.syscall(250, 0, -3, 0) >= 0, '
                   'ctypes.get_errno()',
        'io_uring': 'import ctypes; c = ctypes.CDLL(None, use_errno=True); p = ctypes.create_string_buffer(120); '
                    'assert c.syscall(425, 4, p) >= 0, ctypes.get_errno()',
        'another user namespace': 'import ctypes; c = ctypes.CDLL(None, use_errno=True); '
                                  'assert c.unshare(0x10000000) == 0, ctypes.get_errno()',
        'a folder of the caller': f'import os; print(os.listdir({str(REPO)!r}))',
        'reopen standard input': 'print(open("/proc/self/fd/0", "r+").fileno())',
        'write beside': f'open({str(top / "beside")!r}, "w")',
        'internet': 'import socket; socket.create_connection(("1.1.1.1", 443), 3)',
    }
    for name, code in tries.items():
        done = jail([work], [], path, work, ['/usr/bin/python3', '-c', code])
        say(f'escape: {name}', 'PASSED ' + shown(done) if done.returncode == 0 else done.stderr.decode()[-90:].strip())
        outside = subprocess.run(['/usr/bin/python3', '-c', code], capture_output=True, text=True, input='')
        say('  outside', 'passes' if outside.returncode == 0 else outside.stderr[-90:].strip())

    say('written beside, seen outside', (top / 'beside').exists())  # by the control outside
    (top / 'beside').unlink(missing_ok=True)
    jail([work], [], path, work, ['/usr/bin/python3', '-c', tries['write beside']])
    say('written beside from the inside', (top / 'beside').exists())

    # A virtual environment installed by copy, with an interpreter of uv's own in the caller's home.
    venv, online = work / '.venv', {**os.environ, 'UV_LINK_MODE': 'copy'}
    subprocess.run(['uv', 'venv', '-q', '--managed-python', '--python', '3.14', str(venv)], check=True, env=online)
    subprocess.run(['uv', 'pip', 'install', '-q', '--python', str(venv), 'pytest'], check=True, env=online)
    linked = sum(1 for file in venv.rglob('*')
                 if file.is_file() and not file.is_symlink() and file.stat().st_nlink > 1)
    interpreter = (venv / 'bin' / 'python').resolve().parents[1]
    say('venv', f'{linked} files with a second name; its interpreter is {interpreter}')
    (work / 'test_one.py').write_text('def test_one():\n    assert True\n')
    done = jail([work], [interpreter.parent], path, work, [str(venv / 'bin' / 'python'), '-m', 'pytest', '-q', 'test_one.py'])
    say('venv inside', shown(done))

    # opencode, with the fake model outside behind a Unix socket.
    from toolframe.launcher import canary, render

    stub = canary.Stub([{'id': 'call_0', 'command': 'echo written > by-the-model.txt; id -u'}], top / 'stub.jsonl')
    package = top / 'plugin'
    package.mkdir()
    (package / 'index.js').write_text(PLUGIN)
    (package / 'package.json').write_text(json.dumps({'name': 'shape-probe', 'version': '0.0.1', 'type': 'module',
                                                      'main': 'index.js', 'exports': './index.js'}))
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    door = socket.socket(socket.AF_UNIX)
    door.bind(str(wire / 'model.sock'))
    door.listen(64)

    def serve() -> None:
        while True:
            near, _ = door.accept()
            far = socket.create_connection(stub.server_address)
            threading.Thread(target=pump, args=(near, far), daemon=True).start()
            threading.Thread(target=pump, args=(far, near), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    heard: list[bytes] = []
    take = stub.RequestHandlerClass.do_POST

    def do_POST(handler) -> None:
        import io
        raw = handler.rfile.read(int(handler.headers.get('Content-Length') or 0))
        heard.append(raw)
        handler.rfile = io.BytesIO(raw)
        handler.close_connection = True
        take(handler)

    stub.RequestHandlerClass.do_POST = do_POST
    config = home / 'config' / 'opencode'
    config.mkdir(parents=True)
    (config / 'opencode.json').write_text(json.dumps({
        'plugins': [{'package': str(package), 'options': {'log': str(home / 'shapes.jsonl')}}],
        'update': 'disable', 'model': 'relay/stub-model', 'small_model': 'relay/stub-model',
        'providers': {'relay': {'name': 'Relay', 'env': ['PROBE_KEY'], 'package': render.PROVIDER_PACKAGE,
                                'settings': {'baseURL': 'http://127.0.0.1:4100/v1'},
                                'models': {'stub-model': {'name': 'stub-model'}}}}}))
    (config / 'service.json').write_text(render.SERVICE_SETTINGS)
    inside = top / 'inside.py'
    inside.write_text(INSIDE)
    env = {**path, 'PROBE_KEY': 'not-a-key', 'SHELL': '/bin/bash', 'XDG_CONFIG_HOME': str(home / 'config'),
           'XDG_DATA_HOME': str(home / 'data'), 'XDG_STATE_HOME': str(home / 'state'),
           'XDG_CACHE_HOME': str(home / 'cache'), 'OPENCODE_DB': str(home / 'opencode.db'),
           **dict.fromkeys(render.LAYERS_OFF + render.WATCHER_OFF + render.OPENCODE_SWITCHES, '1')}
    subprocess.run(['git', 'init', '-q', str(work)], check=True)
    command = ['/usr/bin/python3', str(inside), str(wire / 'model.sock'), '4100', str(opencode), 'run', '--standalone',
               '--auto', '--format', 'json', '--title', 'task', '--model', 'relay/stub-model']
    began = time.monotonic()
    try:
        done = jail([work, home], [wire, inside, opencode, package], env, work, command, stdin='Do as told: ação.\n'.encode())
        say('opencode inside', f'{shown(done)} in {time.monotonic() - began:.1f}s')
    except subprocess.TimeoutExpired as late:
        say('opencode inside', f'timed out; out {(late.stdout or b"")[-800:]!r} err {(late.stderr or b"")[-800:]!r}')
    say('the model was asked', (top / 'stub.jsonl').read_text() if (top / 'stub.jsonl').exists() else 'never')
    shapes = home / 'shapes.jsonl'
    for line in shapes.read_text().splitlines() if shapes.exists() else ['no hook was called']:
        say('SHAPE', line)
    kinds: dict[str, int] = {}
    for line in done.stdout.decode().splitlines():
        kind = json.loads(line).get('type')
        kinds[kind] = kinds.get(kind, 0) + 1
    say('KINDS', kinds)
    for raw in heard:
        body = json.loads(raw)
        say('BODY', {key: value if not isinstance(value, (list, dict, str)) else type(value).__name__ for key, value in
                     sorted(body.items())})
        say('BODY tools', sorted({(tool.get('type'), *sorted(tool)) for tool in body.get('tools', [])}))
        say('BODY messages', sorted({(m['role'], type(m.get('content')).__name__, *sorted(m)) for m in body['messages']}))
    say('the tool wrote', (work / 'by-the-model.txt').exists())
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
