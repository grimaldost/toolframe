"""The drivers: one per craft-collection test module the replay drives, each replacing the module's seam by a recorder
that runs the call as the module does and then sends it through the plugin.

`SEAMS` is the one table of the seams the drivers patch or call, one row per seam: the test module's path from the
craft-collection root, the seam's dotted name as the module's namespace resolves it, its signature (parameter names,
`=default` for a constant default and `=...` for any other), and its kind (`call`, a function or method; `value`, an
attribute read). craft-collection's `scripts/test_parity_seams.py` lists these seams with the same signatures and
kinds, and may list more (`seam_problems`), so a seam renamed, removed or given another signature there fails a test
before the replay would record nothing.

Kinds of driver:

- `uv`: engineering-discipline's uv rule; its tests' calls to `verdict` are collected by a recorder wrapping it, and
  replayed as phase 1 does (see `engine.py`).
- `method`: a fixture class whose `run` method runs the hook script (`Box.run`, `Sandbox.run`, `Rig.run`); its
  environment is the fixture's own (`env`). Each fixture instance gets its own plugin instance.
- `helper`: a function of the test module that runs the hook script through `subprocess.run`; while it runs,
  `subprocess.run` is watched, and each call it makes to the script is recorded with its input, environment and
  folder. Calls sharing a state folder share a plugin instance. In a corpus whose script writes in the project's
  folder (`folder`), the opencode side starts from the folder as the direct side found it, what it leaves there is
  compared with what the direct side left (`Folder.unlike`), and the folder is then put back as the direct side left
  it, so neither side, nor the test, sees the other's writes.
- `main`: a script's `main`, which the test module calls in its own process with a stand-in stdin; the recorder reads
  that stdin and gives it back, takes the environment of the process, and runs the script once more as a process of its
  own, as Claude Code does: that run is the direct side, since what the test put in the script's module, and a stdout
  that ends its lines another way, reach no other process.

A unit test may leave out of a payload what its script does not read; `complete` adds what Claude Code always sends.
"""

from __future__ import annotations

import importlib
import inspect
import io
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import convert

ED_HOOKS = 'plugins/engineering-discipline/hooks'
SW_HOOKS = 'plugins/session-workflow/hooks'
SW_ANCHOR = 'plugins/session-workflow/skills/compaction-survival/scripts'
HP_SCRIPTS = 'plugins/humblepowers/skills/choosing-tools/scripts'

# (test module path, seam, signature, kind)
SEAMS: tuple[tuple[str, str, str, str], ...] = (
    (f'{ED_HOOKS}/test_uv_enforce.py', 'verdict', '(command, cwd_has_uv, allow_env)', 'call'),
    (f'{ED_HOOKS}/test_uv_enforce.py', 'uv_enforce.verdict', '(command, cwd_has_uv, allow_env)', 'call'),
    (f'{ED_HOOKS}/test_ruff_format.py', 'ruff_format.main', '(stop_at=None)', 'call'),
    (f'{SW_HOOKS}/test_series_guard.py', 'Box.run', '(self, flag, payload, mode=None, raw=None)', 'call'),
    (f'{SW_HOOKS}/test_series_guard.py', 'Box.env', '(self, mode=None)', 'call'),
    (f'{SW_HOOKS}/test_owner_acts_gate.py', 'Sandbox.run', '(self, payload, flag)', 'call'),
    (f'{SW_HOOKS}/test_owner_acts_gate.py', 'Sandbox.env', '(self)', 'call'),
    (f'{SW_HOOKS}/test_governance_notice.py', 'Rig.run', '(self, flag, payload, script=...)', 'call'),
    (f'{SW_HOOKS}/test_governance_notice.py', 'Rig.env', 'dict', 'value'),
    (f'{SW_HOOKS}/test_final_block_gate.py', '_hook', '(flag, payload, env)', 'call'),
    (f'{SW_ANCHOR}/test_anchor_inject.py', 'run_hook',
     "(cwd, env_on=True, source='compact', extra_env=None, transcript=None)", 'call'),
    (f'{SW_ANCHOR}/test_anchor_inject.py', '_post_write', '(payload, env_off=False, raw=None)', 'call'),
    (f'{SW_ANCHOR}/test_anchor_hook_records.py', '_run', '(script, stdin, data, args=(), extra=None)', 'call'),
    (f'{SW_ANCHOR}/test_anchor_ownership.py', '_run', '(args, stdin, script=...)', 'call'),
    (f'{HP_SCRIPTS}/test_inject_dispatch.py', 'inject_dispatch.main', '(argv=None)', 'call'),
)



