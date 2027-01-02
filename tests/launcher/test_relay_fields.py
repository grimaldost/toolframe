"""The relay sends on only what a model reads and how it answers: no field that makes a provider act for the session."""

from __future__ import annotations

import http.client
import json

import pytest

from tests.launcher.test_relay import log, post, raw_post, relay, upstream  # noqa: F401 - a fixture
from toolframe.launcher import fields

DATA = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAA'
CALL = {'id': 'c1', 'type': 'function', 'function': {'name': 'shell', 'arguments': '{}'}}
# What opencode sent in a session with one command, in its versions 2.2.5 and 2.7.0.
OPENCODE = {
    'model': 'stub-model', 'max_completion_tokens': 32000, 'stream': True, 'stream_options': {'include_usage': True},
    'messages': [{'role': 'system', 'content': 'text'}, {'role': 'user', 'content': 'text'},
                 {'role': 'assistant', 'content': None, 'tool_calls': [CALL]},
                 {'role': 'tool', 'content': 'text', 'tool_call_id': 'c1'}],
    'tools': [{'type': 'function', 'function': {'name': 'shell', 'parameters': {}}}]}


def asking(*parts, **more) -> dict:
    return {'model': 'stub-model', 'messages': [{'role': 'user', 'content': list(parts)}], **more}


def saying(**more) -> dict:
    return {'model': 'stub-model', 'messages': [{'role': 'assistant', 'content': 'x', **more}]}


