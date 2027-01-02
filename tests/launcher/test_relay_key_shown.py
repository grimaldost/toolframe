"""The provider's key in the provider's own errors: some answer a wrong key with the key, or with a piece of it."""

from __future__ import annotations

import json

import pytest

from tests.launcher import test_relay_call as relay_call
from tests.launcher.test_relay_stopped import whole
from toolframe.launcher import relay as relay_mod
from toolframe.launcher.result import Result

KEY = 'mk-' + '7d0f3c9ab25e41f6'  # made up, and with no word of a sentence in it, as a real one has none
START, END = KEY[:6], KEY[-4:]
SHOWN = {
    'whole': f'Incorrect API key provided: {KEY}.', 'quoted': f"the key '{KEY}' is not valid",
    'glued': f'key={KEY}&x=1', 'its-ends': f'Incorrect API key provided: {START}****{END}.',
    'its-ends-by-dots': f'the key {START}...{END} is over',
    'its-ends-by-one-sign': f'the key {START}…{END} is over', 'its-end': f'the key ending in ...{END}',
    'its-start': f'the key {START}*** is over', 'a-run-of-its-middle': f'near {KEY[5:15]}, no such one'}


def telling(text: str) -> bool:
    """Whether `text` still shows enough of the key to be told from another."""
    return any(KEY[i:i + 8] in text for i in range(len(KEY) - 7)) or f'...{END}' in text or f'***{END}' in text


@pytest.mark.parametrize('said', SHOWN.values(), ids=SHOWN)
@pytest.mark.parametrize('how', ['json', 'escaped', 'text', 'inside-a-200', 'in-a-stream'])
def test_an_error_that_shows_the_key_goes_on_without_it(tmp_path, said, how):
    error = {'error': {'message': said, 'code': 401, 'metadata': {'raw': [said]}}}
    raw = said.encode() if how == 'text' else json.dumps(error).encode()
    if how == 'escaped':
        raw = raw.replace(b'-', b'\\u002d')
    if how == 'in-a-stream':
        answer = whole(b'data: ' + raw + b'\n\n', ctype='text/event-stream')
    else:
        answer = whole(raw, '200 OK' if how == 'inside-a-200' else '401 Unauthorized')
    found = Result(tmp_path / 'r.json')
    found.wanted = relay_call.ASKED
    with relay_call.session(tmp_path, answer, notes=found) as (relay, _):
        relay.key = KEY
        body = {**relay_call.REQUEST, 'stream': how == 'in-a-stream'}
        passed = relay_call.send(relay, body)[2].decode()
        found.end(1)
        kept = [path.read_text(encoding='utf-8') for path in (found.path, relay.ledger, relay.log_path)]
    assert '[the key]' in passed
    assert ('[the key]' in json.loads(kept[0])['reason']) is (how != 'text')  # the message of an error that has one
    for text in (passed, json.dumps(json.loads(passed)) if passed.startswith('{') else passed, *kept):
        assert not telling(text), text


@pytest.mark.parametrize('said', [
    'No endpoints found for maker/small... try again', 'the limit of 1,000 requests is over',
    'see https://x.invalid/keys', '7d0f3c9', 'a ***hidden*** word', '...'])
def test_an_error_that_shows_no_key_goes_on_byte_for_byte(said):
    for raw in (json.dumps({'error': {'message': said}}, indent=1).encode(), said.encode()):
        assert relay_mod.error_without_key(raw, KEY) == raw
