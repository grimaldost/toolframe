"""A streamed answer through the relay, seen from outside: each event leaves as soon as it is whole, the cost is in the
ledger before the client can know the answer ended, a stream that ends badly is never worth sending again, and a client
that goes away stops the provider.

The provider is a loopback socket that follows a script; where the order matters it waits for the client, not for a
clock. Every wait has a bound, so a relay that holds something back fails a test and does not hang it."""

from __future__ import annotations

import builtins
import contextlib
import http.client
import io
import json
import re
import shutil
import socket
import socketserver
import ssl
import struct
import subprocess
import sys
import threading
import time
from typing import NamedTuple

import pytest

from tests.launcher.test_relay import ledger_items, log, relay
from tests.launcher.test_relay_cost import Provider
from toolframe.launcher import relay as relay_mod

WAIT = 10.0
RESERVED = 0.25  # of every request, at the prices of `test_relay`
COST = 0.01  # what BILL says
BLANK = rb'(?>\r\n|\n|\r){2}'


def event(delta: dict | None = None, finish: str | None = None, **top) -> bytes:
    """One event of a chat completion, its `finish_reason` null until the last one, as providers send it."""
    chunk = {'id': 'gen-1', 'choices': [{'index': 0, 'delta': delta or {}, 'finish_reason': finish}], **top}
    return f'data: {json.dumps(chunk, ensure_ascii=False)}\n\n'.encode()


def failure(code: object, **top) -> bytes:
    return f'data: {json.dumps({"error": {"code": code, "message": WORDS}, **top})}\n\n'.encode()


WORDS = 'words of the provider'
COMMENT = b': OPENROUTER PROCESSING\n\n'
ROLE = event({'role': 'assistant'})
EMPTY = event({'role': 'assistant', 'content': ''})
TEXT = event({'content': 'a word'})
FINISH = event({}, 'stop')
BILL = b'data: {"choices": [], "usage": {"cost": 0.01}}\n\n'
DONE = b'data: [DONE]\n\n'


def head(*more: str, status: int = 200, ctype: str = 'text/event-stream') -> bytes:
    lines = [f'HTTP/1.1 {status} Answer', f'Content-Type: {ctype}', *(more or ['Transfer-Encoding: chunked'])]
    return ('\r\n'.join(lines) + '\r\n\r\n').encode()


def chunk(data: bytes) -> bytes:
    return b'%x\r\n%s\r\n' % (len(data), data)


def whole(raw: bytes, *more: str, status: int = 200, ctype: str = 'application/json') -> bytes:
    return head(f'Content-Length: {len(raw)}', *more, status=status, ctype=ctype) + raw


# The steps of a script are bytes to send, an Event to wait for, and these. After the last one the connection closes.
RST = struct.pack('hh' if sys.platform == 'win32' else 'ii', 1, 0)  # SO_LINGER: a close is a reset
SEEN = 'wait until the client says it received what came before'
# A provider that saw the relay close its side and still keeps its own socket open until the test is over: a relay whose
# blocked read only the provider's close would end is then seen waiting.
HOLD = 'say nothing, and keep the connection open'
FLOW = 'send events for as long as they can be sent, and keep the connection open'
RESET = 'close with a reset'
HEAD, END = head(), b'0\r\n\r\n'
GOOD = [HEAD, chunk(TEXT + FINISH + BILL + DONE), END]


class Scripted(socketserver.ThreadingMixIn, Provider):
    """Answers the n-th request with the n-th script, and the rest with the last one."""
    daemon_threads = True

    def __init__(self, *scripts: list, tls: ssl.SSLContext | None = None) -> None:
        super().__init__(b'')
        self.RequestHandlerClass = Script
        self.scripts, self.tls, self.requests = scripts, tls, []
        self.seen, self.holding, self.left, self.over = (threading.Event() for _ in range(4))

    @property
    def url(self) -> str:
        return super().url if self.tls is None else super().url.replace('http', 'https')

    def handle_error(self, request, client_address) -> None:
        """A relay that closes its connection is what some of these tests ask for."""

    def __exit__(self, *_) -> None:
        self.seen.set()
        self.over.set()
        super().__exit__()


