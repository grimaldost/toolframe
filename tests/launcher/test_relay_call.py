"""The relay of a session another program called: one model allowed while every price is kept, the effort written in
each request, letters forwarded and counted as they came, and a provider that says to come back much later, which ends
the session's attempts. Each but the letters is an option of the relay, and without it a request goes as before.

A real relay before a provider on a loopback address. Prices are 5 USD for a million input bytes and 20 for a million
output tokens; the other model's are twice as much."""

from __future__ import annotations

import http.client
import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import pytest

from tests.launcher.test_relay import KEY, ledger_items, log
from tests.launcher.test_relay_stopped import MISSING, WHOLE, Provider, Talk, record, settles, until, waits, whole
from toolframe.launcher import relay as relay_mod

ASKED, OTHER = 'maker/small', 'maker/large'
PRICES = {ASKED: (5.0, 20.0), OTHER: (10.0, 40.0)}
CAP = 1000
REQUEST = {'model': ASKED, 'messages': [{'role': 'user', 'content': 'go on'}]}


class Kept(Talk):
    """Keeps each body as it came."""

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers['Content-Length']))
        self.server.bodies.append(body)
        self.wfile.write(self.server.posts.pop(0) if self.server.posts else WHOLE)
        self.close_connection = True


@contextmanager
def session(tmp_path: Path, *posts: bytes, records=(), **options):
    """A relay with `options`, and the provider behind it, which answers with `posts` and then with a small bill."""
    with Provider(*posts, records=records) as provider:
        provider.RequestHandlerClass, provider.bodies = Kept, []
        found = relay_mod.Relay(
            upstream=provider.url, key=KEY, ceilings={'run': 9.0, 'day': 9.0, 'month': 9.0}, prices=PRICES,
            max_output_tokens=CAP, state=tmp_path / 'state', run=tmp_path / 'runs' / 'r1', run_id='r1', **options)
        found.start()
        try:
            yield found, provider
        finally:
            found.stop()


def send(found: relay_mod.Relay, body: dict | bytes) -> tuple[int, dict[str, str], bytes]:
    """The status, the headers and the body of one answer through the relay."""
    connection = http.client.HTTPConnection('127.0.0.1', found.server_address[1], timeout=60)
    try:
        connection.request('POST', relay_mod.ROUTE, body=json.dumps(body).encode() if isinstance(body, dict) else body,
                           headers={'Content-Type': 'application/json', 'Authorization': f'Bearer {found.capability}'})
        answer = connection.getresponse()
        return answer.status, {name.lower(): value for name, value in answer.getheaders()}, answer.read()
    finally:
        connection.close()


# ---- one model


def test_a_request_for_another_model_is_refused_for_good_and_nothing_is_sent(tmp_path):
    with session(tmp_path, only=ASKED) as (found, provider):
        for name in (OTHER, 'maker/unknown'):
            status, headers, body = send(found, {**REQUEST, 'model': name})
            assert status == 400 and json.loads(body)['error']['message'], name
            assert headers.get('x-should-retry') == 'false', name
        assert provider.bodies == [] and not found.ledger.exists()
        assert send(found, REQUEST)[0] == 200
    assert [json.loads(body)['model'] for body in provider.bodies] == [ASKED]


def test_without_a_chosen_model_every_priced_one_goes_through(tmp_path):
    for options in ({}, {'only': None}):
        with session(tmp_path, **options) as (found, provider):
            assert [send(found, {**REQUEST, 'model': name})[0] for name in PRICES] == [200, 200]
        assert len(provider.bodies) == 2


def test_an_answer_of_another_model_stopped_in_an_earlier_run_is_corrected_at_the_start(tmp_path, monkeypatch):
    waits(monkeypatch, 0.0)
    now = datetime.now(UTC).isoformat()
    (tmp_path / 'state').mkdir()
    (tmp_path / 'state' / relay_mod.LEDGER).write_text(''.join(json.dumps(item) + '\n' for item in (
        {'kind': 'reserve', 'request': 'a-1', 'time': now, 'usd': 2.0},
        {'kind': 'settle', 'request': 'a-1', 'time': now, 'usd': 2.0, 'estimate': True, 'generation': 'gen-1',
         'model': OTHER, 'seconds': 1.0})), encoding='utf-8')
    own = record(is_byok=False, upstream_inference_cost=MISSING, total_cost=0.01, native_tokens_prompt=10_000,
                 native_tokens_completion=500)
    with session(tmp_path, records=[own], only=ASKED) as (found, provider):
        corrected = until(lambda: settles(found, 'a-1')[1:], 'the correction')
    assert provider.ids() == ['gen-1']
    # 10,000 tokens in and 500 out, at the prices of the model that answered.
    assert corrected[0]['usd'] == pytest.approx(0.12) and not corrected[0].get('estimate')


# ---- the effort


CLIENT_S = [None, {'effort': 'low'}, {'effort': 'minimal', 'max_tokens': 5, 'exclude': True}, {'enabled': False}, 'low']


