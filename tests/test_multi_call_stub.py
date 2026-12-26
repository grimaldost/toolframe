"""The multi-call stub: a step that answers one model request with several tool calls, beside the stub's own steps."""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path

import pytest

from probes import stub_model

pytestmark = pytest.mark.skipif(
    not os.environ.get('TOOLFRAME_CRAFT_COLLECTION'),
    reason='the stub reuses harness-kit\'s payload builders from TOOLFRAME_CRAFT_COLLECTION, which is unset',
)


def post(url: str, path: str, body: dict) -> tuple[str, str]:
    request = urllib.request.Request(
        url + path, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'}
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=10) as response:
        return response.headers.get('Content-Type', ''), response.read().decode('utf-8')


def chat(first: str, assistants: int = 0, *, stream: bool = False) -> dict:
    messages = [{'role': 'user', 'content': first}]
    for i in range(assistants):
        messages.append({'role': 'assistant', 'content': f'a{i}'})
        messages.append({'role': 'user', 'content': 'next'})
    return {'model': 'stub-model', 'messages': messages, 'stream': stream,
            'tools': [{'type': 'function', 'function': {'name': 'shell'}}]}


def stream_calls(text: str) -> list[dict]:
    """The tool calls of a streamed answer, joined from its chunks by index."""
    calls: dict[int, dict] = {}
    for line in text.splitlines():
        if not line.startswith('data: ') or line == 'data: [DONE]':
            continue
        chunk = json.loads(line[len('data: '):])
        for choice in chunk.get('choices') or []:
            for call in (choice.get('delta') or {}).get('tool_calls') or []:
                held = calls.setdefault(call['index'], {'id': None, 'name': None, 'arguments': ''})
                held['id'] = call.get('id') or held['id']
                function = call.get('function') or {}
                held['name'] = function.get('name') or held['name']
                held['arguments'] += function.get('arguments') or ''
    return [calls[index] for index in sorted(calls)]


SCRIPT = {'main': [{'calls': [{'tool': 'shell', 'args': {'command': 'echo first'}},
                              {'tool': 'shell', 'args': {'command': 'echo second'}}]},
                   {'text': 'done'}]}


@pytest.fixture
def stub(tmp_path: Path):
    from probes.stub_model.multi_call import MultiCallStub

    server = MultiCallStub(tmp_path / 'stub.jsonl', SCRIPT).start()
    yield server
    server.stop()


def test_the_class_subclasses_the_stub_the_package_exports():
    from probes.stub_model.multi_call import MultiCallStub

    assert issubclass(MultiCallStub, stub_model.StubServer)


def test_a_calls_step_answers_one_request_with_every_call_in_order(stub):
    _, text = post(stub.url, '/v1/chat/completions', chat(stub_model.token('main') + ' go'))
    message = json.loads(text)['choices'][0]['message']
    calls = message['tool_calls']
    assert [c['id'] for c in calls] == ['call_tf_main_0_0', 'call_tf_main_0_1']
    assert [json.loads(c['function']['arguments'])['command'] for c in calls] == ['echo first', 'echo second']
    assert json.loads(text)['choices'][0]['finish_reason'] == 'tool_calls'


def test_a_streamed_calls_step_carries_every_call(stub):
    ctype, text = post(stub.url, '/v1/chat/completions', chat(stub_model.token('main'), stream=True))
    assert ctype.startswith('text/event-stream')
    calls = stream_calls(text)
    assert [(c['id'], c['name']) for c in calls] == [('call_tf_main_0_0', 'shell'), ('call_tf_main_0_1', 'shell')]
    assert [json.loads(c['arguments'])['command'] for c in calls] == ['echo first', 'echo second']
    assert text.rstrip().endswith('data: [DONE]')


def test_the_stub_s_own_steps_still_answer_after_a_calls_step(stub):
    _, text = post(stub.url, '/v1/chat/completions', chat(stub_model.token('main'), assistants=1))
    assert json.loads(text)['choices'][0]['message']['content'] == 'done'


SUMMARY_PROMPT = ('You MUST summarize the conversation above into a structured summary that will be given to another '
                  'agent to resume the work.\n\n<template>\n## Objective\n</template>')


def summary_request(stream: bool = False) -> dict:
    body = chat(stub_model.token('main'), assistants=1, stream=stream)
    body['messages'].append({'role': 'user', 'content': SUMMARY_PROMPT})
    return body


def test_a_summary_request_gets_a_summary_naming_the_after_conversation_and_consumes_no_step(tmp_path):
    from probes.stub_model.multi_call import MultiCallStub

    server = MultiCallStub(tmp_path / 'stub.jsonl', SCRIPT, after='later').start()
    try:
        _, text = post(server.url, '/v1/chat/completions', summary_request())
        summary = json.loads(text)['choices'][0]['message']['content']
        assert summary.startswith('## Objective') and stub_model.token('later') in summary
        assert stub_model.token('main') not in summary
        _, streamed = post(server.url, '/v1/chat/completions', summary_request(stream=True))
        assert stub_model.token('later') in streamed
        _, again = post(server.url, '/v1/chat/completions', chat(stub_model.token('main'), assistants=1))
        assert json.loads(again)['choices'][0]['message']['content'] == 'done'
    finally:
        server.stop()
    log = stub_model.read_log(server.log_path)
    assert [entry['decision'] for entry in log] == ['summary', 'summary', 'scripted']


def test_two_requests_on_one_kept_alive_connection_are_each_read_whole(stub):
    import http.client

    connection = http.client.HTTPConnection('127.0.0.1', int(stub.url.rsplit(':', 1)[1]), timeout=10)
    try:
        for body in (chat('title, no token', stream=False) | {'tools': []},
                     chat(stub_model.token('main'), stream=False)):
            connection.request('POST', '/v1/chat/completions', body=json.dumps(body),
                               headers={'Content-Type': 'application/json'})
            connection.getresponse().read()
    finally:
        connection.close()
    log = stub_model.read_log(stub.log_path)
    assert [entry['decision'] for entry in log] == ['aux-no-tools', 'scripted']
    assert [c['id'] for c in log[1]['reply']['calls']] == ['call_tf_main_0_0', 'call_tf_main_0_1']


def test_every_request_is_logged_with_the_step_it_got(stub):
    post(stub.url, '/v1/chat/completions', chat(stub_model.token('main')))
    post(stub.url, '/v1/chat/completions', chat(stub_model.token('main'), assistants=1))
    log = stub_model.read_log(stub.log_path)
    assert [entry['step_index'] for entry in log] == [0, 1]
    assert [c['id'] for c in log[0]['reply']['calls']] == ['call_tf_main_0_0', 'call_tf_main_0_1']
    assert log[1]['reply'] == {'text': 'done'}
    assert all(entry['conversation'] == 'main' for entry in log)
