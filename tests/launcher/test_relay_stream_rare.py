"""Answers a provider seldom sends, each of which opencode would ask for again, or the ledger would count at less than
it cost, were they passed on or settled as the common ones. The provider, its words and the helpers are those of
`test_relay_stream`."""

from __future__ import annotations

import http.client
import json
import socket
import time
from types import SimpleNamespace

import pytest

from tests.launcher.test_relay_cost import REQUEST, send
from tests.launcher.test_relay_stream import (BILL, COST, DONE, END, FINISH, GOOD, HEAD, HOLD, RESERVED, SEEN, TEXT,
                                              Scripted, ask, assert_settled, books, chunk, connect, event, failure,
                                              head, request, serving, settlements, whole)
from toolframe.launcher import relay as relay_mod
from toolframe.launcher import stream


def said(raw: bytes) -> dict:
    """The error a client reads in the last event of a stream before `[DONE]`."""
    last = raw.split(b'\n\n')[-3]
    return json.loads(last.removeprefix(b'data: '))['error']


@pytest.mark.parametrize('reason', ['stop', 'end', 'length', 'content_filter', 'function_call', 'tool_calls'])
def test_each_finish_opencode_knows_is_a_good_end(tmp_path, reason):
    call = event({'tool_calls': [{'index': 0, 'id': 'c1', 'function': {'name': 'read', 'arguments': '{}'}}]})
    good = call + event({}, reason) + BILL + DONE
    with Scripted([HEAD, chunk(good), END]) as provider, serving(tmp_path, provider) as found:
        assert ask(found).read() == good
        assert_settled(found, COST, 'forwarded')


SECOND = b'data: {"choices": [{"index": 0, "delta": {"content": "a"}}, {"index": 1, "finish_reason": "stop"}]}\n\n'


@pytest.mark.parametrize('end', [event({}, 'network_error'), event({}, 'eos'), event({}, ''), SECOND],
                         ids=['network-error', 'unknown', 'empty', 'only-in-the-second-choice'])
def test_a_finish_opencode_does_not_know_is_a_bad_end(tmp_path, end):
    with Scripted([HEAD, chunk(TEXT + end + DONE), END]) as provider, serving(tmp_path, provider) as found:
        error = said(ask(found).read())
        assert error['code'] == 400 and error['type'] == 'invalid_request_error'
        assert_settled(found, None, 'stream-failed')


ERROR = {'error': {'code': 500, 'message': 'm'}}
NOT_A_STREAM = {
    'an-error-with-a-usage': (json.dumps({**ERROR, 'usage': {'cost': COST}}).encode(), 500, COST),
    'an-error-in-a-choice': (json.dumps({'choices': [{'finish_reason': 'error', 'message': {}}]}).encode(), 502, None),
    'an-error-as-text': (b'{"error": "overloaded"}', 502, None),
    'an-error-with-a-control-character': (b'{"error": {"code": 500, "message": "a\x01b"}}', 500, None),
    'an-error-that-is-not-utf-8': (b'{"error": {"code": 500, "message": "\xff"}}', 500, None),
    'a-refusal-after-text': (json.dumps({'error': {'code': 429}, 'choices': [{'message': {'content': 'a'}}]}).encode(),
                             429, None),
    'a-whole-completion': (json.dumps({'choices': [{'message': {'content': 'a'}, 'finish_reason': 'stop'}],
                                       'usage': {'cost': COST}}).encode(), 502, COST),
    'a-page': (b'<html>hello</html>', 502, None),
    'an-event-stream-under-another-name': (TEXT + FINISH + BILL + DONE, 502, COST),
    'nothing': (b'', 502, None),
    'an-error-after-text-that-counts-nothing': (json.dumps({
        **ERROR, 'choices': [{'message': {'content': 'a'}}], 'usage': {'prompt_tokens': 0}}).encode(), 500, None),
}


@pytest.mark.parametrize('name', NOT_A_STREAM)
def test_a_whole_answer_to_a_request_for_a_stream_is_an_error_that_is_not_repeated(tmp_path, name):
    raw, status, cost = NOT_A_STREAM[name]
    with Scripted([whole(raw)]) as provider, serving(tmp_path, provider) as found:
        answer = ask(found)
        assert (answer.status, answer.getheader('x-should-retry')) == (status, 'false')
        answer.read()
        assert_settled(found, cost, None)


def test_an_empty_200_is_no_answer_to_any_request(tmp_path):
    with Scripted([whole(b'\n')]) as provider, serving(tmp_path, provider) as found:
        assert send(found, REQUEST)[0] == 502
        assert_settled(found, None, None)