def test_the_chosen_effort_is_in_every_request_in_place_of_the_client_s(tmp_path):
    with session(tmp_path, effort='high') as (found, provider):
        assert send(found, REQUEST)[0] == 200
        for asked in CLIENT_S:
            assert send(found, {**REQUEST, 'reasoning': asked})[0] == 200
    assert [json.loads(body)['reasoning'] for body in provider.bodies] == [{'effort': 'high'}] * (len(CLIENT_S) + 1)


def test_without_a_chosen_effort_the_client_s_own_goes_on_as_it_came(tmp_path):
    for options in ({}, {'effort': None}):
        with session(tmp_path, **options) as (found, provider):
            assert send(found, REQUEST)[0] == 200
            for asked in CLIENT_S:
                assert send(found, {**REQUEST, 'reasoning': asked})[0] == 200
        first, *others = [json.loads(body) for body in provider.bodies]
        assert 'reasoning' not in first and [body['reasoning'] for body in others] == CLIENT_S


# ---- letters


LETTERS = 'ação, 日本語, \U0001f600 e "aspas"\n'


def reserved(found: relay_mod.Relay, body: bytes) -> None:
    """The last reservation is of these bytes and the output's limit."""
    last = [item for item in ledger_items(found) if item['kind'] == 'reserve'][-1]
    assert last['usd'] == pytest.approx((len(body) * 5 + CAP * 20) / 1e6, abs=1e-12)


@pytest.mark.parametrize('escaped', [True, False], ids=['escaped-by-the-client', 'as-letters'])
def test_letters_are_forwarded_as_letters_and_their_bytes_are_what_is_reserved(tmp_path, escaped):
    asked = {**REQUEST, 'messages': [{'role': 'user', 'content': LETTERS * 50}]}
    with session(tmp_path) as (found, provider):
        assert send(found, json.dumps(asked, ensure_ascii=escaped).encode())[0] == 200
        reserved(found, provider.bodies[0])
    (body,) = provider.bodies
    assert json.loads(body.decode('utf-8'))['messages'] == asked['messages']
    assert b'\\u' not in body and body.count('ação, 日本語, \U0001f600'.encode()) == 50


def test_a_body_with_half_a_character_is_still_forwarded(tmp_path):
    text = r'{"model": "maker/small", "messages": [{"role": "user", "content": "cut \ud83d here, ação"}]}'
    with session(tmp_path) as (found, provider):
        assert send(found, text.encode())[0] == 200
        reserved(found, provider.bodies[0])
    assert json.loads(provider.bodies[0])['messages'] == json.loads(text)['messages']


# ---- a limit that frees much later


PAGE = b'{"error": {"code": 429, "message": "words of the provider"}}'


def limited(wait: str | None, status: str = '429 Too Many Requests') -> bytes:
    return whole(PAGE, status, *([] if wait is None else [f'Retry-After: {wait}']))


def date(**ahead: float) -> str:
    return format_datetime(datetime.now(UTC) + timedelta(**ahead), usegmt=True)


@pytest.mark.parametrize('wait', [lambda: '61', lambda: '3600', lambda: '86400', lambda: date(hours=1),
                                  lambda: date(days=3)], ids=['61', '3600', '86400', 'an-hour-ahead', 'days-ahead'])
def test_a_limit_that_frees_later_than_the_patience_is_final(tmp_path, wait):
    said = wait()
    with session(tmp_path, limited(said), patience_s=60) as (found, provider):
        status, headers, body = send(found, REQUEST)
        assert (status, body, headers['retry-after']) == (429, PAGE, said)
        assert headers.get('x-should-retry') == 'false'
        assert settles(found)[0]['usd'] == 0
        assert send(found, REQUEST)[0] == 200  # the relay itself goes on
    assert len(provider.bodies) == 2


@pytest.mark.parametrize('wait', [lambda: None, lambda: '0', lambda: '5', lambda: '59', lambda: date(seconds=5),
                                  lambda: date(hours=-1)],
                         ids=['absent', '0', '5', '59', 'a-moment-ahead', 'an-hour-ago'])
def test_a_shorter_or_absent_wait_leaves_the_answer_as_it_was(tmp_path, wait):
    said = wait()
    with session(tmp_path, limited(said), patience_s=60) as (found, _):
        status, headers, body = send(found, REQUEST)
    assert (status, body, headers.get('retry-after')) == (429, PAGE, said)
    assert 'x-should-retry' not in headers


def test_without_a_patience_and_for_another_status_a_long_wait_is_not_final(tmp_path):
    for options, status in (({}, '429 Too Many Requests'), ({'patience_s': None}, '429 Too Many Requests'),
                            ({'patience_s': 60}, '503 Unavailable')):
        with session(tmp_path, limited('3600', status), **options) as (found, _):
            got, headers, _ = send(found, REQUEST)
        assert got == int(status[:3]) and 'x-should-retry' not in headers, options
        assert log(found)[-1]['settled_from'] == 'refusal'


def test_the_patience_is_the_caller_s(tmp_path):
    for patience, final in ((10, True), (30, False)):
        with session(tmp_path, limited('20'), patience_s=patience) as (found, _):
            assert (send(found, REQUEST)[1].get('x-should-retry') == 'false') is final
