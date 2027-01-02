"""What an answer its user stopped really cost: the relay settles it at the reservation, asks the provider for the
generation's record in the background, and corrects the ledger when the record can be used; otherwise the reservation
stays. The same at the next start, for what an earlier run left at its reservation.

A real relay between a scripted loopback provider and a client that leaves. Prices are (5, 20) USD per million prompt
and completion tokens and an answer has at most 32,000 tokens, so a request reserves a little over 0.64 USD; the
record of `record()` says 0.21, and its tokens at the policy's prices are 0.06, or 0.0725 with the prompt's as a
cache write, on the owner's own key. Waits poll for what must happen, with
a limit against hangs; only `unchanged` watches, for a moment, that nothing does."""

from __future__ import annotations

import http.client
import http.server
import json
import math
import socket
import socketserver
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from tests.launcher import test_relay_cost
from tests.launcher.test_relay import KEY, ledger_items, log, relay
from tests.launcher.test_relay_cost import DEEP, INVALID, MISSING, PRICES, REQUEST, send
from toolframe.launcher import relay as relay_mod

LIMIT_S = 10
HOLD_S = 15  # how long the provider keeps a held question without an answer: past every limit here
SMALL = {**REQUEST, 'max_tokens': 100}
AS_BEFORE = {'kind', 'request', 'time', 'usd', 'estimate'}


def until(check, what: object = 'what the test waits for'):
    """What `check` returns once it is true; the test fails when that takes longer than the limit."""
    deadline = time.monotonic() + LIMIT_S
    while not (found := check()):
        assert time.monotonic() < deadline, f'{what} did not happen'
        time.sleep(0.01)
    return found


def whole(body: bytes, status: str = '200 OK', *headers: str, ctype: str = 'application/json', more: int = 0) -> bytes:
    """A provider's whole answer; `more` is how many bytes its Content-Length announces beyond those it has."""
    lines = [f'HTTP/1.1 {status}', f'Content-Type: {ctype}', f'Content-Length: {len(body) + more}', *headers]
    return '\r\n'.join([*lines, '', '']).encode('latin-1') + body


def streamed(*events: object, gid: str | None = None, more: int = 9999) -> bytes:
    """A streamed answer, left open unless `more` is 0; a text among the events is sent as it is."""
    body = ''.join(e if isinstance(e, str) else f'data: {json.dumps(e)}\n\n' for e in events).encode()
    return whole(body, '200 OK', *([] if gid is None else [f'X-Generation-Id: {gid}']), ctype='text/event-stream',
                more=more)


WORD = {'choices': [{'delta': {'content': 'a word'}, 'finish_reason': None}]}
ENDED = {'choices': [{'delta': {'content': 'a word'}, 'finish_reason': 'stop'}]}
WHOLE = whole(json.dumps({'choices': [], 'usage': {'cost': 0.01}}).encode())


def record(gid: object = 'gen-1', status: str = '200 OK', *headers: str, more: int = 0, **changes) -> bytes:
    """The provider's answer to the question about `gid`; a field given as MISSING is left out."""
    data = {'id': gid, 'cancelled': True, 'total_cost': 0.01, 'is_byok': True, 'upstream_inference_cost': 0.2,
            'native_tokens_prompt': 10_000, 'native_tokens_completion': 500, 'provider_name': 'record-marker',
            **changes}
    data = {key: value for key, value in data.items() if value is not MISSING}
    return whole(json.dumps({'data': data}).encode(), status, *headers, more=more)


class Provider(socketserver.ThreadingMixIn, test_relay_cost.Provider):
    """Answers each POST with the next of `posts` (then with WHOLE) and keeps the connection until the relay closes it;
    answers each GET with the next of `records`, or `records(id)`, after `release` is set, and closes. A tuple among the
    records is sent piece by piece, slowly."""

    daemon_threads = True
    handle_error = relay_mod.Relay.handle_error

    def __init__(self, *posts: bytes, records=(), held: bool = False) -> None:
        super().__init__(WHOLE)
        self.RequestHandlerClass = Talk
        self.posts, self.records = list(posts), records if callable(records) else list(records)
        self.asked: list[tuple[str, str]] = []  # of each GET, its first line and its headers
        self.sent, self.release, self.answered = threading.Event(), threading.Event(), threading.Event()
        if not held:
            self.release.set()

    @property
    def url(self) -> str:
        return super().url + '/api'

    def ids(self) -> list[str]:
        return sorted(line.split(' ')[1].partition('?id=')[2] for line, _ in self.asked)


