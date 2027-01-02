"""Hook entries: a plugin's hooks file, the list's rows, the digests, and running entries and reading their endings.

- A plugin root holds `.claude-plugin/plugin.json` (its `name` and `version`) and `hooks/hooks.json`. Each command
  entry of the hooks file has an id, `<plugin name>/<script stem>-<event>`: the stem is the file name, without
  `.py`, of the script the entry's command runs (for a command that runs no script, the command's file name without
  its extension), and the event is `pre` (PreToolUse), `post` (PostToolUse), `prompt`
  (UserPromptSubmit), or the event's name in kebab case for any other event.
- A digest is the lowercase hex SHA-256 of, for each file in order of its path relative to the digest's root (as a
  POSIX string, sorted as Python sorts strings): that path, one NUL byte, the file's bytes with every CRLF read as LF,
  and one NUL byte. A plugin's hooks digest is taken over the hooks file, every file inside the root a command entry
  launches, the other files of each such file's folder except tests, and the modules the Python files among them
  import from their own folder or `hooks/` (`hooks_files`). A plugin root with no hooks file has no entries and no
  digest.
- An entry runs as its hooks file writes it: its `command` and `args`, with `${CLAUDE_PLUGIN_ROOT}` and
  `${CLAUDE_PLUGIN_DATA}` expanded and nothing else, in the runner's environment plus those two variables, the
  payload on stdin. The listed entries of one call run at once. The command is found as an absolute file, or in an
  absolute folder of PATH, never in the current folder; an entry with no `args` is a start failure, since it would
  run through a shell. The published hooks' form is not run as written: of `uv run --no-project -- python <script>`,
  with or without `--no-config` and `--directory` naming the plugin's root, the runner starts the script with its own
  Python, without uv, and in that root when it is named (`script_of`). uv takes its interpreter from a `.venv` or a
  `.python-version`, and its cache, which names interpreters too, from a `uv.toml` or a `pyproject.toml`, in the
  folder it runs in or above it: a repository or the agent can leave one there, and another Python would answer in
  place of the entry.
- An entry's ending: exit 2 is a deny with its stderr as the reason; exit 0 with stdout JSON whose
  `hookSpecificOutput.permissionDecision` is `deny`, or whose `decision` is `block`, is a deny with its reason;
  `ask` is reported as `ask`; `allow`, no decision, empty or non-JSON stdout is no opinion; any other exit code, a
  start failure or a timeout is a failure, and so is an entry whose output a process it started still holds open
  after it exited (its process tree is then killed, as on a timeout). On Windows the tree is the entry's job object,
  which holds every process the entry starts, through `uv` or any other process between them, from its start.
- The ending of an entry of any event but PreToolUse also says what it hands on, as `context` (null or the text) and
  `continue` (null or the reason): for UserPromptSubmit and SessionStart, on exit 0, the context is
  `hookSpecificOutput.additionalContext` when stdout is a JSON object holding it as a string, and the whole stdout,
  trimmed, when stdout is not JSON and not empty (a JSON object without it gives none); for PostToolUse, only a JSON
  `additionalContext`, or a `decision` `block`'s reason, on exit 0; for Stop, a JSON `decision` `block` with its
  reason, or exit 2 with its stderr, asks to continue, and a JSON `additionalContext` is a context; PostToolBatch
  hands on nothing. Any other ending hands on nothing.

Standard library only; imported by the runner as a sibling module, and loaded by file by `allowed.py`.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TIMEOUT_S = 60
NAMED_EVENTS = {'PreToolUse': 'pre', 'PostToolUse': 'post', 'UserPromptSubmit': 'prompt'}
ROW_FIELDS = ('entry', 'plugin', 'plugin_version', 'hooks_digest', 'event', 'matcher', 'command', 'types',
              'parity_record')
# How long the runner waits for an ended entry's output pipes to close, should a process it started keep them open.
PIPE_GRACE_S = 2.0
# Set, Windows and its cmd.exe leave the current folder out of a command search.
NO_CWD_SEARCH = 'NoDefaultCurrentDirectoryInExePath'


class ReadError(Exception):
    """A plugin root, hooks file or list that cannot be read as the runner needs it."""


# ---- digests


def digest(root: Path, rels: list[str]) -> str:
    """The digest of the files `rels` (POSIX paths relative to `root`); a missing file raises FileNotFoundError."""
    total = hashlib.sha256()
    for rel in sorted(rels):
        data = (Path(root) / rel).read_bytes().replace(b'\r\n', b'\n')
        total.update(rel.encode('utf-8') + b'\0' + data + b'\0')
    return total.hexdigest()


ROOT_VARIABLE = '${CLAUDE_PLUGIN_ROOT}'


def _inside(path: Path, root: Path) -> Path | None:
    """`path` resolved (links followed, `..` removed) when it is an existing file inside the resolved root."""
    try:
        resolved = path.resolve()
        resolved.relative_to(root)
    except (ValueError, OSError):
        return None
    return resolved if resolved.is_file() else None


def _launched(root: Path, hooks: dict) -> list[Path]:
    """The files the hooks file's command entries launch: every command or argument that, with
    `${CLAUDE_PLUGIN_ROOT}` read as the (resolved) root, names an existing file inside the root, whatever its kind; an
    argument that carries the variable after other text (`--script=${CLAUDE_PLUGIN_ROOT}/s.py`) names the path from
    the variable on."""
    found = []
    events = hooks.get('hooks') if isinstance(hooks, dict) else None
    for groups in (events or {}).values() if isinstance(events, dict) else []:
        for group in groups if isinstance(groups, list) else []:
            items = group.get('hooks') if isinstance(group, dict) else None
            for item in items if isinstance(items, list) else []:
                if not isinstance(item, dict):
                    continue
                args = item.get('args') if isinstance(item.get('args'), list) else []
                for named in [item.get('command', ''), *args]:
                    if not isinstance(named, str) or not named:
                        continue
                    texts = [named]
                    if ROOT_VARIABLE in named and not named.startswith(ROOT_VARIABLE):
                        texts.append(named[named.index(ROOT_VARIABLE):])
                    for text in texts:
                        path = Path(text.replace(ROOT_VARIABLE, str(root)))
                        if not path.is_absolute():
                            continue
                        inside = _inside(path, root)
                        if inside is not None and inside not in found:
                            found.append(inside)
    return found


def _covered(path: Path) -> bool:
    """A file of a launched script's folder that the digest covers: not a test file, not a conftest."""
    return path.is_file() and not (path.name.startswith('test_') and path.suffix == '.py') \
        and path.name != 'conftest.py'


