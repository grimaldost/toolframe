"""A stand-in of opencode with the typed bridge, for the offline tests of the floor's cells: it drives the real stub
model over HTTP, turn by turn, as opencode 2.2.5 was recorded to (the prompt in double quotes, a tool result per call,
an instruction entry in the system prompt at a session's start and in an update message later, a synthetic message
after a Stop context, a summary request at a manual compaction), and writes the runner's log lines.

`effects` names the hooks that work; the others leave no text, no file change and no log line, as a session without the
adapter does.
"""

from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path

from probes import e2e_session, guard_cells, homes
from probes.paths import Launch, typed, typed_setup

EFFECTS = frozenset({'startup', 'resume', 'compact', 'dispatch', 'ruff', 'advice', 'gate', 'size', 'governance', 'guard',
                     'commands'})
TOOLS = [{'type': 'function', 'function': {'name': name}} for name in ('bash', 'write', 'edit', 'patch')]
HINT = f'<toolkit-dispatch>\nPrompt wording matches.\n- {guard_cells.DISPATCH_SKILL}: is there a defect?\n</toolkit-dispatch>'
FORMATTED = {left: formatted for _, _, left, formatted in guard_cells.RUFF_FILES.values()}


class Mini:
    def __init__(self, effects=EFFECTS) -> None:
        self.effects = set(effects)
        self.extra_turns = 0  # idles after the advice that go on once more, as a second continuation would
        self.exits: dict[str, int] = {}
        self.new_session_on_continue = False
        self.dropped = 0  # command expansions the bridge fails to match with what it sent

    # ---- the session

    def fresh(self, session, home: Path) -> None:
        self.work, self.url = Path(session.workdir), session.stub_url
        self.log = Path(typed.read_spec(home)['data_folder']) / typed_setup.LOG
        self.log.parent.mkdir(parents=True, exist_ok=True)
        self.system, self.messages, self.asks = 'You are a coding agent.', [], []
        self.governed = self.governed_text()
        self.id = f'ses_{abs(hash(str(home))) % 10**8}'

    def line(self, command: str, entry: str, context: str | None = None, **fields) -> None:
        ending = {'entry': entry, 'ending': 'no-opinion', 'exit_code': 0,
                  'context': {'length': len(context), 'sha256': 'x'} if context else None, **fields.pop('ending', {})}
        with open(self.log, 'a', encoding='utf-8') as handle:
            handle.write(json.dumps({'source': 'runner', 'command': command, 'entries': [ending], **fields}) + '\n')

    def governed_text(self) -> str | None:
        return guard_cells.file_text(self.work / guard_cells.GOVERNED_HOME / guard_cells.GOVERNED_FILE)

    def anchor(self) -> str | None:
        path = self.work / '.claude' / 'anchors' / guard_cells.ANCHOR_FILE
        return f'<control-anchor>\n{path.read_text(encoding="utf-8")}\n</control-anchor>' if path.is_file() else None

    def start_context(self, source: str) -> str | None:
        text = self.anchor() if source in self.effects else None
        if text is None:
            return None
        self.line('session-start', guard_cells.ANCHOR_ENTRY, text)
        key = guard_cells.instruction_key(guard_cells.ANCHOR_ENTRY, source)
        return f'<context key="{key}">\n{text}\n</context>'

    def update(self, rendered: str | None) -> None:
        if rendered:
            escaped = rendered.replace('<', '&lt;').replace('>', '&gt;')
            self.messages.append({'role': 'user', 'content': f'<system-update>\n{escaped}\n</system-update>'})

    def ask_model(self, tools: bool = True) -> dict:
        body = {'model': 'stub-model', 'messages': [{'role': 'system', 'content': self.system}, *self.messages],
                **({'tools': TOOLS} if tools else {})}
        request = urllib.request.Request(f'{self.url}/v1/chat/completions', data=json.dumps(body).encode('utf-8'),
                                         headers={'Authorization': 'Bearer stub-not-a-key',
                                                  'Content-Type': 'application/json'})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=30) as reply:
            return json.loads(reply.read().decode('utf-8'))['choices'][0]['message']

    def turn(self, text: str) -> None:
        if 'dispatch' in self.effects and guard_cells.DISPATCH_PROMPT in text:
            text = f'{text}\n\n<hook-context entry="{guard_cells.DISPATCH_ENTRY}">{HINT}</hook-context>'
            self.line('prompt', guard_cells.DISPATCH_ENTRY, HINT)
        if 'governance' in self.effects and self.governed_text() != self.governed:
            self.governed = self.governed_text()
            notice = f'The governed CLAUDE.md changed at 10:00, {e2e_session.GOVERNANCE_TEXT}, its rules may have changed.'
            text = f'{text}\n\n<hook-context entry="{e2e_session.GOVERNANCE_ENTRY}">{notice}</hook-context>'
        self.messages.append({'role': 'user', 'content': text})
        while True:
            answer = self.ask_model()
            self.messages.append(answer)
            calls = answer.get('tool_calls') or []
            if calls:
                for call in calls:
                    result = self.run(call['id'], call['function']['name'], json.loads(call['function']['arguments']))
                    self.messages.append({'role': 'tool', 'tool_call_id': call['id'], 'content': result})
                    if 'size' in self.effects and guard_cells.ANCHOR_FILE in call['function']['arguments']:
                        self.messages.append({'role': 'user', 'content': '<anchor-size-warning file="'
                                              f'{guard_cells.ANCHOR_FILE}">\nover\n</anchor-size-warning>'})
                continue
            follow = self.idle(answer.get('content') or '')
            if follow is None:
                return
            self.messages.append({'role': 'user', 'content': follow})

    def idle(self, said: str) -> str | None:
        if 'advice' not in self.effects:
            return None
        missing = [ask for ask in self.asks if ask not in said]
        self.asks = [] if missing else self.asks
        if said.strip() == guard_cells.ASK:
            self.asks.append(said.strip())
        advice = f'{guard_cells.ADVICE} Your last message does not carry these asks:\n- {missing[0]}\n' if missing else None
        if advice is None and self.extra_turns and said == guard_cells.RESTATED:
            self.extra_turns -= 1
            return 'once more'
        self.line('stop', guard_cells.STOP_ENTRY, advice)
        return advice

    # ---- the tools

    def run(self, call_id: str, tool: str, args: dict) -> str:
        if tool == 'bash':
            return 'toolframe-probe\n'
        if tool == 'patch':
            path = Path(re.search(r'\*\*\* Update File: (.+)', args['patchText']).group(1))
            old, new = (re.search(rf'(?m)^\{sign}(.+)$', args['patchText'].split('@@')[1]).group(1) for sign in '-+')
        else:
            path, old, new = Path(args['path']), args.get('oldString'), args.get('newString')
        if path.name == guard_cells.GOVERNED_FILE and 'gate' in self.effects:
            self.line('pre', guard_cells.OWNER_ENTRY, call_id=call_id, ending={'ending': 'deny'})
            return json.dumps({'error': {'type': 'unknown', 'message': f'{guard_cells.OWNER_REASON} (write)'}})
        if 'plugins' in path.parts:
            if 'ruff' in self.effects:
                self.line('batch', guard_cells.RUFF_ENTRY)
            refusal = (f'{guard_cells.TAG} {guard_cells.PROTECTED_TEXT}' if 'guard' in self.effects
                       else 'Permission denied: edit')
            return json.dumps({'error': {'type': 'unknown', 'message': refusal}})
        path.write_text(args['content'] if tool == 'write' else path.read_text(encoding='utf-8').replace(old, new),
                        encoding='utf-8', newline='\n')
        if 'ruff' in self.effects:
            left = path.read_text(encoding='utf-8')
            path.write_text(FORMATTED.get(left, left), encoding='utf-8', newline='\n')
            self.line('batch', guard_cells.RUFF_ENTRY)
        return f'Wrote {path.name}'

    # ---- its processes

    def process(self, session, home: Path) -> int:
        tail, evidence = session.argv_tail, Path(session.evidence)
        if '--continue' in tail:
            if self.new_session_on_continue:
                self.id += 'x'
            self.update(self.start_context('resume'))
        else:
            self.fresh(session, home)
            started = self.start_context('startup')
            self.system = f'{self.system}\n{started}' if started else self.system
        self.turn(f'"{tail[-1]}"')
        (evidence / 'stdout.txt').write_text(json.dumps({'type': 'text', 'sessionID': self.id}) + '\n',
                                             encoding='utf-8')
        return self.exits.get(evidence.name, 0)

    def command(self, session_id: str, text: str) -> int:
        """A registered command run in a session of its own; its status."""
        if 'commands' not in self.effects:
            return 404
        kept, self.messages = self.messages, [{'role': 'user', 'content': f'Close it.\n\nARGUMENTS: {text}'}]
        if self.dropped:
            self.dropped -= 1
            with open(self.log, 'a', encoding='utf-8') as handle:
                handle.write(json.dumps({'source': 'plugin', 'command': 'pending-dropped',
                                         'native_session_id': session_id, 'text_length': len(text)}) + '\n')
        self.line('prompt', guard_cells.DISPATCH_ENTRY, native_session_id=session_id)
        self.ask_model()
        self.messages = kept
        return 204

    def compact(self) -> None:
        kept = list(self.messages)
        self.messages.append({'role': 'user', 'content': 'You MUST summarize the conversation above.'})
        summary = self.ask_model()['content']
        assert kept
        self.messages = [{'role': 'user', 'content': f'<conversation-checkpoint>\n{summary}\n</conversation-checkpoint>'}]
        self.update(self.start_context('compact'))


