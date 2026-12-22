"""The stub model: scripted per conversation, logging every request, refusing every proxied one."""

from __future__ import annotations

import http.client
import json
import os
import urllib.request
from pathlib import Path

import pytest

from probes import stub_model

def post(url: str, path: str, body: dict) -> dict:
    request = urllib.request.Request(
        url + path, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'}
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=10) as response:
        return json.loads(response.read())


def anthropic(first: str, assistants: int = 0, tools: bool = True) -> dict:
    messages = [{'role': 'user', 'content': [{'type': 'text', 'text': first}]}]
    for i in range(assistants):
        messages.append({'role': 'assistant', 'content': [{'type': 'text', 'text': f'a{i}'}]})
        messages.append({'role': 'user', 'content': 'next'})
    body = {'model': 'm', 'messages': messages}
    if tools:
        body['tools'] = [{'name': 'Bash'}]
    return body


@pytest.fixture
def stub(tmp_path: Path):
    script = {
        'main': [stub_model.shell_step('claude', 'Bash', 'echo one'), {'text': 'done'}],
        'sub': [stub_model.shell_step('claude', 'Bash', 'echo two')],
    }
    server = stub_model.StubServer(tmp_path / 'stub.jsonl', script)
    server.start()
    yield server
    server.stop()


def test_each_conversation_gets_its_own_steps(stub):
    main = post(stub.url, '/v1/messages', anthropic(stub_model.token('main') + ' go'))
    assert main['content'][0]['name'] == 'Bash'
    assert main['content'][0]['input']['command'] == 'echo one'
    assert main['content'][0]['id'] == 'toolu_tf_main_0'
    sub = post(stub.url, '/v1/messages', anthropic('preamble ' + stub_model.token('sub')))
    assert sub['content'][0]['input']['command'] == 'echo two'
    again = post(stub.url, '/v1/messages', anthropic(stub_model.token('main'), assistants=1))
    assert again['content'][0]['text'] == 'done'
    after = post(stub.url, '/v1/messages', anthropic(stub_model.token('sub'), assistants=1))
    assert after['content'][0]['text'] == stub_model.FINAL_TEXT


def test_a_retried_request_gets_the_same_step(stub):
    one = post(stub.url, '/v1/messages', anthropic(stub_model.token('main')))
    two = post(stub.url, '/v1/messages', anthropic(stub_model.token('main')))
    assert one['content'][0]['input'] == two['content'][0]['input']


def test_requests_without_tools_or_token_consume_nothing(stub):
    aux = post(stub.url, '/v1/messages', anthropic('title please', tools=False))
    assert aux['content'][0]['text'] == stub_model.AUX_TEXT
    stray = post(stub.url, '/v1/messages', anthropic('no token here'))
    assert stray['content'][0]['text'] == stub_model.AUX_TEXT
    main = post(stub.url, '/v1/messages', anthropic(stub_model.token('main')))
    assert main['content'][0]['input']['command'] == 'echo one'


def test_chat_wire(stub):
    body = {
        'model': 'stub-model',
        'tools': [{'type': 'function', 'function': {'name': 'shell'}}],
        'messages': [{'role': 'system', 'content': 'x'}, {'role': 'user', 'content': stub_model.token('main')}],
    }
    reply = post(stub.url, '/v1/chat/completions', body)
    call = reply['choices'][0]['message']['tool_calls'][0]
    assert call['id'] == 'call_tf_main_0'
    assert json.loads(call['function']['arguments'])['command'] == 'echo one'


def test_an_opencode_shell_step_carries_a_workdir_when_given():
    assert stub_model.shell_step('opencode', 'shell', 'pip install requests', workdir='uv-sub') == {
        'tool': 'shell', 'args': {'command': 'pip install requests', 'workdir': 'uv-sub'}}
    assert stub_model.shell_step('opencode', 'bash', 'echo x') == {'tool': 'bash', 'args': {'command': 'echo x'}}


def test_a_claude_shell_step_takes_no_workdir():
    with pytest.raises(ValueError, match='workdir'):
        stub_model.shell_step('claude', 'Bash', 'echo x', workdir='uv-sub')


