"""The relay: a local HTTP server on 127.0.0.1, run inside the launcher's process, the only holder of the provider
key, and the session's proxy.

- `POST /v1/chat/completions` with this run's capability as its bearer is forwarded to the upstream
  (`<upstream>/v1/chat/completions`) with `http.client`, which reads no proxy variable, carrying
  `Authorization: Bearer <key>` and none of the incoming headers but the body's type. A request without the
  capability, or carrying the key itself, is refused.
- Prices: a request whose `model` has no price is refused (400). The relay writes the output cap into the body
  (`max_tokens`, and `max_completion_tokens` when present, at most `max_output_tokens`) and reserves the worst cost:
  the forwarded body's bytes as input tokens (a token is at least one byte) plus the capped output, at the model's
  prices. When the run's total, the day's or the month's (UTC) would pass its ceiling with that reservation, the
  request is refused with 402 and the ceiling's name, and nothing is forwarded. The answer settles the request at the
  larger of its reported `usage.cost` and its `usage` tokens at the model's prices, else at the reservation.
- The ledger: reservations and settlements are appended to `<state>/ledger.ndjson`, which the next start replays,
  so the day and month ceilings hold across runs. A ledger that exists and cannot be read, or holds a line that is
  not a ledger entry, refuses the start; the relay holds an exclusive lock on `<state>/relay.lock` for its life.
- A proxied request (an absolute URL, or `CONNECT`) is refused with 403 and logged with its host, so a client that
  honours the proxy variables reaches only the provider and the hosts the policy puts in `NO_PROXY`.

Every request gets one line in `<run>/relay-log.ndjson`: never a body, a header value, the key or the capability.
Under `same-user` a program the session runs can still read the key from this process or rewrite the ledger; the
key's own credit limit at the provider is the hard cap.
"""

from __future__ import annotations

import hmac
import http.client
import http.server
import json
import os
import secrets
import socketserver
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

ROUTE = '/v1/chat/completions'
MAX_BODY = 32 * 1024 * 1024
LEDGER = 'ledger.ndjson'
LOG = 'relay-log.ndjson'
LOCK = 'relay.lock'
UPSTREAM_TIMEOUT_S = 600


def _now() -> datetime:
    return datetime.now(UTC)


def _refused(reason: str) -> Exception:
    from toolframe.launcher.policy import Refused

    return Refused(reason)


def read_ledger(ledger: Path) -> list[dict]:
    """The ledger's entries; [] when it does not exist. Refused when it cannot be read or holds a bad line."""
    if not ledger.exists():
        return []
    try:
        lines = ledger.read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeDecodeError) as error:
        raise _refused(f'the relay ledger {ledger} cannot be read: {type(error).__name__}') from None
    items = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
            ok = (isinstance(item, dict) and item.get('kind') in ('reserve', 'settle')
                  and isinstance(item.get('request'), str) and isinstance(item.get('time'), str)
                  and isinstance(item.get('usd'), (int, float)) and not isinstance(item.get('usd'), bool))
        except ValueError:
            ok = False
        if not ok:
            raise _refused(f'the relay ledger {ledger} holds a line that is not a ledger entry (line {number})')
        items.append(item)
    return items


def totals(ledger: Path, now: datetime) -> tuple[float, float]:
    """The day's and the month's spend (UTC) in the ledger: each request at its settlement, else its reservation."""
    requests: dict[str, tuple[str, float]] = {}
    for item in read_ledger(ledger):
        key, stamp, usd = item['request'], item['time'], float(item['usd'])
        if item.get('kind') == 'settle' or key not in requests:
            requests[key] = (stamp, usd)
    day = month = 0.0
    for stamp, usd in requests.values():
        if stamp[:7] == now.strftime('%Y-%m'):
            month += usd
            if stamp[:10] == now.strftime('%Y-%m-%d'):
                day += usd
    return day, month


def usage_of(raw: bytes) -> dict | None:
    """`usage` of a JSON answer or of the last SSE chunk that carries one."""
    text = raw.decode('utf-8', errors='replace')
    candidates = [text] + [line[5:].strip() for line in text.splitlines() if line.startswith('data:')]
    found = None
    for item in candidates:
        try:
            value = json.loads(item)
        except ValueError:
            continue
        usage = value.get('usage') if isinstance(value, dict) else None
        if isinstance(usage, dict):
            found = usage
    return found