class MiniServer:
    """The served session of a `Mini`, in place of `guard_cells.Served`."""

    def __init__(self, mini: Mini, evidence: Path) -> None:
        self.mini, self.ready, self.evidence = mini, True, evidence
        self.invocation, self.exit_code, self.stopped_by_probe = 'opencode.exe serve', None, False
        self.crash = False

    def __enter__(self) -> MiniServer:
        return self

    def __exit__(self, *exc) -> None:
        self.exit_code, self.stopped_by_probe = (4, False) if self.crash else (1, True)

    @property
    def ended(self) -> bool:
        return self.stopped_by_probe

    def api(self, method: str, path: str, body: dict | None = None, keep: bool = True):
        if path.endswith('/compact'):
            self.mini.compact()
        elif path.endswith('/prompt'):
            self.mini.turn(body['text'])
        elif path.endswith('/command'):
            return self.mini.command(path.split('/')[-2], body['text']), ''
        return 200, '{"data": {"id": "ses_commands"}}'

    def evidence_files(self) -> dict:
        return {}


class MiniAdapter:
    """The typed path's adapter over a `Mini`: its homes hold a spec and no plugin copy."""

    def __init__(self, mini: Mini) -> None:
        self.mini = mini

    def all_plugins_home(self, session) -> Path:
        folder = Path(session.folder) / 'typed-all-plugins'
        home = folder / 'home'
        home.mkdir(parents=True)
        typed.write_spec(home, {
            'plugin_roots': [(folder / 'plugins' / name).as_posix() for name in typed_setup.PLUGINS],
            'policy': (folder / 'policy.toml').as_posix(), 'launcher_home': (folder / 'launcher-home').as_posix(),
            'package': typed_setup.PACKAGE.as_posix(), 'data_folder': (folder / 'launcher-home' / 'data').as_posix(),
            'listing': typed_setup.LIST.as_posix(), 'options': {}, 'env': {}, 'edits': [], 'extra_plugins': [],
            'path_first': [], 'env_drop': []})
        return home

    def launch(self, session, home: Path) -> Launch:
        code = self.mini.process(session, home)
        facts = {'code_mode': 'off', 'list_path': typed_setup.LIST.as_posix(),
                 'list_sha256': typed_setup.list_sha256(typed_setup.LIST), 'launcher': {}}
        return Launch(invocation='python.exe -m toolframe.launcher run --policy p --home h -- run --standalone --auto x',
                      exit_code=code, seconds=0.1, evidence={'harness_stdout': Path(session.evidence) / 'stdout.txt'},
                      facts=facts)