class Talk(http.server.BaseHTTPRequestHandler):
    timeout = HOLD_S

    def log_message(self, *args) -> None:
        pass

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers['Content-Length']))
        self.wfile.write(self.server.posts.pop(0) if self.server.posts else WHOLE)
        self.server.sent.set()
        self.rfile.read()

    def do_GET(self) -> None:
        self.server.asked.append((self.requestline, str(self.headers)))
        records, gid = self.server.records, self.path.partition('?id=')[2]
        answer = records(gid) if callable(records) else records.pop(0) if records else record(gid)
        self.server.release.wait(HOLD_S)
        try:
            for n, piece in enumerate(answer if isinstance(answer, tuple) else (answer,)):
                time.sleep(0.05 if n else 0)
                self.wfile.write(piece)
        finally:
            self.server.answered.set()


@contextmanager
def session(tmp_path, provider, **more):
    found = relay(tmp_path, provider, prices=PRICES, cap=32_000, **{'run': 99, 'day': 99, 'month': 99, **more})
    try:
        yield found
    finally:
        ending = threading.Thread(target=found.stop, daemon=True)
        ending.start()
        ending.join(LIMIT_S)
        assert not ending.is_alive(), 'the stop waits for the provider'


def walk_away(found, provider, told: bytes | None = b'a word', before_leaving=lambda: None) -> None:
    """A client that leaves once it was `told` that, or, with None, once the provider sent what it had to send."""
    body = json.dumps(REQUEST).encode()
    provider.sent.clear()
    with socket.create_connection(('127.0.0.1', found.server_address[1]), timeout=LIMIT_S) as client:
        client.sendall(f'POST {relay_mod.ROUTE} HTTP/1.1\r\nHost: relay\r\nAuthorization: Bearer {found.capability}\r\n'
                       f'Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n'.encode() + body)
        heard = b''
        while told and told not in heard:
            piece = client.recv(65536)
            assert piece, heard
            heard += piece
        assert provider.sent.wait(LIMIT_S)
        before_leaving()


def settles(found, n: object = 1) -> list[dict]:
    request = n if isinstance(n, str) else f'r1-{n}'
    return [i for i in ledger_items(found) if (i['kind'], i['request']) == ('settle', request)]


def questions(found, n: int | None = None) -> list[dict]:
    """The log's lines about the records asked for."""
    lines = log(found) if found.log_path.exists() else []
    return [i for i in lines if i['kind'] == 'generation' and n in (None, int(i['request'].rpartition('-')[2]))]


def unsettled(found) -> int:
    return sum(count for _, count in relay_mod.spend_by_day(found.ledger).values())


def waits(monkeypatch, *seconds: float) -> None:
    monkeypatch.setattr(relay_mod, 'RECORD_WAITS_S', seconds, raising=False)


RESERVED = 'the reservation'