def _number(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
        return float(value)
    return None


def cost_of(raw: bytes) -> float | None:
    """`usage.cost` of a JSON answer or of the last SSE chunk that carries one."""
    usage = usage_of(raw)
    return _number(usage.get('cost')) if usage else None


def settled_cost(raw: bytes, price: tuple[float, float]) -> float | None:
    """The larger of the reported `usage.cost` and the `usage` tokens at `price`; None when the answer has neither."""
    usage = usage_of(raw)
    if not usage:
        return None
    reported = _number(usage.get('cost'))
    prompt, completion = _number(usage.get('prompt_tokens')), _number(usage.get('completion_tokens'))
    priced = None
    if prompt is not None or completion is not None:
        priced = (prompt or 0.0) * price[0] / 1e6 + (completion or 0.0) * price[1] / 1e6
    found = [v for v in (reported, priced) if v is not None]
    return max(found) if found else None


def capped(body: dict, cap: int) -> tuple[dict, int]:
    """`body` with its output limit at most `cap`, and that limit."""
    out = dict(body)
    limit = cap
    for key in ('max_tokens', 'max_completion_tokens'):
        value = out.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            limit = min(limit, value)
    out['max_tokens'] = limit
    if 'max_completion_tokens' in out:
        out['max_completion_tokens'] = limit
    return out, limit


def _lock(path: Path):
    """An open handle holding an exclusive lock on `path`; Refused when another process holds it."""
    handle = open(path, 'a+b')
    try:
        if os.name == 'nt':
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise _refused(f'another relay holds the lock {path} on this state folder') from None
    return handle


def _unlock(handle) -> None:
    try:
        if os.name == 'nt':
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    handle.close()


class Relay(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, *, upstream: str, key: str, ceilings: dict[str, float], prices: dict[str, tuple[float, float]],
                 max_output_tokens: int, state: Path, run: Path, run_id: str) -> None:
        self.ledger = Path(state) / LEDGER
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        self.state_lock = _lock(Path(state) / LOCK)
        try:
            read_ledger(self.ledger)
            super().__init__(('127.0.0.1', 0), Handler)
        except BaseException:
            _unlock(self.state_lock)
            raise
        self.upstream = urlsplit(upstream)
        self.key = key
        self.capability = secrets.token_hex(32)
        self.ceilings = ceilings
        self.prices = dict(prices)
        self.max_output_tokens = max_output_tokens
        self.log_path = Path(run) / LOG
        self.run_id = run_id
        self.run_total = 0.0
        self.lock = threading.Lock()
        self.count = 0
        self.reserved: dict[str, float] = {}
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.thread: threading.Thread | None = None

    def handle_error(self, request, client_address) -> None:
        """A client that drops its connection is not an error worth printing."""

    @property
    def url(self) -> str:
        return f'http://127.0.0.1:{self.server_address[1]}'

    def start(self) -> Relay:
        self.thread = threading.Thread(target=self.serve_forever, daemon=True)
        self.thread.start()
        return self

    def stop(self) -> None:
        if self.thread is not None:
            self.shutdown()
        self.server_close()
        _unlock(self.state_lock)

    def log(self, **fields) -> None:
        fields['time'] = _now().isoformat()
        with self.lock, open(self.log_path, 'a', encoding='utf-8') as out:
            out.write(json.dumps(fields) + '\n')

    def _append(self, item: dict) -> None:
        with open(self.ledger, 'a', encoding='utf-8') as out:
            out.write(json.dumps(item) + '\n')
            out.flush()

    def worst_cost(self, model: str, body_bytes: int, output_limit: int) -> float:
        price_in, price_out = self.prices[model]
        return body_bytes * price_in / 1e6 + output_limit * price_out / 1e6

    def reserve(self, amount: float) -> tuple[str | None, str | None]:
        """(request id, None) when the reservation fits every ceiling, else (None, the ceiling's name)."""
        with self.lock:
            now = _now()
            day, month = totals(self.ledger, now)
            for name, spent in (('run', self.run_total), ('day', day), ('month', month)):
                if spent + amount > self.ceilings[name] + 1e-9:
                    return None, name
            self.count += 1
            request = f'{self.run_id}-{self.count}'
            self.run_total += amount
            self.reserved[request] = amount
            self._append({'kind': 'reserve', 'request': request, 'time': now.isoformat(), 'usd': amount})
            return request, None

    def settle(self, request: str, usd: float) -> None:
        with self.lock:
            self.run_total += usd - self.reserved.pop(request, 0.0)
            self._append({'kind': 'settle', 'request': request, 'time': _now().isoformat(), 'usd': usd})


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server: Relay

    def log_message(self, *args) -> None:
        pass

    def _reply(self, code: int, body: bytes, ctype: str = 'application/json') -> None:
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, code: int, reason: str) -> None:
        self._reply(code, json.dumps({'error': {'message': f'toolframe relay: {reason}', 'type': 'relay'}}).encode())

    def _body(self) -> bytes | None:
        length = self.headers.get('Content-Length')
        if length is None or not length.isdigit() or int(length) > MAX_BODY:
            return None
        return self.rfile.read(int(length))

    def do_CONNECT(self) -> None:
        host = self.path.split(':', 1)[0]
        self.server.log(kind='CONNECT-refused', host=host)
        self.close_connection = True
        self._error(403, f'CONNECT to {host} refused: only the provider is reachable')

    def _proxied(self) -> bool:
        if self.path.startswith(('http://', 'https://')) or '://' in self.path.split('/', 1)[0]:
            host = urlsplit(self.path).hostname or ''
            self.server.log(kind=f'PROXY-{self.command}-refused', host=host)
            self.close_connection = True
            self._error(403, f'proxied request to {host} refused')
            return True
        return False

    def do_GET(self) -> None:
        if self._proxied():
            return
        self.server.log(kind='GET', path=self.path.split('?', 1)[0], status=404)
        self._error(404, 'no such route')

    def do_POST(self) -> None:
        if self._proxied():
            return
        route = self.path.split('?', 1)[0]
        body = self._body()
        if route != ROUTE:
            self.server.log(kind='POST', path=route, status=404)
            return self._error(404, 'no such route')
        bearer = self.headers.get('Authorization', '')
        given = bearer[7:] if bearer.startswith('Bearer ') else ''
        if not hmac.compare_digest(given.encode(), self.server.capability.encode()):
            self.server.log(kind='POST', path=route, status=401, decision='no-capability')
            return self._error(401, 'this run\'s capability is required')
        key = self.server.key.encode()
        headers = ' '.join(f'{k}:{v}' for k, v in self.headers.items()).encode()
        if body is None or key in body or key in headers:
            self.server.log(kind='POST', path=route, status=400, decision='refused-body')
            return self._error(400, 'the request cannot be forwarded')
        try:
            parsed = json.loads(body.decode('utf-8'))
        except (UnicodeDecodeError, ValueError):
            parsed = None
        if not isinstance(parsed, dict):
            self.server.log(kind='POST', path=route, status=400, decision='refused-body')
            return self._error(400, 'the request body is not a JSON object')
        model = parsed.get('model')
        if not isinstance(model, str) or model not in self.server.prices:
            self.server.log(kind='POST', path=route, status=400, decision='refused-unpriced-model')
            return self._error(400, 'the model has no price in the policy; the relay refuses unpriced models')
        parsed, limit = capped(parsed, self.server.max_output_tokens)
        body = json.dumps(parsed).encode('utf-8')
        worst = self.server.worst_cost(model, len(body), limit)
        request, ceiling = self.server.reserve(worst)
        if request is None:
            self.server.log(kind='POST', path=route, status=402, decision=f'refused-{ceiling}-ceiling')
            return self._error(402, f'the {ceiling} spend ceiling is reached')
        upstream = self.server.upstream
        connection_class = http.client.HTTPSConnection if upstream.scheme == 'https' else http.client.HTTPConnection
        try:
            connection = connection_class(upstream.hostname, upstream.port, timeout=UPSTREAM_TIMEOUT_S)
            connection.request('POST', upstream.path.rstrip('/') + ROUTE, body=body, headers={
                'Authorization': f'Bearer {self.server.key}',
                'Content-Type': self.headers.get('Content-Type', 'application/json'),
            })
            answer = connection.getresponse()
            raw = answer.read()
            status = answer.status
            ctype = answer.getheader('Content-Type', 'application/json')
            connection.close()
        except (OSError, http.client.HTTPException) as error:
            self.server.settle(request, worst)
            self.server.log(kind='POST', path=route, status=502, decision='upstream-failed', error=type(error).__name__)
            return self._error(502, 'the upstream did not answer')
        cost = settled_cost(raw, self.server.prices[model])
        self.server.settle(request, cost if cost is not None else worst)
        self.server.log(kind='POST', path=route, status=status, decision='forwarded', request=request,
                        settled_from='usage' if cost is not None else 'reservation')
        self._reply(status, raw, ctype)

    def handle_other(self) -> None:
        if self._proxied():
            return
        self.server.log(kind=self.command, path=self.path.split('?', 1)[0], status=405)
        self._error(405, 'method not served')

    def __getattr__(self, name: str):
        if name.startswith('do_'):
            return self.handle_other
        raise AttributeError(name)


def read_key(path: Path) -> str:
    from toolframe.launcher.policy import Refused

    try:
        key = Path(path).read_text(encoding='utf-8').strip()
    except OSError as error:
        raise Refused(f'the relay key file cannot be read: {type(error).__name__}') from None
    if not key or any(c.isspace() for c in key):
        raise Refused('the relay key file does not hold one key')
    return key


def wait_ready(url: str, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    parts = urlsplit(url)
    while time.monotonic() < deadline:
        try:
            connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=1)
            connection.request('GET', '/ready')
            connection.getresponse().read()
            connection.close()
            return
        except OSError:
            time.sleep(0.05)