def seam_problems(rows, craft_rows) -> list[str]:
    """How `rows` (this table) fail to be a subset of craft-collection's table `craft_rows`: a row craft does not list,
    or lists with another signature or kind. craft's table may hold more rows (seams its own tests pin that the
    replay does not patch)."""
    listed = {(module, seam): (signature, kind) for module, seam, signature, kind in craft_rows}
    problems = []
    for module, seam, signature, kind in rows:
        found = listed.get((module, seam))
        if found is None:
            problems.append(f'{module} {seam}: absent from craft-collection\'s table')
        elif found[0] != signature:
            problems.append(f'{module} {seam}: signature {signature} here, {found[0]} in craft-collection\'s table')
        elif found[1] != kind:
            problems.append(f'{module} {seam}: kind {kind} here, {found[1]} in craft-collection\'s table')
    return problems


# The environment variables naming a hook script's state folder outside `CLAUDE_PLUGIN_DATA` (which the runner sets
# for the opencode side itself): the opencode side gets a twin of each folder, copied when the folder is first seen,
# so the two sides never share state.
READERS = Path.read_text, Path.open
STATE_ENV = ('SESSION_WORKFLOW_FINAL_BLOCK_GATE_DIR', 'SESSION_WORKFLOW_GOVERNANCE_NOTICE_DIR',
             'HUMBLEPOWERS_DISPATCH_STATE_DIR', 'ENGINEERING_DISCIPLINE_STATE_DIR')


@dataclass(frozen=True)
class Corpus:
    """One test module the replay drives: its plugin, its path inside the plugin, the entries its calls reach, its
    driver's kind, the seam it patches and the script whose calls it records."""
    name: str
    plugin: str
    module: str
    entries: tuple[str, ...]
    kind: str
    seam: str = ''
    script: str = ''
    flags: tuple[str, ...] = field(default=())  # for `main`: a call is a hook call when its argv holds one of these
    # (event, field, value): what Claude Code always sends and the module's payloads leave out, since the script does
    # not read it; an event of None is any payload's.
    fills: tuple[tuple[str | None, str, str], ...] = field(default=())
    folder: bool = False  # for `helper`: the script writes in the project's `.claude` folder

    @property
    def path(self) -> str:
        return f'plugins/{self.plugin}/{self.module}'


CORPORA: tuple[Corpus, ...] = (
    Corpus('uv', 'engineering-discipline', 'hooks/test_uv_enforce.py', ('engineering-discipline/uv_enforce-pre',),
           'uv', 'verdict', 'uv_enforce'),
    Corpus('ruff', 'engineering-discipline', 'hooks/test_ruff_format.py',
           ('engineering-discipline/ruff_format-post-tool-batch',), 'main', 'ruff_format.main', 'ruff_format',
           fills=((None, 'hook_event_name', 'PostToolBatch'), (None, 'session_id', 'parity-session'))),
    Corpus('series', 'session-workflow', 'hooks/test_series_guard.py',
           ('session-workflow/series_guard-pre', 'session-workflow/series_guard-post'), 'method', 'Box.run',
           'series_guard'),
    Corpus('owner', 'session-workflow', 'hooks/test_owner_acts_gate.py',
           ('session-workflow/owner_acts_gate-pre', 'session-workflow/owner_acts_gate-prompt'), 'method',
           'Sandbox.run', 'owner_acts_gate'),
    Corpus('governance', 'session-workflow', 'hooks/test_governance_notice.py',
           ('session-workflow/governance_notice-session-start', 'session-workflow/governance_notice-prompt'),
           'method', 'Rig.run', 'governance_notice', fills=(('SessionStart', 'source', 'startup'),)),
    Corpus('final', 'session-workflow', 'hooks/test_final_block_gate.py',
           ('session-workflow/final_block_gate-stop', 'session-workflow/final_block_gate-prompt'), 'helper', '_hook',
           'final_block_gate'),
    Corpus('anchor', 'session-workflow', 'skills/compaction-survival/scripts/test_anchor_inject.py',
           ('session-workflow/anchor_inject-session-start', 'session-workflow/anchor_inject-post'), 'helper',
           'run_hook,_post_write', 'anchor_inject', folder=True),
    Corpus('anchor-records', 'session-workflow', 'skills/compaction-survival/scripts/test_anchor_hook_records.py',
           ('session-workflow/anchor_inject-session-start', 'session-workflow/anchor_inject-post'), 'helper', '_run',
           'anchor_inject', folder=True),
    Corpus('anchor-ownership', 'session-workflow', 'skills/compaction-survival/scripts/test_anchor_ownership.py',
           ('session-workflow/anchor_inject-session-start', 'session-workflow/anchor_inject-post'), 'helper', '_run',
           'anchor_inject', folder=True),
    Corpus('dispatch', 'humblepowers', 'skills/choosing-tools/scripts/test_inject_dispatch.py',
           ('humblepowers/inject_dispatch-prompt',), 'main', 'inject_dispatch.main', 'inject_dispatch',
           ('--prompt-submit',)),
)


