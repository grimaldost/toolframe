"""The stub model's own payload builders, wire table and base server: they live in toolframe and read no
craft-collection tree."""

from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

from probes.stub_model import builders

REPO = Path(__file__).resolve().parents[1]
TOOL_STEP = {'tool': 'Bash', 'args': {'command': 'echo hi'}}
TEXT_STEP = {'text': 'all done'}


def sse(text: str) -> list[dict]:
    events = []
    for block in text.split('\n\n'):
        data = [line[5:].strip() for line in block.splitlines() if line.startswith('data:')]
        if data and data[0] != '[DONE]':
            events.append(json.loads(data[0]))
    return events


@contextmanager
def served(tmp_path: Path, script: list[dict] | None = None):
    server = builders.Stub(tmp_path / 'out' / 'log.jsonl', script or [], 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=10)


def call(port: int, method: str, path: str, body: dict | None = None, headers: dict | None = None):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=30)
    try:
        conn.request(method, path, body=None if body is None else json.dumps(body), headers=headers or {})
        response = conn.getresponse()
        return response.status, response.read().decode('utf-8')
    finally:
        conn.close()


def rows(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines() if line.strip()]


# ---- the payload builders


def test_the_chat_payload_answers_a_tool_call_and_a_text_plain_and_streamed():
    body, ctype = builders.chat_payload(dict(TOOL_STEP, id='call_x'), 'm', False)
    message = json.loads(body)['choices'][0]['message']
    assert ctype == 'application/json'
    assert message['tool_calls'][0]['id'] == 'call_x'
    assert json.loads(message['tool_calls'][0]['function']['arguments']) == TOOL_STEP['args']
    assert json.loads(body)['choices'][0]['finish_reason'] == 'tool_calls'
    text, ctype = builders.chat_payload(TEXT_STEP, 'm', True)
    assert ctype == 'text/event-stream' and text.endswith('data: [DONE]\n\n')
    chunks = sse(text)
    assert chunks[0]['choices'][0]['delta']['content'] == 'all done'
    assert chunks[1]['choices'][0]['finish_reason'] == 'stop'


def test_the_anthropic_payload_answers_a_tool_call_and_a_text_plain_and_streamed():
    body, ctype = builders.anthropic_payload(dict(TOOL_STEP, id='toolu_x'), 3, 'm', False)
    data = json.loads(body)
    assert ctype == 'application/json' and data['stop_reason'] == 'tool_use'
    assert data['content'][0] == {'type': 'tool_use', 'id': 'toolu_x', 'name': 'Bash', 'input': TOOL_STEP['args']}
    text, ctype = builders.anthropic_payload(TEXT_STEP, 4, 'm', True)
    events = sse(text)
    assert ctype == 'text/event-stream'
    assert [e['type'] for e in events] == ['message_start', 'content_block_start', 'content_block_delta',
                                           'content_block_stop', 'message_delta', 'message_stop']
    assert events[2]['delta']['text'] == 'all done' and events[0]['message']['id'] == 'msg_stub4'


def test_the_wire_table_has_tools_and_not_found():
    assert builders.WIRES['/v1/chat/completions'] == 'chat' and builders.WIRES['/v1/messages'] == 'anthropic'
    assert builders.has_tools({'tools': [{'name': 'x'}]}) and not builders.has_tools({'tools': []})
    assert not builders.has_tools(['not', 'a', 'dict'])
    assert builders.NOT_FOUND['error']['type'] == 'not_found'


# ---- the base server and its handler


def test_a_proxied_request_and_a_connect_are_refused_and_logged_with_a_refused_kind(tmp_path):
    with served(tmp_path) as server:
        status, _ = call(server.port, 'GET', 'http://example.invalid/x')
        assert status == 403
        status, _ = call(server.port, 'POST', 'http://example.invalid/v1/messages', {'model': 'm'})
        assert status == 403
        conn = http.client.HTTPConnection('127.0.0.1', server.port, timeout=30)
        try:
            conn.request('CONNECT', 'example.invalid:443')
            assert conn.getresponse().status == 403
        finally:
            conn.close()
    kinds = [row['kind'] for row in rows(server.log_path)]
    assert kinds == ['PROXY-GET-refused', 'PROXY-POST-refused', 'CONNECT-refused']


