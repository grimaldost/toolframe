"""What a request cost, as the relay counts it: the provider's own bill when the owner's provider key is used through
a router (BYOK), else the larger of the reported cost and the tokens at the policy's price; what the ledger and the
next request's ceiling then hold; the reservation, which does not change; and the spending of each UTC day.

Prices are (5, 20) USD per million prompt and completion tokens, so 80,000 prompt and 1,000 completion tokens are
0.42 USD at the policy's price. Loopback stubs and scratch folders only."""

from __future__ import annotations

import http.client
import http.server
import json
import math
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.launcher.test_relay import ledger_items, log, relay
from toolframe.launcher import relay as relay_mod
from toolframe.launcher.policy import Refused

PRICE = (5.0, 20.0)
TOKENS = {'prompt_tokens': 80_000, 'completion_tokens': 1_000}
AT_PRICE = 0.42
MISSING = object()
DEEP = b'[' * 200_000


def body_of(usage: object) -> bytes:
    """A provider's JSON answer with this `usage`. `json` writes NaN and Infinity, and reads them back."""
    return json.dumps({'id': 'gen-1', 'choices': [], 'usage': usage}).encode()


def byok(cost: object = 0.01, upstream: object = 0.03, **more) -> dict:
    """A `usage` paid with the owner's provider key; a field given as MISSING is left out."""
    details = {} if upstream is MISSING else {'upstream_inference_cost': upstream}
    usage = {'is_byok': True, 'cost': cost, 'cost_details': details, **more}
    return {key: value for key, value in usage.items() if value is not MISSING}


def settled(usage: object, price: tuple[float, float] = PRICE) -> float | None:
    return relay_mod.settled_cost(body_of(usage), price)


# ---- the owner's own provider key: the router's fee plus what the provider bills


def test_a_byok_answer_with_cached_tokens_costs_the_fee_plus_the_provider_s_bill():
    # As a router answers: most of the prompt was read from the provider's cache, so the tokens at the policy's price
    # (0.438 USD) are far above the bill.
    usage = {'prompt_tokens': 84_353, 'completion_tokens': 814, 'total_tokens': 85_167, 'cost': 0.0031, 'is_byok': True,
             'prompt_tokens_details': {'cached_tokens': 81_187, 'cache_write_tokens': 3_160, 'audio_tokens': 0},
             'cost_details': {'upstream_inference_cost': 0.0612, 'upstream_inference_prompt_cost': 0.045,
                              'upstream_inference_completions_cost': 0.0162},
             'completion_tokens_details': {'reasoning_tokens': 120}}
    assert settled(usage) == pytest.approx(0.0643)


@pytest.mark.parametrize('cost, upstream, want', [
    (0.01, 0.03, 0.04), (0.0, 0.03, 0.03), (0, 2, 2.0), (1, 2, 3.0), (3.0, 4.0, 7.0)],
    ids=['both', 'no-fee', 'integers-no-fee', 'integers', 'above-the-tokens-at-price'])
def test_a_byok_sum_is_the_answer_whatever_the_tokens_say(cost, upstream, want):
    for tokens in (TOKENS, {}, {'prompt_tokens': 'many'}):
        assert settled(byok(cost, upstream, **tokens)) == pytest.approx(want), tokens


INVALID = [MISSING, None, -0.01, -1, True, False, '0.03', math.nan, math.inf, -math.inf, [0.03], {'usd': 0.03}]
INVALID_IDS = ['missing', 'null', 'negative', 'negative-integer', 'true', 'false', 'text', 'nan', 'infinity',
               'minus-infinity', 'a-list', 'an-object']


@pytest.mark.parametrize('bad', INVALID, ids=INVALID_IDS)
def test_byok_without_a_valid_provider_bill_falls_back_to_the_larger_of_cost_and_tokens(bad):
    assert settled(byok(0.01, bad, **TOKENS)) == pytest.approx(AT_PRICE)
    assert settled(byok(0.5, bad, **TOKENS)) == pytest.approx(0.5)
    assert settled(byok(0.5, bad)) == pytest.approx(0.5)


