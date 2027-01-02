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

from toolframe.launcher.policy import Refused
from toolframe.launcher.relay import Relay, cost_of, totals

KEY = 'scratch-provider-key-not-real'


class Upstream(http.server.HTTPServer):
    def __init__(self, cost: float | None = None, usage: dict | None = None) -> None:
        super().__init__(('127.0.0.1', 0), UpstreamHandler)
        self.seen: list[dict] = []
        self.cost = cost
        self.usage = usage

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
        usage = dict(self.server.usage or {})
        if self.server.cost is not None:
            usage['cost'] = self.server.cost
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


# With no input price and 250 USD per million output tokens, a request capped at 1,000 output tokens reserves 0.25.
PRICES = {'stub-model': (0.0, 250.0)}
CAP = 1000


def relay(tmp_path: Path, upstream: Upstream, *, run=1.0, day=10.0, month=100.0, run_id='r1', prices=None,
          cap=CAP, providers=None) -> Relay:
    return Relay(upstream=upstream.url, key=KEY, ceilings={'run': run, 'day': day, 'month': month},
                 prices=PRICES if prices is None else prices, max_output_tokens=cap, state=tmp_path / 'state',
                 run=tmp_path / 'runs' / run_id, run_id=run_id, providers=providers).start()


def post(found: Relay, capability: str | None = None, body: dict | None = None, path: str = '/v1/chat/completions',
         headers: dict | None = None) -> tuple[int, dict]:
    connection = http.client.HTTPConnection('127.0.0.1', found.server_address[1], timeout=60)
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
    found = relay(tmp_path, upstream, run=0.5)
    try:
        codes = [post(found)[0] for _ in range(3)]
    finally:
        found.stop()
    assert codes == [200, 200, 402]
    assert len(upstream.seen) == 2
    assert log(found)[-1]['decision'] == 'refused-run-ceiling'


def test_the_day_ceiling_holds_across_runs(tmp_path, upstream):
    first = relay(tmp_path, upstream, day=0.5, run_id='a')
    try:
        assert [post(first)[0] for _ in range(2)] == [200, 200]
    finally:
        first.stop()
    second = relay(tmp_path, upstream, day=0.5, run_id='b')
    try:
        assert post(second)[0] == 402
    finally:
        second.stop()
    assert log(second)[-1]['decision'] == 'refused-day-ceiling'


def test_the_month_ceiling_refuses_once_reached(tmp_path, upstream):
    found = relay(tmp_path, upstream, day=10.0, month=0.25)
    try:
        assert [post(found)[0] for _ in range(2)] == [200, 402]
    finally:
        found.stop()
    assert log(found)[-1]['decision'] == 'refused-month-ceiling'


def test_connect_and_proxied_requests_are_refused_and_logged_with_their_host(tmp_path, upstream):
    found = relay(tmp_path, upstream)
    try:
        sock = socket.create_connection(('127.0.0.1', found.server_address[1]), timeout=60)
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


# ---- review round: priced reservations, settlement, the ledger and its lock


def ledger_items(found: Relay) -> list[dict]:
    return [json.loads(x) for x in found.ledger.read_text(encoding='utf-8').splitlines()]


def test_an_unpriced_model_is_refused_and_nothing_is_forwarded(tmp_path, upstream):
    found = relay(tmp_path, upstream)
    try:
        status, _ = post(found, body={'model': 'other-model', 'messages': []})
    finally:
        found.stop()
    assert status == 400 and not upstream.seen
    assert log(found)[-1]['decision'] == 'refused-unpriced-model'


def test_the_reservation_is_the_worst_cost_from_body_bytes_and_the_capped_output(tmp_path, upstream):
    found = relay(tmp_path, upstream, prices={'stub-model': (2.0, 10.0)}, cap=500)
    try:
        status, _ = post(found, body={'model': 'stub-model', 'messages': [], 'max_tokens': 100000})
    finally:
        found.stop()
    assert status == 200
    (seen,) = upstream.seen
    assert seen['body']['max_tokens'] == 500
    forwarded = len(json.dumps(seen['body']).encode())
    reserve = next(i for i in ledger_items(found) if i['kind'] == 'reserve')
    assert reserve['usd'] >= forwarded * 2.0 / 1e6 + 500 * 10.0 / 1e6 - 1e-12
    assert reserve['usd'] < (forwarded + 64) * 2.0 / 1e6 + 500 * 10.0 / 1e6


def test_a_smaller_requested_output_lowers_the_reservation(tmp_path, upstream):
    found = relay(tmp_path, upstream, prices={'stub-model': (0.0, 10.0)}, cap=500)
    try:
        post(found, body={'model': 'stub-model', 'messages': [], 'max_completion_tokens': 50})
    finally:
        found.stop()
    assert upstream.seen[0]['body']['max_completion_tokens'] == 50
    assert next(i for i in ledger_items(found) if i['kind'] == 'reserve')['usd'] == pytest.approx(50 * 10.0 / 1e6)


