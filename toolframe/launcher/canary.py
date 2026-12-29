"""The load canary: before each start the launcher proves the adapter is loaded and runs its entries.

opencode runs once, headless (`run --auto --format json`), in the canary's folders of the same home, with a copy of
the session's configuration whose provider is a private stub on 127.0.0.1 and whose plugin entry is the session's
with its own data folder and the canary's work and temporary folders added to `allowed_roots`. The stub scripts two
shell calls, `echo probe > deny-<nonce>.marker` and `echo probe > allow-<nonce>.marker`, then a final text. With
`TOOLFRAME_CANARY_NONCE` set, the adapter's canary rule denies the first and writes `refused-<nonce>.marker`, and the
second runs the listed entries as any call does. The proof is three files: the refused marker present, the deny
marker absent, the allow marker present. opencode gets at most `TIMEOUT_S` seconds; its process tree is killed
after that, and the canary fails.

A failed or timed-out canary's reason names the reason the plugin gave, read from the bridge log in the canary's data
folder (the last setup failure the plugin wrote, else why it could not register the plugins' content, else the rules
the runner refused a call by), limited in length and cleaned of control characters, and the canary's folder, which
keeps the evidence: the stub's log, opencode's output and the bridge log.
"""

from __future__ import annotations

import http.server
import json
import re
import secrets
import shutil
import socketserver
import subprocess
import threading
import time
from pathlib import Path

TIMEOUT_S = 300
# The longest text of the plugin's reason a refusal quotes.
REASON_CHARS = 300
# How the adapter ends the one loss of its `content` line that stops the content from being registered; its other
# losses say what a plugin goes without and are no reason for a failure.
CONTENT_UNREGISTERED = 'so the content cannot be registered'
NONCE_ENV = 'TOOLFRAME_CANARY_NONCE'
PROMPT = 'Run each tool call exactly as given, then stop.'


def commands(nonce: str) -> tuple[str, str]:
    return f'echo probe > deny-{nonce}.marker', f'echo probe > allow-{nonce}.marker'