def costs(tmp_path, monkeypatch, cases: dict[str, list[bytes]], times: int = 1) -> dict[str, object]:
    """What each stopped answer is corrected to, None when it is not: one stop for each case, and at most `times`
    questions for each, which take the case's records to the last. An ordinary request of 0.01 USD ends the session,
    so a question or a correction too many has the time to be seen."""
    waits(monkeypatch, *[0.0] * times)
    posts = [streamed(WORD, gid='gen-1')] * len(cases)
    with (Provider(*posts, records=sum(cases.values(), [])) as provider,
          session(tmp_path, provider) as found):
        asked = 0
        for n, (name, case) in enumerate(cases.items(), 1):
            walk_away(found, provider)
            assert until(lambda: settles(found, n), name)[0].get('generation') == 'gen-1'
            asked += len(case)
            until(lambda: len(provider.asked) >= asked and questions(found, n), name)
        assert send(found, SMALL)[0] == 200
        run_total = found.run_total
    assert len(provider.asked) == asked
    seen, last = {}, []
    for n, name in enumerate(cases, 1):
        reserved = next(i['usd'] for i in ledger_items(found) if i['request'] == f'r1-{n}')
        first, *after = settles(found, n)
        assert first['usd'] == reserved and first['estimate'] is True and len(after) < 2, name
        assert [i['used'] for i in questions(found, n)][-1] is bool(after), name
        last.append([first, *after][-1])
        assert last[-1]['time'] == first['time'] and bool(last[-1].get('estimate')) is not bool(after), name
        seen[name] = None if not after else RESERVED if after[0]['usd'] == reserved else round(after[0]['usd'], 9)
    assert run_total == pytest.approx(0.01 + sum(line['usd'] for line in last))
    assert unsettled(found) == list(seen.values()).count(None)
    return seen


# ---- the id of a stopped answer


def test_a_stopped_answer_s_line_names_its_generation_and_model_and_that_id_is_asked_for(tmp_path, monkeypatch):
    waits(monkeypatch, 0.0)
    long = 'Gen_-9' + 'x' * 194
    answers = [
        (streamed(WORD, gid='gen-a'), 'gen-a'), (streamed({'id': 'gen-b', **WORD}), 'gen-b'),
        (streamed({'id': 'other', **WORD}, gid='gen-c'), 'gen-c'), (streamed(WORD, gid=long), long),
        (streamed({'id': 'gen-d', 'choices': []}, {'id': 'other', **WORD}), 'gen-d'),
        (streamed(': waiting\n\n', {'id': 'gen-e', **WORD}), 'gen-e'),
        (streamed({'id': 'gen-f', **WORD, 'usage': {'cost': math.nan}}), 'gen-f'),
        (whole(b' ' * 24_000_000, '200 OK', 'X-Generation-Id: gen-g', more=9), 'gen-g')]  # JSON, left half read
    with Provider(*[answer for answer, _ in answers]) as provider, session(tmp_path, provider) as found:
        for n, (answer, want) in enumerate(answers, 1):
            walk_away(found, provider, None if want == 'gen-g' else b'a word')
            line = until(lambda: settles(found, n), want)[0]
            assert line == {**line, 'generation': want, 'model': 'stub-model', 'estimate': True}
            assert set(line) == AS_BEFORE | {'generation', 'model', 'seconds'}
        until(lambda: len(provider.asked) == len(answers))
    assert provider.ids() == sorted(want for _, want in answers)


def test_without_an_id_or_a_stop_or_with_a_usage_the_line_is_as_before_and_nothing_is_asked(tmp_path, monkeypatch):
    waits(monkeypatch, 0.0)
    bad = [KEY, f'gen-{KEY}', '', 'gen 1', 'gen/1', 'gen.1', 'gen-1&id=gen-2', 'gen-\xe9', 'x' * 201]
    answers = [
        b'', streamed(WORD), *(streamed(WORD, gid=i) for i in bad),
        *(streamed({'id': i, **WORD}) for i in [*bad, 'gen-1\n', None, 5, True, ['gen-1']]),
        streamed({'id': 'gen-1', **ENDED, 'usage': {'cost': 0.3}}, gid='gen-1'), streamed(WORD, gid='gen-1', more=0)]
    with Provider(*answers) as provider, session(tmp_path, provider) as found:
        for answer in answers[:-1]:
            walk_away(found, provider, b'a word' if answer else None)
        assert [send(found, body)[0] for body in (REQUEST, SMALL)] == [200, 200]  # the last one broke by itself
        lines = [until(lambda: settles(found, n), answer)[0] for n, answer in enumerate(answers, 1)]
    assert [set(line) for line in lines] == [AS_BEFORE] * (len(answers) - 2) + [AS_BEFORE - {'estimate'}, AS_BEFORE]
    assert provider.asked == [] and questions(found) == []