@pytest.mark.parametrize('bad', INVALID, ids=INVALID_IDS)
def test_byok_without_a_valid_cost_falls_back_to_the_tokens_and_drops_the_provider_s_bill(bad):
    assert settled(byok(bad, 3.0, **TOKENS)) == pytest.approx(AT_PRICE)
    assert settled(byok(bad, 3.0)) is None


@pytest.mark.parametrize('details', [MISSING, None, [], [0.03], 0.03, '0.03', True, {}],
                         ids=['absent', 'null', 'an-empty-list', 'a-list', 'a-number', 'a-text', 'true', 'empty'])
def test_byok_with_cost_details_that_hold_no_bill_falls_back(details):
    usage = {'is_byok': True, 'cost': 0.01, **TOKENS, **({} if details is MISSING else {'cost_details': details})}
    assert settled(usage) == pytest.approx(AT_PRICE)


@pytest.mark.parametrize('flag', [False, MISSING, None, 0, 1, 1.0, 'true', 'True', [True], {'byok': True}],
                         ids=['false', 'absent', 'null', 'zero', 'one', 'one-point-zero', 'text', 'capital-text',
                              'a-list', 'an-object'])
def test_only_a_true_is_byok_makes_the_sum(flag):
    for cost, want in ((0.01, AT_PRICE), (0.5, 0.5)):
        usage = byok(cost, 3.0, **TOKENS)
        del usage['is_byok']
        if flag is not MISSING:
            usage['is_byok'] = flag
        assert settled(usage) == pytest.approx(want)


def test_without_byok_the_provider_s_bill_repeated_in_the_details_is_not_added():
    usage = {'cost': 0.02, 'cost_details': {'upstream_inference_cost': 0.02}}
    assert settled(usage) == pytest.approx(0.02)
    assert settled({**usage, 'is_byok': False}) == pytest.approx(0.02)
    assert settled({**usage, 'is_byok': False, 'cost_details': {'upstream_inference_cost': 9.0}}) == pytest.approx(0.02)
    assert settled({'cost_details': {'upstream_inference_cost': 0.02}}) is None


# ---- a sum of zero


@pytest.mark.parametrize('tokens, want', [
    (TOKENS, AT_PRICE), ({'prompt_tokens': 80_000}, 0.4), ({'completion_tokens': 1_000}, 0.02)],
    ids=['both', 'prompt-only', 'completion-only'])
def test_a_byok_sum_of_zero_with_tokens_counted_is_not_believed(tokens, want):
    assert settled(byok(0, 0, **tokens)) == pytest.approx(want)
    assert settled(byok(0.0, 0.0, **tokens)) == pytest.approx(want)


@pytest.mark.parametrize('tokens', [{}, {'prompt_tokens': 0, 'completion_tokens': 0}, {'prompt_tokens': '80000'}],
                         ids=['absent', 'zero', 'not-a-number'])
def test_a_byok_sum_of_zero_with_no_tokens_counted_is_zero_and_not_unknown(tokens):
    found = settled(byok(0, 0, **tokens))
    assert found is not None and found == 0.0


# ---- a provider's bill of zero beside a fee


@pytest.mark.parametrize('tokens, at_price', [
    (TOKENS, AT_PRICE), ({'prompt_tokens': 80_000}, 0.4), ({'completion_tokens': 1_000}, 0.02),
    ({'prompt_tokens': 80_000, 'completion_tokens': 'many'}, 0.4), ({'prompt_tokens': 0, 'completion_tokens': 1_000},
                                                                    0.02)],
    ids=['both', 'prompt-only', 'completion-only', 'one-count-not-usable', 'one-count-zero'])
def test_a_byok_bill_of_zero_with_tokens_counted_is_not_believed_whatever_the_fee(tokens, at_price):
    for bill in (0, 0.0):
        assert settled(byok(0.01, bill, **tokens)) == pytest.approx(at_price)
        assert settled(byok(0.5, bill, **tokens)) == pytest.approx(0.5)


@pytest.mark.parametrize('count', [MISSING, 0, 'many', -1, True, math.nan, math.inf, 10 ** 400],
                         ids=['absent', 'zero', 'text', 'negative', 'true', 'nan', 'infinity', 'no-float-holds-it'])
