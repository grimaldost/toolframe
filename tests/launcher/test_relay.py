"""The relay against a loopback stub: the capability, the key held back, each spend ceiling, and the refusal of
proxied requests and CONNECT."""

from __future__ import annotations

import http.client
import http.server
import json
import socket
import threading
from pathlib import Path

import pytest

from toolframe.launcher.relay import Relay, cost_of, totals

KEY = 'scratch-provider-key-not-real'


class Upstream(http.server.HTTPServer):
    def __init__(self, cost: float | None = None) -> None:
        super().__init__(('127.0.0.1', 0), UpstreamHandler)
        self.seen: list[dict] = []
        self.cost = cost

    @property
    def url(self) -> str:
        return f'http://127.0.0.1:{self.server_address[1]}'


class UpstreamHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers['Content-Length']))
        self.server.seen.append({'path': self.path, 'auth': self.headers.get('Authorization'),
                                 'headers': dict(self.headers), 'body': json.loads(body)})
        usage = {'prompt_tokens': 1} if self.server.cost is None else {'cost': self.server.cost}
        raw = json.dumps({'choices': [], 'usage': usage}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@pytest.fixture
def upstream():
    server = Upstream()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def relay(tmp_path: Path, upstream: Upstream, *, run=1.0, day=10.0, month=100.0, reserve=0.25, run_id='r1') -> Relay:
    return Relay(upstream=upstream.url, key=KEY, ceilings={'run': run, 'day': day, 'month': month},
                 reserve_usd=reserve, state=tmp_path / 'state', run=tmp_path / 'runs' / run_id, run_id=run_id).start()


def post(found: Relay, capability: str | None = None, body: dict | None = None, path: str = '/v1/chat/completions',
         headers: dict | None = None) -> tuple[int, dict]:
    connection = http.client.HTTPConnection('127.0.0.1', found.server_address[1], timeout=10)
    raw = json.dumps(body or {'model': 'stub-model', 'messages': []}).encode()
    connection.request('POST', path, body=raw, headers={
        'Content-Type': 'application/json', 'Authorization': f'Bearer {capability or found.capability}',
        **(headers or {})})
    answer = connection.getresponse()
    data = answer.read()
    connection.close()
    return answer.status, json.loads(data) if data else {}


def log(found: Relay) -> list[dict]:
    return [json.loads(line) for line in found.log_path.read_text(encoding='utf-8').splitlines()]


def test_a_request_with_the_capability_is_forwarded_with_the_key_and_nothing_else(tmp_path, upstream):
    found = relay(tmp_path, upstream)
    try:
        status, _ = post(found, headers={'X-Other': 'dropped'})
    finally:
        found.stop()
    assert status == 200
    (seen,) = upstream.seen
    assert seen['path'] == '/v1/chat/completions' and seen['auth'] == f'Bearer {KEY}'
    assert 'X-Other' not in seen['headers']
    assert found.capability not in json.dumps(seen)


def test_a_request_without_the_capability_is_refused(tmp_path, upstream):
    found = relay(tmp_path, upstream)
    try:
        status, _ = post(found, capability='wrong')
    finally:
        found.stop()
    assert status == 401 and not upstream.seen


def test_a_request_carrying_the_key_is_refused(tmp_path, upstream):
    found = relay(tmp_path, upstream)
    try:
        status, _ = post(found, body={'model': 'm', 'messages': [{'role': 'user', 'content': KEY}]})
    finally:
        found.stop()
    assert status == 400 and not upstream.seen


def test_the_run_ceiling_refuses_the_request_that_would_pass_it(tmp_path, upstream):
    found = relay(tmp_path, upstream, run=0.5, reserve=0.25)
    try:
        codes = [post(found)[0] for _ in range(3)]
    finally:
        found.stop()
    assert codes == [200, 200, 402]
    assert len(upstream.seen) == 2
    assert log(found)[-1]['decision'] == 'refused-run-ceiling'


def test_the_day_ceiling_holds_across_runs(tmp_path, upstream):
    first = relay(tmp_path, upstream, day=0.5, reserve=0.25, run_id='a')
    try:
        assert [post(first)[0] for _ in range(2)] == [200, 200]
    finally:
        first.stop()
    second = relay(tmp_path, upstream, day=0.5, reserve=0.25, run_id='b')
    try:
        assert post(second)[0] == 402
    finally:
        second.stop()
    assert log(second)[-1]['decision'] == 'refused-day-ceiling'


def test_the_month_ceiling_refuses_once_reached(tmp_path, upstream):
    found = relay(tmp_path, upstream, day=10.0, month=0.25, reserve=0.25)
    try:
        assert [post(found)[0] for _ in range(2)] == [200, 402]
    finally:
        found.stop()
    assert log(found)[-1]['decision'] == 'refused-month-ceiling'


def test_an_answer_reporting_its_cost_settles_at_that_cost(tmp_path):
    server = Upstream(cost=0.01)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    found = relay(tmp_path, server, run=0.3, reserve=0.25)
    try:
        assert [post(found)[0] for _ in range(2)] == [200, 200]
    finally:
        found.stop()
        server.shutdown()
        server.server_close()
    day, _ = totals(found.ledger, __import__('datetime').datetime.now(__import__('datetime').UTC))
    assert day == pytest.approx(0.02)


def test_connect_and_proxied_requests_are_refused_and_logged_with_their_host(tmp_path, upstream):
    found = relay(tmp_path, upstream)
    try:
        sock = socket.create_connection(('127.0.0.1', found.server_address[1]), timeout=10)
        sock.sendall(b'CONNECT example.invalid:443 HTTP/1.1\r\nHost: example.invalid:443\r\n\r\n')
        first = sock.recv(200)
        sock.close()
        status, _ = post(found, path='http://other.example.invalid/v1/chat/completions')
    finally:
        found.stop()
    assert b' 403 ' in first and status == 403
    kinds = [(line['kind'], line.get('host')) for line in log(found)]
    assert ('CONNECT-refused', 'example.invalid') in kinds and ('PROXY-POST-refused', 'other.example.invalid') in kinds


def test_the_log_never_holds_the_key_or_the_capability(tmp_path, upstream):
    found = relay(tmp_path, upstream)
    try:
        post(found)
        post(found, capability='wrong')
    finally:
        found.stop()
    text = found.log_path.read_text(encoding='utf-8') + found.ledger.read_text(encoding='utf-8')
    assert KEY not in text and found.capability not in text


def test_cost_of_reads_json_and_the_last_sse_chunk():
    assert cost_of(b'{"usage": {"cost": 0.5}}') == 0.5
    assert cost_of(b'data: {"choices": []}\n\ndata: {"usage": {"cost": 0.2}}\n\ndata: [DONE]\n\n') == 0.2
    assert cost_of(b'{"usage": {"prompt_tokens": 3}}') is None
