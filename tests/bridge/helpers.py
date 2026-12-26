"""Builders for the runner's tests: plugin roots with stand-in hook scripts, candidate lists, options and envelopes.

The digest and the entry ids here are computed by the tests' own reading of the rule (a SHA-256 over each file's
relative path, a NUL, its bytes with CRLF read as LF, and a NUL, in path order, over the files the hooks digest
covers), apart from the runner's code, so that a test checks the runner against the rule and not against itself.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BRIDGE = REPO / 'toolframe' / 'bridge'
RUNNER = BRIDGE / 'runner.py'
STANDIN = Path(__file__).resolve().parent / 'standins' / 'standin.py'
VERSION = '2.2.5'
SHELL_TYPES = {'PreToolUse': ['shell'], 'PostToolUse': ['shell'], 'UserPromptSubmit': []}


def python() -> str:
    """The interpreter the runner and the stand-ins run under: the shared environment's, else this test's."""
    return os.environ.get('TOOLFRAME_PYTHON') or sys.executable


# ---- the rule, read apart from the runner


def c1_digest(root: Path, rels: list[str]) -> str:
    digest = hashlib.sha256()
    for rel in sorted(rels):
        data = (Path(root) / rel).read_bytes().replace(b'\r\n', b'\n')
        digest.update(rel.encode('utf-8') + b'\0' + data + b'\0')
    return digest.hexdigest()


def launched(root: Path) -> list[Path]:
    """The files the hooks file's entries launch: each command or argument naming a file inside the root, the plugin
    root expanded."""
    hooks = json.loads((Path(root) / 'hooks' / 'hooks.json').read_text(encoding='utf-8'))['hooks']
    found = []
    for groups in hooks.values():
        for group in groups:
            for item in group['hooks']:
                for named in [item.get('command', ''), *item.get('args', [])]:
                    path = Path(str(named).replace('${CLAUDE_PLUGIN_ROOT}', str(root)))
                    if path.is_absolute() and path.is_file() and Path(root).resolve() in path.resolve().parents \
                            and path not in found:
                        found.append(path)
    return found


def imported(path: Path, root: Path) -> set[Path]:
    """The modules `path` imports, anywhere in its tree, from its own folder or the plugin's `hooks/` folder."""
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
        if isinstance(node, ast.Import):
            names |= {alias.name.split('.')[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            if node.level and not node.module:
                names |= {alias.name for alias in node.names}
            elif node.module:
                names.add(node.module.split('.')[0])
    found = set()
    for name in names:
        for folder in (path.parent, Path(root) / 'hooks'):
            if (folder / f'{name}.py').is_file():
                found.add(folder / f'{name}.py')
                break
    return found


def hooks_files(root: Path) -> list[str]:
    """The files the hooks digest covers: the hooks file, each launched file and the other files of its folder
    but `test_*.py` and `conftest.py`, and the modules the `.py` files import from their folder or `hooks/`,
    transitively."""
    root = Path(root)
    files = {root / 'hooks' / 'hooks.json'}
    for script in launched(root):
        files.add(script)
        files |= {p for p in script.parent.iterdir() if p.is_file() and p.name != 'conftest.py'
                  and not (p.name.startswith('test_') and p.suffix == '.py')}
    todo = [p for p in files if p.suffix == '.py']
    while todo:
        for found in imported(todo.pop(), root) - files:
            files.add(found)
            todo.append(found)
    return sorted(p.relative_to(root).as_posix() for p in files)


def hooks_digest(root: Path) -> str:
    return c1_digest(root, hooks_files(root))


def suffix(event: str) -> str:
    named = {'PreToolUse': 'pre', 'PostToolUse': 'post', 'UserPromptSubmit': 'prompt'}
    return named.get(event) or re.sub(r'(?<!^)(?=[A-Z])', '-', event).lower()


def stem(command: str, args: list | None) -> str:
    for item in reversed([command, *(args or [])]):
        if str(item).lower().endswith('.py'):
            return re.split(r'[\\/]', str(item))[-1][:-3]
    name = re.split(r'[\\/]', str(command))[-1]
    return name.rsplit('.', 1)[0] if '.' in name[1:] else name


def entry_id(plugin: str, event: str, entry: dict) -> str:
    return f"{plugin}/{stem(entry['command'], entry.get('args'))}-{suffix(event)}"


# ---- plugin roots


def standin(script: str, *args: str, timeout: float | None = None) -> dict:
    """A hooks.json entry that runs the stand-in, copied as hooks/<script>.py, under the exact interpreter."""
    entry = {'type': 'command', 'command': python(),
             'args': ['-I', '${CLAUDE_PLUGIN_ROOT}/hooks/' + script + '.py', *args]}
    if timeout is not None:
        entry['timeout'] = timeout
    return entry


def recording(script: str, *args: str, timeout: float | None = None) -> dict:
    """A stand-in that appends its payload to ${CLAUDE_PLUGIN_DATA}/<script>.jsonl before doing what args say."""
    return standin(script, '--record', '${CLAUDE_PLUGIN_DATA}/' + script + '.jsonl', *args, timeout=timeout)


def make_plugin(folder: Path, name: str, hooks: dict, *, version: str = '1.0.0') -> Path:
    """A plugin root: `.claude-plugin/plugin.json`, `hooks/hooks.json` and a copy of the stand-in per script."""
    root = Path(folder) / name
    (root / '.claude-plugin').mkdir(parents=True, exist_ok=True)
    (root / 'hooks').mkdir(parents=True, exist_ok=True)
    (root / '.claude-plugin' / 'plugin.json').write_text(json.dumps({'name': name, 'version': version}),
                                                         encoding='utf-8')
    (root / 'hooks' / 'hooks.json').write_text(json.dumps({'hooks': hooks}, indent=2), encoding='utf-8')
    for groups in hooks.values():
        for group in groups:
            for entry in group['hooks']:
                for arg in entry.get('args', []):
                    if arg.startswith('${CLAUDE_PLUGIN_ROOT}/hooks/') and arg.endswith('.py'):
                        shutil.copyfile(STANDIN, root / 'hooks' / arg.rsplit('/', 1)[1])
    return root


def rows_for(root: Path, types: dict | None = None, *, only: set[str] | None = None) -> list[dict]:
    """The list rows of every command entry of a plugin root (or of the entry ids in `only`), by the rule. A
    UserPromptSubmit row carries `marks_session = true`, so its entry's failure leaves the session's prompt mark, as
    every prompt entry's did before the mark was narrowed to such rows."""
    types = SHELL_TYPES if types is None else types
    meta = json.loads((Path(root) / '.claude-plugin' / 'plugin.json').read_text(encoding='utf-8'))
    hooks = json.loads((Path(root) / 'hooks' / 'hooks.json').read_text(encoding='utf-8'))['hooks']
    digest = hooks_digest(root)
    rows = []
    for event, groups in hooks.items():
        if event not in types:
            continue
        for group in groups:
            for entry in group['hooks']:
                ident = entry_id(meta['name'], event, entry)
                if only is not None and ident not in only:
                    continue
                row = {'entry': ident, 'plugin': meta['name'], 'plugin_version': meta['version'],
                       'hooks_digest': digest, 'event': event, 'matcher': group.get('matcher', ''),
                       'command': entry['command'], 'types': list(types[event]),
                       'parity_record': ident.replace('/', '--') + '.json'}
                if 'args' in entry:
                    row['args'] = list(entry['args'])
                if event == 'UserPromptSubmit':
                    row['marks_session'] = True
                rows.append(row)
    return rows


def toml_value(value) -> str:
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return '[' + ', '.join(toml_value(v) for v in value) + ']'
    raise TypeError(value)


def write_list(path: Path, rows: list[dict]) -> Path:
    lines = ['schema = 1', 'harness = "opencode"', '']
    for row in rows:
        lines.append('[[row]]')
        lines += [f'{key} = {toml_value(value)}' for key, value in row.items()]
        lines.append('')
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text('\n'.join(lines), encoding='utf-8')
    return Path(path)


# ---- envelopes


def shell_event(command: str, *, session: str = 'ses_root', call: str = 'call_1', workdir: str | None = None,
                tool: str = 'shell', agent: str = 'build') -> dict:
    data = {'tool': tool, 'sessionID': session, 'agent': agent, 'messageID': 'msg_1', 'id': call,
            'input': {'command': command}}
    if workdir is not None:
        data['input']['workdir'] = workdir
    return data


def after_event(command: str, *, exit_code: int | None = 0, output: str = '(no output)', **kwargs) -> dict:
    data = shell_event(command, **kwargs)
    if exit_code is None:
        data.update(status='error', error={'_tag': 'Tool.Error', 'message': output, 'error': {}})
    else:
        data.update(status='completed', result={
            'output': {'exit': exit_code, 'truncated': False, 'output': output, 'status': 'completed'},
            'content': [{'type': 'text', 'text': output}],
            'metadata': {'status': 'completed', 'truncated': False, 'exit': exit_code}})
    return data


def prompt_event(text: str, *, session: str = 'ses_root', message: str = 'msg_p') -> dict:
    return {'sessionID': session, 'messageID': message, 'prompt': {'text': text, 'files': []}, 'delivery': 'steer'}


def seed_owner_record(data_folder, prompt: str, session: str = 'ses_root') -> Path:
    """Write session-workflow's owner-acts record for `session` under the runner's data folder `data_folder`, as the
    gate writes it for an owner prompt (`<CLAUDE_PLUGIN_DATA>/owner-acts-gate/prompts/<session>.json`, the plugin's
    data folder being `<data_folder>/plugins/session-workflow`). It stands for a record an earlier build left: the
    runner passes on no origin that records one."""
    path = owner_record_path(data_folder, session)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(owner_record_text(prompt, session), encoding='utf-8')
    return path


def owner_record_path(data_folder, session: str = 'ses_root') -> Path:
    return Path(data_folder) / 'plugins' / 'session-workflow' / 'owner-acts-gate' / 'prompts' / f'{session}.json'


def owner_record_text(prompt: str, session: str = 'ses_root') -> str:
    return json.dumps({'session_id': session, 'ts': '2026-12-26T00:00:00', 'prompt': prompt})


def envelope(event: dict | None, agent_folder, *, version: str | None = VERSION, root: str | None = None,
             lookup: str = 'not-needed', config_shell=None, env_shell=None) -> dict:
    native = event.get('sessionID') if event else None
    return {'event': event, 'agent_folder': str(agent_folder), 'harness_version': version,
            'harness_version_source': 'ctx.app.version' if version is not None else 'ctx.app.version was not set',
            'shell_inputs': {'config_shell': config_shell, 'env_shell': env_shell, 'source': 'test envelope'},
            'root_session_id': None if event is None else (root or native), 'root_lookup': lookup}


# ---- the bridge under test


def off_launcher(options: dict) -> dict:
    """Options of a session the launcher did not start: `test_no_launcher` set, unless the options carry a
    `launch_token` or name `test_no_launcher` themselves; `test_no_launcher=None` leaves the option out."""
    found = dict(options)
    if 'test_no_launcher' in found and found['test_no_launcher'] is None:
        del found['test_no_launcher']
    elif 'launch_token' not in found and 'test_no_launcher' not in found:
        found['test_no_launcher'] = True
    return found


class Bridge:
    """A runner's options, data folder and list in a temporary folder, as a session the launcher did not start has
    them (`off_launcher`)."""

    def __init__(self, folder: Path, roots: list[Path], rows: list[dict] | None = None, *, runner: Path = RUNNER,
                 **test_options) -> None:
        self.folder = Path(folder)
        self.data = self.folder / 'data'
        self.data.mkdir(parents=True, exist_ok=True)
        self.work = self.folder / 'work'
        self.work.mkdir(exist_ok=True)
        self.list = write_list(self.folder / 'list' / 'opencode.toml', rows or [])
        self.runner = Path(runner)
        self.options = {'plugin_roots': [str(r) for r in roots], 'data_folder': str(self.data),
                        'python': python(), 'allowed_list': str(self.list), **off_launcher(test_options)}
        self.options_file = self.data / 'bridge-options.json'
        self.write_options()

    def write_options(self) -> None:
        self.options_file.write_text(json.dumps(self.options), encoding='utf-8')

    def argv(self, command: str) -> list[str]:
        return [python(), '-I', str(self.runner), command, '--options', str(self.options_file)]

    def run(self, command: str, env_extra: dict | None = None, envelope_data: dict | None = None,
            timeout: float = 120, *, cwd: Path | None = None, env_drop: tuple = (), as_plugin: bool = False
            ) -> tuple[dict | str, subprocess.CompletedProcess, float]:
        """Run the runner's `command`; with `as_plugin`, the envelope goes in as the plugin writes it (UTF-8 text,
        no ASCII escapes)."""
        env = dict(os.environ, **(env_extra or {}))
        dropped = {name.upper() for name in env_drop}
        env = {key: value for key, value in env.items() if key.upper() not in dropped}
        started = time.monotonic()
        text = '' if command == 'status' else json.dumps(envelope_data, ensure_ascii=not as_plugin)
        done = subprocess.run(self.argv(command), input=text, capture_output=True, text=True, encoding='utf-8',
                              env=env, timeout=timeout, cwd=cwd)
        elapsed = time.monotonic() - started
        if command == 'status':
            return done.stdout, done, elapsed
        assert done.returncode == 0, (done.returncode, done.stdout, done.stderr)
        lines = [line for line in done.stdout.splitlines() if line.strip()]
        assert len(lines) == 1, done.stdout
        return json.loads(lines[0]), done, elapsed

    def plan(self, version: str | None = VERSION, **kwargs) -> dict:
        return self.run('plan', envelope_data=envelope(None, self.work, version=version), **kwargs)[0]

    def pre(self, command: str, *, env_extra: dict | None = None, **kwargs) -> dict:
        event_kwargs = {k: kwargs.pop(k) for k in ('session', 'call', 'workdir', 'tool') if k in kwargs}
        return self.run('pre', env_extra, envelope(shell_event(command, **event_kwargs), self.work, **kwargs))[0]

    def post(self, command: str, *, env_extra: dict | None = None, exit_code: int | None = 0,
             output: str = '(no output)', **kwargs) -> dict:
        event_kwargs = {k: kwargs.pop(k) for k in ('session', 'call', 'workdir', 'tool') if k in kwargs}
        event = after_event(command, exit_code=exit_code, output=output, **event_kwargs)
        return self.run('post', env_extra, envelope(event, self.work, **kwargs))[0]

    def prompt(self, text: str, *, session: str = 'ses_root', message: str = 'msg_p',
               env_extra: dict | None = None) -> dict:
        return self.run('prompt', env_extra, envelope(prompt_event(text, session=session, message=message),
                                                      self.work))[0]

    def status(self) -> str:
        return self.run('status')[0]

    def log(self) -> list[dict]:
        path = self.data / 'bridge-log.jsonl'
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]

    def recorded(self, plugin: str, script: str) -> list[dict]:
        path = self.data / 'plugins' / plugin / f'{script}.jsonl'
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]

    def mark(self, session: str) -> Path:
        return self.data / 'prompt-marks' / re.sub(r'[^A-Za-z0-9_.-]', '_', session)