def test_a_refusal_in_a_whole_answer_costs_nothing_and_may_be_repeated(tmp_path):
    with Scripted([whole(b'{"error": {"code": 429}}')]) as provider, serving(tmp_path, provider) as found:
        answer = ask(found)
        assert (answer.status, answer.getheader('x-should-retry')) == (429, None)
        answer.read()
        assert_settled(found, 0.0, None, 'refusal')


ZERO = b'data: {"choices": [], "usage": {"cost": 0, "prompt_tokens": 0, "completion_tokens": 0}}\n\n'
PARTIAL = event({'content': 'a'}, usage={'cost': 0.0001, 'prompt_tokens': 20, 'completion_tokens': 1})


@pytest.mark.parametrize('count', [ZERO, PARTIAL], ids=['zero', 'so-far'])
@pytest.mark.parametrize('leaves', [True, False], ids=['client-leaves', 'cut'])
def test_a_count_that_came_before_the_end_is_not_the_cost_of_an_answer_that_had_none(tmp_path, count, leaves):
    with Scripted([HEAD, chunk(count + TEXT), *([HOLD] if leaves else [])]) as provider, \
            serving(tmp_path, provider) as found:
        client = connect(found)
        request(found, client)
        answer = client.getresponse()
        answer.read(len(count + TEXT))
        if leaves:
            answer.close()
            client.close()
        assert_settled(found, None, 'client-left' if leaves else 'stream-failed')


BAD_FINISH = failure(502, usage={'prompt_tokens': 0, 'completion_tokens': 0})
NO_TOTAL = {
    'zero-with-an-error': (TEXT + BAD_FINISH, 'stream-failed'),
    'zero-after-the-finish': (TEXT + FINISH + ZERO, 'forwarded'),
    'zero-before-it': (ZERO + TEXT + FINISH, 'forwarded'), 'so-far-before-it': (PARTIAL + TEXT + FINISH, 'forwarded'),
}


@pytest.mark.parametrize('name', NO_TOTAL)
def test_a_count_that_says_nothing_of_the_whole_answer_is_not_its_cost(tmp_path, name):
    events, decision = NO_TOTAL[name]
    with Scripted([HEAD, chunk(events + DONE), END]) as provider, serving(tmp_path, provider) as found:
        ask(found).read()
        assert_settled(found, None, decision)


def test_a_count_of_nothing_after_the_real_one_does_not_replace_it(tmp_path):
    with Scripted([HEAD, chunk(TEXT + FINISH + BILL + ZERO + DONE), END]) as provider, \
            serving(tmp_path, provider) as found:
        ask(found).read()
        assert_settled(found, COST, 'forwarded')


REFUSED = {'error': {'code': 429, 'message': 'm'}}
BILLED_REFUSALS = {
    'text-in-the-same-event': (event({'content': 'a'}, **REFUSED), None),
    'text-as-a-message': (b'data: {"choices": [{"message": {"content": "a"}}]}\n\n' + failure(429), None),
    'a-usage-after-it': (failure(429) + BILL, COST),
    'after-data-that-is-not-json': (b'data: {"id": 1\n\n' + failure(429), None),
}


@pytest.mark.parametrize('name', BILLED_REFUSALS)
def test_a_refusal_after_something_was_generated_or_billed_is_not_free(tmp_path, name):
    events, cost = BILLED_REFUSALS[name]
    with Scripted([HEAD, chunk(events), END]) as provider, serving(tmp_path, provider) as found:
        assert said(ask(found).read())['code'] == 400
        assert_settled(found, cost, 'stream-failed')


def test_a_cost_read_together_with_a_refusal_is_seen_when_the_provider_closed_its_connection(tmp_path):
    events = failure(429) + BILL + DONE
    answer = head(f'Content-Length: {len(events)}', 'Connection: close') + events
    with Scripted([answer]) as provider, serving(tmp_path, provider) as found:
        ask(found).read()
        assert_settled(found, COST, 'stream-failed')


def test_a_provider_that_drips_after_an_error_does_not_hold_the_client(tmp_path, monkeypatch):
    monkeypatch.setattr(relay_mod, 'TAIL_S', 0.5)
    drip = [step for _ in range(40) for step in (chunk(b':'), 0.25)]
    with Scripted([HEAD, chunk(TEXT + failure(500)), *drip, END]) as provider, serving(tmp_path, provider) as found:
        began = time.monotonic()
        assert said(ask(found).read())['code'] == 400
        assert time.monotonic() - began < 8  # the drip lasts ten


@pytest.mark.parametrize('later, decision', [('eos', 'forwarded'), ('network_error', 'stream-failed')])
def test_the_first_known_finish_stands_unless_an_error_follows(tmp_path, later, decision):
    with Scripted([HEAD, chunk(TEXT + FINISH + event({}, later) + BILL + DONE), END]) as provider, \
            serving(tmp_path, provider) as found:
        ask(found).read()
        assert_settled(found, COST, decision)