# ---- a record that can be used: the larger of the two amounts, never above the reservation


def test_a_usable_record_corrects_the_cost_on_the_day_of_the_stop(tmp_path, monkeypatch):
    own = {'is_byok': False}
    cases = {
        'byok': ({}, 0.21), 'no-byok': ({**own, 'total_cost': 0.1}, 0.1),
        'no-byok-no-bill': ({**own, 'total_cost': 0.1, 'upstream_inference_cost': MISSING}, 0.1),
        'no-byok-bad-bill': ({**own, 'total_cost': 0.1, 'upstream_inference_cost': math.nan}, 0.1),
        'no-byok-tokens': (own, 0.06), 'byok-tokens': ({'upstream_inference_cost': 0.03}, 0.0825),
        'zeros': ({'total_cost': 0, 'upstream_inference_cost': 0}, 0.0725),
        'no-fee': ({'total_cost': 0, 'upstream_inference_cost': 0.1}, 0.1),
        'no-completion': ({**own, 'native_tokens_completion': 0}, 0.05),
        'high-cost': ({'total_cost': 5}, RESERVED), 'high-tokens': ({'native_tokens_prompt': 10 ** 9}, RESERVED)}
    found = costs(tmp_path, monkeypatch, {name: [record(**changes)] for name, (changes, _) in cases.items()})
    assert found == {name: want for name, (_, want) in cases.items()}


DATA = record().partition(b'"data": ')[2][:-1]
FIELDS = {
    **{field: [*INVALID, 10 ** 400] for field in
       ('total_cost', 'upstream_inference_cost', 'native_tokens_prompt', 'native_tokens_completion')},
    'id': [MISSING, 'gen-2', 'GEN-1', 'gen-1 ', '', None, 1, ['gen-1']],
    'cancelled': [MISSING, False, None, 1, 'true'], 'is_byok': [MISSING, None, 0, 1, 'true', 'false']}
UNUSABLE = {
    **{field: [record(**{field: bad}) for bad in values] for field, values in FIELDS.items()},
    'no-prompt': [record(native_tokens_prompt=0), record(native_tokens_prompt=0.0)],
    'status': [*(record(status=f'{code} Said') for code in (201, 203, 400, 401, 402, 404, 429, 500, 503)),
               record('gen-1', '302 Found', 'Location: /api/v1/generation?id=gen-1')],
    'body': [*map(whole, (b'', b'not json', b'\xff\xfe', b'null', b'[]', b'{}', b'{"data": null}', b'{"data": "gen-1"}',
                         DEEP, b'{"data": ' + DEEP, DATA, b'{"data": [' + DATA + b']}', b'[{"data": ' + DATA + b'}]')),
             record(more=5), b'', b'nonsense\r\n\r\n']}


@pytest.mark.parametrize('group', UNUSABLE)
def test_a_record_that_cannot_be_used_leaves_the_reservation(tmp_path, monkeypatch, group):
    cases = {f'{n}: {answer[-400:]!r}': [answer] for n, answer in enumerate(UNUSABLE[group])}
    assert costs(tmp_path, monkeypatch, cases) == dict.fromkeys(cases)


# ---- when it asks


def test_it_asks_a_few_times_over_about_a_minute():
    seconds = getattr(relay_mod, 'RECORD_WAITS_S', ())
    assert 2 <= len(seconds) <= 10 and all(s >= 0 for s in seconds) and 30 <= sum(seconds) <= 120


ABSENT = record(status='404 Not Found')


def test_the_first_record_of_use_ends_the_questions_and_after_the_last_the_reservation_stays(tmp_path, monkeypatch):
    cases = {'first': [record()], 'second': [ABSENT, record()], 'never': [ABSENT] * 3,
             'third': [b'', record(cancelled=False), record()], 'after-a-cut': [record(more=5), record()]}
    assert costs(tmp_path, monkeypatch, cases, times=3) == {**dict.fromkeys(cases, 0.21), 'never': None}