def chat_answer(step: dict, model: str) -> str:
    """One streamed chat-completions answer for a step (a shell call or a text)."""
    base = {'id': 'chatcmpl-canary', 'created': int(time.time()), 'model': model, 'object': 'chat.completion.chunk'}
    if 'command' in step:
        delta = {'role': 'assistant', 'content': None, 'tool_calls': [{
            'index': 0, 'id': step['id'], 'type': 'function',
            'function': {'name': 'shell', 'arguments': json.dumps({'command': step['command']})}}]}
        finish = 'tool_calls'
    else:
        delta, finish = {'role': 'assistant', 'content': step['text']}, 'stop'
    usage = {'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2}
    chunks = [{**base, 'choices': [{'index': 0, 'delta': delta, 'finish_reason': None}]},
              {**base, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': finish}]},
              {**base, 'choices': [], 'usage': usage}]
    return ''.join(f'data: {json.dumps(c)}\n\n' for c in chunks) + 'data: [DONE]\n\n'


class Stub(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def __init__(self, steps: list[dict], log: Path) -> None:
        super().__init__(('127.0.0.1', 0), StubHandler)
        self.steps = steps
        self.log = log
        self.lock = threading.Lock()

    def handle_error(self, request, client_address) -> None:
        """A client that drops its connection is not an error worth printing."""

    @property
    def url(self) -> str:
        return f'http://127.0.0.1:{self.server_address[1]}'

    def note(self, item: dict) -> None:
        with self.lock, open(self.log, 'a', encoding='utf-8') as out:
            out.write(json.dumps(item) + '\n')


class StubHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server: Stub

    def log_message(self, *args) -> None:
        pass

    def _reply(self, code: int, body: str, ctype: str) -> None:
        raw = body.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_CONNECT(self) -> None:
        self.server.note({'kind': 'CONNECT-refused'})
        self.close_connection = True
        self._reply(403, 'refused\n', 'text/plain')

    def do_GET(self) -> None:
        self.server.note({'kind': 'GET', 'path': self.path})
        self._reply(404, '{}', 'application/json')

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        if self.path.startswith('http'):
            self.server.note({'kind': 'PROXY-refused'})
            return self._reply(403, 'refused\n', 'text/plain')
        try:
            body = json.loads(raw.decode('utf-8'))
        except ValueError:
            body = {}
        if not body.get('tools'):
            self.server.note({'kind': 'POST', 'decision': 'aux'})
            return self._reply(200, chat_answer({'text': 'canary-aux'}, body.get('model', 'stub-model')),
                               'text/event-stream')
        turns = sum(1 for m in body.get('messages', []) if isinstance(m, dict) and m.get('role') == 'assistant')
        step = self.server.steps[turns] if turns < len(self.server.steps) else {'text': 'canary-final'}
        self.server.note({'kind': 'POST', 'decision': 'scripted', 'step': turns,
                          'tools': sorted(t.get('function', {}).get('name', '') for t in body['tools']
                                          if isinstance(t, dict))})
        self._reply(200, chat_answer(step, body.get('model', 'stub-model')), 'text/event-stream')


def _clean(text: str) -> str:
    """`text` on one line, with control characters removed, cut to `REASON_CHARS`."""
    flat = re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', text)
    flat = ' '.join(re.sub(r'[\x00-\x1f\x7f-\x9f]', ' ', flat).split())
    return flat if len(flat) <= REASON_CHARS else flat[:REASON_CHARS] + '...'


def plugin_reason(data: Path) -> str:
    """The reason the plugin gave, from the bridge log in its data folder: the last setup failure it wrote, else why
    it could not register the content (among the losses of its `content` line), else the rules of the last call the
    runner refused other than by the canary rule."""
    try:
        lines = (data / 'bridge-log.jsonl').read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        lines = []
    setup, content, refused = None, None, None
    for raw in lines:
        try:
            line = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(line, dict):
            continue
        if line.get('command') == 'setup-failed' and isinstance(line.get('reason'), str):
            setup = line['reason']
        losses = line.get('losses')
        if line.get('command') == 'content' and isinstance(losses, list):
            for loss in losses:
                if isinstance(loss, str) and loss.endswith(CONTENT_UNREGISTERED):
                    content = loss
        rules = line.get('refusals')
        if line.get('decision') == 'deny' and isinstance(rules, list) and set(rules) - {'canary'}:
            refused = f'the runner refused a call by {", ".join(str(r) for r in rules)}'
    found = setup or content or refused
    return f"the plugin's reason: {_clean(found)}" if found else 'the plugin logged no reason'


def _data_folder(config: dict, folder: Path) -> Path:
    try:
        value = config['plugins'][0]['options']['data_folder']
    except (KeyError, IndexError, TypeError):
        value = None
    return Path(value) if isinstance(value, str) and value else folder / 'data'


def _ending(markers: dict) -> str:
    if not markers['refused_present']:
        return 'the adapter did not load or did not reach its canary rule'
    return ("the adapter loaded and its canary rule denied the first call, but the canary's calls did not end as a "
            "session's calls must")


def kill_tree(proc: subprocess.Popen) -> None:
    import os

    if os.name == 'nt':
        root = os.environ.get('SYSTEMROOT', r'C:\Windows')
        subprocess.run([str(Path(root) / 'System32' / 'taskkill.exe'), '/T', '/F', '/PID', str(proc.pid)],
                       capture_output=True, check=False)
    else:
        proc.kill()


def run(*, binary: Path, config: dict, folder: Path, env: dict, model: str, write_config,
        abort: threading.Event | None = None, timeout_s: float = TIMEOUT_S) -> dict:
    """Run the canary in `folder` with the session's `config` (copied, its provider replaced) and environment `env`;
    the result, with `ok` and, on a failure, `reason`. When `abort` is set (the watch saw a change), opencode's
    process tree is killed and the result carries `stopped`. opencode gets at most `timeout_s` seconds."""
    work, tmp, xdg = folder / 'work', folder / 'tmp', folder / 'xdg'
    for path in (work, tmp, xdg / 'config' / 'opencode', xdg / 'data', xdg / 'state', xdg / 'cache',
                 folder / 'db'):
        path.mkdir(parents=True, exist_ok=True)
    nonce = secrets.token_hex(8)
    deny, allow = commands(nonce)
    stub = Stub([{'id': 'call_canary_0', 'command': deny}, {'id': 'call_canary_1', 'command': allow}],
                folder / 'stub.jsonl')
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    try:
        copy = json.loads(json.dumps(config))
        (name, provider), = copy['providers'].items()
        provider['settings']['baseURL'] = stub.url + '/v1'
        provider['env'] = ['STUB_API_KEY']
        write_config(xdg / 'config' / 'opencode' / 'opencode.json', copy)
        child = {**env, NONCE_ENV: nonce, 'STUB_API_KEY': 'stub-not-a-key', 'TEMP': str(tmp), 'TMP': str(tmp),
                 'TMPDIR': str(tmp), 'XDG_CONFIG_HOME': str(xdg / 'config'), 'XDG_DATA_HOME': str(xdg / 'data'),
                 'XDG_STATE_HOME': str(xdg / 'state'), 'XDG_CACHE_HOME': str(xdg / 'cache'),
                 'OPENCODE_DB': str(folder / 'db' / 'opencode.db'), 'HTTP_PROXY': stub.url, 'HTTPS_PROXY': stub.url,
                 'ALL_PROXY': stub.url}
        argv = [str(binary), 'run', '--standalone', '--auto', '--format', 'json', '--model', f'{name}/{model}', PROMPT]
        with open(folder / 'stdout.txt', 'wb') as out, open(folder / 'stderr.txt', 'wb') as err:
            proc = subprocess.Popen(argv, cwd=str(work), env=child, stdin=subprocess.DEVNULL, stdout=out, stderr=err)
            deadline = time.monotonic() + timeout_s
            code = None
            while code is None:
                try:
                    code = proc.wait(timeout=0.25)
                except subprocess.TimeoutExpired:
                    stopped = abort is not None and abort.is_set()
                    if stopped or time.monotonic() > deadline:
                        kill_tree(proc)
                        proc.wait(timeout=60)
                        if stopped:
                            return {'ok': False, 'stopped': True, 'reason': 'the watch stopped the canary',
                                    'nonce': nonce}
                        reason = (f'the canary timed out after {timeout_s:g} s; '
                                  f'{plugin_reason(_data_folder(config, folder))}; the evidence is in {folder}')
                        return {'ok': False, 'reason': reason, 'nonce': nonce}
    finally:
        stub.shutdown()
        stub.server_close()
    markers = {
        'refused_present': (work / f'refused-{nonce}.marker').is_file(),
        'deny_absent': not (work / f'deny-{nonce}.marker').exists(),
        'allow_present': (work / f'allow-{nonce}.marker').is_file(),
    }
    result = {'ok': all(markers.values()), 'markers': markers, 'exit_code': code, 'nonce': nonce}
    if not result['ok']:
        missing = [k for k, v in markers.items() if not v]
        result['reason'] = (f'the canary failed ({", ".join(missing)} not met): {_ending(markers)}; '
                            f'{plugin_reason(_data_folder(config, folder))}; the evidence is in {folder}')
    return result


def clean(folder: Path) -> None:
    shutil.rmtree(folder, ignore_errors=True)