def seam_form(signature: inspect.Signature) -> str:
    """A signature as `SEAMS` writes it."""
    parts: list[str] = []
    star_done = False
    for p in signature.parameters.values():
        if p.kind is p.VAR_POSITIONAL:
            parts.append(f'*{p.name}')
            star_done = True
            continue
        if p.kind is p.VAR_KEYWORD:
            parts.append(f'**{p.name}')
            continue
        if p.kind is p.KEYWORD_ONLY and not star_done:
            parts.append('*')
            star_done = True
        if p.default is p.empty:
            parts.append(p.name)
        elif isinstance(p.default, (type(None), bool, int, float, str, bytes)) or p.default == ():
            parts.append(f'{p.name}={p.default!r}')
        else:
            parts.append(f'{p.name}=...')
    return '(' + ', '.join(parts) + ')'


# ---- running a test module


def import_from(folder: Path, name: str):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
    return importlib.import_module(name)


def run_tests(module) -> list[str]:
    """Run every `test_*` function of a test module, giving a fresh temporary folder to a test whose one parameter is
    `tmp_path`; the failures, by name."""
    failed = []
    for name, fn in sorted(vars(module).items()):
        if not (name.startswith('test_') and callable(fn)):
            continue
        try:
            params = list(inspect.signature(fn).parameters)
        except (TypeError, ValueError):
            params = []
        try:
            if params == ['tmp_path']:
                with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
                    fn(Path(folder))
            else:
                fn()
        except Exception as error:  # noqa: BLE001 - a core test that fails is the corpus's problem
            failed.append(f'the core test {name} failed: {type(error).__name__}: {str(error)[:300]}')
    return failed


def as_bytes(value: object) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        return value.encode('utf-8')
    return b''


def complete(corpus: Corpus, data: bytes) -> bytes:
    """The payload with the fields of the corpus's `fills` it does not hold; any other input as it is."""
    try:
        payload = json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        return data
    if not isinstance(payload, dict):
        return data
    event = payload.get('hook_event_name')
    added = {name: value for when, name, value in corpus.fills if when in (None, event) and name not in payload}
    return json.dumps({**payload, **added}).encode('utf-8') if added else data


LOGS = ('log.ndjson',)


class Folder:
    """The files under some folders, with their times, to be put back later."""

    def __init__(self, roots: list[Path]) -> None:
        self.roots = roots
        self.folders, self.files = self._read()

    def _read(self) -> tuple[set[Path], dict[Path, tuple[bytes, int]]]:
        folders, files = set(), {}
        for root in self.roots:
            for path in [root, *root.rglob('*')] if root.is_dir() else []:
                if path.is_dir():
                    folders.add(path)
                else:
                    files[path] = (path.read_bytes(), path.stat().st_mtime_ns)
        return folders, files

    def unlike(self) -> list[str]:
        """The files that now differ in presence or bytes from the ones held here, but for the scripts' own logs, whose
        lines carry times."""
        now = {path: data for path, (data, _) in self._read()[1].items()}
        then = {path: data for path, (data, _) in self.files.items()}
        return sorted(path.name for path in now.keys() | then.keys()
                      if path.name not in LOGS and now.get(path) != then.get(path))

    def restore(self) -> None:
        folders, files = self._read()
        for path in set(files) - set(self.files):
            path.unlink()
        for path in sorted(folders - self.folders, key=lambda p: len(p.parts), reverse=True):
            path.rmdir()
        for path in sorted(self.folders - folders, key=lambda p: len(p.parts)):
            path.mkdir()
        for path, (data, stamp) in self.files.items():
            if files.get(path) != (data, stamp):
                path.write_bytes(data)
                os.utime(path, ns=(stamp, stamp))


