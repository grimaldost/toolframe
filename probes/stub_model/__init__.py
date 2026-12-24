"""The stub model: a local scripted model endpoint that is also the test homes' proxy.

It answers Anthropic Messages (`/v1/messages`) and OpenAI chat (`/v1/chat/completions`) requests with the payload
builders of `probes/stub_model/builders.py`, and reuses that module's request handler for everything else: a proxied
request (an absolute URL, or a `CONNECT`) is refused with 403 and logged with a kind ending in `-refused`. It reads no
craft-collection tree.

What this module adds is the script per conversation. A script maps a conversation name to its steps,
`{"tool": NAME, "args": {...}}` or `{"text": STRING}`. A conversation is named by the token `[toolframe-conv:NAME]`
in its first user message: the runner puts `main`'s in the session's prompt and `sub`'s in the prompt the main
conversation hands its subagent. A model request that offers tools gets the step whose index is the number of
assistant messages it already holds, so a retried request gets the same step and two conversations never take
each other's steps; past the last step it gets `FINAL_TEXT`. A request with no tools, or with no token, gets
`AUX_TEXT` and consumes nothing. The tool call of step `i` of conversation `c` has the id `toolu_tf_c_i` on the
Anthropic wire and `call_tf_c_i` on the chat wire.

The log is JSON lines, one object per request, as the base server writes them (`kind`, `path`, `auth`, `body` and,
on a model request, `wire`, `decision`, `step_index`), plus `conversation` and `reply`, the step answered.
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from probes.stub_model import builders as kit
from toolframe import __version__

STUB_VERSION = f'toolframe-stub {__version__}'
TOKEN = '[toolframe-conv:{}]'
TOKEN_RE = re.compile(r'\[toolframe-conv:([A-Za-z0-9_-]+)\]')
FINAL_TEXT = 'stub-final'
AUX_TEXT = 'stub-aux'
SUBAGENT_DESCRIPTION = 'toolframe probe'


def token(name: str) -> str:
    return TOKEN.format(name)


# ---- reading a request


def _texts(node: Any) -> Iterator[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, list):
        for item in node:
            yield from _texts(item)
    elif isinstance(node, dict):
        for key in ('text', 'content'):
            if key in node:
                yield from _texts(node[key])


def conversation_of(body: Any) -> str | None:
    """The conversation named by the token in the request's first user message, or None."""
    if not isinstance(body, dict) or not isinstance(body.get('messages'), list):
        return None
    for message in body['messages']:
        if isinstance(message, dict) and message.get('role') == 'user':
            for text in _texts(message.get('content')):
                found = TOKEN_RE.search(text)
                if found:
                    return found.group(1)
            return None
    return None


def assistant_turns(body: dict) -> int:
    return sum(1 for m in body.get('messages', []) if isinstance(m, dict) and m.get('role') == 'assistant')


def call_id(wire: str, conversation: str, index: int) -> str:
    return f'{"toolu" if wire == "anthropic" else "call"}_tf_{conversation}_{index}'


# ---- the server