class Script(socketserver.BaseRequestHandler):
    server: Scripted

    def handle(self) -> None:
        tls = self.server.tls
        self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        with tls.wrap_socket(self.request, server_side=True) if tls else self.request as conn:
            conn.settimeout(WAIT)
            with conn.makefile('rb') as reader:
                lines = list(iter(lambda: reader.readline().strip().lower(), b''))
                length = next(int(line.split(b':')[1]) for line in lines if line.startswith(b'content-length:'))
                self.server.requests.append(reader.read(length))
            for step in self.server.scripts[min(len(self.server.requests), len(self.server.scripts)) - 1]:
                self.take(conn, step)

    def take(self, conn: socket.socket, step: bytes | str | float | threading.Event) -> None:
        if isinstance(step, bytes):
            conn.sendall(step)
        elif isinstance(step, float):
            time.sleep(step)
        elif step == SEEN or isinstance(step, threading.Event):
            (self.server.seen if step == SEEN else step).wait(WAIT)
        elif step == RESET:
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, RST)
        else:
            self.server.holding.set()
            conn.settimeout(0.05)
            while not self.server.over.is_set():
                try:
                    if step == FLOW:
                        conn.sendall(chunk(TEXT))
                    if self.server.left.is_set():
                        self.server.over.wait(0.01)
                    elif conn.recv(1) == b'':
                        self.server.left.set()
                except TimeoutError:
                    pass
                except OSError:
                    self.server.left.set()
                    self.server.over.wait()


# ---- the client


@contextlib.contextmanager
def serving(tmp_path, provider: Scripted, run: float = 1000.0):
    """A relay before `provider`. `errors` holds what raised out of its handlers, `ended` how many connections ended."""
    found = relay(tmp_path, provider, run=run, day=1000.0, month=1000.0)
    found.errors, found.ended = [], []
    close = found.shutdown_request
    found.handle_error = lambda *_: found.errors.append(repr(sys.exc_info()[1]))
    found.shutdown_request = lambda request: (close(request), found.ended.append(1))
    try:
        yield found
    finally:
        found.stop()


def connect(found) -> http.client.HTTPConnection:
    return http.client.HTTPConnection('127.0.0.1', found.server_address[1], timeout=WAIT)