def test_a_byok_bill_of_zero_with_no_tokens_counted_leaves_the_fee(count):
    usage = byok(0.01, 0, prompt_tokens=count, completion_tokens=count)
    assert settled(usage) == pytest.approx(0.01)


# ---- without BYOK: as before, with amounts that are numbers only


@pytest.mark.parametrize('usage, want', [
    ({'cost': 0.5, **TOKENS}, 0.5), ({'cost': 0.01, **TOKENS}, AT_PRICE), (TOKENS, AT_PRICE), ({'cost': 0.25}, 0.25),
    ({'cost': 0}, 0.0), ({'total_tokens': 5}, None), ({}, None)],
    ids=['cost-larger', 'tokens-larger', 'tokens-only', 'cost-only', 'cost-zero', 'neither', 'empty'])
def test_without_byok_the_larger_of_the_cost_and_the_tokens_counts(usage, want):
    assert settled(usage) == (None if want is None else pytest.approx(want))


@pytest.mark.parametrize('bad', [math.nan, math.inf, -math.inf, -1, True, '5'],
                         ids=['nan', 'infinity', 'minus-infinity', 'negative', 'true', 'text'])
def test_an_amount_that_is_not_valid_counts_nowhere(bad):
    assert settled({'cost': bad, **TOKENS}) == pytest.approx(AT_PRICE)
    assert settled({'cost': bad}) is None
    assert settled({'prompt_tokens': bad, 'completion_tokens': 1_000}) == pytest.approx(0.02)
    assert settled({'prompt_tokens': 80_000, 'completion_tokens': bad}) == pytest.approx(0.4)
    assert settled({'cost': 0.01, 'prompt_tokens': bad, 'completion_tokens': bad}) == pytest.approx(0.01)
    assert settled({'prompt_tokens': bad, 'completion_tokens': bad}) is None


def test_a_number_json_reads_as_infinity_is_not_a_cost():
    raw = b'{"usage": {"cost": 1e999, "prompt_tokens": 80000, "completion_tokens": 1000}}'
    assert relay_mod.settled_cost(raw, PRICE) == pytest.approx(AT_PRICE)


@pytest.mark.parametrize('field', ['cost', 'upstream', 'prompt_tokens', 'completion_tokens'])
def test_an_integer_no_float_can_hold_neither_raises_nor_becomes_the_cost(field):
    # JSON integers have no limit; 10**400 is one, and float() raises on it.
    usage = byok(0.01, 0.03, **TOKENS)
    usage['is_byok'] = field == 'upstream'
    if field == 'upstream':
        usage['cost_details']['upstream_inference_cost'] = 10 ** 400
    else:
        usage[field] = 10 ** 400
    found = settled(usage)
    assert found is not None and math.isfinite(found) and found <= AT_PRICE + 1e-9


# ---- a JSON answer, a stream, and what is neither


def stream(*chunks: object, end: str = '\n\n') -> bytes:
    lines = [': waiting for the provider', *(f'data: {json.dumps(chunk)}' for chunk in chunks), 'data: [DONE]']
    return (end.join(lines) + end).encode()


TEXT = {'choices': [{'delta': {'content': 'a word'}, 'finish_reason': 'stop'}]}


@pytest.mark.parametrize('end', ['\n\n', '\r\n\r\n'], ids=['lf', 'crlf'])
def test_a_stream_s_last_chunk_with_a_usage_holds_the_cost(end):
    last = {'choices': [], 'usage': byok(0.01, 0.03, **TOKENS)}
    assert relay_mod.settled_cost(stream(TEXT, last, end=end), PRICE) == pytest.approx(0.04)


def test_a_stream_s_earlier_chunks_do_not_count_nor_mix_with_the_last():
    last = {'choices': [], 'usage': byok(0.01, 0.03, **TOKENS)}
    for early in (byok(5.0, 6.0), {'cost': 7.0, 'is_byok': False}, {'prompt_tokens': 10 ** 9}):
        assert relay_mod.settled_cost(stream({'usage': early}, TEXT, last), PRICE) == pytest.approx(0.04), early
    plain = {'choices': [], 'usage': {'cost': 0.01, **TOKENS}}
    assert relay_mod.settled_cost(stream({'usage': byok(5.0, 6.0)}, plain), PRICE) == pytest.approx(AT_PRICE)


