"""The relay when the provider refuses, fails or answers strangely: what the client receives, and so whether it sends
the request again; what the ledger, the run's total and the day's spending hold; the answer delivered when a local
file cannot be written; the ledger lines that are refused; and where a line of a stream ends.

Every request here reserves 0.25 USD, and a stub on 127.0.0.1 writes the provider's answer byte by byte as given."""

from __future__ import annotations

import http.client
import json
import os
import socket
import socketserver
import struct
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import pytest

from tests.launcher.test_relay import ledger_items, log, raw_post, relay
from tests.launcher.test_relay_cost import DEEP, PRICE, TEXT, entry, ledger, stream
from toolframe.launcher import relay as relay_mod
from toolframe.launcher.policy import Refused

RESERVED = 0.25
COST = 0.1
USED = json.dumps({'usage': {'cost': COST}}).encode()
PAGE = b'<html>the provider\'s own page</html>'
REFUSALS = [400, 401, 402, 403, 404, 413, 422, 429, 503, 529]
MAYBE_BILLED = [302, 405, 408, 409, 410, 425, 500, 501, 502, 504, 520, 524, 599]


class Act(NamedTuple):
    """What the stub does with a request: the bytes it writes, and how it ends (`close`, `reset`, or `hold`, which
    keeps the connection open). With `whole` false it reads the request's headers only."""

    raw: bytes = b''
    end: str = 'close'
    whole: bool = True


def answer(status: int, body: bytes = PAGE, *headers: bytes, length: int | None = None) -> Act:
    """An answer with a provider's own word on retries, which is never the relay's."""
    head = [b'HTTP/1.1 %d Any' % status, b'Content-Type: text/x-stub', b'x-should-retry: true',
            b'Content-Length: %d' % (len(body) if length is None else length), *headers]
    return Act(b'\r\n'.join(head) + b'\r\n\r\n' + body)


def chunked(body: bytes) -> bytes:
    """A 200 in chunks, with no last chunk: what came holds all of `body`, and the answer is still cut."""
    return b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n%x\r\n%s\r\n' % (len(body), body)


class Stub(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, act: Act) -> None:
        super().__init__(('127.0.0.1', 0), StubHandler)
        self.act = act
        self.seen = 0
        self.before = lambda: None
        self.done = threading.Event()
        self.url = f'http://127.0.0.1:{self.server_address[1]}'


class StubHandler(socketserver.BaseRequestHandler):
    server: Stub

    def handle(self) -> None:
        got = b''
        while b'\r\n\r\n' not in got:
            more = self.request.recv(4096)
            if not more:
                return
            got += more
        head, _, body = got.partition(b'\r\n\r\n')
        length = next(int(x.split(b':')[1]) for x in head.split(b'\r\n') if x.lower().startswith(b'content-length:'))
        while self.server.act.whole and len(body) < length:
            more = self.request.recv(65536)
            if not more:
                return
            body += more
        self.server.seen += 1
        self.server.before()
        self.request.sendall(self.server.act.raw)
        if self.server.act.end == 'hold':
            self.server.done.wait(60)
        if self.server.act.end == 'reset':
            no_wait = struct.pack('hh' if os.name == 'nt' else 'ii', 1, 0)
            self.request.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, no_wait)
            self.request.close()