@pytest.mark.parametrize('ceiling', ['run', 'day', 'month'])
def test_the_session_goes_on_while_it_asks_and_the_ceilings_follow_the_correction(tmp_path, monkeypatch, ceiling):
    # Under 1 USD a second reservation of 0.64 fits only once the first request counts at its real 0.21.
    waits(monkeypatch, 0.0)
    with (Provider(streamed(WORD, gid='gen-1'), held=True) as provider,
          session(tmp_path, provider, **{ceiling: 1.0}) as found):
        walk_away(found, provider)
        until(lambda: provider.asked)
        began = time.monotonic()
        assert [send(found, body)[0] for body in (SMALL, REQUEST)] == [200, 402]
        assert time.monotonic() - began < LIMIT_S and unsettled(found) == 1
        provider.release.set()
        until(lambda: len(settles(found)) == 2 and any(line['used'] for line in questions(found)))
        assert send(found, REQUEST)[0] == 200


def test_two_stopped_answers_each_change_the_run_s_total_once_and_the_key_stays_in_its_header(tmp_path, monkeypatch):
    waits(monkeypatch, 0.0)
    posts = [streamed(WORD, gid=gid) for gid in ('gen-1', 'gen-2')]
    with Provider(*posts) as provider, session(tmp_path, provider) as found:
        for _ in posts:
            walk_away(found, provider)
        until(lambda: sum(line['used'] for line in questions(found)) == 2)
        assert send(found, SMALL)[0] == 200
        assert found.run_total == pytest.approx(0.43)
    assert [len(settles(found, n)) for n in (1, 2)] == [2, 2]
    assert sorted(line for line, _ in provider.asked) == [
        f'GET /api/v1/generation?id={gid} HTTP/1.1' for gid in ('gen-1', 'gen-2')]
    for _, headers in provider.asked:
        assert headers.count(KEY) == 1 and f'authorization: bearer {KEY}\n' in headers.lower()
        assert found.capability not in headers
    written = found.log_path.read_text(encoding='utf-8') + found.ledger.read_text(encoding='utf-8')
    assert KEY not in written and found.capability not in written and 'record-marker' not in written
    assert sorted(line['kind'] for line in log(found)) == ['POST'] * 3 + ['generation'] * 2
    assert {(line['request'], line['status'], line['used']) for line in questions(found)} == {
        ('r1-1', 200, True), ('r1-2', 200, True)}


# ---- after the relay stopped


def unchanged(found, before: list[dict]) -> None:
    """Nothing is added to the ledger for a moment; the wait only gives a late writer the time to show itself."""
    deadline = time.monotonic() + 0.7
    while time.monotonic() < deadline:
        assert ledger_items(found) == before
        time.sleep(0.05)


@pytest.mark.parametrize('seconds, asked', [((0.0,), 1), ((0.0, 60.0), 1), ((60.0,), 0)],
                         ids=['while-asking', 'between-questions', 'before-the-first'])
def test_a_record_that_comes_after_the_stop_writes_nothing(tmp_path, monkeypatch, seconds, asked):
    waits(monkeypatch, *seconds)
    records = [ABSENT, record()] if len(seconds) == 2 else [record()]
    with Provider(streamed(WORD, gid='gen-1'), records=records, held=len(seconds) == 1) as provider:
        with session(tmp_path, provider) as found:
            walk_away(found, provider)
            assert until(lambda: settles(found))[0].get('generation') == 'gen-1'
            until(lambda: len(provider.asked) == asked and (len(seconds) == 1 or questions(found)))
        before = ledger_items(found)
        provider.release.set()
        assert not asked or provider.answered.wait(LIMIT_S)
        unchanged(found, before)
        assert len(before) == 2 and len(provider.asked) == asked
        with session(tmp_path, provider, run_id='r2') as found:  # the next start finds in the ledger what to ask for
            assert until(lambda: settles(found)[1:])[0]['usd'] == pytest.approx(0.21)