def _imports(path: Path, root: Path) -> list[Path]:
    """The modules `path` imports, anywhere in its tree, that resolve to a `.py` file in its own folder or in the
    plugin's `hooks/` folder, and that lies inside the root once links are followed. A file that does not parse
    imports nothing."""
    try:
        tree = ast.parse(path.read_text(encoding='utf-8'))
    except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
        return []
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [alias.name.split('.')[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.append(node.module.split('.')[0])
            elif node.level:
                names += [alias.name for alias in node.names]
    found = []
    for name in names:
        for folder in (path.parent, root / 'hooks'):
            candidate = folder / f'{name}.py'
            if candidate.is_file():
                inside = _inside(candidate, root)
                if inside is not None and inside not in found:
                    found.append(inside)
                break
    return found


def hooks_files(root: Path) -> list[str]:
    """The files the hooks digest covers, as sorted POSIX paths relative to the root; none without a hooks file.

    They are `hooks/hooks.json`, every file inside the root a command entry names as its command or an argument
    (`${CLAUDE_PLUGIN_ROOT}` read as the root; a shell script as much as a Python one), every other file in its folder
    except `test_*.py`, `conftest.py` and folders such as `__pycache__`, and every module the `.py` files import by a
    plain `import` or `from ... import`, wherever it stands in the module, that resolves to a `.py` file in the
    importing file's folder or the plugin's `hooks/` folder, followed transitively. The root is resolved first, and
    every file but the hooks file counts only when it lies inside the root once links are followed."""
    root = Path(root).resolve()
    hooks_file = root / 'hooks' / 'hooks.json'
    if not hooks_file.is_file():
        return []
    try:
        hooks = json.loads(hooks_file.read_text(encoding='utf-8'))
    except ValueError:
        hooks = {}
    files = {hooks_file}
    for script in _launched(root, hooks):
        files.add(script)
        for sibling in script.parent.iterdir():
            inside = _inside(sibling, root) if _covered(sibling) else None
            if inside is not None:
                files.add(inside)
    todo = [p for p in files if p.suffix == '.py']
    while todo:
        for found in _imports(todo.pop(), root):
            if found not in files:
                files.add(found)
                todo.append(found)
    return sorted(p.relative_to(root).as_posix() for p in files)


def hooks_digest(root: Path) -> str | None:
    """The plugin's hooks digest over `hooks_files`, or None for a root with no hooks file."""
    rels = hooks_files(root)
    return digest(Path(root).resolve(), rels) if rels else None


# ---- entries and plugins


def event_suffix(event: str) -> str:
    return NAMED_EVENTS.get(event) or re.sub(r'(?<!^)(?=[A-Z])', '-', event).lower()


def script_stem(command: str, args: list | None) -> str:
    for item in reversed([command, *(args or [])]):
        if str(item).lower().endswith('.py'):
            return re.split(r'[\\/]', str(item))[-1][:-3]
    name = re.split(r'[\\/]', str(command))[-1]
    return name.rsplit('.', 1)[0] if '.' in name[1:] else name


@dataclass
class Entry:
    plugin: str
    event: str
    matcher: str
    kind: str
    command: str
    args: list | None
    timeout: float | None

    @property
    def id(self) -> str:
        return f'{self.plugin}/{script_stem(self.command, self.args)}-{event_suffix(self.event)}'


@dataclass
class Plugin:
    name: str
    version: str
    root: Path
    entries: list[Entry]
    digest: str | None


def read_plugin(root: Path) -> Plugin:
    """A plugin root's name, version, entries and hooks digest. A root with no `hooks/hooks.json` is a plugin with
    no entries and no digest (its digest is None)."""
    root = Path(root)
    hooks_file = root / 'hooks' / 'hooks.json'
    try:
        meta = json.loads((root / '.claude-plugin' / 'plugin.json').read_text(encoding='utf-8'))
        hooks = json.loads(hooks_file.read_text(encoding='utf-8')) if hooks_file.exists() else None
    except (OSError, ValueError) as error:
        raise ReadError(f'the plugin root {root} cannot be read: {error}') from error
    meta = meta if isinstance(meta, dict) else {}
    name, version = meta.get('name'), meta.get('version')
    if not isinstance(name, str) or not name or not isinstance(version, str):
        raise ReadError(f'the plugin root {root} has no name and version in .claude-plugin/plugin.json')
    if hooks is None:
        return Plugin(name, version, root, [], None)
    events = hooks.get('hooks') if isinstance(hooks, dict) else None
    if not isinstance(events, dict):
        raise ReadError(f'the hooks file of {root} holds no hooks object')
    entries = []
    for event, groups in events.items():
        for group in groups if isinstance(groups, list) else []:
            if not isinstance(group, dict):
                continue
            matcher = group.get('matcher', '')
            for item in group.get('hooks') or []:
                if not isinstance(item, dict):
                    continue
                args = item.get('args')
                timeout = item.get('timeout')
                entries.append(Entry(name, event, matcher if isinstance(matcher, str) else str(matcher),
                                     str(item.get('type')), str(item.get('command', '')),
                                     list(args) if isinstance(args, list) else None,
                                     timeout if isinstance(timeout, (int, float)) and not isinstance(timeout, bool)
                                     else None))
    return Plugin(name, version, root, entries, hooks_digest(root))


def read_list(path: Path) -> list[dict]:
    """The list's rows; a list that is not this harness's, of schema 1, with whole rows, raises ReadError."""
    try:
        data = tomllib.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise ReadError(f'the list {path} cannot be read: {error}') from error
    if data.get('schema') != 1 or data.get('harness') != 'opencode':
        raise ReadError(f'the list {path} is not an opencode list of schema 1')
    rows = data.get('row', [])
    for row in rows:
        missing = [name for name in ROW_FIELDS if name not in row]
        if missing:
            raise ReadError(f'a row of the list {path} lacks {", ".join(missing)}')
        if not isinstance(row['types'], list):
            raise ReadError(f'the row {row["entry"]} of the list {path} has types that are not a list')
    return rows


def row_matches(row: dict, entry: Entry) -> bool:
    return (row.get('entry') == entry.id and row.get('event') == entry.event and row.get('matcher', '') ==
            entry.matcher and row.get('command') == entry.command and row.get('args') == entry.args)


# ---- running entries


# a matcher of these characters only is a list of exact names, as Claude Code reads it
EXACT_MATCHER = re.compile(r'[A-Za-z0-9_\- ,|]*')


def matcher_covers(matcher: object, subject: object) -> tuple[bool, str | None]:
    """Whether a hook entry's `matcher` covers `subject` (a tool's name, a session start's source) as Claude Code's
    hooks documentation states the rule, and why not when it cannot be read: no matcher, an empty one or `*` covers
    everything; one of letters, digits, `_`, `-`, spaces, `,` and `|` only is a list of exact names separated by `|`
    or `,`, spaces around them dropped; any other is a regular expression that may match anywhere in the name. An
    expression Python's `re` cannot read (a JavaScript-only form among them) covers nothing, with its reason. The
    runner's plan and the parity replay both read matchers through this function."""
    if matcher is None or str(matcher).strip() in ('', '*'):
        return True, None
    text = str(matcher)
    if EXACT_MATCHER.fullmatch(text):
        return str(subject) in {name.strip() for name in re.split(r'[|,]', text)}, None
    try:
        return re.search(text, str(subject)) is not None, None
    except re.error as error:
        return False, f'the matcher {text!r} is not a regular expression the adapter can read ({error})'


def expand(value: str, root: str, data: str) -> str:
    return str(value).replace('${CLAUDE_PLUGIN_ROOT}', root).replace('${CLAUDE_PLUGIN_DATA}', data)


def _kill_tree(process: subprocess.Popen) -> None:
    """Kill an entry's process group, then the entry itself (POSIX; on Windows its job object is closed instead)."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (OSError, AttributeError):
        pass
    try:
        process.kill()
    except OSError:
        pass


class _Job:
    """A Windows job object that holds an entry's whole process tree from its first instruction.

    The entry is created suspended, put in the job, then resumed, so every process it starts, and every process those
    start, is in the job whatever process stands between them (`uv`, a virtual environment's `python.exe`, a shell)
    and whether or not that process has already exited. Closing the job on a timeout, or on an output left open,
    ends them all. The job sets no limit: an entry that ends normally leaves its job and its processes as they are."""

    CREATE_SUSPENDED = 0x00000004
    _ACCESS = 0x0001 | 0x0100 | 0x0800  # PROCESS_TERMINATE | PROCESS_SET_QUOTA | PROCESS_SUSPEND_RESUME

    def __init__(self, pid: int) -> None:
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        ntdll = ctypes.WinDLL('ntdll')
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.TerminateJobObject.restype = wintypes.BOOL
        kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        ntdll.NtResumeProcess.restype = ctypes.c_long
        ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
        self._kernel32 = kernel32
        self._job = kernel32.CreateJobObjectW(None, None)
        if not self._job:
            raise OSError(ctypes.get_last_error(), 'the entry\'s job object cannot be created')
        process = kernel32.OpenProcess(self._ACCESS, False, pid)
        if not process:
            error = ctypes.get_last_error()
            self.close()
            raise OSError(error, 'the entry\'s process cannot be opened to put it in its job object')
        try:
            if not kernel32.AssignProcessToJobObject(self._job, process):
                error = ctypes.get_last_error()
                self.close()
                raise OSError(error, 'the entry\'s process cannot be put in its job object')
            status = ntdll.NtResumeProcess(process)
            if status < 0:
                self.terminate()
                self.close()
                raise OSError(status & 0xFFFFFFFF, 'the entry\'s process cannot be resumed in its job object')
        finally:
            kernel32.CloseHandle(process)

    def terminate(self) -> None:
        """End every process in the job: the entry and all it started, however they hang together."""
        if self._job:
            self._kernel32.TerminateJobObject(self._job, 1)

    def close(self) -> None:
        if self._job:
            self._kernel32.CloseHandle(self._job)
            self._job = None


def _write_payload(stream, payload: bytes) -> None:
    try:
        stream.write(payload)
    except (OSError, ValueError):
        pass  # The entry closed its stdin or ended; its ending says what it did.
    try:
        stream.close()
    except (OSError, ValueError):
        pass


def _reader(stream, sink: list) -> threading.Thread:
    def read() -> None:
        try:
            sink.append(stream.read())
        except (OSError, ValueError):
            pass
    thread = threading.Thread(target=read, daemon=True)
    thread.start()
    return thread


def run_one(argv: list[str] | str, payload: bytes, *, env: dict, cwd: str | None, timeout_s: float,
            shell: bool = False) -> dict:
    """Run one process; return its code (or why there is none), its stdout and stderr, and its milliseconds."""
    started = time.monotonic()
    flags = {}
    if os.name == 'nt':
        flags['creationflags'] = (getattr(subprocess, 'CREATE_NO_WINDOW', 0) | subprocess.CREATE_NEW_PROCESS_GROUP
                                  | _Job.CREATE_SUSPENDED)
    else:
        flags['start_new_session'] = True
    try:
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   env=env, cwd=cwd, shell=shell, **flags)
    except (OSError, ValueError) as error:
        return {'start_error': str(error), 'ms': round((time.monotonic() - started) * 1000)}
    job = None
    if os.name == 'nt':
        try:
            job = _Job(process.pid)
        except OSError as error:
            # An entry whose tree cannot be held cannot be ended whole: it does not run (it is still suspended).
            process.kill()
            process.communicate()
            return {'start_error': str(error), 'ms': round((time.monotonic() - started) * 1000)}
    try:
        return _run_started(process, job, payload, timeout_s, started)
    finally:
        if job is not None:
            job.close()


def _end_tree(process: subprocess.Popen, job: _Job | None) -> None:
    if job is not None:
        job.terminate()
    else:
        _kill_tree(process)


def _run_started(process: subprocess.Popen, job: _Job | None, payload: bytes, timeout_s: float,
                 started: float) -> dict:
    out: list = []
    err: list = []
    readers = [_reader(process.stdout, out), _reader(process.stderr, err)]
    # The payload goes in from its own thread, so the timeout below runs whatever the entry does with its stdin.
    threading.Thread(target=_write_payload, args=(process.stdin, payload), daemon=True).start()
    timed_out = False
    try:
        process.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        _end_tree(process, job)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    for thread in readers:
        thread.join(PIPE_GRACE_S)
    output_open = not timed_out and any(thread.is_alive() for thread in readers)
    if output_open:
        # A process the entry started still holds its output: kill what is left of the tree, as on a timeout.
        _end_tree(process, job)
        for thread in readers:
            thread.join(PIPE_GRACE_S)
    ms = round((time.monotonic() - started) * 1000)
    text = (lambda parts: b''.join(parts).decode('utf-8', 'replace'))
    return {'code': None if timed_out else process.returncode, 'timed_out': timed_out, 'output_open': output_open,
            'stdout': text(out), 'stderr': text(err), 'ms': ms}


# The events whose entries hand something on; a PreToolUse ending keeps the first phase's fields alone.
HANDING_ON = ('UserPromptSubmit', 'SessionStart', 'PostToolUse', 'Stop', 'PostToolBatch')


def _json_object(stdout: str) -> tuple[bool, dict | None]:
    """Whether stdout is JSON, and the object it holds (None when it is not an object)."""
    try:
        answer = json.loads(stdout)
    except ValueError:
        return False, None
    return True, answer if isinstance(answer, dict) else None


def _additional_context(answer: dict | None) -> str | None:
    specific = answer.get('hookSpecificOutput') if isinstance(answer, dict) else None
    value = specific.get('additionalContext') if isinstance(specific, dict) else None
    return value if isinstance(value, str) else None


def handed_on(event: str, result: dict) -> tuple[str | None, str | None]:
    """What an entry of `event` hands on, (context, continue), by the reading rules above."""
    if 'start_error' in result or result.get('timed_out') or result.get('output_open'):
        return None, None
    code, stdout, stderr = result.get('code'), result.get('stdout', ''), result.get('stderr', '')
    if event == 'Stop' and code == 2:
        return None, stderr.strip() or 'exited 2 with no reason on stderr'
    if code != 0:
        return None, None
    is_json, answer = _json_object(stdout) if stdout.strip() else (False, None)
    if event in ('UserPromptSubmit', 'SessionStart'):
        if is_json:
            return _additional_context(answer), None
        return (stdout.strip() or None), None
    if event == 'PostToolUse':
        context = _additional_context(answer)
        if context is None and isinstance(answer, dict) and answer.get('decision') == 'block':
            reason = answer.get('reason')
            context = str(reason) if reason else 'blocked with no reason'
        return context, None
    if event == 'Stop':
        cont = None
        if isinstance(answer, dict) and answer.get('decision') == 'block':
            reason = answer.get('reason')
            cont = str(reason) if reason else 'blocked with no reason'
        return _additional_context(answer), cont
    return None, None


def _digest_of(text: object) -> object:
    if not isinstance(text, str):
        return text
    return {'length': len(text), 'sha256': hashlib.sha256(text.encode('utf-8')).hexdigest()}


def logged(endings: list[dict]) -> list[dict]:
    """The endings as a log line keeps them: each context and continuation reason by its length and SHA-256, never
    its text; so is a `reason` that repeats one of them (a Stop's or PostToolUse's block reason, a Stop's exit 2
    stderr)."""
    found = []
    for ending in endings:
        ending = dict(ending)
        handed = [ending[key] for key in ('context', 'continue') if isinstance(ending.get(key), str)]
        if ending.get('reason') in handed:
            ending['reason'] = _digest_of(ending['reason'])
        for key in ('context', 'continue'):
            if key in ending:
                ending[key] = _digest_of(ending[key])
        found.append(ending)
    return found


def read_ending(entry_id: str, result: dict, timeout_s: float, event: str | None = None) -> dict:
    """The ending of one entry's run, by the reading rules above; an entry of an event that hands something on gets
    `context` and `continue` too."""
    ending = _read_ending(entry_id, result, timeout_s)
    if event in HANDING_ON:
        ending['context'], ending['continue'] = handed_on(event, result)
    return ending


def _read_ending(entry_id: str, result: dict, timeout_s: float) -> dict:
    ending = {'entry': entry_id, 'ending': 'failure', 'exit_code': result.get('code'), 'cause': None,
              'ms': result.get('ms', 0), 'reason': ''}
    if 'start_error' in result:
        ending.update(cause='start', exit_code=None, reason=f'did not start: {result["start_error"]}')
        return ending
    if result.get('timed_out'):
        ending.update(cause='timeout', exit_code=None, reason=f'ran past its {timeout_s:g} s timeout')
        return ending
    code, stdout, stderr = result['code'], result['stdout'], result['stderr']
    if result.get('output_open'):
        ending.update(cause='exit', reason=f'exited {code}, but its output did not close after it exited (a process '
                                           'it started kept it open), so what it wrote cannot be read whole')
        return ending
    if code == 2:
        ending.update(ending='deny', reason=stderr.strip() or 'exited 2 with no reason on stderr')
        return ending
    if code != 0:
        tail = stderr.strip()[-400:]
        ending.update(cause='exit', reason=f'exited {code}, which is not a decision' + (f': {tail}' if tail else ''))
        return ending
    try:
        answer = json.loads(stdout) if stdout.strip() else None
    except ValueError:
        answer = None
        ending.update(ending='no-opinion', reason='exit 0 with stdout that is not JSON')
        return ending
    specific = answer.get('hookSpecificOutput') if isinstance(answer, dict) else None
    decision = specific.get('permissionDecision') if isinstance(specific, dict) else None
    reason = specific.get('permissionDecisionReason') if isinstance(specific, dict) else None
    if decision == 'deny':
        ending.update(ending='deny', reason=str(reason or answer.get('reason') or 'denied with no reason'))
    elif decision == 'ask':
        ending.update(ending='ask', reason=f'{reason or "the entry asked for confirmation"} (the entry asked for '
                                           "confirmation; opencode's execute.before has no ask channel, so the "
                                           'bridge denies the call)')
    elif isinstance(answer, dict) and answer.get('decision') == 'block':
        ending.update(ending='deny', reason=str(answer.get('reason') or 'blocked with no reason'))
    else:
        ending.update(ending='no-opinion',
                      reason='' if answer is not None or not stdout.strip() else 'exit 0 with stdout that is not JSON')
    return ending


def no_current_folder_search(env: dict) -> dict:
    """`env` with Windows told to keep the current folder out of a command search (cmd.exe and the system both read
    this variable), whatever case an existing key has."""
    kept = {key: value for key, value in env.items() if key.upper() != NO_CWD_SEARCH.upper()}
    kept[NO_CWD_SEARCH] = '1'
    return kept


def find_command(command: str, path_value: str | None) -> str | None:
    """The absolute file a command names: itself when absolute, else the first match in an absolute PATH element.

    The current folder, relative or empty PATH elements, and a command with a relative folder are never searched, so
    a file written where the runner or an entry runs cannot stand in for a listed entry's command.
    """
    if os.path.isabs(command):
        found = shutil.which(command)
        return found if found and os.path.isabs(found) else None
    if os.path.dirname(command) or not command:
        return None
    for element in (path_value or '').split(os.pathsep):
        element = element.strip().strip('"')
        if not element or not os.path.isabs(element):
            continue
        found = shutil.which(os.path.join(element, command))
        if found and os.path.isabs(found):
            return found
    return None


# What a published hook may tell uv: none of them matters to a script started without uv, which reads no such file.
UV_OPTIONS = frozenset({'--no-project', '--no-config', '--no-env-file'})


def script_of(command: str, args: list[str], root: str) -> tuple[list[str], str | None] | None:
    """Of an entry written in one of the published hooks' forms, `uv run [--directory <root>] --no-project [--no-config]
    [--no-env-file] -- python <script> ...` with its options in any order, each once: the script with its arguments, and
    the folder `--directory` runs it in, which is the plugin's own `root`. None for any other form, another folder
    included."""
    if Path(command).stem.lower() != 'uv' or '--' not in args:
        return None
    options, rest = args[:args.index('--')], args[args.index('--') + 1:]
    folder = None
    if options[1:] and '--directory' in options[:-1]:
        at = options.index('--directory')
        folder = options[at + 1]
        options = options[:at] + options[at + 2:]
        if os.path.normcase(os.path.normpath(folder)) != os.path.normcase(os.path.normpath(root)):
            return None
    given = options[1:]
    known = '--no-project' in given and len(set(given)) == len(given) and UV_OPTIONS.issuperset(given)
    if options[:1] != ['run'] or not known:
        return None
    return (rest[1:], folder) if rest[:1] == ['python'] and len(rest) > 1 else None


def run_entry(entry: Entry, *, root: Path, data: Path, payload: bytes, env: dict, cwd: str | None,
              timeout_s: float) -> dict:
    """Run one entry. `cwd` is the folder the session opened: the entry runs in it unless its form names the plugin's
    own, and is told it as `CLAUDE_PROJECT_DIR`, as Claude Code does; one the runner inherited is never passed on."""
    root_text, data_text = str(root), str(data)
    try:
        Path(data).mkdir(parents=True, exist_ok=True)
    except OSError:
        pass  # A data folder that cannot be made is the entry's to find.
    entry_env = dict(no_current_folder_search(env), CLAUDE_PLUGIN_ROOT=root_text, CLAUDE_PLUGIN_DATA=data_text)
    for name in [name for name in entry_env if name.upper() == 'CLAUDE_PROJECT_DIR']:
        del entry_env[name]
    if cwd:
        entry_env['CLAUDE_PROJECT_DIR'] = str(cwd)
    if entry.kind != 'command':
        return read_ending(entry.id, {'start_error': f'an entry of type {entry.kind} cannot run here', 'ms': 0},
                           timeout_s, entry.event)
    if entry.args is None:
        # Run through a shell, the command would be searched for in the current folder first. A plugin that publishes
        # this form has its entries refused.
        return read_ending(entry.id, {'start_error': 'an entry with no args would run through a shell, which the '
                                                     'bridge does not do', 'ms': 0}, timeout_s, entry.event)
    command = expand(entry.command, root_text, data_text)
    args = [expand(arg, root_text, data_text) for arg in entry.args]
    script, folder = script_of(command, args, root_text) or (None, None)
    path_value = next((value for key, value in entry_env.items() if key.upper() == 'PATH'), os.defpath)
    found = sys.executable if script else find_command(command, path_value)
    if found is None:
        result = {'start_error': f'{command} was not found in an absolute folder of PATH', 'ms': 0}
    else:
        argv = [found, *(script or args)]
        result = run_one(argv, payload, env=entry_env, cwd=folder or cwd, timeout_s=timeout_s)
    return read_ending(entry.id, result, timeout_s, entry.event)


def run_all(jobs: list[dict]) -> list[dict]:
    """Run every job (the keyword arguments of `run_entry`) at once; the endings in the jobs' order."""
    endings: list = [None] * len(jobs)

    def work(index: int, job: dict) -> None:
        try:
            endings[index] = run_entry(**job)
        except Exception as error:  # noqa: BLE001 - an entry the runner could not run is that entry's failure.
            endings[index] = read_ending(job['entry'].id, {'start_error': repr(error), 'ms': 0}, job['timeout_s'],
                                         job['entry'].event)

    threads = [threading.Thread(target=work, args=(i, job), daemon=True) for i, job in enumerate(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return endings