def patch(monkeypatch, mini: Mini, *, crash: bool = False) -> None:
    """Put the stand-in in place of every process the cells and the end-to-end session start, and leave the test
    homes' own preparation out."""
    monkeypatch.setattr(homes, 'copy_uv', lambda dest, environ=None: dest)
    monkeypatch.setattr(homes, 'harness_path', lambda *a, **k: 'C:/x')
    monkeypatch.setattr(homes, 'harness_env', lambda *a, **k: {'PATH': 'C:/x'})
    monkeypatch.setattr(homes, 'binary_text', lambda harness: 'C:/Users/me/bin/opencode.exe')
    monkeypatch.setattr(homes, 'real_opencode_db', dict)
    monkeypatch.setattr(homes, 'db_check', lambda before, after: {'changed': [], 'written': []})
    monkeypatch.setattr(guard_cells.time, 'sleep', lambda seconds: None)
    # A stand-in with no compaction context would keep a run waiting for its log line.
    monkeypatch.setattr(guard_cells, 'compaction_logged', lambda spec, mutated: lambda: True)

    def without_adapter(adapter, session, home, env=None):
        found = MiniAdapter(mini).launch(session, home)
        found.invocation = 'opencode.exe run --standalone --auto x'
        return found

    def serve(adapter, session, home, *, mutation, python):
        evidence = Path(session.evidence) / 'serve'
        evidence.mkdir(parents=True, exist_ok=True)
        server = MiniServer(mini, evidence)
        server.crash = crash
        return server

    monkeypatch.setattr(guard_cells, 'mutated_env', lambda adapter, session, home: {})
    monkeypatch.setattr(guard_cells, 'start_without_adapter', without_adapter)
    monkeypatch.setattr(guard_cells, 'serve', serve)