def test_a_last_chunk_without_a_usage_leaves_the_one_before():
    chunk = {'choices': [], 'usage': byok(0.01, 0.03, **TOKENS)}
    assert relay_mod.settled_cost(stream(chunk, {**TEXT, 'usage': None}), PRICE) == pytest.approx(0.04)
    assert relay_mod.settled_cost(stream(chunk, TEXT), PRICE) == pytest.approx(0.04)


@pytest.mark.parametrize('raw', [
    b'', b'\xff\xfe\x00\x80', b'<html>502</html>', b'null', b'5', b'[]', b'"usage"', b'{"usage": null}',
    b'{"usage": []}', b'{"usage": "0.5"}', b'{"usage": 0.5}', b'{"usage": {}}', b'{"usage": {"cost": 0.5',
    b'data: {"usage": {"cost": 0.5', b'data: [DONE]\n\n', DEEP, b'data: ' + DEEP],
    ids=['empty', 'not-utf-8', 'html', 'null', 'a-number', 'a-list', 'a-text', 'usage-null', 'usage-a-list',
         'usage-a-text', 'usage-a-number', 'usage-empty', 'cut', 'stream-cut', 'stream-of-nothing', 'nested-deep',
         'stream-nested-deep'])
def test_an_answer_without_a_usage_to_read_has_no_cost_and_raises_nothing(raw):
    assert relay_mod.settled_cost(raw, PRICE) is None


def test_bytes_that_are_not_utf_8_beside_the_usage_do_not_hide_it():
    raw = b'{"choices": ["\xff\xfe"], "usage": {"cost": 0.25}}'
    assert relay_mod.settled_cost(raw, PRICE) == pytest.approx(0.25)


# ---- through the relay: the ledger, the run's total and the next request