@contextmanager
def session(tmp_path: Path, act: Act) -> Iterator[tuple[relay_mod.Relay, Stub]]:
    """A relay in front of the stub. When it ends, every request is over, and `raised` holds what left a handler."""
    with Stub(act) as provider:
        threading.Thread(target=provider.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
        found = relay(tmp_path, provider)
        found.daemon_threads = False  # so that `stop` waits for the handlers
        found.raised = []
        found.handle_error = lambda *_: found.raised.append(sys.exception())
        try:
            yield found, provider
        finally:
            provider.done.set()
            found.stop()
            provider.shutdown()


def spent(path: Path) -> tuple[float, int]:
    """The USD and the unsettled requests of every day in the ledger, so a test may cross midnight."""
    days = relay_mod.spend_by_day(path).values()
    return sum(usd for usd, _ in days), sum(count for _, count in days)


def assert_settled(found: relay_mod.Relay, usd: float, *, known: bool) -> dict:
    """The ledger, the run's total and the day's spending agree on one request that cost `usd`, and nothing left the
    handler. Returns the request's line of the relay log."""
    reserved, paid = ledger_items(found)
    assert (reserved['kind'], reserved['usd']) == ('reserve', pytest.approx(RESERVED))
    assert (paid['kind'], paid['request'], paid['usd']) == ('settle', reserved['request'], pytest.approx(usd))
    assert paid.get('estimate', False) is not known
    assert found.run_total == pytest.approx(usd)
    assert spent(found.ledger) == (pytest.approx(usd), 0 if known else 1)
    assert not found.raised
    return log(found)[-1]


# ---- an error answer of the provider


@pytest.mark.parametrize('status', REFUSALS)
def test_a_refusal_before_any_generation_costs_nothing_and_may_be_sent_again(tmp_path, status):
    with session(tmp_path, answer(status, PAGE, b'Retry-After: 7')) as (found, _):
        got, headers, body = raw_post(found)
    assert (got, body, headers['content-type']) == (status, PAGE, 'text/x-stub')
    assert 'x-should-retry' not in headers and headers.get('retry-after') == '7'
    assert assert_settled(found, 0.0, known=True)['settled_from'] == 'refusal'


@pytest.mark.parametrize('status', MAYBE_BILLED)
def test_an_error_that_may_have_been_billed_is_final_and_stays_at_the_reservation(tmp_path, status):
    with session(tmp_path, answer(status)) as (found, _):
        got, headers, body = raw_post(found)
    assert (got, body, headers['content-type']) == (status, PAGE, 'text/x-stub')
    assert headers.get('x-should-retry') == 'false'
    assert assert_settled(found, RESERVED, known=False)['settled_from'] == 'reservation'


NOT_BELIEVED = {'is_byok': True, 'cost': 0, 'cost_details': {'upstream_inference_cost': 0}, 'completion_tokens': 400}


@pytest.mark.parametrize('status', [400, 429, 500, 503])
@pytest.mark.parametrize('usage, usd', [({'cost': COST}, COST), (NOT_BELIEVED, COST), ({'cost': 0}, 0.0)],
                         ids=['a-cost', 'tokens-with-a-bill-of-zero', 'a-cost-of-zero'])
def test_an_error_with_a_usage_costs_what_it_says_and_is_final_when_that_is_not_zero(tmp_path, status, usage, usd):
    with session(tmp_path, answer(status, json.dumps({'error': {}, 'usage': usage}).encode())) as (found, _):
        got, headers, body = raw_post(found)
    assert got == status and json.loads(body)['usage'] == usage
    assert headers.get('x-should-retry') == ('false' if usd else None)
    assert assert_settled(found, usd, known=True)['settled_from'] == 'usage'


@pytest.mark.parametrize('usage', [None, 'much', {'total_tokens': 5}, {'cost': float('nan')}, {'cost': -1}],
                         ids=['null', 'a-text', 'no-amount', 'nan', 'negative'])
@pytest.mark.parametrize('status, usd, source', [(429, 0.0, 'refusal'), (500, RESERVED, 'reservation')])
def test_an_error_whose_usage_cannot_be_used_is_judged_by_its_status(tmp_path, status, usd, source, usage):
    with session(tmp_path, answer(status, json.dumps({'usage': usage}).encode())) as (found, _):
        _, headers, _ = raw_post(found)
    assert headers.get('x-should-retry') == ('false' if usd else None)
    assert assert_settled(found, usd, known=not usd)['settled_from'] == source


@pytest.mark.parametrize('status', [200, 201])
@pytest.mark.parametrize('body, usd, source', [(USED, COST, 'usage'), (PAGE, RESERVED, 'reservation')],
                         ids=['with-a-usage', 'without'])
def test_an_answer_that_is_no_error_never_carries_the_header(tmp_path, status, body, usd, source):
    with session(tmp_path, answer(status, body)) as (found, _):
        got, headers, data = raw_post(found)
    assert (got, data) == (status, body) and 'x-should-retry' not in headers
    assert assert_settled(found, usd, known=source == 'usage')['settled_from'] == source


def test_a_date_in_retry_after_is_passed_on(tmp_path):
    when = 'Wed, 06 Jan 2027 07:28:00 GMT'
    with session(tmp_path, answer(503, PAGE, f'Retry-After: {when}'.encode())) as (found, _):
        assert raw_post(found)[1].get('retry-after') == when


@pytest.mark.parametrize('value', [
    b'7\r\n x-injected: 1', b'7\r\n 8', b'7\x007', b'\x1b[2J7', b'7\x0b7', b'\xb2', b'7\xe9'],
                         ids=['folded-header', 'folded', 'nul', 'escape', 'vertical-tab', 'superscript-two', 'latin-1'])
def test_a_retry_after_with_anything_odd_in_it_is_dropped_and_the_answer_still_delivered(tmp_path, value):
    with session(tmp_path, answer(429, PAGE, b'Retry-After: ' + value)) as (found, _):
        status, headers, body = raw_post(found)
    assert (status, body) == (429, PAGE)
    assert not {'retry-after', 'x-injected', 'x-should-retry'} & set(headers)
    assert_settled(found, 0.0, known=True)


# ---- the provider's connection fails


CUT = {
    'closed-with-no-answer': Act(),
    'not-http': Act(b'hello\r\n\r\n'),
    'cut-before-its-length': answer(200, USED, length=len(USED) + 100),
    'a-length-no-memory-holds': answer(200, USED, length=10 ** 20),
    'a-refusal-cut': answer(429, PAGE, length=len(PAGE) + 100),
    'chunks-cut-after-a-whole-usage': Act(chunked(stream(TEXT, json.loads(USED)))),
    'reset-in-the-answer': answer(200, USED, length=len(USED) + 100)._replace(end='reset'),
}


def assert_cut(found: relay_mod.Relay, status: int, headers: dict) -> None:
    assert status == 502 and headers.get('x-should-retry') == 'false'
    line = assert_settled(found, RESERVED, known=False)
    assert line['decision'] == 'upstream-failed' and line.get('settled_from', 'reservation') == 'reservation'


@pytest.mark.parametrize('act', CUT.values(), ids=CUT)
def test_an_answer_that_is_cut_or_never_comes_is_final_and_stays_at_the_reservation(tmp_path, act):
    with session(tmp_path, act) as (found, _):
        status, headers, _ = raw_post(found)
    assert_cut(found, status, headers)


def test_a_provider_that_goes_silent_is_final_and_stays_at_the_reservation(tmp_path, monkeypatch):
    monkeypatch.setattr(relay_mod, 'UPSTREAM_TIMEOUT_S', 1)
    with session(tmp_path, Act(end='hold')) as (found, _):
        status, headers, _ = raw_post(found)
    assert_cut(found, status, headers)


def test_a_reset_while_the_body_is_being_sent_is_final_and_stays_at_the_reservation(tmp_path):
    # The body is larger than the sockets' buffers, so the relay is still sending when the connection is reset.
    body = json.dumps({'model': 'stub-model', 'messages': [{'role': 'user', 'content': 'x' * (8 << 20)}]})
    with session(tmp_path, Act(end='reset', whole=False)) as (found, _):
        client = http.client.HTTPConnection('127.0.0.1', found.server_address[1], timeout=60)
        client.request('POST', relay_mod.ROUTE, body=body, headers={'Authorization': f'Bearer {found.capability}'})
        got = client.getresponse()
        status, headers = got.status, {name.lower(): value for name, value in got.getheaders()}
        got.read()
        client.close()
    assert_cut(found, status, headers)


def test_a_provider_that_cannot_be_reached_costs_nothing_for_certain(tmp_path):
    with socket.socket() as deaf:  # bound and not listening: the connection is refused, and nobody takes the port
        deaf.bind(('127.0.0.1', 0))
        found = relay(tmp_path, SimpleNamespace(url=f'http://127.0.0.1:{deaf.getsockname()[1]}'))
        found.raised = []
        try:
            status, headers, _ = raw_post(found)
        finally:
            found.stop()
    assert status == 502 and 'x-should-retry' not in headers
    assert assert_settled(found, 0.0, known=True)['decision'] == 'upstream-unreachable'


# ---- the harm itself: a client that sends a failed request again by itself


def insist(found: relay_mod.Relay) -> None:
    """As opencode does, with no waits: 408, 409, 429 and every status from 500 on are sent again, up to ten times,
    unless the answer says not to."""
    for _ in range(11):
        status, headers, _ = raw_post(found)
        if headers.get('x-should-retry') == 'false' or not (status in (408, 409, 429) or status >= 500):
            return


@pytest.mark.parametrize('act, requests, usd', [
    *(pytest.param(answer(status), 11 if status in (429, 503, 529) else 1, 0.0, id=f'{status}')
      for status in REFUSALS),
    *(pytest.param(answer(status), 1, RESERVED, id=f'{status}') for status in MAYBE_BILLED),
    *(pytest.param(answer(status, USED), 1, COST, id=f'{status}-with-a-cost') for status in (429, 500)),
    *(pytest.param(act, 1, RESERVED, id=name) for name, act in CUT.items())])
def test_a_client_that_insists_pays_at_most_once_and_a_refusal_uses_no_ceiling(tmp_path, act, requests, usd):
    with session(tmp_path, act) as (found, provider):
        insist(found)
    assert provider.seen == requests
    assert found.run_total == pytest.approx(usd) and spent(found.ledger)[0] == pytest.approx(usd)


# ---- an estimate in the ledger


def test_a_settlement_at_an_estimate_counts_as_not_settled_on_its_day_and_in_full_in_the_totals(tmp_path):
    lines = [entry('reserve', 'a-1', '2027-01-04T23:59:00', 0.9), entry('settle', 'a-1', '2027-01-05T00:01:00', 0.9),
             entry('reserve', 'a-2', '2027-01-05T10:00:00', 0.7), entry('settle', 'a-2', '2027-01-05T10:01:00', 0.1)]
    noon = datetime(2027, 1, 5, 12, tzinfo=UTC)
    plain = relay_mod.totals(ledger(tmp_path, *lines), noon)
    lines[1]['estimate'] = True
    path = ledger(tmp_path, *lines)
    assert relay_mod.totals(path, noon) == plain == (pytest.approx(1.0), pytest.approx(1.0))
    assert relay_mod.spend_by_day(path)['2027-01-05'] == (pytest.approx(1.0), 1)


# ---- a ledger or a log that cannot be written


@pytest.mark.parametrize('spoiled', [('ledger',), ('log_path',), ('ledger', 'log_path')], ids=['ledger', 'log', 'both'])
@pytest.mark.parametrize('act, want, retry, usd', [
    (answer(200, USED), (200, USED), None, COST), (answer(500), (500, PAGE), 'false', RESERVED),
    (CUT['cut-before-its-length'], None, 'false', RESERVED)], ids=['an-answer', 'an-error', 'a-cut-answer'])
def test_the_client_gets_the_answer_when_a_local_file_cannot_be_written(tmp_path, spoiled, act, want, retry, usd):
    def spoil() -> None:
        """While the provider answers, a folder takes the place of each file."""
        for path in (getattr(found, name) for name in spoiled):
            if path.exists():
                path.rename(path.with_suffix('.kept'))
            path.mkdir()

    with session(tmp_path, act) as (found, provider):
        provider.before = spoil
        status, headers, body = raw_post(found)
    assert (status, body) == want if want else status == 502
    assert headers.get('x-should-retry') == retry
    assert found.run_total == pytest.approx(usd)
    assert not found.raised
    if 'ledger' in spoiled:
        assert spent(found.ledger.with_suffix('.kept')) == (pytest.approx(RESERVED), 1)
    else:
        assert spent(found.ledger) == (pytest.approx(usd), int(usd == RESERVED))


def test_a_request_whose_reservation_cannot_be_written_is_not_forwarded(tmp_path):
    with session(tmp_path, answer(200, USED)) as (found, provider):
        found.ledger.touch()
        found.ledger.chmod(0o444)
        try:
            if os.access(found.ledger, os.W_OK):
                pytest.skip('this account writes read-only files')
            raw_post(found)
        except (OSError, http.client.HTTPException):
            pass  # a dropped connection is an answer too: nothing was paid for
        finally:
            found.ledger.chmod(0o644)
    assert provider.seen == 0


# ---- ledger lines no relay writes


def line_with(usd: str, more: str = '') -> bytes:
    return f'{{"kind": "settle", "request": "a", "time": "2026-01-04T10:00:00+00:00", "usd": {usd}{more}}}'.encode()


STRANGE = {'nan': line_with('NaN'), 'infinity': line_with('Infinity'), 'minus-infinity': line_with('-Infinity'),
           'read-as-infinity': line_with('1e999'), 'negative': line_with('-0.01'),
           'an-integer-no-float-holds': line_with(f'{10 ** 400}'), 'nested-deep': DEEP,
           'nested-deep-in-an-entry': line_with('0.1', f', "more": {"[" * len(DEEP)}{"]" * len(DEEP)}')}


@pytest.mark.parametrize('read', [
    lambda path, tmp: relay_mod.read_ledger(path), lambda path, tmp: relay_mod.spend_by_day(path),
    lambda path, tmp: relay_mod.totals(path, datetime.now(UTC)),
    lambda path, tmp: relay(tmp, SimpleNamespace(url='http://127.0.0.1:9')).stop()],
    ids=['read_ledger', 'spend_by_day', 'totals', 'start'])
@pytest.mark.parametrize('line', STRANGE.values(), ids=STRANGE)
def test_a_ledger_line_with_an_amount_or_a_depth_no_relay_writes_is_refused(tmp_path, line, read):
    path = tmp_path / 'state' / 'ledger.ndjson'
    path.parent.mkdir()
    path.write_bytes(line_with('0.1') + b'\n' + line + b'\n')
    with pytest.raises(Refused, match=r'not a ledger entry \(line 2\)'):
        read(path, tmp_path)


# ---- where a line of a stream ends


@pytest.mark.parametrize('end', ['\r', '\r\r', '\n', '\r\n'], ids=['cr', 'two-cr', 'lf', 'crlf'])
def test_a_stream_s_lines_end_at_each_of_the_three_line_ends(end):
    assert relay_mod.settled_cost(stream(TEXT, json.loads(USED), end=end), PRICE) == pytest.approx(COST)


@pytest.mark.parametrize('char', ['\u2028', '\u2029', '\x85', '\x0b', '\x0c', '\x1c'], ids=ascii)
def test_no_other_separator_ends_a_line_of_a_stream(tmp_path, char):
    last = {'choices': [{'delta': {'content': 'a SEPARATOR b'}}], 'usage': {'cost': COST}}
    raw = stream(TEXT, last).replace(b'SEPARATOR', char.encode())
    assert relay_mod.settled_cost(raw, PRICE) == pytest.approx(COST)
    with session(tmp_path, answer(200, raw)) as (found, _):
        assert raw_post(found)[2] == raw
    assert assert_settled(found, COST, known=True)['settled_from'] == 'usage'