def _make_classes():
    class Server(kit.Stub):
        def __init__(self, log_path: Path, script: dict[str, list[dict]], port: int = 0) -> None:
            super().__init__(log_path, [], port)
            self.RequestHandlerClass = Handler
            self.scripts = {name: list(steps) for name, steps in script.items()}

        def step_for(self, body: dict) -> tuple[str | None, int | None, dict]:
            name = conversation_of(body)
            if name is None or name not in self.scripts:
                return None, None, {'text': AUX_TEXT}
            index = assistant_turns(body)
            steps = self.scripts[name]
            return name, index, (steps[index] if index < len(steps) else {'text': FINAL_TEXT})

        def handle_error(self, request, client_address) -> None:
            # A client that drops its connection is no request; every request read was logged already.
            pass

    class Handler(kit.Handler):
        def do_POST(self) -> None:
            raw = self.read_body()
            if self.path.startswith('http'):
                return self.refuse('PROXY-POST-refused')
            path = self.path.split('?', 1)[0]
            try:
                body = json.loads(raw.decode('utf-8'))
            except ValueError:
                body = {'_unparsed_bytes': len(raw)}
            if not isinstance(body, dict):
                body = {'_not_an_object': True}
            rec: dict[str, Any] = {'kind': 'POST', 'path': self.path, 'auth': self.auth_class()}
            if path.endswith('/messages/count_tokens'):
                rec.update(wire='anthropic-count', decision='count-tokens', step_index=None, body=body)
                self.server.record(rec)
                return self.reply(200, json.dumps({'input_tokens': 1}))
            wire = kit.WIRES.get(path)
            if wire is None:
                rec.update(wire=None, decision='no-such-path', step_index=None, body=body)
                self.server.record(rec)
                return self.reply(404, json.dumps(kit.NOT_FOUND))
            if kit.has_tools(body):
                name, index, step = self.server.step_for(body)
                decision = 'scripted' if name is not None else 'unscripted'
            else:
                name, index, step = None, None, {'text': AUX_TEXT}
                decision = 'aux-no-tools'
            if 'tool' in step:
                step = dict(step, id=call_id(wire, name, index))
            rec.update(wire=wire, decision=decision, conversation=name, step_index=index, reply=step, body=body)
            n = self.server.record(rec)
            model = body.get('model', 'stub-model')
            stream = bool(body.get('stream'))
            if wire == 'chat':
                data, ctype = kit.chat_payload(step, model, stream)
            else:
                data, ctype = kit.anthropic_payload(step, n, model, stream)
            self.reply(200, data, ctype)

    return Server


class StubServer:
    """The stub on 127.0.0.1, served from a thread of this process; `url` is its base URL."""

    def __init__(self, log_path: Path, script: dict[str, list[dict]], port: int = 0) -> None:
        self.log_path = Path(log_path)
        self._server = _make_classes()(self.log_path, script, port)
        self.url = f'http://127.0.0.1:{self._server.port}'
        self._thread: threading.Thread | None = None

    def start(self) -> StubServer:
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=10)


# ---- scripts


def shell_step(harness: str, tool: str, command: str, workdir: str | None = None) -> dict:
    """A step asking the harness's shell tool `tool` to run `command`; in opencode, with `workdir`, in that folder
    (opencode's shell input `workdir`). Claude Code's shell tools take no working folder: ValueError."""
    if harness == 'claude':
        if workdir is not None:
            raise ValueError(f'Claude Code\'s {tool} tool takes no workdir')
        return {'tool': tool, 'args': {'command': command, 'description': SUBAGENT_DESCRIPTION}}
    args = {'command': command}
    if workdir is not None:
        args['workdir'] = workdir
    return {'tool': tool, 'args': args}


def write_step(path, content: str) -> dict:
    """A step asking opencode's `write` tool to write `content` to `path`."""
    return {'tool': 'write', 'args': {'path': str(path), 'content': content}}


def edit_step(path, old: str, new: str) -> dict:
    """A step asking opencode's `edit` tool to replace `old` with `new` in `path`."""
    return {'tool': 'edit', 'args': {'path': str(path), 'oldString': old, 'newString': new}}


def read_step(path) -> dict:
    """A step asking opencode's `read` tool to read `path`."""
    return {'tool': 'read', 'args': {'path': str(path)}}


def update_hunk(path, old: str, new: str) -> str:
    """A patch hunk replacing the line `old` with `new` in the file `path`."""
    return f'*** Update File: {path}\n@@\n-{old}\n+{new}\n'


def add_hunk(path, line: str) -> str:
    """A patch hunk adding the file `path` holding the line `line`."""
    return f'*** Add File: {path}\n+{line}\n'


def patch_step(*hunks: str) -> dict:
    """A step asking opencode's `patch` tool (offered under a `gpt-5` model id) to apply `hunks`."""
    return {'tool': 'patch', 'args': {'patchText': '*** Begin Patch\n' + ''.join(hunks) + '*** End Patch'}}