def folder_state(data: bytes) -> Folder:
    """The `.claude` folders a call can write in: its own folder's, its session's first folder's, and the folder of
    the file it names when that lies in a `.claude` folder."""
    try:
        payload = json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, ValueError):
        payload = {}
    payload = payload if isinstance(payload, dict) else {}
    cwd = payload.get('cwd')
    roots = {Path(folder) / '.claude' for folder in (cwd, convert.start_folder(payload, cwd))
             if isinstance(folder, str) and folder}
    given = payload.get('tool_input')
    named = given.get('file_path') if isinstance(given, dict) else None
    if isinstance(named, str) and '.claude' in Path(named).parts:
        roots.add(Path(named).parent)
    return Folder(sorted(roots))


def payload_bytes(payload: object) -> bytes:
    return payload if isinstance(payload, bytes) else json.dumps(payload).encode('utf-8')


def _read_stdin() -> bytes:
    """The stand-in stdin's bytes, given back unread to the script."""
    stream = sys.stdin
    if isinstance(stream, io.TextIOBase) and not hasattr(stream, 'buffer'):
        text = stream.read()
        sys.stdin = io.StringIO(text)
        return text.encode('utf-8')
    if isinstance(getattr(stream, 'buffer', None), io.BytesIO):
        data = stream.buffer.read()
        stream.buffer = io.BytesIO(data)
        return data
    text = stream.read()
    sys.stdin = io.StringIO(text)
    return text.encode('utf-8')


# ---- the drivers


def _is_script(argv: object, stem: str) -> bool:
    items = argv if isinstance(argv, (list, tuple)) else [argv]
    return any(isinstance(item, (str, os.PathLike)) and Path(str(item)).stem == stem
               and str(item).endswith('.py') for item in items)


def drive_method(run, corpus: Corpus, module) -> list[str]:
    """`Box.run`, `Sandbox.run` or `Rig.run`: the fixture instance is the key of its plugin instance."""
    cls_name = corpus.seam.split('.')[0]
    fixture = getattr(module, cls_name)
    real = fixture.run
    alive: list = []  # every fixture seen stays alive while the module runs, so no later one reuses its id as a key

    def key_of(box) -> tuple:
        if not any(seen is box for seen in alive):
            alive.append(box)
        return ('box', id(box))

    def env_of(box, mode=None) -> dict:
        value = box.env(mode) if cls_name == 'Box' else box.env() if callable(getattr(box, 'env')) else box.env
        return dict(value)

    if cls_name == 'Box':
        def wrapped(box, flag, payload, mode=None, raw=None):
            env = env_of(box, mode)
            run.starting(env)
            proc = real(box, flag, payload, mode, raw)
            data = raw if raw is not None else json.dumps(payload).encode('utf-8')
            run.replay_call(corpus, key_of(box), data, env, proc.returncode, as_bytes(proc.stdout),
                            as_bytes(proc.stderr))
            return proc
    elif cls_name == 'Sandbox':
        def wrapped(box, payload, flag):
            env = env_of(box)
            run.starting(env)
            proc = real(box, payload, flag)
            run.replay_call(corpus, key_of(box), payload_bytes(payload), env, proc.returncode,
                            as_bytes(proc.stdout), as_bytes(proc.stderr))
            return proc
    else:
        signature = inspect.signature(real)
        script = signature.parameters.get('script')
        default = script.default if script is not None and script.default is not inspect.Parameter.empty else None

        def wrapped(rig, *args, **kwargs):
            bound = signature.bind(rig, *args, **kwargs)
            bound.apply_defaults()
            env = env_of(rig)
            run.starting(env)
            proc = real(rig, *args, **kwargs)
            given = bound.arguments.get('script')
            # a copy of the script elsewhere (with a helper left out) is another program, which no side here runs
            if (given == default) if default is not None else Path(str(given)).stem == corpus.script:
                run.replay_call(corpus, key_of(rig), payload_bytes(bound.arguments['payload']), env,
                                proc.returncode, as_bytes(proc.stdout), as_bytes(proc.stderr))
            return proc

    fixture.run = wrapped
    try:
        return run_tests(module)
    finally:
        fixture.run = real
        alive.clear()