@pytest.mark.parametrize('reported, usage, want', [
    (0.5, {'prompt_tokens': 1000, 'completion_tokens': 1000}, 0.5),
    (0.000001, {'prompt_tokens': 1000, 'completion_tokens': 1000}, 1000 * 1.0 / 1e6 + 1000 * 3.0 / 1e6),
    (None, {'prompt_tokens': 2000, 'completion_tokens': 10}, 2000 * 1.0 / 1e6 + 10 * 3.0 / 1e6),
])
def test_settlement_is_the_larger_of_the_reported_and_the_priced_cost(tmp_path, reported, usage, want):
    server = Upstream(cost=reported, usage=usage)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    found = relay(tmp_path, server, prices={'stub-model': (1.0, 3.0)})
    try:
        assert post(found)[0] == 200
    finally:
        found.stop()
        server.shutdown()
        server.server_close()
    settle = next(i for i in ledger_items(found) if i['kind'] == 'settle')
    assert settle['usd'] == pytest.approx(want)


def test_a_ledger_with_a_bad_line_is_refused_at_start(tmp_path, upstream):
    (tmp_path / 'state').mkdir()
    (tmp_path / 'state' / 'ledger.ndjson').write_text('{"kind": "reserve"}\nnot json\n', encoding='utf-8')
    with pytest.raises(Refused, match='ledger'):
        relay(tmp_path, upstream)


def test_a_ledger_that_cannot_be_read_is_refused_at_start(tmp_path, upstream):
    (tmp_path / 'state' / 'ledger.ndjson').mkdir(parents=True)
    with pytest.raises(Refused, match='ledger'):
        relay(tmp_path, upstream)


def test_a_second_relay_on_the_same_state_folder_is_refused_while_the_first_lives(tmp_path, upstream):
    first = relay(tmp_path, upstream, run_id='a')
    try:
        with pytest.raises(Refused, match='lock'):
            relay(tmp_path, upstream, run_id='b')
    finally:
        first.stop()
    relay(tmp_path, upstream, run_id='c').stop()


# ---- a request that may have been billed is never sent again


def raw_post(found: Relay) -> tuple[int, dict, bytes]:
    connection = http.client.HTTPConnection('127.0.0.1', found.server_address[1], timeout=60)
    connection.request('POST', '/v1/chat/completions', body=json.dumps({'model': 'stub-model', 'messages': []}),
                       headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {found.capability}'})
    answer = connection.getresponse()
    data = answer.read()
    connection.close()
    return answer.status, {name.lower(): value for name, value in answer.getheaders()}, data


def test_an_upstream_that_drops_a_request_it_received_is_final_and_settles_at_the_reservation(tmp_path):
    """The provider may have billed it: the client is told not to repeat it, and the worst cost stays counted."""
    with socket.create_server(('127.0.0.1', 0)) as listener:
        def take_and_drop() -> None:
            client, _ = listener.accept()
            client.recv(65536)
            client.close()

        threading.Thread(target=take_and_drop, daemon=True).start()
        found = Relay(upstream=f'http://127.0.0.1:{listener.getsockname()[1]}', key=KEY, prices=PRICES,
                      ceilings={'run': 1.0, 'day': 1.0, 'month': 1.0}, max_output_tokens=CAP, state=tmp_path / 'state',
                      run=tmp_path / 'runs' / 'r1', run_id='r1').start()
        try:
            status, headers, _ = raw_post(found)
        finally:
            found.stop()
    assert status == 502 and headers.get('x-should-retry') == 'false'
    assert found.run_total == pytest.approx(0.25)
    assert log(found)[-1]['decision'] == 'upstream-failed'


def test_an_upstream_that_cannot_be_reached_costs_nothing_and_may_be_tried_again(tmp_path):
    with socket.create_server(('127.0.0.1', 0)) as listener:
        closed = listener.getsockname()[1]
    found = Relay(upstream=f'http://127.0.0.1:{closed}', key=KEY, prices=PRICES,
                  ceilings={'run': 1.0, 'day': 1.0, 'month': 1.0}, max_output_tokens=CAP, state=tmp_path / 'state',
                  run=tmp_path / 'runs' / 'r1', run_id='r1').start()
    try:
        status, headers, _ = raw_post(found)
    finally:
        found.stop()
    assert status == 502 and 'x-should-retry' not in headers
    assert found.run_total == 0.0
    assert log(found)[-1]['decision'] == 'upstream-unreachable'


@pytest.mark.parametrize('asked', [None, {}, {'only': ['other']}, {'order': ['other'], 'allow_fallbacks': True}, 'other'])
def test_every_request_names_the_providers_of_its_model_whatever_it_asked(tmp_path, upstream, asked):
    found = relay(tmp_path, upstream, providers={'stub-model': ('one', 'two')})
    try:
        body = {'model': 'stub-model', 'messages': [], **({} if asked is None else {'provider': asked})}
        assert post(found, body=body)[0] == 200
        assert upstream.seen[0]['body']['provider'] == {'only': ['one', 'two'], 'allow_fallbacks': False}
    finally:
        found.stop()


def test_each_model_goes_to_its_own_providers_and_one_that_names_none_as_it_came(tmp_path, upstream):
    found = relay(tmp_path, upstream, prices={'a': (1.0, 1.0), 'b': (1.0, 1.0), 'c': (1.0, 1.0)},
                  providers={'a': ('one',), 'b': ('two',)})
    try:
        for model in 'abc':
            assert post(found, body={'model': model, 'messages': []})[0] == 200
        sent = [(item['body'].get('provider') or {}).get('only') for item in upstream.seen]
        assert sent == [['one'], ['two'], None]
    finally:
        found.stop()