def request(found, client: http.client.HTTPConnection) -> None:
    client.request('POST', relay_mod.ROUTE, body=json.dumps({'model': 'stub-model', 'messages': [], 'stream': True}),
                   headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {found.capability}'})


def ask(found, client: http.client.HTTPConnection | None = None) -> http.client.HTTPResponse:
    client = client or connect(found)
    request(found, client)
    return client.getresponse()


def until(condition) -> bool:
    deadline = time.monotonic() + WAIT
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    return condition()


def settlements(found) -> list[dict]:
    return [item for item in ledger_items(found) if item['kind'] == 'settle']


def books(found, requests: int = 1) -> tuple[dict, dict]:
    """The first request's settlement and log line, once each of `requests` has exactly one of both."""
    assert until(lambda: found.log_path.exists() and len(log(found)) >= requests), 'no settlement'
    settled, lines = settlements(found), log(found)
    assert len(settled) == len(lines) == len(ledger_items(found)) - len(settled) == requests
    assert found.run_total == pytest.approx(sum(item['usd'] for item in settled))
    return settled[0], lines[0]


def assert_settled(found, cost: float | None, decision: str | None, source: str = 'usage') -> None:
    """At `cost`, or at the reservation and marked so when it is None."""
    settled, line = books(found)
    assert settled['usd'] == pytest.approx(RESERVED if cost is None else cost)
    assert settled.get('estimate', False) is (cost is None)
    assert line['settled_from'] == ('reservation' if cost is None else source)
    assert decision is None or line['decision'] == decision
    assert WORDS not in found.log_path.read_text(encoding='utf-8')


def impatient(monkeypatch, name: str) -> None:
    """In the case of a silent provider, one second of silence is enough, wherever the relay's code reads the limit."""
    for module in [m for n, m in sys.modules.items() if n.startswith('toolframe.') and name == 'silent']:
        if hasattr(module, 'UPSTREAM_TIMEOUT_S'):
            monkeypatch.setattr(module, 'UPSTREAM_TIMEOUT_S', 1)


@pytest.fixture(autouse=True)
def relays_that_stop_at_once(monkeypatch) -> None:
    serve = relay_mod.Relay.serve_forever
    monkeypatch.setattr(relay_mod.Relay, 'serve_forever', lambda found: serve(found, poll_interval=0.02))


@pytest.fixture(scope='module', params=['http', 'https'])
def tls(request, tmp_path_factory):
    """None, or the provider's side of TLS for 127.0.0.1, with a certificate made now and trusted by this process."""
    if request.param == 'http':
        yield None
        return
    openssl = shutil.which('openssl')
    if openssl is None:
        pytest.skip('the openssl command is not on the PATH')
    folder = tmp_path_factory.mktemp('tls')
    subprocess.run([openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-subj', '/CN=127.0.0.1',
                    '-keyout', 'key.pem', '-out', 'cert.pem', '-addext', 'subjectAltName=IP:127.0.0.1',
                    '-addext', 'keyUsage=critical,digitalSignature,keyCertSign'],
                   cwd=folder, check=True, capture_output=True, timeout=60)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(folder / 'cert.pem', folder / 'key.pem')
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv('SSL_CERT_FILE', str(folder / 'cert.pem'))
        yield context


# ---- each event leaves as soon as it is whole


def test_each_event_reaches_the_client_before_the_provider_sends_the_next(tmp_path, tls):
    """Each part is sent only after the client has all the events of the parts before it. The third holds an event and a
    half; the others end their lines in each of the three ways."""
    crlf, cr = TEXT.replace(b'\n', b'\r\n'), TEXT.replace(b'\n', b'\r')
    parts = [(COMMENT, COMMENT), (ROLE, ROLE), (TEXT + TEXT + FINISH[:9], TEXT + TEXT), (FINISH[9:], FINISH),
             (crlf, crlf), (cr, cr), (BILL, BILL), (DONE, DONE)]
    turns = [threading.Event() for _ in parts]
    script = [step for (sent, _), turn in zip(parts, turns, strict=True) for step in (chunk(sent), turn)]
    with (Scripted([head(ctype='text/event-stream; charset=utf-8', status=201), *script, END], tls=tls) as provider,
          serving(tmp_path, provider) as found):
        answer = ask(found)
        assert (answer.status, answer.getheader('Content-Type')) == (201, 'text/event-stream; charset=utf-8')
        assert (answer.version, answer.chunked, answer.getheader('Content-Length')) == (11, True, None)
        for (_, whole_events), turn in zip(parts, turns, strict=True):
            assert answer.read(len(whole_events)) == whole_events
            turn.set()
        assert answer.read() == b''
        assert_settled(found, COST, 'forwarded')


RICH = b''.join([
    COMMENT, ROLE, event({'content': 'caf\u00e9 \u4e2d\u6587 \U0001f642 \u2028\u2028\u2029\u2029\u0085\u0085'}),
    event({'content': '\n\ndata: [DONE]\n\n{"error": {"code": 500}}'}, error=None), b': one\n: two\n\n\n',
    b'event: message\nid: 7\ndata: not JSON\n\n', b'data:' + event({}, 'stop', note='\u2028\u2028')[6:],
    event(usage={'cost': 3.0}), event(usage={'cost': COST}, note='\u2029\u2029')])


@pytest.mark.parametrize('size', [1, 7, len(RICH) * 2], ids=['a-byte-a-read', 'seven-bytes-a-read', 'all-in-one-read'])
@pytest.mark.parametrize('end', [b'\n', b'\r\n', b'\r'], ids=['lf', 'crlf', 'cr'])
def test_the_client_receives_the_provider_s_bytes(tmp_path, end, size):
    # In small reads the last line end is one byte: a read between `\r` and `\n` there finds the stream already whole.
    raw = RICH.replace(b'\n', end) + (DONE if size < len(RICH) else DONE.replace(b'\n', end))
    script = [HEAD + b''.join(chunk(raw[at:at + size]) for at in range(0, len(raw), size)) + END]
    with Scripted(script) as provider, serving(tmp_path, provider) as found:
        answer = ask(found)
        assert answer.read() == raw
        assert_settled(found, COST, 'forwarded')


def test_a_stream_split_in_two_reads_at_any_byte_arrives_the_same(tmp_path):
    text = 'data: {"choices": [{"delta": {"content": "\u4e2d\U0001f642"}}]}\n\n'.encode()
    last = b'data: {"choices": [{"finish_reason": "stop"}], "usage": {"cost": 0.01}}\r\n\r\n'
    raw = b': wait\r\n\r\n' + text + text.replace(b'\n', b'\r') + last + DONE
    cuts = range(1, len(raw))
    with Scripted(*([HEAD + chunk(raw[:cut]) + chunk(raw[cut:]) + END] for cut in cuts)) as provider:
        with serving(tmp_path, provider) as found:
            got = {cut: ask(found).read() for cut in cuts}
            books(found, len(cuts))
            assert {item['usd'] for item in settlements(found)} == {COST}
    assert [cut for cut, data in got.items() if data != raw] == []


def on_settling(monkeypatch, found, action) -> None:
    """Run `action` whenever the ledger is opened to add the line after a reservation."""
    real = io.open

    def opened(file, mode='r', *args, **more):
        if 'a' in mode and str(file) == str(found.ledger) and found.ledger.exists():
            with real(found.ledger, encoding='utf-8') as lines:
                if '"reserve"' in lines.read().splitlines()[-1]:
                    action()
        return real(file, mode, *args, **more)

    monkeypatch.setattr(io, 'open', opened)
    monkeypatch.setattr(builtins, 'open', opened)


@pytest.mark.parametrize('events, cost', [(TEXT + FINISH + BILL + DONE, COST), (TEXT + FINISH + DONE, None),
                                          (TEXT + failure(500) + BILL, COST), (TEXT + FINISH + BILL, COST)],
                         ids=['a-good-end', 'no-usage', 'a-bad-end', 'no-done'])
def test_the_ledger_holds_the_cost_when_the_client_sees_the_end(tmp_path, monkeypatch, events, cost):
    """The disk is slow, so an end sent before the settlement is seen before it. The next request is judged at once: one
    reservation beside the real cost fits this run's ceiling, and two do not."""
    with Scripted([HEAD, chunk(events), END], GOOD) as provider, serving(tmp_path, provider, run=0.3) as found:
        on_settling(monkeypatch, found, lambda: time.sleep(0.3))
        answer, got = ask(found), b''
        while not re.search(rb'^data: \[DONE\]' + BLANK, got, re.M) and (byte := answer.read(1)):
            got += byte
        (settled,) = settlements(found)
        assert got and settled['usd'] == pytest.approx(RESERVED if cost is None else cost)
        assert ask(found).status == (402 if cost is None else 200)


def test_a_ledger_that_cannot_be_written_does_not_cost_the_client_its_stream(tmp_path, monkeypatch):
    def full() -> None:
        raise OSError('no space left')

    with Scripted(GOOD) as provider, serving(tmp_path, provider) as found:
        on_settling(monkeypatch, found, full)
        answer = ask(found)
        assert answer.chunked and answer.read() == TEXT + FINISH + BILL + DONE
        assert not settlements(found) and found.run_total == pytest.approx(COST)


# ---- a stream that ends badly, and what the client does with each ending


class Ending(NamedTuple):
    steps: list
    good: bytes  # what the client receives of the provider's bytes
    cost: float | None = None  # what the provider says it cost; None when it may be anything up to the reservation
    code: int | None = None
    kind: str = 'failed'


def bad(good: bytes, event: bytes, code: int | None = None, cost: float | None = None) -> Ending:
    """A bad event after `good`; the provider then keeps its connection open, so the relay ends the answer by itself."""
    return Ending([HEAD, chunk(good), chunk(event), HOLD], good, cost, code)


def finished(*rest: bytes | str, good: bytes = TEXT + FINISH, cost: float | None = None) -> Ending:
    return Ending([HEAD, chunk(good), *rest], good, cost, kind='whole')


def refused(good: bytes, rest: bytes = b'') -> Ending:
    return Ending([HEAD, chunk(good + rest), END], good, 0.0, kind='refused')


LONG = head(f'Content-Length: {len(TEXT + FINISH) + 100}')
MENTION = event({'content': '"finish_reason": "stop"\n\ndata: [DONE]'})
ENDINGS = {
    'cut': Ending([HEAD, chunk(TEXT)], TEXT),
    'cut-after-a-usage': Ending([HEAD, chunk(TEXT + BILL)], TEXT + BILL),  # a count before the end is no total
    'cut-inside-a-chunk': Ending([HEAD, chunk(TEXT), b'fff\r\n' + TEXT[:20]], TEXT),
    'cut-before-the-blank-line': Ending([HEAD, chunk(TEXT), chunk(FINISH[:-1])], TEXT),
    'cut-before-the-blank-line-of-a-crlf-stream': Ending([HEAD, chunk(TEXT + FINISH[:-2] + b'\r\n')], TEXT),
    'reset': Ending([HEAD, chunk(TEXT), SEEN, RESET], TEXT),
    'shorter-than-its-length': Ending([LONG, TEXT], TEXT),
    'silent': Ending([HEAD, chunk(TEXT), HOLD], TEXT),
    'no-finish': Ending([HEAD, chunk(MENTION), END], MENTION),
    'no-finish-and-no-length': Ending([head('Connection: close'), TEXT], TEXT),
    'nothing': Ending([HEAD, END], b''),
    'done-with-no-finish': bad(TEXT, DONE),
    'error': bad(TEXT, failure(502), 502),
    'error-in-a-crlf-stream': bad(TEXT.replace(b'\n', b'\r\n'), failure(502).replace(b'\n', b'\r\n'), 502),
    'error-after-a-usage': bad(TEXT + BILL, failure(500), 500),
    'error-with-a-text-code': bad(TEXT, failure(WORDS)),
    'error-after-the-finish': bad(TEXT + FINISH, failure(500), 500),
    'error-before-any-text': bad(COMMENT + ROLE, failure(500), 500),
    'finish-error': bad(TEXT, event({'content': WORDS}, 'error')),
    'finish-error-with-its-error': bad(TEXT, event({}, 'error', error={'code': 503, 'message': WORDS}), 503),
    'refusal-after-text': bad(ROLE + TEXT, failure(429), 429),
    'refusal-after-reasoning': bad(event({'role': 'assistant', 'reasoning': 'so'}), failure(429), 429),
    'refusal-after-a-tool-call': bad(event({'tool_calls': [{'index': 0, 'id': 'c'}]}), failure(503), 503),
    'refusal-after-a-usage': bad(BILL, failure(429), 429),
    'refusal-with-a-usage': bad(ROLE, failure(429, usage={'cost': COST}), 429, COST),
    'refusal-at-once': refused(failure(429)),
    'refusal-after-a-comment-and-a-done': refused(COMMENT + failure(429), DONE),
    'refusal-after-the-role': bad(COMMENT + ROLE, failure(503), 503),  # a model may have reasoned, and not said so
    'refusal-after-empty-text': bad(EMPTY, failure(429), 429),
    'finished-and-cut': finished(),
    'finished-and-cut-after-the-usage': finished(good=TEXT + FINISH + BILL, cost=COST),
    'finished-and-cut-inside-the-usage': finished(chunk(BILL[:30])),
    'finished-and-cut-inside-the-done': finished(chunk(DONE[:9]), good=TEXT + FINISH + BILL, cost=COST),
    'done-and-silent': finished(chunk(DONE), HOLD, good=TEXT + FINISH + BILL, cost=COST),
    'done-and-cut': finished(chunk(DONE), good=TEXT + FINISH + BILL, cost=COST),
    'done-and-another-event': finished(chunk(DONE + TEXT), good=TEXT + FINISH + BILL, cost=COST),
    'finished-and-reset': finished(SEEN, RESET),
    'finished-and-shorter-than-its-length': finished()._replace(steps=[LONG, TEXT + FINISH]),
}


def cases(endings: dict) -> pytest.MarkDecorator:
    return pytest.mark.parametrize('name, ending', endings.items(), ids=endings)


@cases(ENDINGS)
def test_a_stream_that_breaks_ends_well_for_the_client(tmp_path, monkeypatch, name, ending):
    """After the good part: one error that is not worth repeating; only the end, when the answer had finished; nothing,
    when the provider refused. The body ends as HTTP wants it, and its connection serves the next request."""
    impatient(monkeypatch, name)
    with Scripted(ending.steps, GOOD) as provider, serving(tmp_path, provider) as found:
        client = connect(found)
        answer = ask(found, client)
        assert answer.status == 200 and answer.chunked
        assert answer.read(len(ending.good)) == ending.good
        provider.seen.set()
        tail = re.fullmatch(rb'(?:data: (\{[^\r\n]*\})' + BLANK + rb')?(data: \[DONE\]' + BLANK + rb')?', answer.read())
        assert tail and bool(tail[1]) is (ending.kind == 'failed') and (tail[2] or ending.kind == 'refused')
        if ending.kind == 'failed':
            error = json.loads(tail[1])
            message = error['error'].pop('message')
            assert error == {'error': {'code': 400, 'type': 'invalid_request_error'}}
            assert message.startswith('toolframe relay: ') and 'billed' in message and WORDS not in message
            assert re.findall(r'\d{3,}', message) == ([] if ending.code is None else [str(ending.code)])
        decision = 'stream-failed' if ending.kind == 'failed' else None
        assert_settled(found, ending.cost, decision, 'refusal' if ending.kind == 'refused' else 'usage')
        assert len(provider.requests) == 1
        client.auto_open = 0
        assert ask(found, client).read() == TEXT + FINISH + BILL + DONE


@pytest.mark.parametrize('code, status', [(429, 429), (400, 400), (599, 599), (500, 500), (408, 408), (399, 502),
                                          (600, 502), ('429', 502), (None, 502), (429.5, 502)], ids=str)
def test_an_error_in_a_whole_2xx_answer_is_an_answer_of_its_status(tmp_path, code, status):
    raw = json.dumps({'error': {'code': code, 'message': WORDS}}).encode()
    free = status in (400, 429)
    with Scripted([whole(raw, 'Retry-After: 7')]) as provider, serving(tmp_path, provider) as found:
        answer = ask(found)
        assert (answer.status, answer.getheader('Content-Type'), answer.read()) == (status, 'application/json', raw)
        assert answer.getheader('x-should-retry') == (None if free else 'false')
        assert not free or answer.getheader('Retry-After') == '7'
        assert_settled(found, 0.0 if free else None, None, 'refusal')


def coding_client(found) -> None:
    """Sends the request again, up to three times in all, whenever opencode would: the connection or the body is cut,
    the status or an error event's code is one it repeats, or the stream has no `finish_reason`."""
    def repeated(code: object) -> bool:
        return isinstance(code, int) and (code in (408, 409, 429) or code >= 500)

    for _ in range(3):
        try:
            answer = ask(found)
            raw = answer.read()
        except (OSError, http.client.HTTPException):
            continue
        events = [json.loads(line[5:]) for line in re.split(rb'[\r\n]+', raw) if re.match(rb'data: *\{', line)]
        errors = [item['error'] for item in events if item.get('error')]
        if answer.status != 200:
            again = repeated(answer.status) and answer.getheader('x-should-retry') != 'false'
        elif errors:
            again = repeated(errors[0].get('code'))
        else:
            again = not any(choice.get('finish_reason') for item in events for choice in item.get('choices', []))
        if not again:
            return


@cases({**ENDINGS, 'good': Ending(GOOD, b'', COST), 'json-500': Ending([whole(failure(500)[6:])], b''),
        'json-429': Ending([whole(failure(429)[6:])], b'', 0.0),
        'status-500-with-a-stream': Ending([whole(TEXT, status=500, ctype='text/event-stream')], b'')})
def test_what_may_have_been_billed_is_asked_once_and_never_counted_at_less(tmp_path, monkeypatch, name, ending):
    impatient(monkeypatch, name)
    with Scripted(ending.steps) as provider, serving(tmp_path, provider) as found:
        provider.seen.set()
        coding_client(found)
        asked = len(provider.requests)
        books(found, asked)
        counted = sum(item['usd'] for item in settlements(found))
    billed = RESERVED if ending.cost is None else ending.cost
    assert asked == (1 if billed else 3)
    assert counted >= asked * billed - 1e-9


# ---- the client goes away


LEAVING = {
    'before-the-headers': Ending([HOLD], b''),
    'in-a-silence': Ending([HEAD, chunk(TEXT), HOLD], TEXT),
    'in-a-silence-with-a-reset': Ending([HEAD, chunk(TEXT), HOLD], TEXT),
    'in-a-silence-after-the-usage': Ending([HEAD, chunk(TEXT + FINISH + BILL), HOLD], TEXT + FINISH + BILL, COST),
    'while-events-flow': Ending([HEAD, chunk(TEXT), FLOW], TEXT),
    'while-events-flow-after-a-usage': Ending([HEAD, chunk(TEXT + BILL), FLOW], TEXT + BILL),
    'at-the-done': Ending([HEAD, chunk(TEXT + FINISH + BILL + DONE), HOLD], TEXT + FINISH + BILL + DONE, COST,
                          kind='forwarded'),  # as a client does that reads no further than the end it knows
    'inside-a-json-answer': Ending([head('Content-Length: 99', ctype='application/json') + b'{"id":', HOLD], b''),
}


@cases(LEAVING)
def test_a_client_that_goes_away_stops_the_provider(tmp_path, tls, name, ending):
    with Scripted(ending.steps, GOOD, tls=tls) as provider, serving(tmp_path, provider) as found:
        client = connect(found)
        request(found, client)
        sock = client.sock
        assert provider.holding.wait(WAIT)
        if ending.good:
            answer = client.getresponse()
            assert answer.read(len(ending.good)) == ending.good
            if name.endswith('reset'):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, RST)
            answer.close()
        client.close()
        assert provider.left.wait(WAIT / 2), 'the provider was left generating'
        assert_settled(found, ending.cost, 'forwarded' if ending.kind == 'forwarded' else 'client-left')
        assert until(lambda: found.ended) and (found.errors == [] or ending.kind == 'forwarded')
        assert ask(found).read() == TEXT + FINISH + BILL + DONE
        assert len(provider.requests) == 2


def test_a_second_request_is_answered_while_the_first_one_streams(tmp_path):
    first = [HEAD, chunk(TEXT), SEEN, chunk(FINISH + BILL + DONE), END]
    with Scripted(first, GOOD) as provider, serving(tmp_path, provider) as found:
        slow = ask(found)
        assert slow.read(len(TEXT)) == TEXT
        assert ask(found).read() == TEXT + FINISH + BILL + DONE
        assert len(settlements(found)) == 1
        provider.seen.set()
        assert slow.read() == FINISH + BILL + DONE
        books(found, 2)