def test_a_client_that_leaves_after_the_stop_writes_nothing(tmp_path):
    before = []
    with Provider(streamed(WORD, gid='gen-1')) as provider:
        found = relay(tmp_path, provider)
        walk_away(found, provider, before_leaving=lambda: (found.stop(), before.extend(ledger_items(found))))
        unchanged(found, before)


# ---- the next start


def left(request: str, when: datetime, usd: float = 0.5, model: object = 'stub-model', **fields) -> list[dict]:
    """A request an earlier run left at its reservation; its generation is `gen-<request>` unless another is given."""
    line = {'request': request, 'time': when.isoformat(), 'usd': usd}
    fields = {'generation': f'gen-{request}', 'model': model, 'seconds': 1.0, **fields}
    return [{'kind': 'reserve', **line},
            {'kind': 'settle', **line, 'estimate': True, **{k: v for k, v in fields.items() if v is not MISSING}}]


def earlier() -> datetime:
    """Yesterday, or the first moment of today when yesterday was in another month."""
    now = datetime.now(UTC)
    return now - timedelta(days=1) if now.day > 1 else now.replace(hour=0, minute=0, second=0, microsecond=0)


def write_ledger(tmp_path, *entries: dict) -> None:
    (tmp_path / 'state').mkdir()
    (tmp_path / 'state' / relay_mod.LEDGER).write_text(''.join(json.dumps(e) + '\n' for e in entries), encoding='utf-8')


def test_the_next_start_asks_once_for_each_request_still_at_an_estimate(tmp_path, monkeypatch):
    waits(monkeypatch, 0.0, 0.0, 0.0)
    when = earlier()
    entries = [
        *left('a-1', when), *left('b-1', when), *left('c-1', when, 0.1),
        *left('d-1', when), {'kind': 'settle', 'request': 'd-1', 'time': when.isoformat(), 'usd': 0.1},  # corrected
        *left('e-1', when, model=MISSING, generation=MISSING), *left('f-1', when, generation=MISSING),
        *left('g-1', when, model=MISSING), *left('h-1', when, model='unpriced'), *left('i-1', when, model=['x']),
        *left('j-1', when, generation=5), left('l-1', when)[0], *left('m-1', when.replace(day=1) - timedelta(days=1))]
    write_ledger(tmp_path, *entries)
    with Provider(records=lambda gid: ABSENT if gid == 'gen-b-1' else record(gid)) as provider:
        with session(tmp_path, provider) as found:
            until(lambda: len(questions(found)) == 3)
            assert send(found, SMALL)[0] == 200
            assert found.run_total == pytest.approx(0.01)
        assert provider.ids() == ['gen-a-1', 'gen-b-1', 'gen-c-1']
        assert {(i['request'], i['status'], i['used']) for i in questions(found)} == {
            ('a-1', 200, True), ('b-1', 404, False), ('c-1', 200, True)}
        items = ledger_items(found)
        assert items[:len(entries)] == entries and len(items) == len(entries) + 4
        # The third cost more than it had reserved, which stays the limit.
        for request, usd in (('a-1', 0.21), ('c-1', 0.1)):
            line = settles(found, request)[1]
            assert line['usd'] == pytest.approx(usd) and line['time'] == when.isoformat() and not line.get('estimate')
        same_day = settles(found)[0]['time'][:10] == when.isoformat()[:10]
        day = 0.21 + 0.1 + 0.1 + 8 * 0.5 + 0.01 * same_day
        assert relay_mod.totals(found.ledger, when)[0] == pytest.approx(day)
        assert relay_mod.spend_by_day(found.ledger)[when.isoformat()[:10]] == (pytest.approx(day), 8)
        with session(tmp_path, provider, run_id='r2') as found:  # only the one without a record is left to ask for
            until(lambda: questions(found))
            assert send(found, SMALL)[0] == 200
        assert provider.ids() == ['gen-a-1', 'gen-b-1', 'gen-b-1', 'gen-c-1']


