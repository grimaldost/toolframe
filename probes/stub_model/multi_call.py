"""A stub step with several tool calls in one model response, for measuring a model step that holds more than one call.

`MultiCallStub` is the stub server (`StubServer` as this package exports it) with one more step form: a script step
`{"calls": [{"tool": NAME, "args": {...}}, ...]}` answers one OpenAI chat request with every call in that order, in
one assistant message whose finish reason is `tool_calls`. Call `k` of step `i` of conversation `c` has the id
`call_tf_c_i_k`. Every other step, every other request and every request on another wire are answered by the stub as
before. A calls step is logged like any step, its `reply` holding the calls with their ids.

It also answers opencode's compaction requests, whose last user message asks for the conversation's summary (measured
on 2.2.5: `You MUST summarize the conversation above ...`, and when the reply was not a summary, `The previous response
did not fill in the required summary template ...`), with a summary in opencode's template, consuming no step and
logged with the decision `summary`. The summary names the conversation `after` (by default the conversation the
request belongs to), so the requests that follow a compaction, whose first user message is the checkpoint holding
the summary, take that conversation's steps.
"""

from __future__ import annotations

import json
import time
from typing import Any

from probes.stub_model import TOKEN_RE, StubServer, conversation_of, token

CHAT_PATH = '/v1/chat/completions'
USAGE = {'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2}
SUMMARY_ASKS = ('You MUST summarize the conversation', 'The previous response did not fill in the required summary')
SUMMARY = ('## Objective\n- {token} a conversation of the stub (stub summary)\n\n## Requirements\n- (none)\n\n'
           '## Decisions\n- (none)\n\n## Work State\n### Completed\n- (none)\n\n### Active\n- (none)\n\n'
           '### Blocked\n- (none)\n\n## Next Move\n1. (none)\n\n## Relevant Files\n- (none)\n\n'
           '## Important Context\n- (none)')


def call_id(conversation: str, index: int, position: int) -> str:
    return f'call_tf_{conversation}_{index}_{position}'


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def calls_payload(calls: list[dict], model: str, stream: bool) -> tuple[str, str]:
    """The chat answer carrying every call of a calls step (each with its `id`), and its content type."""
    base = {'id': 'chatcmpl-stub-calls', 'created': int(time.time()), 'model': model}
    tool_calls = [{'index': position, 'id': call['id'], 'type': 'function',
                   'function': {'name': call['tool'], 'arguments': _dump(call.get('args', {}))}}
                  for position, call in enumerate(calls)]
    if not stream:
        message = {'role': 'assistant', 'content': None, 'tool_calls': tool_calls}
        body = {**base, 'object': 'chat.completion', 'usage': USAGE,
                'choices': [{'index': 0, 'message': message, 'finish_reason': 'tool_calls'}]}
        return _dump(body), 'application/json'
    chunk = {**base, 'object': 'chat.completion.chunk'}
    chunks = [{**chunk, 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': None}, 'finish_reason': None}]}]
    for call in tool_calls:
        chunks.append({**chunk, 'choices': [{'index': 0, 'delta': {'tool_calls': [call]}, 'finish_reason': None}]})
    chunks.append({**chunk, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'tool_calls'}]})
    chunks.append({**chunk, 'choices': [], 'usage': USAGE})
    return ''.join(f'data: {_dump(c)}\n\n' for c in chunks) + 'data: [DONE]\n\n', 'text/event-stream'


def _last_user_text(body: Any) -> str:
    messages = body.get('messages') if isinstance(body, dict) else None
    for message in reversed(messages if isinstance(messages, list) else []):
        if isinstance(message, dict) and message.get('role') == 'user':
            content = message.get('content')
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return ''.join(part.get('text', '') for part in content if isinstance(part, dict))
            return ''
    return ''


def is_summary_request(body: Any) -> bool:
    return _last_user_text(body).lstrip().startswith(SUMMARY_ASKS)


def text_payload(text: str, model: str, stream: bool) -> tuple[str, str]:
    """A chat answer holding one text, and its content type."""
    base = {'id': 'chatcmpl-stub-summary', 'created': int(time.time()), 'model': model}
    if not stream:
        body = {**base, 'object': 'chat.completion', 'usage': USAGE, 'choices': [
            {'index': 0, 'message': {'role': 'assistant', 'content': text}, 'finish_reason': 'stop'}]}
        return _dump(body), 'application/json'
    chunk = {**base, 'object': 'chat.completion.chunk'}
    chunks = [{**chunk, 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': text}, 'finish_reason': None}]},
              {**chunk, 'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]},
              {**chunk, 'choices': [], 'usage': USAGE}]
    return ''.join(f'data: {_dump(c)}\n\n' for c in chunks) + 'data: [DONE]\n\n', 'text/event-stream'


def _has_tools(body: Any) -> bool:
    return isinstance(body, dict) and isinstance(body.get('tools'), list) and bool(body['tools'])


def _handler_class(base: type) -> type:
    class Handler(base):
        def do_POST(self) -> None:
            raw = self.read_body()
            path = self.path.split('?', 1)[0]
            try:
                body = json.loads(raw.decode('utf-8'))
            except ValueError:
                body = None
            step = None
            chat = not self.path.startswith('http') and path == CHAT_PATH and isinstance(body, dict)
            if chat and is_summary_request(body):
                after = self.server.after or conversation_of(body) or 'main'
                text = SUMMARY.format(token=token(after))
                rec = {'kind': 'POST', 'path': self.path, 'auth': self.auth_class(), 'wire': 'chat',
                       'decision': 'summary', 'conversation': conversation_of(body), 'step_index': None,
                       'reply': {'text': text}, 'body': body}
                self.server.record(rec)
                data, ctype = text_payload(text, body.get('model', 'stub-model'), bool(body.get('stream')))
                return self.reply(200, data, ctype)
            if chat and _has_tools(body):
                name, index, step = self.server.step_for(body)
            if not (isinstance(step, dict) and isinstance(step.get('calls'), list)):
                # Every other request goes to the stub's own handler, which reads the same bytes again. One handler
                # serves every request of a kept-alive connection, so the stand-in reader lasts for this one only.
                self.read_body = lambda: raw
                try:
                    return super().do_POST()
                finally:
                    del self.read_body
            calls = [dict(call, id=call_id(name, index, position)) for position, call in enumerate(step['calls'])]
            reply = {'calls': calls}
            rec = {'kind': 'POST', 'path': self.path, 'auth': self.auth_class(), 'wire': 'chat',
                   'decision': 'scripted', 'conversation': name, 'step_index': index, 'reply': reply, 'body': body}
            self.server.record(rec)
            data, ctype = calls_payload(calls, body.get('model', 'stub-model'), bool(body.get('stream')))
            self.reply(200, data, ctype)

    return Handler


class MultiCallStub(StubServer):
    """The stub on 127.0.0.1 with the calls step form added; started and stopped as the stub is."""

    def __init__(self, log_path, script: dict[str, list[dict]], port: int = 0, *, after: str | None = None) -> None:
        super().__init__(log_path, script, port)
        if after is not None and not TOKEN_RE.fullmatch(token(after)):
            raise ValueError(f'{after!r} cannot name a conversation')
        self._server.after = after
        self._server.RequestHandlerClass = _handler_class(self._server.RequestHandlerClass)