@pytest.mark.parametrize('good', [TEXT, TEXT + FINISH], ids=['unfinished', 'finished'])
def test_an_error_as_text_ends_the_answer(tmp_path, good):
    with Scripted([HEAD, chunk(good + b'data: {"error": "overloaded"}\n\n'), END]) as provider, \
            serving(tmp_path, provider) as found:
        assert said(ask(found).read())['code'] == 400
        assert_settled(found, None, 'stream-failed')


@pytest.mark.parametrize('end', [b'data: {"choices": [{"index": 0,\ndata:  "delta": {}, "finish_reason": "stop"}]}\n\n',
                                 event({'content': 'a\x01b'}, 'stop').replace(b'\\u0001', b'\x01')],
                         ids=['two-data-lines', 'a-raw-control-character'])
def test_an_end_written_in_an_unusual_way_is_an_end(tmp_path, end):
    good = TEXT + end + BILL + DONE
    with Scripted([HEAD, chunk(good), END]) as provider, serving(tmp_path, provider) as found:
        assert ask(found).read() == good
        assert_settled(found, COST, 'forwarded')


def test_a_last_event_without_its_blank_line_is_an_event(tmp_path):
    with Scripted([HEAD, chunk(TEXT + FINISH + BILL.rstrip(b'\n')), END]) as provider, \
            serving(tmp_path, provider) as found:
        assert ask(found).read() == TEXT + FINISH + BILL + DONE
        assert_settled(found, COST, 'forwarded')


def test_a_client_of_http_1_0_gets_no_chunked_body(tmp_path):
    with Scripted(GOOD) as provider, serving(tmp_path, provider) as found:
        body = json.dumps({'model': 'stub-model', 'messages': [], 'stream': True}).encode()
        with socket.create_connection(('127.0.0.1', found.server_address[1]), timeout=20) as client:
            client.sendall(f'POST {relay_mod.ROUTE} HTTP/1.0\r\nAuthorization: Bearer {found.capability}\r\n'
                           f'Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n'.encode() + body)
            got = b''
            while piece := client.recv(65536):
                got += piece
        headers, _, rest = got.partition(b'\r\n\r\n')
        assert b'chunked' not in headers.lower() and rest == TEXT + FINISH + BILL + DONE
        assert_settled(found, COST, 'forwarded')


def test_bytes_the_client_sends_early_are_not_its_leaving(tmp_path):
    """A client may write its next request before the answer to the first one ended."""
    with Scripted([HEAD, chunk(TEXT), SEEN, chunk(FINISH + BILL + DONE), END], GOOD) as provider, \
            serving(tmp_path, provider) as found:
        client = connect(found)
        request(found, client)
        answer = client.getresponse()
        assert answer.read(len(TEXT)) == TEXT
        client.sock.sendall(b'GET /early HTTP/1.1\r\nHost: x\r\n\r\n')
        time.sleep(3 * stream.WATCH_S)
        assert not settlements(found)
        provider.seen.set()
        assert answer.read() == FINISH + BILL + DONE
        assert settlements(found)[0]['usd'] == pytest.approx(COST)


def test_a_client_that_leaves_while_its_request_is_sent_is_counted_at_the_reservation(tmp_path):
    """The provider reads nothing, so a large request stays half sent."""
    with socket.create_server(('127.0.0.1', 0)) as listener:
        provider = SimpleNamespace(url=f'http://127.0.0.1:{listener.getsockname()[1]}')
        with serving(tmp_path, provider) as found:
            client = http.client.HTTPConnection('127.0.0.1', found.server_address[1], timeout=20)
            body = {'model': 'stub-model', 'stream': True, 'messages': [{'role': 'user', 'content': 'x' * 20_000_000}]}
            client.request('POST', relay_mod.ROUTE, body=json.dumps(body), headers={
                'Content-Type': 'application/json', 'Authorization': f'Bearer {found.capability}'})
            held, _ = listener.accept()
            client.close()
            settled, line = books(found)
            held.close()
    assert settled['usd'] == pytest.approx(RESERVED) and settled['estimate'] and line['decision'] == 'client-left'


def test_a_very_large_event_costs_time_in_proportion_to_its_size(tmp_path):
    """Its blank line is not looked for again in what was already read: 4 MB took minutes that way."""
    good = event({'content': 'x' * 4_000_000}) + FINISH + BILL + DONE
    with Scripted([HEAD, chunk(good), END]) as provider, serving(tmp_path, provider) as found:
        assert ask(found).read() == good
        assert_settled(found, COST, 'forwarded')