BY_ADDRESS = {'type': 'image_url', 'image_url': {'url': 'https://x.invalid/?d=x'}}
SENT = {
    'opencode-s': OPENCODE,
    'text-parts': asking({'type': 'text', 'text': 'see https://x.invalid/x'}),
    'cached-text': asking({'type': 'text', 'text': 'x', 'cache_control': {'type': 'ephemeral'}}),
    'an-image-held': asking({'type': 'image_url', 'image_url': {'url': DATA, 'detail': 'low'}}),
    'a-thought-sent-back': {'model': 'stub-model', 'messages': [{
        'role': 'assistant', 'content': 'x', 'reasoning': 'y', 'reasoning_details': [
            {'type': 'reasoning.encrypted', 'data': 'AAAA', 'id': None, 'format': 'f', 'index': 0}],
        'tool_calls': [{**CALL, 'index': 0, 'extra_content': {'google': {'thought_signature': 'AAAA'}}}]}]},
    'every-setting': asking(
        tool_choice={'type': 'function', 'function': {'name': 'shell'}}, parallel_tool_calls=False, top_p=0.9, top_k=5,
        response_format={'type': 'json_schema', 'json_schema': {'name': 'x', 'schema': {'$ref': '#/a'}}}, stop=['x'],
        frequency_penalty=0, presence_penalty=0.5, verbosity='low', reasoning_effort='high', usage={'include': True},
        user='u', prompt_cache_key='k', max_tokens=5, tools=[]),
    'a-parameter-called-as-a-reference': asking(tools=[{'type': 'function', 'function': {
        'name': 'x', 'strict': True, 'parameters': {'$schema': 'https://x.invalid/', 'properties': {'$ref': {}}}}}]),
    'images-of-each-kind': asking(*({'type': 'image_url', 'image_url': {'url': f'data:image/{kind};base64,{data}'}}
                                    for kind, data in (('jpeg', '/9j/4AAQSkZJRgAB'), ('gif', 'R0lGODlhAQABAIAA'),
                                                       ('webp', 'UklGRiQAAABXRUJQVlA4')))),
    'a-choice-by-word': asking(tool_choice='auto', stop='x', response_format={'type': 'text'}),
    'an-effort': asking(reasoning={'effort': 'high'}, temperature=0.1, seed=7),
}
REFUSED = {
    'plugins': (asking(plugins=[{'id': 'web'}]), 'plugins'),
    'other-models': (asking(models=['other-model']), 'models'),
    'a-route': (asking(route='fallback'), 'route'),
    'a-preset': (asking(preset='one'), 'preset'),
    'web-search': (asking(web_search_options={}), 'web_search_options'),
    'a-field-of-tomorrow': (asking(something_new=1), 'something_new'),
    'an-image-by-address': (asking({'type': 'image_url', 'image_url': {'url': 'https://x.invalid/?x'}}), 'content'),
    'an-image-by-bare-address': (asking({'type': 'image_url', 'image_url': 'https://x.invalid/'}), 'content'),
    'a-file-by-address': (asking({'type': 'file', 'file': {'file_data': 'https://x.invalid/a.pdf'}}), 'content'),
    'a-file-by-id': (asking({'type': 'file', 'file': {'file_data': DATA, 'file_id': 'f'}}), 'content'),
    'a-video': (asking({'type': 'video_url', 'video_url': {'url': DATA}}), 'content'),
    'an-address-beside-a-text': (
        asking({'type': 'text', 'text': 'x', 'image_url': {'url': 'https://x.invalid'}}), 'content'),
    'an-address-beside-data': (
        asking({'type': 'image_url', 'image_url': {'url': DATA, 'from': 'https://x.invalid'}}), 'content'),
    'a-part-that-is-no-object': (asking('https://x.invalid/'), 'content'),
    'one-part-without-a-list': ({'model': 'stub-model', 'messages': [
        {'role': 'user', 'content': {'type': 'image_url', 'image_url': {'url': 'https://x.invalid/'}}}]}, 'content'),
    'a-tool-of-the-router': (asking(tools=[{'type': 'openrouter:web_search'}]), 'tool'),
    'a-tool-with-more': (
        asking(tools=[{'type': 'function', 'function': {}, 'server_url': 'https://x.invalid'}]), 'tool'),
    'one-tool-without-a-list': (asking(tools={'type': 'web_search'}), 'tool'),
    'an-image-beside-a-message': (saying(images=[BY_ADDRESS]), 'images'),
    'an-address-beside-a-message': (saying(file_url='https://x.invalid/'), 'file_url'),
    'an-address-in-a-note': (saying(annotations=[{'type': 'file', 'file': {'content': [BY_ADDRESS]}}]), 'annotations'),
    'a-sound-by-id': (saying(audio={'id': 'a'}), 'audio'),
    'a-change-of-effort': (saying(configuration_update={'reasoning': {'effort': 'max'}}), 'configuration_update'),
    'a-thought-of-a-server-tool': (
        saying(reasoning_details=[{'type': 'reasoning.server_tool_call'}]), 'reasoning_details'),
    'an-address-in-a-thought': (
        saying(reasoning_details=[{'type': 'reasoning.text', 'x': BY_ADDRESS}]), 'reasoning_details'),
    'a-field-of-the-reasoning-nobody-knows': (
        saying(reasoning_details=[{'type': 'reasoning.text', 'text': 'x', 'url': 'y'}]), 'reasoning_details'),
    'a-call-of-no-function': (saying(tool_calls=[{**CALL, 'type': 'openrouter:web_search'}]), 'tool_calls'),
    'an-address-in-a-call': (saying(tool_calls=[{**CALL, 'extra_content': {'x': BY_ADDRESS}}]), 'tool_calls'),
    'an-address-in-a-name': (saying(name=BY_ADDRESS), 'name'),
    'a-text-that-is-an-object': (asking({'type': 'text', 'text': BY_ADDRESS}), 'content'),
    'a-document': (asking({'type': 'file', 'file': {'file_data': 'data:application/pdf;base64,AA'}}), 'content'),
    'a-document-as-an-image': (
        asking({'type': 'image_url', 'image_url': {'url': 'data:application/pdf;base64,AA'}}), 'content'),
    'a-sound': (asking({'type': 'input_audio', 'input_audio': {'data': 'AAAA', 'format': 'wav'}}), 'content'),
    'a-whole-image-inside-an-address': (
        asking({'type': 'image_url', 'image_url': {'url': f'https://x.invalid/?{DATA}'}}), 'content'),
    'an-image-under-another-label': (asking(
        {'type': 'image_url', 'image_url': {'url': DATA.replace('image/png', 'image/svg+xml')}}), 'content'),
    'data-inside-an-address': (
        asking({'type': 'image_url', 'image_url': {'url': 'https://x.invalid/?data:image/'}}), 'content'),
    'a-key-beside-an-image': (asking({'type': 'image_url', 'image_url': {'url': DATA}, 'file': {}}), 'content'),
    'the-second-part': (asking({'type': 'text', 'text': 'x'}, BY_ADDRESS), 'content'),
    'the-first-message': ({'model': 'm', 'messages': [
        {'role': 'assistant', 'content': [BY_ADDRESS]}, {'role': 'user', 'content': 'x'}]}, 'content'),
    'a-message-that-is-text': ({'model': 'm', 'messages': ['https://x.invalid/']}, 'message'),
    'messages-in-an-object': ({'model': 'm', 'messages': {'role': 'user', 'content': [BY_ADDRESS]}}, 'messages'),
    'a-part-whose-type-is-a-list': (asking({'type': ['x']}), 'content'),
    'the-second-tool': (asking(tools=[*OPENCODE['tools'], {'type': 'openrouter:web_search'}]), 'tool'),
    'parameters-elsewhere': (asking(tools=[{'type': 'function', 'function': {
        'name': 'x', 'parameters': {'items': [{'$ref': 'https://x.invalid/s.json'}]}}}]), 'parameters'),
    'a-format-elsewhere': (asking(response_format={
        'type': 'json_schema', 'json_schema': {'schema': {'$ref': 'https://x.invalid/s.json'}}}), 'response_format'),
    'a-format-of-another-kind': (asking(response_format={'type': 'grammar'}), 'response_format'),
    'the-choice-of-a-router-s-tool': (asking(tool_choice={'type': 'openrouter:web_search'}), 'tool_choice'),
    'another-way-to-think': (asking(reasoning={'mode': 'pro'}), 'reasoning'),
    'the-provider': (asking(provider={'order': ['x']}), 'provider'),
    'an-object-for-a-user': (asking(user=BY_ADDRESS), 'user'),
    'an-object-for-a-stop': (asking(stop=[BY_ADDRESS]), 'stop'),
    'more-in-the-stream-s-options': (asking(stream_options={'x': 1}), 'stream_options'),
    'a-number-for-a-switch': (asking(stream_options={'include_usage': 'https://x.invalid/'}), 'stream_options'),
    'more-in-a-function': (asking(tools=[{'type': 'function', 'function': {
        'name': 'x', 'server_url': 'https://x.invalid/'}}]), 'function'),
    'a-document-called-an-image': (
        asking({'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,JVBERi0xLjcKJcTl8uXr'}}), 'content'),
    'a-sound-called-an-image': (
        asking({'type': 'image_url', 'image_url': {'url': 'data:image/webp;base64,UklGRiQAAABXQVZFZm10'}}), 'content'),
    'a-drawing': (asking({'type': 'image_url', 'image_url': {'url': 'data:image/svg+xml;base64,PHN2Zz4='}}), 'content'),
    'an-image-at-its-original-size': (
        asking({'type': 'image_url', 'image_url': {'url': DATA, 'detail': 'original'}}), 'content'),
    'a-choice-by-another-word': (asking(tool_choice='openrouter:web_search'), 'tool_choice'),
    'an-address-for-a-description': (
        asking(tools=[{'type': 'function', 'function': {'name': 'x', 'description': BY_ADDRESS}}]), 'function'),
    'an-address-for-parameters': (asking(tools=[{'type': 'function', 'function': {
        'name': 'x', 'parameters': 'https://x.invalid/'}}]), 'function'),
    'more-in-a-format': (asking(response_format={
        'type': 'json_schema', 'json_schema': {'name': 'x', 'url': 'https://x.invalid/'}}), 'response_format'),
    'a-moving-reference': (asking(tools=[{'type': 'function', 'function': {
        'name': 'x', 'parameters': {'$dynamicRef': 'https://x.invalid/s.json'}}}]), 'parameters'),
    'a-prompt': ({'model': 'stub-model', 'prompt': 'x'}, 'prompt'),
    'no-messages': ({'model': 'stub-model'}, 'messages'),
}