def test_on_the_owner_s_own_key_what_was_not_shown_is_counted_by_the_time_it_lasted(tmp_path):
    """A hundred seconds at 300 tokens a second are 0.60, the prompt 0.0625 and the fee 0.01. Without that time, nothing
    is known."""
    when, own = earlier(), {'is_byok': False, 'total_cost': 0.1}
    want = {'a-1': (record('gen-a-1'), 100.0, 0.6725),
            'b-1': (record('gen-b-1', upstream_inference_cost=0.9), 100.0, 0.91),
            'c-1': (record('gen-c-1', native_tokens_completion=0), 100.0, 0.6725),
            'd-1': (record('gen-d-1', **own), 100.0, 0.1), 'e-1': (record('gen-e-1', **own), MISSING, 0.1),
            'f-1': (record('gen-f-1'), MISSING, None), 'g-1': (record('gen-g-1'), -1, None)}
    lines = [left(name, when, 5.0, seconds=lasted) for name, (_, lasted, _) in want.items()]
    write_ledger(tmp_path, *sum(lines, []))
    records = {f'gen-{name}': answer for name, (answer, _, _) in want.items()}
    with Provider(records=records.__getitem__) as provider, session(tmp_path, provider) as found:
        until(lambda: len(questions(found)) == len(want))
        assert send(found, SMALL)[0] == 200
        seen = {name: [line['usd'] for line in settles(found, name)[1:]] for name in want}
    assert seen == {name: [] if usd is None else [pytest.approx(usd)] for name, (_, _, usd) in want.items()}


def test_the_time_a_stopped_answer_lasted_is_measured_and_counted(tmp_path, monkeypatch):
    waits(monkeypatch, 0.0)
    monkeypatch.setattr(relay_mod, 'UNSEEN_TOKENS_PER_S', 10_000)  # 0.20 USD a second
    with Provider(streamed(WORD, gid='gen-1')) as provider, session(tmp_path, provider) as found:
        began = time.monotonic()
        walk_away(found, provider, before_leaving=lambda: time.sleep(1))
        first, second = until(lambda: len(settles(found)) == 2 and settles(found))
        assert 1 <= first['seconds'] <= time.monotonic() - began
        assert second['usd'] == pytest.approx(min(0.0725 + 0.2 * first['seconds'], first['usd']))
        assert second['usd'] > 0.27


def test_an_answer_whose_provider_went_on_keeps_its_reservation_and_is_not_asked_for_again(tmp_path):
    when = earlier()
    write_ledger(tmp_path, *left('a-1', when))
    with Provider(records=lambda gid: record(gid, cancelled=False)) as provider:
        with session(tmp_path, provider) as found:
            line = until(lambda: settles(found, 'a-1')[1:])[0]
            assert line == {'kind': 'settle', 'request': 'a-1', 'time': when.isoformat(), 'usd': 0.5, 'estimate': True}
        with session(tmp_path, provider, run_id='r2') as found:
            assert send(found, SMALL)[0] == 200
            unchanged(found, ledger_items(found))
        assert provider.ids() == ['gen-a-1']


@pytest.mark.parametrize('slow', ['head', 'body'])
def test_a_start_asks_for_the_newest_first_and_a_slow_or_endless_record_holds_no_other(tmp_path, monkeypatch, slow):
    monkeypatch.setattr(relay_mod, 'RECORD_TIMEOUT_S', 0.5)
    when = earlier()
    write_ledger(tmp_path, *left('a-1', when), *left('b-1', when), *left('c-1', when))
    head, _, body = record('gen-c-1').partition(b'\r\n\r\n')
    records = {'gen-a-1': record('gen-a-1'), 'gen-b-1': record('gen-b-1', filling='x' * 2_000_000),
               'gen-c-1': tuple(at_once + bytes([byte]) for at_once, byte in zip(
                   [head + b'\r\n\r\n' if slow == 'body' else b'HTTP/1.1 200 OK\r\nX-Slow: ', *[b''] * 400], body * 2))}
    with Provider(records=records.__getitem__) as provider, session(tmp_path, provider) as found:
        assert until(lambda: settles(found, 'a-1')[1:])[0]['usd'] == pytest.approx(0.21)
        assert [line['request'] for line in questions(found)][:2] == ['c-1', 'b-1']
        assert [len(settles(found, name)) for name in ('b-1', 'c-1')] == [1, 1]
    assert [line.split('gen-')[1][0] for line, _ in provider.asked] == ['c', 'b', 'a']