class Provider(http.server.HTTPServer):
    """A loopback provider that answers every request with `answer`, and keeps each body's size as it received it."""

    def __init__(self, answer: bytes, ctype: str = 'application/json') -> None:
        super().__init__(('127.0.0.1', 0), ProviderHandler)
        self.answer = answer
        self.ctype = ctype
        self.sizes: list[int] = []

    @property
    def url(self) -> str:
        return f'http://127.0.0.1:{self.server_address[1]}'

    def __enter__(self) -> Provider:
        threading.Thread(target=self.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()
        return self

    def __exit__(self, *_) -> None:
        self.shutdown()
        self.server_close()


class ProviderHandler(http.server.BaseHTTPRequestHandler):
    server: Provider

    def log_message(self, *args) -> None:
        pass

    def do_POST(self) -> None:
        self.server.sizes.append(len(self.rfile.read(int(self.headers['Content-Length']))))
        self.send_response(200)
        self.send_header('Content-Type', self.server.ctype)
        self.send_header('Content-Length', str(len(self.server.answer)))
        self.end_headers()
        self.wfile.write(self.server.answer)


def send(found: relay_mod.Relay, body: dict) -> tuple[int, bytes]:
    """The status and the whole answer of one request through the relay, with the run's capability."""
    connection = http.client.HTTPConnection('127.0.0.1', found.server_address[1], timeout=60)
    connection.request('POST', relay_mod.ROUTE, body=json.dumps(body).encode(), headers={
        'Content-Type': 'application/json', 'Authorization': f'Bearer {found.capability}'})
    answer = connection.getresponse()
    data = answer.read()
    connection.close()
    return answer.status, data


PRICES = {'stub-model': PRICE}
REQUEST = {'model': 'stub-model', 'messages': []}
BILL = {'choices': [], 'usage': byok(0.001, 0.009, **TOKENS)}


@pytest.mark.parametrize('raw, ctype', [
    (json.dumps(BILL).encode(), 'application/json'), (stream(TEXT, BILL), 'text/event-stream')],
    ids=['json', 'stream'])
def test_the_ledger_and_the_run_hold_the_real_cost_after_a_byok_answer(tmp_path, raw, ctype):
    with Provider(raw, ctype) as provider:
        found = relay(tmp_path, provider, prices=PRICES)
        try:
            assert send(found, REQUEST) == (200, raw)
            run_total = found.run_total
        finally:
            found.stop()
    assert [(item['kind'], item['usd']) for item in ledger_items(found)][1:] == [('settle', pytest.approx(0.01))]
    assert run_total == pytest.approx(0.01)
    assert log(found)[-1]['settled_from'] == 'usage'


def test_the_next_request_is_judged_against_the_real_cost(tmp_path):
    # Each request reserves 0.02 USD of output and under 0.001 of input, and really costs 0.01: under 0.055 USD a run,
    # the fifth is the first that does not fit. At the tokens' price (0.42 each) the second would not.
    with Provider(json.dumps(BILL).encode()) as provider:
        found = relay(tmp_path, provider, prices=PRICES, run=0.055)
        try:
            codes = [send(found, REQUEST)[0] for _ in range(5)]
        finally:
            found.stop()
    assert codes == [200, 200, 200, 200, 402]
    assert log(found)[-1]['decision'] == 'refused-run-ceiling'


@pytest.mark.parametrize('usage', [None, {'is_byok': True, 'cost': math.inf},
                                   byok(math.nan, math.inf, prompt_tokens=math.inf)],
                         ids=['no-usage', 'infinity', 'no-finite-number'])
def test_an_answer_whose_cost_is_unknown_is_settled_at_its_reservation(tmp_path, usage):
    with Provider(body_of(usage)) as provider:
        found = relay(tmp_path, provider, prices=PRICES)
        try:
            assert send(found, REQUEST)[0] == 200
        finally:
            found.stop()
    reserved, paid = ledger_items(found)
    assert paid['kind'] == 'settle' and paid['usd'] == reserved['usd']
    assert log(found)[-1]['settled_from'] == 'reservation'


# ---- the reservation is unchanged


def test_the_reservation_is_every_forwarded_byte_as_a_prompt_token_plus_the_capped_output(tmp_path):
    body = {**REQUEST, 'messages': [{'role': 'user', 'content': 'x' * 50_000}]}
    with Provider(json.dumps(BILL).encode()) as provider:
        found = relay(tmp_path, provider, prices=PRICES, cap=32_000)
        try:
            assert send(found, body)[0] == 200
            assert send(found, {**body, 'max_tokens': 100})[0] == 200
        finally:
            found.stop()
    reserved = [item['usd'] for item in ledger_items(found) if item['kind'] == 'reserve']
    first, second = provider.sizes
    assert first > 50_000
    assert reserved == [pytest.approx(first * 5.0 / 1e6 + 0.64), pytest.approx(second * 5.0 / 1e6 + 0.002)]


# ---- the spending of each UTC day, from ledgers with fixed times


def entry(kind: str, request: str, time: str, usd: float) -> dict:
    return {'kind': kind, 'request': request, 'time': f'{time}+00:00', 'usd': usd}


def ledger(tmp_path: Path, *entries: dict) -> Path:
    path = tmp_path / 'ledger.ndjson'
    path.write_text(''.join(json.dumps(item) + '\n' for item in entries), encoding='utf-8')
    return path


def test_a_settled_request_counts_at_its_settlement_and_an_unsettled_one_at_its_reservation(tmp_path):
    settled_one = [entry('reserve', 'a-1', '2027-01-04T10:00:00', 0.9),
                   entry('settle', 'a-1', '2027-01-04T10:01:00', 0.1)]
    unsettled = [entry('reserve', 'a-2', '2027-01-04T10:02:00', 0.7)]
    for entries, want in ((settled_one, (0.1, 0)), (unsettled, (0.7, 1)), (settled_one + unsettled, (0.8, 1)),
                          (settled_one + unsettled + [entry('reserve', 'b-1', '2027-01-04T11:00:00', 0.2)], (1.0, 2))):
        found = relay_mod.spend_by_day(ledger(tmp_path, *entries))
        assert found == {'2027-01-04': (pytest.approx(want[0]), want[1])}


def test_the_days_come_oldest_first_each_with_its_own_numbers(tmp_path):
    # The first request of the ledger is settled on the later day, so the order of the lines is not the order of days.
    path = ledger(tmp_path, entry('reserve', 'a-1', '2027-01-04T23:58:00', 0.9),
                  entry('reserve', 'a-2', '2027-01-04T23:59:00', 0.4),
                  entry('settle', 'a-1', '2027-01-05T00:01:00', 0.1),
                  entry('reserve', 'a-3', '2027-02-01T08:00:00', 0.5),
                  entry('settle', 'a-3', '2027-02-01T08:01:00', 0.3))
    assert list(relay_mod.spend_by_day(path).items()) == [
        ('2027-01-04', (pytest.approx(0.4), 1)), ('2027-01-05', (pytest.approx(0.1), 0)),
        ('2027-02-01', (pytest.approx(0.3), 0))]


def test_a_request_reserved_on_one_day_and_settled_on_the_next_counts_once_on_the_settlement_s_day(tmp_path):
    path = ledger(tmp_path, entry('reserve', 'a-1', '2027-01-31T23:59:59', 0.9),
                  entry('settle', 'a-1', '2027-02-01T00:00:01', 0.1))
    found = relay_mod.spend_by_day(path)
    assert found.pop('2027-02-01') == (pytest.approx(0.1), 0)
    # The reservation's day has nothing left to count, whether or not it is named.
    assert found in ({}, {'2027-01-31': (0.0, 0)})


def test_a_ledger_that_does_not_exist_or_is_empty_has_no_day(tmp_path):
    missing = tmp_path / 'no-state' / 'ledger.ndjson'
    assert relay_mod.spend_by_day(missing) == {}
    assert not missing.parent.exists()
    assert relay_mod.spend_by_day(ledger(tmp_path)) == {}


@pytest.mark.parametrize('line', [b'not json', b'[]', b'{"kind": "settle", "request": "a-1", "usd": 0.1}',
                                  b'{"kind": "other", "request": "a", "time": "2027-01-04T10:00:00+00:00", "usd": 1}',
                                  b'{"kind": "settle", "request": "a", "time": "2027-01-04T10:00:00+00:00", "usd": ""}',
                                  b'\xff\xfe'],
                         ids=['not-json', 'a-list', 'no-time', 'another-kind', 'usd-a-text', 'not-utf-8'])
def test_a_ledger_with_a_bad_line_is_refused(tmp_path, line):
    path = ledger(tmp_path, entry('settle', 'a-0', '2027-01-04T10:00:00', 0.1))
    path.write_bytes(path.read_bytes() + line + b'\n')
    spend_by_day = relay_mod.spend_by_day
    with pytest.raises(Refused, match='ledger'):
        spend_by_day(path)


def test_a_ledger_that_cannot_be_read_is_refused(tmp_path):
    path = tmp_path / 'ledger.ndjson'
    path.mkdir()
    spend_by_day = relay_mod.spend_by_day
    with pytest.raises(Refused, match='cannot be read'):
        spend_by_day(path)


def test_each_day_and_month_agree_with_the_totals_the_ceilings_are_judged_by(tmp_path):
    path = ledger(
        tmp_path, entry('reserve', 'a-1', '2027-01-30T10:00:00', 0.9),
        entry('settle', 'a-1', '2027-01-30T10:01:00', 0.11),
        entry('reserve', 'a-2', '2027-01-30T23:59:00', 0.8), entry('reserve', 'b-1', '2027-01-31T09:00:00', 0.7),
        entry('settle', 'b-1', '2027-02-01T00:00:10', 0.05), entry('reserve', 'b-2', '2027-02-01T00:01:00', 0.6),
        entry('settle', 'c-1', '2027-02-01T12:00:00', 0.33), entry('reserve', 'c-2', '2027-01-30T23:59:59', 0.21))
    found = relay_mod.spend_by_day(path)
    assert {'2027-01-30', '2027-02-01'} <= set(found)
    for day, (spent, _) in found.items():
        now = datetime.fromisoformat(f'{day}T12:00:00').replace(tzinfo=UTC)
        today, month = relay_mod.totals(path, now)
        assert spent == pytest.approx(today), day
        assert sum(usd for name, (usd, _) in found.items() if name[:7] == day[:7]) == pytest.approx(month), day
    assert found['2027-01-30'] == (pytest.approx(1.12), 2) and found['2027-02-01'] == (pytest.approx(0.98), 1)