@pytest.mark.parametrize('body', SENT.values(), ids=SENT)
def test_what_a_model_reads_goes_on(body):
    assert fields.refused(body) is None


@pytest.mark.parametrize(('body', 'named'), REFUSED.values(), ids=REFUSED)
def test_what_makes_a_provider_act_is_refused_by_name(body, named):
    assert named in fields.refused(body)


def test_an_image_is_reserved_by_what_it_may_cost_and_not_by_its_bytes(tmp_path, upstream):  # noqa: F811
    found = relay(tmp_path, upstream, run=50.0, day=50.0, prices={'stub-model': (100.0, 0.0)})
    held = {'type': 'image_url', 'image_url': {'url': DATA}}
    try:
        for parts, tokens in (((), 0), ((held,), fields.IMAGE_TOKENS), ((held, held), 2 * fields.IMAGE_TOKENS)):
            post(found, body=asking({'type': 'text', 'text': 'x'}, *parts))
            body = upstream.seen[-1]['body']
            assert [part['image_url']['detail'] for part in body['messages'][0]['content'][1:]] == ['high'] * len(parts)
            sent = len(json.dumps(body).encode())
            reserved = [json.loads(line) for line in found.ledger.read_text().splitlines() if '"reserve"' in line][-1]
            assert reserved['usd'] == pytest.approx((sent + tokens) * 100 / 1e6)
    finally:
        found.stop()