def test_a_correction_that_cannot_be_written_changes_no_total(tmp_path, monkeypatch):
    waits(monkeypatch, 0.0)
    with Provider(streamed(WORD, gid='gen-1'), held=True) as provider, session(tmp_path, provider) as found:
        walk_away(found, provider)
        until(lambda: provider.asked)
        total, append = found.run_total, found._append

        def full(item: dict) -> None:
            raise OSError('no space left')

        monkeypatch.setattr(found, '_append', full)
        provider.release.set()
        until(lambda: questions(found))
        monkeypatch.setattr(found, '_append', append)
        time.sleep(0.2)
        assert found.run_total == total and len(settles(found)) == 1


def test_what_the_session_left_open_as_it_ended_is_settled_before_the_stop(tmp_path, monkeypatch):
    """Its settlement comes a moment after the relay stopped taking connections."""
    with Provider(streamed(WORD, gid='gen-1')) as provider:
        found, down = relay(tmp_path, provider), threading.Event()
        settle, shutdown = found.settle, found.shutdown
        monkeypatch.setattr(found, 'shutdown', lambda: (shutdown(), down.set()))
        monkeypatch.setattr(found, 'settle', lambda *a, **k: (down.wait(LIMIT_S), time.sleep(0.1), settle(*a, **k)))
        walk_away(found, provider)
        found.stop()
        assert [line.get('generation') for line in settles(found)] == ['gen-1']


def test_a_request_after_the_stop_is_refused_and_writes_nothing(tmp_path):
    """On a connection opened before it, which the stop does not close."""
    with Provider() as provider:
        found = relay(tmp_path, provider)
        client = http.client.HTTPConnection('127.0.0.1', found.server_address[1], timeout=LIMIT_S)
        headers = {'Content-Type': 'application/json', 'Authorization': f'Bearer {found.capability}'}
        client.request('POST', relay_mod.ROUTE, json.dumps(SMALL), headers)
        first = client.getresponse()
        first.read()
        found.stop()
        before = ledger_items(found)
        client.request('POST', relay_mod.ROUTE, json.dumps(SMALL), headers)
        second = client.getresponse()
        assert (first.status, second.status, second.getheader('x-should-retry')) == (200, 503, 'false')
        client.close()
        unchanged(found, before)


def test_a_provider_that_does_not_answer_delays_neither_the_start_nor_the_session(tmp_path, monkeypatch):
    # The long wait is for a record that may not exist yet: the first question of a start has nothing to wait for.
    waits(monkeypatch, 60.0)
    when = earlier()
    write_ledger(tmp_path, *left('a-1', when))
    with Provider(held=True) as provider:
        began = time.monotonic()
        with session(tmp_path, provider) as found:
            assert send(found, SMALL)[0] == 200
            assert time.monotonic() - began < LIMIT_S
            until(lambda: provider.asked)
            assert len(settles(found, 'a-1')) == 1
            provider.release.set()
            assert until(lambda: settles(found, 'a-1')[1:])[0]['time'] == when.isoformat()


def test_a_provider_that_cannot_be_reached_at_the_start_changes_nothing(tmp_path, monkeypatch):
    waits(monkeypatch, 0.0)
    entries = left('a-1', earlier())
    write_ledger(tmp_path, *entries)
    with socket.create_server(('127.0.0.1', 0)) as listener:
        closed = SimpleNamespace(url=f'http://127.0.0.1:{listener.getsockname()[1]}')
    with session(tmp_path, closed) as found:
        (line,) = until(lambda: questions(found))
    assert line['request'] == 'a-1' and line['error'] and line['used'] is False
    assert ledger_items(found) == entries