def test_every_request_appends_one_line_and_a_stub_that_receives_nothing_leaves_no_log(tmp_path):
    with served(tmp_path / 'quiet') as quiet:
        pass
    assert not quiet.log_path.exists()
    with served(tmp_path, [TOOL_STEP]) as server:
        call(server.port, 'POST', '/v1/messages', {'model': 'm', 'tools': [{'name': 'Bash'}], 'messages': []})
        call(server.port, 'POST', '/v1/messages', {'model': 'm', 'messages': []})
        call(server.port, 'GET', '/v1/models')
        call(server.port, 'DELETE', '/x')
    logged = rows(server.log_path)
    assert [r['kind'] for r in logged] == ['POST', 'POST', 'GET', 'DELETE']
    assert [r.get('decision') for r in logged[:2]] == ['scripted', 'aux-no-tools']
    assert [r['n'] for r in logged] == [1, 2, 3, 4]


def test_a_malformed_request_is_logged_and_the_server_keeps_serving(tmp_path):
    with served(tmp_path) as server:
        with socket.create_connection(('127.0.0.1', server.port), timeout=10) as raw:
            raw.sendall(b'NOT A REQUEST\r\n\r\n')
            raw.recv(4096)
        status, _ = call(server.port, 'GET', '/v1/models')
        assert status == 200
    kinds = [r['kind'] for r in rows(server.log_path)]
    assert kinds[0].startswith('ERROR-') and kinds[-1] == 'GET'


def test_a_foreign_key_is_flagged_and_the_fake_one_is_not(tmp_path):
    with served(tmp_path) as server:
        call(server.port, 'GET', '/v1/models', headers={'x-api-key': builders.FAKE_KEY})
        call(server.port, 'GET', '/v1/models', headers={'x-api-key': 'another'})
    logged = rows(server.log_path)
    assert logged[0]['auth'] == ['x-api-key:fake'] and logged[1]['auth'] == [f'x-api-key:{builders.FOREIGN_KEY}']


# ---- no craft-collection tree


def test_the_stub_imports_nothing_from_a_craft_collection_path_and_answers_with_the_variable_unset(tmp_path):
    env = {k: v for k, v in os.environ.items() if k not in ('TOOLFRAME_CRAFT_COLLECTION', 'TOOLFRAME_KIT_REFERENCE')}
    code = (
        'import json, sys, urllib.request\n'
        'from pathlib import Path\n'
        'from probes import stub_model\n'
        f'server = stub_model.StubServer(Path({str(tmp_path / "log.jsonl")!r}), {{"main": [{{"text": "hi"}}]}}).start()\n'
        'request = urllib.request.Request(server.url + "/v1/chat/completions", data=json.dumps({"model": "m", '
        '"tools": [{"name": "x"}], "messages": [{"role": "user", "content": "[toolframe-conv:main] go"}]}).encode())\n'
        'opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))\n'
        'answer = json.loads(opener.open(request, timeout=10).read())\n'
        'server.stop()\n'
        'loaded = [m.__file__ for m in list(sys.modules.values()) if getattr(m, "__file__", None)]\n'
        'print(json.dumps({"text": answer["choices"][0]["message"]["content"], "loaded": loaded}))\n'
    )
    proc = subprocess.run([sys.executable, '-B', '-c', code], cwd=str(REPO), env=env, capture_output=True, text=True,
                          timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out['text'] == 'hi'
    assert not [f for f in out['loaded'] if 'harness-kit' in f.replace('\\', '/') or 'harness_kit' in f]


def test_the_stub_package_names_no_craft_collection_variable_and_loads_no_file_by_path():
    for path in (REPO / 'probes' / 'stub_model').glob('*.py'):
        text = path.read_text(encoding='utf-8')
        assert 'TOOLFRAME_CRAFT_COLLECTION' not in text, path
        assert 'spec_from_file_location' not in text, path