def drive_helper(run, corpus: Corpus, module) -> list[str]:
    """A helper that runs the script through `subprocess.run`: each call it makes to the script is recorded."""
    names = corpus.seam.split(',')
    reals = {name: getattr(module, name) for name in names}
    real_run = subprocess.run
    state = {'active': 0}

    def spy(*args, **kwargs):
        argv = args[0] if args else kwargs.get('args')
        if not state['active'] or not _is_script(argv, corpus.script):
            return real_run(*args, **kwargs)
        env = dict(kwargs.get('env') if kwargs.get('env') is not None else os.environ)
        data = kwargs.get('input')
        found = folder_state(as_bytes(data)) if corpus.folder else None
        run.starting(env)
        proc = real_run(*args, **kwargs)
        left = folder_state(as_bytes(data)) if corpus.folder else None
        if found is not None:
            found.restore()
        state['active'] -= 1
        try:
            key = ('state', env.get('CLAUDE_PLUGIN_DATA'), *(env.get(name) for name in STATE_ENV))
            run.replay_call(corpus, key, as_bytes(data), env, proc.returncode, as_bytes(proc.stdout),
                            as_bytes(proc.stderr), cwd=kwargs.get('cwd'), left=left)
        finally:
            state['active'] += 1
            if left is not None:
                left.restore()
        return proc

    def wrap(real):
        def wrapped(*args, **kwargs):
            state['active'] += 1
            try:
                return real(*args, **kwargs)
            finally:
                state['active'] -= 1
        return wrapped

    for name, real in reals.items():
        setattr(module, name, wrap(real))
    subprocess.run = spy
    try:
        return run_tests(module)
    finally:
        subprocess.run = real_run
        for name, real in reals.items():
            setattr(module, name, real)


def drive_main(run, corpus: Corpus, module) -> list[str]:
    """A script's `main`, run by the test module in its own process."""
    script = sys.modules.get(corpus.script) or import_from(Path(module.__file__).parent, corpus.script)
    real, real_run = script.main, subprocess.run

    def wrapped(*args, **kwargs):
        argv = args[0] if args else kwargs.get('argv')
        if corpus.flags and not (isinstance(argv, (list, tuple)) and any(flag in argv for flag in corpus.flags)):
            return real(*args, **kwargs)
        if (Path.read_text, Path.open) != READERS:
            return real(*args, **kwargs)  # the test put its own reader in this process, which no other one sees
        data = _read_stdin()
        env = dict(os.environ)
        run.starting(env)
        direct_env = run.twins_for(env, 'direct')
        try:
            return real(*args, **kwargs)
        finally:
            flags = argv if isinstance(argv, (list, tuple)) else ()  # ruff_format's one parameter is no argv
            stand_in, subprocess.run = subprocess.run, real_run  # a test may have put its own `run` in the module
            try:
                proc = subprocess.run([run.python, '-B', str(script.__file__), *flags], input=data,
                                      capture_output=True, env=direct_env, cwd=os.getcwd(), check=False)
                key = ('state', env.get('CLAUDE_PLUGIN_DATA'), *(env.get(name) for name in STATE_ENV))
                run.replay_call(corpus, key, data, env, proc.returncode, proc.stdout, proc.stderr, cwd=os.getcwd())
            finally:
                subprocess.run = stand_in

    script.main = wrapped
    try:
        return run_tests(module)
    finally:
        script.main = real


DRIVERS = {'method': drive_method, 'helper': drive_helper, 'main': drive_main}