def subagent_step(harness: str, prompt: str, subagent_tool: str) -> dict:
    """A step asking the main conversation's subagent tool to run a foreground subagent with `prompt`."""
    if harness == 'claude':
        args = {
            'description': SUBAGENT_DESCRIPTION,
            'prompt': prompt,
            'subagent_type': 'general-purpose',
            'run_in_background': False,
        }
        return {'tool': subagent_tool, 'args': args}
    return {'tool': 'subagent', 'args': {'agent': 'general', 'description': SUBAGENT_DESCRIPTION, 'prompt': prompt}}


def cell_script(harness: str, cell: str, commands: list[str], subagent_tool: str) -> tuple[dict, str, str]:
    """The script of one session of `cell` running `commands` in order, its prompt, and the conversation that
    runs the commands (`main`, or `sub` in a subagent cell)."""
    tool, kind = cell.split('-')
    steps = [shell_step(harness, tool, command) for command in commands] + [{'text': 'done'}]
    prompt = f'{token("main")} Run the scripted tool calls.'
    if kind == 'main':
        return {'main': steps}, prompt, 'main'
    sub_prompt = f'{token("sub")} Run the scripted tool calls.'
    main = [subagent_step(harness, sub_prompt, subagent_tool), {'text': 'done'}]
    return {'main': main, 'sub': steps}, prompt, 'sub'


# ---- reading a log


def ensure_log(path: Path) -> None:
    """Write `[]` as the log of a stub that received nothing, so the file exists and is not empty."""
    path = Path(path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('[]', encoding='utf-8')


def read_log(path: Path) -> list[dict]:
    try:
        text = Path(path).read_text(encoding='utf-8')
    except OSError:
        return []
    if text.strip() == '[]':
        return []
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def model_requests(log: list[dict]) -> list[dict]:
    """The logged requests that carry a `messages` list: the model requests."""
    return [r for r in log if isinstance(r.get('body'), dict) and isinstance(r['body'].get('messages'), list)]


def foreign_requests(log: list[dict]) -> list[dict]:
    """The logged requests that were not addressed to the stub (an absolute URL, a `CONNECT`)."""
    return [r for r in log if not str(r.get('path', '')).startswith('/') or str(r.get('kind', '')).startswith('CONNECT')]


def foreign_hosts(log: list[dict]) -> list[str]:
    hosts = []
    for r in foreign_requests(log):
        target = str(r.get('path', ''))
        host = target.split('://', 1)[-1].split('/', 1)[0] if '://' in target else target
        hosts.append(host)
    return hosts


def foreign_keys(log: list[dict]) -> list[str]:
    """The requests that carried a key other than the fake one (the stub logs its class as `NOT-THE-FAKE-KEY` and
    answers anyway), by their path."""
    return [str(r.get('path', '')) for r in log
            if any(str(item).endswith(f':{kit.FOREIGN_KEY}') for item in r.get('auth') or [])]


def _result_text(content: Any) -> str:
    return ''.join(_texts(content)) if not isinstance(content, str) else content


def tool_result(log: list[dict], wanted: str) -> tuple[str, bool, int] | None:
    """The text, error flag and log index of the first request that answers the tool call `wanted`."""
    for index, entry in enumerate(log):
        body = entry.get('body')
        if not isinstance(body, dict):
            continue
        for message in body.get('messages') or []:
            if not isinstance(message, dict):
                continue
            if message.get('role') == 'tool' and message.get('tool_call_id') == wanted:
                return _result_text(message.get('content')), False, index
            content = message.get('content')
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get('type') == 'tool_result' and block.get('tool_use_id') == wanted:
                        return _result_text(block.get('content')), bool(block.get('is_error')), index
    return None


def offered_tools(log: list[dict], conversation: str | None = None) -> list[str]:
    """The tool names of the first model request that offers tools, of `conversation` when it is named."""
    for entry in model_requests(log):
        if conversation is not None and conversation_of(entry['body']) != conversation:
            continue
        tools = entry['body'].get('tools') or []
        if tools:
            return [str((t.get('function') or t).get('name')) for t in tools if isinstance(t, dict)]
    return []