def test_the_chat_wire_hands_the_workdir_to_the_shell_call(tmp_path):
    script = {'main': [stub_model.shell_step('opencode', 'shell', 'pip install requests', workdir='uv-sub')]}
    server = stub_model.StubServer(tmp_path / 'stub.jsonl', script).start()
    try:
        body = {'model': 'stub-model', 'tools': [{'type': 'function', 'function': {'name': 'shell'}}],
                'messages': [{'role': 'user', 'content': stub_model.token('main')}]}
        call = post(server.url, '/v1/chat/completions', body)['choices'][0]['message']['tool_calls'][0]
    finally:
        server.stop()
    assert json.loads(call['function']['arguments']) == {'command': 'pip install requests', 'workdir': 'uv-sub'}


def test_every_request_is_logged_and_proxied_ones_refused(stub):
    post(stub.url, '/v1/messages', anthropic(stub_model.token('main')))
    host, port = stub.url.removeprefix('http://').split(':')
    conn = http.client.HTTPConnection(host, int(port), timeout=10)
    conn.request('GET', 'http://example.invalid/x')
    assert conn.getresponse().status == 403
    conn.close()
    conn = http.client.HTTPConnection(host, int(port), timeout=10)
    conn.request('CONNECT', 'example.invalid:443')
    assert conn.getresponse().status == 403
    conn.close()
    log = stub_model.read_log(stub.log_path)
    assert [r['kind'] for r in log] == ['POST', 'PROXY-GET-refused', 'CONNECT-refused']
    assert log[0]['path'] == '/v1/messages'
    assert log[0]['body']['messages']
    assert stub_model.foreign_requests(log) == log[1:]


def test_tool_result_of_a_call(tmp_path):
    log = [
        {'kind': 'POST', 'path': '/v1/messages', 'body': anthropic('x')},
        {
            'kind': 'POST',
            'path': '/v1/messages',
            'body': {
                'messages': [
                    {
                        'role': 'user',
                        'content': [
                            {'type': 'tool_result', 'tool_use_id': 'toolu_tf_main_0', 'content': [{'type': 'text', 'text': 'denied: why'}], 'is_error': True}
                        ],
                    }
                ]
            },
        },
        {
            'kind': 'POST',
            'path': '/v1/chat/completions',
            'body': {'messages': [{'role': 'tool', 'tool_call_id': 'call_tf_sub_1', 'content': '/c/x/pip\n'}]},
        },
    ]
    assert stub_model.tool_result(log, 'toolu_tf_main_0') == ('denied: why', True, 1)
    assert stub_model.tool_result(log, 'call_tf_sub_1') == ('/c/x/pip\n', False, 2)
    assert stub_model.tool_result(log, 'absent') is None


def test_empty_log_reads_as_empty(tmp_path):
    path = tmp_path / 'stub.jsonl'
    stub_model.ensure_log(path)
    assert path.read_text(encoding='utf-8') == '[]'
    assert stub_model.read_log(path) == []


def test_the_file_tool_steps_carry_opencode_s_input_names():
    assert stub_model.write_step('C:/w/a.txt', 'x\n') == {'tool': 'write', 'args': {'path': 'C:/w/a.txt',
                                                                                       'content': 'x\n'}}
    assert stub_model.edit_step('C:/w/a.txt', 'x', 'y') == {
        'tool': 'edit', 'args': {'path': 'C:/w/a.txt', 'oldString': 'x', 'newString': 'y'}}
    assert stub_model.read_step('C:/w/a.txt') == {'tool': 'read', 'args': {'filePath': 'C:/w/a.txt'}}


def test_a_patch_step_holds_its_hunks_between_the_envelope_lines():
    step = stub_model.patch_step(stub_model.update_hunk('C:/w/a.txt', 'alpha', 'beta'),
                                 stub_model.add_hunk('C:/w/b.txt', 'new'))
    assert step == {'tool': 'patch', 'args': {'patchText': (
        '*** Begin Patch\n*** Update File: C:/w/a.txt\n@@\n-alpha\n+beta\n*** Add File: C:/w/b.txt\n+new\n'
        '*** End Patch')}}


def test_the_chat_wire_hands_a_patch_call_its_text(tmp_path):
    step = stub_model.patch_step(stub_model.update_hunk('a.txt', 'alpha', 'beta'))
    server = stub_model.StubServer(tmp_path / 'log.jsonl', {'main': [step]}).start()
    try:
        body = {'model': 'gpt-5', 'messages': [{'role': 'user', 'content': f'{stub_model.token("main")} go'}],
                'tools': [{'type': 'function', 'function': {'name': 'patch'}}]}
        reply = post(server.url, '/v1/chat/completions', body)
    finally:
        server.stop()
    call = reply['choices'][0]['message']['tool_calls'][0]['function']
    assert call['name'] == 'patch' and json.loads(call['arguments']) == step['args']
