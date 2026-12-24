"""Shared helpers of the launcher's tests: scratch policies, plugin roots and repositories, never the owner's."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

STUB = 'http://127.0.0.1:9'


def toml_value(value) -> str:
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (list, tuple)):
        return '[' + ', '.join(toml_value(v) for v in value) + ']'
    if isinstance(value, dict):
        return '{ ' + ', '.join(f'"{k}" = {toml_value(v)}' for k, v in value.items()) + ' }'
    return '"' + str(value).replace('\\', '/').replace('"', '\\"') + '"'


def write_policy(path: Path, fields: dict, relay: dict | None = None) -> Path:
    relay = {'upstream': 'none', 'endpoint': STUB, 'run_usd': 1.0, 'day_usd': 2.0, 'month_usd': 3.0,
             **(relay or {})}
    lines = [f'{key} = {toml_value(value)}' for key, value in fields.items() if value is not None]
    lines += ['', '[relay]'] + [f'{key} = {toml_value(value)}' for key, value in relay.items() if value is not None]
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return Path(path)


def plugin_root(parent: Path, name: str = 'demo') -> Path:
    root = Path(parent) / name
    (root / '.claude-plugin').mkdir(parents=True, exist_ok=True)
    (root / '.claude-plugin' / 'plugin.json').write_text('{"name": "%s", "version": "0.1.0"}' % name,
                                                          encoding='utf-8')
    return root


def git_env(tmp: Path) -> dict:
    """An environment for git in tests: no global or system configuration of the machine, every credential
    helper reset in the scratch global file, and Git Credential Manager never interactive."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('GIT_', 'GH_'))}
    (tmp / 'gitconfig-empty').write_text('[credential]\n\thelper =\n', encoding='utf-8')
    env.update({'GIT_CONFIG_GLOBAL': str(tmp / 'gitconfig-empty'), 'GIT_CONFIG_NOSYSTEM': '1',
                'GIT_TERMINAL_PROMPT': '0', 'GCM_INTERACTIVE': 'never'})
    return env


def git(args: list[str], cwd: Path, env: dict) -> str:
    done = subprocess.run(['git', *args], cwd=str(cwd), env=env, capture_output=True, text=True, check=False,
                          stdin=subprocess.DEVNULL, timeout=60)
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout


def repo(folder: Path, env: dict, *, remote: str | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    git(['init', '-q', '-b', 'main'], folder, env)
    git(['-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '--allow-empty', '-m', 'x'],
        folder, env)
    if remote is not None:
        git(['remote', 'add', 'origin', remote], folder, env)
    return folder


TOKEN = 'scratch-token-not-real'
OWNER = ('owner-scratch', 'scratch-owner-pass-not-real')


class LoopbackGitServer:
    """`git http-backend` on 127.0.0.1 behind Basic auth for pushes; accepts the scratch token and the scratch owner
    pair only. Its own git calls read no configuration of the machine."""

    def __init__(self, root: Path) -> None:
        import http.server
        import threading

        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.log: list[dict] = []
        env = git_env(self.root)
        git(['init', '-q', '--bare', '-b', 'main', str(self.root / 'r.git')], self.root, env)
        git(['config', 'http.receivepack', 'true'], self.root / 'r.git', env)
        owner = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def handle_one(self, method: str) -> None:
                import base64

                path, _, query = self.path.partition('?')
                push = 'git-receive-pack' in path or 'service=git-receive-pack' in query
                user = None
                auth = self.headers.get('Authorization', '')
                if auth.startswith('Basic '):
                    name, _, password = base64.b64decode(auth[6:]).decode().partition(':')
                    if (name, password) in (('x-access-token', TOKEN), OWNER):
                        user = name
                owner.log.append({'method': method, 'path': path, 'auth_sent': bool(auth), 'user': user})
                if push and user is None:
                    self.send_response(401)
                    self.send_header('WWW-Authenticate', 'Basic realm="scratch"')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
                length = int(self.headers.get('Content-Length') or 0)
                data = self.rfile.read(length) if method == 'POST' else b''
                cgi = {**env, 'GIT_PROJECT_ROOT': str(owner.root), 'GIT_HTTP_EXPORT_ALL': '1', 'PATH_INFO': path,
                       'QUERY_STRING': query, 'REQUEST_METHOD': method,
                       'CONTENT_TYPE': self.headers.get('Content-Type', ''), 'CONTENT_LENGTH': str(len(data)),
                       'REMOTE_USER': user or '', 'REMOTE_ADDR': '127.0.0.1'}
                done = subprocess.run(['git', 'http-backend'], input=data, env=cgi, capture_output=True, timeout=60)
                head, _, rest = done.stdout.partition(b'\r\n\r\n')
                status, headers = 200, []
                for line in head.decode('latin-1').split('\r\n'):
                    key, _, value = line.partition(':')
                    if key.lower() == 'status':
                        status = int(value.strip().split()[0])
                    elif key:
                        headers.append((key, value.strip()))
                self.send_response(status)
                for key, value in headers:
                    self.send_header(key, value)
                self.send_header('Content-Length', str(len(rest)))
                self.end_headers()
                self.wfile.write(rest)

            def do_GET(self) -> None:
                self.handle_one('GET')

            def do_POST(self) -> None:
                self.handle_one('POST')

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.url = f'http://127.0.0.1:{self.server.server_address[1]}/r.git'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