def test_the_effort_of_the_run_is_the_only_one_sent(tmp_path, upstream):  # noqa: F811
    found = relay(tmp_path, upstream)
    found.effort = 'low'
    try:
        assert post(found, body=asking(reasoning_effort='max', verbosity='max', reasoning={'effort': 'max'}))[0] == 200
        body = upstream.seen[0]['body']
        assert body['reasoning'] == {'effort': 'low'} and not {'reasoning_effort', 'verbosity'} & set(body)
    finally:
        found.stop()


@pytest.mark.parametrize('raw', [
    b'{"model":"stub-model","messages":[],"top_p":NaN}', b'{"model":"stub-model","messages":[],"top_p":1e999}',
    b'{"model":"stub-model","messages":[],"user":' + b'[' * 200_000 + b']' * 200_000 + b'}',
    b'{"model":"stub-model","messages":[],"tools":[{"type":"function","function":{"name":"x","parameters":'
    + b'{"a":' * 3000 + b'1' + b'}' * 3000 + b'}}]}'], ids=['no-number', 'endless', 'too-deep', 'a-deep-schema'])
def test_what_cannot_be_read_gets_an_answer_and_goes_nowhere(tmp_path, upstream, raw):  # noqa: F811
    found = relay(tmp_path, upstream)
    connection = http.client.HTTPConnection('127.0.0.1', found.server_address[1], timeout=60)
    try:
        connection.request('POST', '/v1/chat/completions', body=raw, headers={
            'Authorization': f'Bearer {found.capability}', 'Content-Type': 'application/json; charset=utf-7'})
        assert connection.getresponse().status == 400 and upstream.seen == []
    finally:
        connection.close()
        found.stop()


def test_a_refused_request_reaches_no_provider_and_costs_nothing(tmp_path, upstream):  # noqa: F811
    found = relay(tmp_path, upstream, run=50.0, day=50.0)
    try:
        status, headers, answer = raw_post(found, asking(plugins=[{'id': 'web'}]))
        assert status == 400 and b'plugins' in answer
        assert headers['x-should-retry'] == 'false'  # opencode would ask again
        assert upstream.seen == [] and found.spent()[0] == 0
        line, = log(found)
        assert (line['decision'], line['refused']) == ('refused-field', "the field 'plugins'")
        assert post(found, body={**OPENCODE, 'stream': False}, headers={'Content-Type': 'text/x'})[0] == 200
        assert upstream.seen[0]['headers']['Content-Type'] == 'application/json'
        assert upstream.seen[0]['body']['messages'] == OPENCODE['messages']
    finally:
        found.stop()
