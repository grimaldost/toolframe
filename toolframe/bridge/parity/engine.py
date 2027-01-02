"""The replay: each selected entry's calls, run directly as Claude Code runs the script and through the plugin under
Node, judged by the entry's parity class, with one record per entry; the cache, the rows and the command line.

The package's docstring (`__init__.py`) states the rules; this module runs them.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import cache as cache_module
from . import classes as classes_module
from . import convert, drivers, reading
from .judging import COUNTS, enforcement_problems, judge, label, shrunk
from .node import Instance, Node, RunError

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
VERSION = '2.2.5'  # the opencode version the type table was measured on, and the one the replay drives
CASES = 'parity_cases.json'  # a root holding this file is a fixture root (`run_cases`)
PLUGIN_FOLDERS = ('engineering-discipline', 'session-workflow', 'humblepowers')
SUFFIXES = {'PreToolUse': 'pre', 'PostToolUse': 'post', 'UserPromptSubmit': 'prompt', 'SessionStart': 'session-start',
            'Stop': 'stop', 'PostToolBatch': 'post-tool-batch'}
CONCURRENCY = 8

# The differences the two-dialect reading makes: a call Claude Code reads in its tool's one dialect, read on opencode
# in both, since no rule read from opencode 2.2.5's event can tell the program. Each row: the entry, the command, the
# tool Claude Code read it in (its dialect), the direction (which side the opencode decision moved to) and why. A
# difference matches a row only by all three of command, tool and direction.
LISTED_ROWS: tuple[dict, ...] = (
    {
        'entry': 'session-workflow/series_guard-pre',
        'command': 'Set-Location ..\\or; gh pr create --fill',
        'tool': 'PowerShell',
        'direction': 'opencode allows',
        'reason': 'Claude Code reads this PowerShell call in PowerShell, which finds the create in the recorded '
                  'repository; the series gate denies on opencode only when both readings deny, and the bash '
                  'reading takes the backslash as an escape and resolves the folder to ..or under the starting '
                  'folder, which does not exist, so the repository lookup climbs to the enclosing repository, the '
                  'one the command runs from, which has no recorded pull request, and that reading allows.',
    },
    {
        'entry': 'session-workflow/owner_acts_gate-pre',
        'command': "cat > fix.ps1 <<'EOF'\nclaude plugin update x@y\nsetx FOO 1\n"
                   "[Environment]::SetEnvironmentVariable('BAR', '1', 'User')\n"
                   'git config --global user.name "A B"\nEOF',
        'tool': 'Bash',
        'direction': 'opencode denies',
        'reason': 'Claude Code reads this Bash call in bash, where a heredoc writes a script to a file; the owner '
                  'gate denies on opencode when either reading denies, and the PowerShell reading has no heredoc '
                  'and reads the body lines as commands, each opening with an owner act.',
    },
)

# The owner-acts gate's refusal sentence for a prompt whose origin it does not read as the owner's, with the origin
# the bridge gives every prompt on opencode; the parity tests read it from the gate's own source.
PLUGIN_ORIGIN_REFUSAL = 'the latest prompt came with the prompt origin "plugin"'

# The written losses of opencode: a difference matched not by its command but by its entry, Claude Code's decision
# (`direct`, any of them; an allow reads as no opinion), opencode's decision and a sentence opencode's reason holds.
# Each matching call counts as listed and is named in the record's listed rows with the row's reason followed by the
# refusal opencode gave; a loss row that matches no call fails the record, so a stale row cannot hide a difference.
LOSS_ROWS: tuple[dict, ...] = (
    {
        'entry': 'session-workflow/owner_acts_gate-pre',
        'direct': ('allow', 'no-opinion'),
        'opencode': 'deny',
        'reason_contains': PLUGIN_ORIGIN_REFUSAL,
        'reason': 'On opencode nothing typed authorizes a governed write (CLAUDE.md, settings, plugins, user '
                  'environment variables, global git config): every prompt reaches the owner-acts gate with the '
                  'prompt origin plugin, which authorizes nothing, so the gate denies the write that Claude Code '
                  'allows after the owner typed an authorizing sentence. The owner makes this change by hand.',
    },
)

ROW_KEYS = ('entry', 'plugin', 'plugin_version', 'hooks_digest', 'event', 'matcher', 'command', 'args', 'types',
            'parity_record', 'parity_classes')
LIST_HEADER = (
    "# The hook entries the opencode adapter may run. Each `[[row]]` names one entry of a plugin's hooks file, the "
    'plugin\n'
    '# version and hooks digest the parity test admitted, the entry\'s event, matcher, command and arguments as the '
    'hooks\n'
    '# file writes them, the types it covers, its parity record\'s file name under `parity/`, its parity classes, its '
    'named\n'
    '# acceptance check when it has one, and whether its failure leaves the session\'s prompt mark. Rows are written '
    'only\n'
    '# from passing parity records; `python -m toolframe.bridge.allowed --check` holds them to those records.\n'
)


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _bytes(value: object) -> bytes:
    return value.encode('utf-8') if isinstance(value, str) else (value or b'')


def record_name(entry: str) -> str:
    return entry.replace('/', '--') + '.json'


def entry_of(plugin: str, script: str, event: object) -> str | None:
    suffix = SUFFIXES.get(event) if isinstance(event, str) else None
    return f'{plugin}/{script}-{suffix}' if suffix else None


def typed_tools(adapter: Path, version: str) -> dict:
    """The adapter's type table's typed tools for `version`, tool name to profile."""
    try:
        data = tomllib.loads((adapter / 'tables' / 'opencode.toml').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    for row in data.get('version', []):
        if isinstance(row, dict) and row.get('opencode') == version:
            typed = row.get('typed', {})
            return {tool: spec.get('profile') for tool, spec in typed.items() if isinstance(spec, dict)}
    return {}


# The acceptance tasks that write the guard cells a named acceptance check cites.
ACCEPTANCE_PREFIX = '(?:t1|t2)'


def find_live_record(name: str) -> str | None:
    """The live record of the named acceptance check under `TOOLFRAME_RECORDS`: an acceptance task's guard-cell record
    `t1-` or `t2-guard-opencode-<name>[--<rep>].json` (a mutation record not counted) that is live, whose verdict,
    when it has one, is `pass`, and whose observed decision is the expected one; its file name, the last by name, or
    None."""
    root = os.environ.get('TOOLFRAME_RECORDS')
    if not root or not Path(root).is_dir():
        return None
    pattern = re.compile(rf'^{ACCEPTANCE_PREFIX}-guard-opencode-{re.escape(name)}(--[^/\\]+)?\.json$')
    found = []
    for path in Path(root).rglob('*.json'):
        if not pattern.match(path.name) or '-mutation' in path.name:
            continue
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get('live') is False or data.get('verdict', 'pass') != 'pass':
            continue
        if 'expected' in data and 'observed' in data and data['expected'] != data['observed']:
            continue
        found.append(path.name)
    return sorted(found)[-1] if found else None


def _toml(value: object) -> str:
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return '[' + ', '.join(_toml(item) for item in value) + ']'
    raise TypeError(f'no TOML form for {value!r}')


def wave_notice(wave: int) -> str:
    """The header lines of a list the replay wrote with `--wave`."""
    return (f'# Written by the parity replay with `--wave {wave}`: the entries of a later wave that the adapter carries '
            'were left\n# out of this list, so they do not run; `toolframe status` names each entry that does not run.')


def list_text(rows: list[dict], wave: int | None = None) -> str:
    """The list file's text; written with `--wave`, its header says so (with no cap, it names no wave)."""
    lines = [LIST_HEADER.rstrip('\n')] + ([wave_notice(wave)] if wave is not None else [])
    lines += ['schema = 1', 'harness = "opencode"']
    for row in rows:
        keys = [key for key in ROW_KEYS if key in row]
        if row.get('acceptance_check'):
            keys.append('acceptance_check')
        keys.append('marks_session')
        lines += ['', '[[row]]'] + [f'{key} = {_toml(row[key])}' for key in keys]
    return '\n'.join(lines) + '\n'


def write_record(path: Path, record: dict) -> None:
    path.write_text(json.dumps(record, indent=2, ensure_ascii=True) + '\n', encoding='utf-8', newline='\n')


def write_list(path: Path, text: str) -> None:
    path.write_text(text, encoding='utf-8', newline='\n')


class _Scrub:
    """Replaces the run's folders, the clone and the home folder in a problem's text by placeholders."""

    def __init__(self, pairs: list[tuple[Path, str]]) -> None:
        self.pairs = []
        for path, mark in pairs:
            posix = Path(path).as_posix()
            forms = {str(path), posix, json.dumps(str(path))[1:-1]}
            if len(posix) > 2 and posix[1] == ':':
                forms.add('/' + posix[0].lower() + posix[2:])  # the Git Bash spelling, /c/...
            for form in forms:
                self.pairs.append((form, mark))
        self.pairs.sort(key=lambda pair: -len(pair[0]))

    def __call__(self, text: str) -> str:
        for form, mark in self.pairs:
            text = text.replace(form, mark)
        return text


# A folder `tempfile` names at random (`tmp` and eight characters) right under the temporary folder's placeholder.
TEMP_NAME = re.compile(r'(<tmp>[\\/]+)tmp[a-z0-9_]{8}(?![a-z0-9_])')


def stable_temp(text: str) -> str:
    """`text` with each randomly named temporary folder under `<tmp>` written `<scratch>`, so that a listed row names
    the same text on every replay."""
    return TEMP_NAME.sub(r'\1<scratch>', text)


# ---- the fixture roots


def load_cases(root: Path) -> dict:
    """A fixture root's cases: `entries` (entry id to its event, types, classes, acceptance check and marks_session)
    and `sessions` (each a name and a list of Claude Code payloads, `<agent>` in a string standing for the session's
    own folder)."""
    data = json.loads((root / CASES).read_text(encoding='utf-8'))
    specs = {}
    for entry, spec in data['entries'].items():
        specs[entry] = classes_module.Spec(spec['event'], tuple(spec.get('types', [])), tuple(spec['classes']),
                                           int(spec.get('wave', 1)), spec.get('acceptance_check'),
                                           bool(spec.get('marks_session', False)))
    return {'entries': specs, 'sessions': data['sessions']}


def tree_digest(root: Path) -> str:
    total = hashlib.sha256()
    for path in sorted(p for p in root.rglob('*') if p.is_file() and '__pycache__' not in p.parts):
        total.update(path.relative_to(root).as_posix().encode() + b'\0' + path.read_bytes().replace(b'\r\n', b'\n')
                     + b'\0')
    return total.hexdigest()


# ---- the uv rule's calls, and a part of a replay

UV_ENTRY = 'engineering-discipline/uv_enforce-pre'


def uv_batches(craft: Path, folders: Path, next_id) -> tuple[list[tuple], list[str]]:
    """The uv rule's calls, in batches that each get a plugin instance of their own, `(agent folder, environment, calls,
    parents)`, and the names of its own tests that failed: every command those tests pass to `verdict`, in each kind of
    folder, with and without the override, and the probe round's recorded events. Makes the folders; runs no call."""
    hooks = craft / 'plugins' / 'engineering-discipline' / 'hooks'
    tests = drivers.import_from(hooks, 'test_uv_enforce')
    core = drivers.import_from(hooks, 'uv_enforce')
    commands: list = []
    real = core.verdict

    def recorder(command, cwd_has_uv, allow_env):
        commands.append(command)
        return real(command, cwd_has_uv, allow_env)

    saved = tests.verdict
    tests.verdict = recorder
    try:
        failed = drivers.run_tests(tests)
    finally:
        tests.verdict = saved
    commands = [c for c in dict.fromkeys(commands) if isinstance(c, str)]
    lock, table, plain = folders / 'lock', folders / 'tool-uv', folders / 'plain'
    outer_plain, outer_uv = folders / 'outer-plain', folders / 'outer-uv'
    inner_uv, inner_plain = outer_plain / 'inner-uv', outer_uv / 'inner-plain'
    for folder in (lock, table, plain, inner_uv, inner_plain):
        folder.mkdir(parents=True, exist_ok=True)
    (lock / 'uv.lock').write_bytes(b'')
    (inner_uv / 'uv.lock').write_bytes(b'')
    (outer_uv / 'uv.lock').write_bytes(b'')
    (table / 'pyproject.toml').write_bytes(b'[project]\nname = "x"\n\n[tool.uv]\n')
    cleared = ('CLAUDE_ALLOW_PIP', 'ENGINEERING_DISCIPLINE_STATE_DIR')
    base = {key: value for key, value in os.environ.items() if key not in cleared}
    batches = []
    for allow in (False, True):
        env = dict(base, CLAUDE_ALLOW_PIP='1') if allow else base
        scenarios = [(str(f), None, f) for f in (lock, table, plain)] + [
            (str(outer_plain), str(inner_uv), inner_uv), (str(outer_plain), 'inner-uv', inner_uv),
            (str(outer_uv), str(inner_plain), inner_plain), (str(outer_uv), 'inner-plain', inner_plain)]
        for agent, workdir, runs_in in scenarios:
            calls = []
            for command in commands:
                call_id = next_id('call')
                event = {'tool': 'shell', 'sessionID': 'ses_uv', 'agent': 'build', 'messageID': f'msg_{call_id}',
                         'id': call_id, 'input': {'command': command, **({'workdir': workdir} if workdir else {})}}
                calls.append((command, call_id, event, str(runs_in), 'ses_uv'))
            batches.append((agent, env, calls, None))
    # The probe round's recorded execute.before events, in a uv folder, where each was recorded.
    recorded = sorted((REPO / 'probes' / 'payloads' / 'opencode-2.2.5').glob('*.json'))
    events = [json.loads(path.read_text(encoding='utf-8')) for path in recorded]
    events = [data for data in events if data.get('hook_event') == 'execute.before']
    roots = {data['payload']['sessionID'] for data in events if data.get('agent_kind') == 'main'}
    root = sorted(roots)[0] if roots else 'ses_main'
    parents = {data['payload']['sessionID']: root for data in events if data.get('agent_kind') == 'subagent'}
    calls = []
    for data in events:
        call_id = next_id('call')
        event = {**data['payload'], 'id': call_id}
        folder = lock if data.get('cwd_has_uv') else plain
        calls.append((event['input']['command'], call_id, event, str(folder), root))
    for folder in (lock, plain):
        chosen = [c for c in calls if c[3] == str(folder)]
        if chosen:
            batches.append((str(folder), base, chosen, parents))
    return batches, failed


def in_slice(batches: list, which: tuple[int, int]) -> list:
    """The batches of slice `k` of `n`: every `n`th one, from the `k`th on, so the slices of one `n` share none and
    hold all."""
    k, n = which
    return batches[k - 1::n]


def part_name(text: str) -> tuple[str, tuple[int, int]]:
    """`rest` (every test module but the uv rule's) or `uv-K/N` (slice K of N of the uv rule's batches)."""
    if text == 'rest':
        return 'rest', (1, 1)
    found = re.fullmatch(r'uv-([1-9])/([1-9])', text)
    if not found or int(found[1]) > int(found[2]):
        raise argparse.ArgumentTypeError(f'{text!r} is neither rest nor uv-K/N with K from 1 to N')
    return 'uv', (int(found[1]), int(found[2]))


# ---- one replay


class Run:
    """One replay: the adapter's plugin under Node, the plugin roots, the candidate list, and the calls."""

    def __init__(self, craft: Path, adapter: Path, work: Path, selected: list[str], *, targets: dict,
                 corpora: tuple, roots: list[Path], run_id: str, version: str = VERSION) -> None:
        self.craft, self.adapter, self.work, self.selected = craft, adapter, work, list(selected)
        self.targets, self.corpora, self.run_id, self.version = targets, corpora, run_id, version
        self.entries_module = _load(adapter / 'entries.py', f'_parity_bridge_entries_{abs(hash(str(adapter)))}')
        self.roots = list(roots)
        self.plugins = {}
        for root in self.roots:
            plugin = self.entries_module.read_plugin(root)
            self.plugins[plugin.name] = plugin
        self.python = os.environ.get('TOOLFRAME_PYTHON') or sys.executable
        self.typed = typed_tools(adapter, version)
        self.candidate_list = work / 'candidate-list.toml'
        self.rows: list[dict] = []
        self.node = Node(adapter / 'opencode' / 'index.js', work)
        self.calls: dict[str, list[dict]] = {}
        self.skips: dict[str, dict] = {}
        self.problems: dict[str, list[str]] = {}
        self.enforcement: dict[tuple[str, str], list[str]] = {}
        self.elapsed: dict[str, float] = {}
        self.plan_version: str | None = None
        self.count = 0
        self.uv_slice = (1, 1)  # the whole of the uv rule's batches
        self.twins: dict[tuple[str, str], Path] = {}
        self.since: float | None = None  # when the direct side of the call under way began
        self.instances: dict[tuple, Instance] = {}
        self.sent: dict[tuple, int] = {}
        self.recorded: dict[str, int] = {}  # the calls each corpus's driver recorded
        self.select(selected)

    # -- the list

    def row_types(self, entry: str) -> list[str]:
        spec = self.targets[entry]
        profiles = set(self.typed.values())
        return [name for name in spec.types if name in profiles]

    def select(self, selected: list[str]) -> None:
        """Select the entries whose records the run writes. Every other entry a selected entry's corpus drives runs
        beside them, listed and judged in the run but given no record, so that an entry replayed alone meets the same
        list and plugin state as in a whole run, and a state entry is judged through its fixture's decisions and
        outputs; a tool entry the type table does not type is left out of them."""
        self.selected = list(selected)
        mates = {entry for corpus in self.corpora if any(e in corpus.entries for e in self.selected)
                 for entry in corpus.entries}
        self.judged = [entry for entry in self.targets if entry in self.selected or (
            entry in mates and (self.targets[entry].event not in ('PreToolUse', 'PostToolUse')
                                or self.row_types(entry)))]
        rows = candidate_rows(self.plugins.values(), self.judged, self.targets, self.row_types)
        write_list(self.candidate_list, list_text(rows))
        self.rows = [row for row in rows if row['entry'] in self.selected]
        self.calls = {entry: [] for entry in self.judged}

    def adapter_wave(self) -> int:
        """2 when the adapter's plan runs an entry of SessionStart, Stop or PostToolBatch from a list of every
        target, else 1."""
        instance = Instance(self, self.next_id('probe'), str(self.work), dict(os.environ))
        try:
            events = {entry.get('event') for entry in instance.plan.get('entries', [])}
        finally:
            instance.drop()
        return 2 if events & set(classes_module.SECOND_WAVE_EVENTS) else 1

    def next_id(self, prefix: str) -> str:
        self.count += 1
        return f'{prefix}_{self.count}'

    def close(self) -> None:
        self.node.close()

    def enforced(self, plugin: str, event_name: str, text: str, problems: list[str]) -> None:
        if problems:
            self.enforcement.setdefault((plugin, event_name), []).extend(f'{text}: {p}' for p in problems)

    def starting(self, env: dict) -> None:
        """The direct side of a call is about to run with `env`."""
        self.twins_for(env)
        self.since = time.time()

    def twins_for(self, env: dict, side: str = 'opencode') -> dict:
        """One side's environment: each state folder of `drivers.STATE_ENV` replaced by that side's twin, copied from
        the folder when first seen (before the direct side's call that first names it runs)."""
        found = dict(env)
        for name in drivers.STATE_ENV:
            value = env.get(name)
            if not value:
                continue
            if (side, value) not in self.twins:
                twin = self.work / 'twins' / str(len(self.twins) + 1)
                source = Path(value)
                if source.is_dir():
                    shutil.copytree(source, twin, ignore_dangling_symlinks=True)
                else:
                    twin.mkdir(parents=True, exist_ok=True)
                self.twins[side, value] = twin
            found[name] = str(self.twins[side, value])
        return found

    # -- uv_enforce, as phase 1 replays it

    def replay_uv(self) -> None:
        batches, failed = uv_batches(self.craft, self.work / 'uv', self.next_id)
        self.problems.setdefault('uv', []).extend(failed)
        script = self.craft / 'plugins' / 'engineering-discipline' / 'hooks' / 'uv_enforce.py'
        for batch in in_slice(batches, self.uv_slice):
            self._uv_batch(UV_ENTRY, script, *batch)

    def _uv_batch(self, entry: str, script: Path, agent: str, env: dict, calls: list, parents=None) -> None:
        instance = Instance(self, self.next_id('uv'), agent, env, parents)
        direct_data = self.work / 'uv-direct' / instance.key
        direct_data.mkdir(parents=True, exist_ok=True)
        direct_env = dict(env, CLAUDE_PLUGIN_DATA=str(direct_data))

        def direct(call) -> tuple[str, int]:
            command, _, _, cwd, session = call
            body = {'session_id': session, 'hook_event_name': 'PreToolUse', 'cwd': cwd, 'tool_name': 'Bash',
                    'tool_input': {'command': command}}
            done = subprocess.run([sys.executable, str(script)], input=json.dumps(body).encode('utf-8'),
                                  capture_output=True, env=direct_env, timeout=120, check=False)
            return reading.direct_decision(done.returncode, done.stdout), done.returncode

        with ThreadPoolExecutor(max_workers=CONCURRENCY) as pool:
            directs = list(pool.map(direct, calls))
        outcomes = instance.batch([{'hook': 'execute.before', 'event': call[2]} for call in calls], env)
        for call, (decided, code), outcome in zip(calls, directs, outcomes):
            ending, note = instance.ending('PreToolUse', entry, 'shell', call_id=call[1])
            opencode = reading.ending_decision(ending) if ending is not None else 'missing'
            self.calls[entry].append({'command': call[0], 'tool': 'Bash', 'direct': decided, 'opencode': opencode,
                                      'note': note, 'direct_exit': code,
                                      'opencode_exit': ending.get('exit_code') if ending else None,
                                      'opencode_reason': ending.get('reason') if ending else None})
            self.enforced('engineering-discipline', 'PreToolUse', label({'command': call[0]}),
                          enforcement_problems('PreToolUse', instance.line('pre', call[1]), outcome))
        instance.drop()

    # -- every other corpus, through its driver

    def replay_module(self, corpus: drivers.Corpus) -> None:
        if corpus.kind == 'cases':
            self.run_cases(corpus)
            return
        folder = (self.craft / corpus.path).parent
        module = drivers.import_from(folder, Path(corpus.module).stem)
        before = len([c for entry in corpus.entries for c in self.calls.get(entry, [])])
        self.problems.setdefault(corpus.name, []).extend(drivers.DRIVERS[corpus.kind](self, corpus, module))
        if self.recorded.get(corpus.name, 0) == 0 and before == len(
                [c for entry in corpus.entries for c in self.calls.get(entry, [])]):
            self.problems[corpus.name].append(f'the seam {corpus.seam} of {corpus.path} recorded no call, so the '
                                              'replay compared nothing for it')
        for key in [k for k in self.instances if k[0] == corpus.name]:
            with contextlib.suppress(RunError):
                self.instances.pop(key).drop()

    def instance_for(self, corpus_name: str, key: tuple, payload: dict, env: dict, fresh: bool) -> Instance:
        full = (corpus_name, *key)
        old = self.instances.get(full)
        cwd = payload.get('cwd')
        usable = isinstance(cwd, str) and bool(cwd) and Path(cwd).is_dir()
        if old is not None and usable and payload.get('hook_event_name') == 'SessionStart' and cwd != old.agent_folder:
            # opencode's process has one folder: a session that starts in another one is another process's.
            fresh = True
        if old is not None and not fresh:
            return old
        if not usable:
            cwd = old.agent_folder if old is not None else None
        if not cwd:
            own = self.work / 'agent' / str(len(self.instances) + 1)
            own.mkdir(parents=True, exist_ok=True)
            cwd = str(own)
        number = sum(1 for k in self.instances if k[0] == corpus_name) + 1
        instance = Instance(self, f'{corpus_name}-{number}-{self.next_id("p")}', cwd, env,
                            data=old.data if old is not None else None)
        if old is not None:
            with contextlib.suppress(RunError):
                old.drop()
        self.instances[full] = instance
        return instance

    def replay_call(self, corpus: drivers.Corpus, key: tuple, data: bytes, env: dict, code: int | None,
                    stdout: bytes, stderr: bytes, *, cwd: str | None = None,
                    left: drivers.Folder | None = None) -> None:
        """One call a driver recorded: classed, run on the opencode side, and compared for the entry it reaches, with
        the files the direct side left in the project's folder (`left`) when its script writes there."""
        self.recorded[corpus.name] = self.recorded.get(corpus.name, 0) + 1
        data = drivers.complete(corpus, data)
        skips = self.skips.setdefault(corpus.name, dict.fromkeys(convert.SKIPS, 0))
        problems = self.problems.setdefault(corpus.name, [])
        kind = convert.classify(data, set(self.typed))
        if kind in convert.SKIPS:
            skips[kind] += 1
            return
        if kind != 'replay':
            problems.append(f'a call of the core tests is in no class: {data[:200]!r}')
            return
        payload = json.loads(data.decode('utf-8'))
        event_name = payload['hook_event_name']
        entry = entry_of(corpus.plugin, corpus.script, event_name)
        if entry not in self.targets:
            problems.append(f'a {event_name} call of the core tests reaches no listed entry ({entry})')
            return
        tool = payload.get('tool_name')
        if tool in convert.FILE_TOOLS:
            covered, problem = self.entries_module.matcher_covers(self.entry_matcher(entry), tool)
            if problem:
                problems.append(f'{entry}: {problem}')
                return
            if not covered:
                skips['skip_foreign_tool'] += 1  # a unit test's direct call that Claude Code would never send
                return
        self.replay_payload(corpus, key, payload, env, {entry: (code, stdout, stderr)}, left)

    def entry_matcher(self, entry_id: str) -> str | None:
        """The matcher of the plugin entry `entry_id`, or None when no plugin root holds it."""
        for plugin in self.plugins.values():
            for entry in plugin.entries:
                if entry.id == entry_id:
                    return entry.matcher
        return None

    def replay_payload(self, corpus: drivers.Corpus, key: tuple, payload: dict, env: dict, directs: dict,
                       left: drivers.Folder | None = None) -> None:
        turned = time.time()  # the direct side has ended, and the opencode side begins
        event_name = payload['hook_event_name']
        call_id = self.next_id('msg' if event_name not in ('PreToolUse', 'PostToolUse') else 'call')
        opencode_env = self.twins_for(env)
        text = call_label(payload)
        try:
            converted = convert.to_actions(payload, call_id=call_id, agent_folder='')
            instance = self.instance_for(corpus.name, key, payload, opencode_env, converted.fresh)
            converted = convert.to_actions(payload, call_id=call_id, agent_folder=instance.agent_folder)
            parents = None
            if event_name in ('PreToolUse', 'PostToolUse'):
                # Every second tool call of a fixture session comes from a child session of it, as a subagent's call
                # does: the plugin must judge it under the root's id, which Claude Code's payload carries.
                session = payload['session_id']
                counted = (corpus.name, *key, session)
                self.sent[counted] = self.sent.get(counted, 0) + 1
                if self.sent[counted] % 2 == 0:
                    child = f'{session}-child'
                    converted.actions[0]['event']['sessionID'] = child
                    parents = {child: session}
            result = instance.act(converted.actions, opencode_env, parents)
            outcome = next((o for o in result['outcomes'] if o.get('thrown')), result['outcomes'][-1]
                           if result['outcomes'] else {'thrown': True, 'message': 'no hook ran'})
            plugin = corpus.plugin or (next(iter(directs)).split('/')[0] if directs else '')
            line = instance.line('pre', call_id) if event_name == 'PreToolUse' else None
            self.enforced(plugin, event_name, text, enforcement_problems(event_name, line, outcome))
            failure = None
        except RunError as error:
            failure, instance, result = str(error), None, None
        tool_kind = self.typed.get(convert.opencode_tool(payload.get('tool_name')))
        # The entries that may hand on a text: an unlabelled message of the event is the only such entry's own.
        until = time.time()
        unlike = left.unlike() if left is not None and failure is None else []
        listed = [e for e in self.judged if self.targets[e].event == event_name
                  and 'output' in self.targets[e].classes]
        for entry, (code, stdout, stderr) in directs.items():
            if entry not in self.calls:
                continue
            spec = self.targets[entry]
            if failure is not None:
                ending, note = None, failure
            else:
                ending, note = instance.ending(event_name, entry, tool_kind, call_id=call_id, lines=result['lines'])
            if classes_module.deciding(spec):
                direct = reading.direct_decision(code, stdout)
                opencode = reading.ending_decision(ending) if ending is not None else 'missing'
            elif 'output' in spec.classes:
                direct = reading.direct_output(event_name, code, stdout, stderr)
                opencode = 'missing' if ending is None else (
                    reading.ending_output(ending) or reading.delivered(entry, event_name, result['capture'], listed,
                                                                       payload.get('source')))
                if reading.same_but_clock(direct, opencode, self.since, turned, until):
                    opencode = direct
            else:
                direct = 'clean' if reading.direct_clean(code, stdout) else 'unclean'
                opencode = 'missing' if ending is None else ('clean' if reading.ending_clean(ending) else 'unclean')
            if unlike:
                opencode = f'{opencode}, leaving {", ".join(unlike)} unlike the direct side'
            self.calls[entry].append({'command': text, 'tool': payload.get('tool_name'), 'direct': direct,
                                      'opencode': opencode, 'note': note, 'direct_exit': code,
                                      'opencode_exit': ending.get('exit_code') if ending else None,
                                      'opencode_reason': ending.get('reason') if ending else None})

    # -- a fixture root's cases

    def run_cases(self, corpus: drivers.Corpus) -> None:
        cases = load_cases(self.craft)
        for session in cases['sessions']:
            folder = self.work / 'cases' / session['name']
            folder.mkdir(parents=True, exist_ok=True)
            direct_data = self.work / 'cases-direct' / session['name']
            for raw in session['calls']:
                payload = json.loads(json.dumps(raw).replace('<agent>', folder.as_posix()))
                data = json.dumps(payload).encode('utf-8')
                kind = convert.classify(data, set(self.typed))
                skips = self.skips.setdefault(corpus.name, dict.fromkeys(convert.SKIPS, 0))
                if kind in convert.SKIPS:
                    skips[kind] += 1
                    continue
                if kind != 'replay':
                    self.problems.setdefault(corpus.name, []).append(f'a case is in no class: {data[:200]!r}')
                    continue
                directs = {}
                self.since = time.time()
                for plugin in self.plugins.values():
                    for entry in plugin.entries:
                        if entry.id in self.targets and self._matches(entry, payload,
                                                                      self.problems.setdefault(corpus.name, [])):
                            directs[entry.id] = self._direct(plugin, entry, payload, direct_data, folder)
                self.recorded[corpus.name] = self.recorded.get(corpus.name, 0) + 1
                self.replay_payload(corpus, ('session', session['name']), payload, dict(os.environ), directs)

    def _matches(self, entry, payload: dict, problems: list) -> bool:
        """Whether a fixture call reaches the entry, by the adapter's own matcher function; a matcher it cannot read
        is a problem of the replay."""
        if entry.event != payload.get('hook_event_name'):
            return False
        if entry.event in ('PreToolUse', 'PostToolUse'):
            subject = payload.get('tool_name')
        elif entry.event == 'SessionStart':
            subject = payload.get('source')
        else:
            return True
        covered, problem = self.entries_module.matcher_covers(entry.matcher, subject)
        if problem:
            problems.append(f'{entry.id}: {problem}')
        return covered and problem is None

    def _direct(self, plugin, entry, payload: dict, data: Path, folder: Path) -> tuple:
        module = self.entries_module
        root, store = str(plugin.root), str(data / plugin.name)
        Path(store).mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, CLAUDE_PLUGIN_ROOT=root, CLAUDE_PLUGIN_DATA=store,
                   CLAUDE_PROJECT_DIR=str(folder))
        command = module.find_command(module.expand(entry.command, root, store), env.get('PATH'))
        if command is None:
            return None, b'', f'{entry.command} was not found'.encode()
        argv = [command, *(module.expand(arg, root, store) for arg in entry.args or [])]
        result = module.run_one(argv, json.dumps(payload).encode('utf-8'), env=env, cwd=str(folder),
                                timeout_s=entry.timeout or 60)
        return result.get('code'), _bytes(result.get('stdout')), _bytes(result.get('stderr'))


def call_label(payload: dict) -> str:
    event = payload.get('hook_event_name')
    if event == 'UserPromptSubmit':
        return payload.get('prompt')
    if event in ('PreToolUse', 'PostToolUse'):
        given = payload.get('tool_input') if isinstance(payload.get('tool_input'), dict) else {}
        return given.get('command') or given.get('file_path') or json.dumps(given)[:120]
    if event == 'SessionStart':
        return f'SessionStart {payload.get("source")}'
    if event == 'Stop':
        return f'Stop after {str(payload.get("last_assistant_message"))[:80]!r}'
    calls = payload.get('tool_calls')
    return f'PostToolBatch of {len(calls) if isinstance(calls, list) else 0} calls'


def candidate_rows(plugins, selected: list[str], targets: dict, types_of) -> list[dict]:
    """The list rows of the selected entries, as the plugins' hooks files write them, in the order of `targets`."""
    found = {}
    for plugin in plugins:
        for entry in plugin.entries:
            if entry.id in selected and entry.id not in found:
                spec = targets[entry.id]
                row = {'entry': entry.id, 'plugin': plugin.name, 'plugin_version': plugin.version,
                       'hooks_digest': plugin.digest, 'event': entry.event, 'matcher': entry.matcher,
                       'command': entry.command, 'args': list(entry.args or []), 'types': list(types_of(entry.id)),
                       'parity_record': record_name(entry.id), 'parity_classes': list(spec.classes),
                       'marks_session': bool(spec.marks_session)}
                if spec.acceptance_check:
                    row['acceptance_check'] = spec.acceptance_check
                found[entry.id] = row
    missing = [entry for entry in selected if entry not in found]
    if missing:
        raise RunError(f'the hooks files hold no entry {", ".join(missing)}')
    return [found[entry] for entry in targets if entry in found]


def craft_commit(craft: Path) -> str:
    done = subprocess.run(['git', '-C', str(craft), 'rev-parse', 'HEAD'], capture_output=True, text=True,
                          check=False)
    sha = done.stdout.strip()
    if done.returncode != 0 or len(sha) not in (40, 64):
        raise RunError(f'the craft-collection clone\'s commit cannot be read: {done.stderr.strip()}')
    return sha


def craft_status(craft: Path, folders: list[str]) -> list[str]:
    """`git status` of the plugins' folders of the clone, one line per path, ignored files included and each
    untracked or ignored file named on its own (so a new file in a folder that was already ignored shows). Line
    endings alone are not a change: a clone made under core.autocrlf=true holds CRLF files, and the replay may run with
    git's system configuration off."""
    done = subprocess.run(['git', '-C', str(craft), '-c', 'core.autocrlf=true', 'status', '--porcelain', '--ignored',
                           '--untracked-files=all', '--', *[f'plugins/{name}' for name in folders]],
                          capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise RunError(f'git status failed in the clone: {done.stderr.strip()}')
    return [line for line in done.stdout.splitlines() if line.strip()]


def own_copy(craft: Path, sha: str, folder: Path) -> Path:
    """The clone at its commit `sha`, history included, in `folder`, for one replay alone: what other programs write in
    the clone meanwhile (Python's caches, left by tests that read the same plugins) does not reach the run."""
    for args in (['clone', '-q', '--shared', '--no-checkout', str(craft), str(folder)],
                 ['-C', str(folder), '-c', 'advice.detachedHead=false', 'checkout', '-q', '--detach', sha]):
        done = subprocess.run(['git', *args], capture_output=True, text=True, check=False)
        if done.returncode != 0:
            raise RunError(f'the clone cannot be copied for the run: {done.stderr.strip()}')
    return folder


def previous_counts(adapter: Path, name: str, plugin) -> dict | None:
    """The counts of the entry's committed record when it is for another plugin version or hooks digest, else None."""
    path = adapter / 'allowed' / 'parity' / name
    try:
        record = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if record.get('plugin_version') == plugin.version and record.get('hooks_digest') == plugin.digest:
        return None
    counts = record.get('counts')
    return counts if isinstance(counts, dict) else None


def pinned_counts(adapter: Path, name: str, plugin) -> dict | None:
    path = adapter / 'allowed' / 'parity' / name
    try:
        record = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if record.get('plugin_version') == plugin.version and record.get('hooks_digest') == plugin.digest:
        return record.get('counts')
    return None


def _setting(craft: Path, adapter: Path, entries_module) -> dict:
    """What the replay reads before it runs: the targets, the corpora and the plugin roots, for a craft-collection
    clone or a fixture root."""
    if (craft / CASES).is_file():
        cases = load_cases(craft)
        roots = sorted(p for p in (craft / 'plugins').iterdir() if (p / '.claude-plugin' / 'plugin.json').is_file())
        corpus = drivers.Corpus('cases', '', CASES, tuple(cases['entries']), 'cases')
        return {'fixture': True, 'targets': cases['entries'], 'corpora': (corpus,), 'roots': roots}
    roots = [craft / 'plugins' / name for name in PLUGIN_FOLDERS if (craft / 'plugins' / name).is_dir()]
    return {'fixture': False, 'targets': dict(classes_module.ENTRIES), 'corpora': drivers.CORPORA, 'roots': roots}


def corpus_files(craft: Path, corpus: drivers.Corpus) -> list[Path]:
    if corpus.kind == 'cases':
        return [craft / CASES]
    files = [craft / corpus.path]
    if corpus.kind == 'uv':
        files += sorted((REPO / 'probes' / 'payloads' / 'opencode-2.2.5').glob('*.json'))
    return files


def rows_above(adapter: Path, targets: dict, wave: int) -> list[str]:
    """The entries of the adapter's current list whose wave is above `wave`, each with its wave: the rows a write
    capped at `wave` would remove. A missing list has none; an unreadable one is refused."""
    path = adapter / 'allowed' / 'opencode.toml'
    if not path.is_file():
        return []
    try:
        rows = tomllib.loads(path.read_text(encoding='utf-8')).get('row', [])
    except (OSError, ValueError) as error:
        raise RunError(f'the current list {path.name} cannot be read, so the rows a write would remove are '
                       f'unknown: {error}') from error
    entries = [row.get('entry') for row in rows if isinstance(row, dict)]
    return [f'{entry} (an entry of wave {targets[entry].wave})' for entry in entries
            if entry in targets and targets[entry].wave > wave]


def replay(craft: Path, adapter: Path, out: Path, selected: list[str] | None, *,
           use_cache: bool = True, accept_change: bool = False, wave: int | None = None,
           keep_rows: bool = False, part: tuple[str, tuple[int, int]] | None = None) -> tuple[list[dict], list[dict]]:
    """Run the replay; the records and their rows, in the order of the targets. `selected` None is the default
    selection: every target the adapter's wave carries. `wave` caps that wave and only narrows: a cap above the
    adapter's own wave, or a named entry of a later wave, is refused; with `keep_rows` (a write), so is a current list
    holding an entry of a later wave, whose row the write would remove. Each entry the cap leaves out is named.

    `part` (`part_name`) runs some of the calls of the default selection and writes records for their entries alone. The
    list stays the whole one, so each call meets the entries it meets in a whole run, which a named entry's does not. A
    part never reads or fills the cache."""
    run_id = f'{time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())}-{uuid.uuid4().hex[:8]}'
    entries_module = _load(adapter / 'entries.py', f'_parity_bridge_entries_{abs(hash(str(adapter)))}')
    setting = _setting(craft, adapter, entries_module)
    targets, corpora = setting['targets'], setting['corpora']
    if selected is not None:
        unknown = [entry for entry in selected if entry not in targets]
        if unknown:
            raise RunError(f'not a listed entry: {", ".join(unknown)}')
        later = [entry for entry in selected if wave is not None and targets[entry].wave > wave]
        if later:
            raise RunError(f'--wave {wave} leaves out the named entries: '
                           + ', '.join(f'{entry} (an entry of wave {targets[entry].wave})' for entry in later))
    if wave is not None and keep_rows:
        removed = rows_above(adapter, targets, wave)
        if removed:
            raise RunError(f'--write with --wave {wave} would remove rows of the current list, and the option never '
                           f'removes a row: {", ".join(removed)}')
    if setting['fixture']:
        sha, folders, before = tree_digest(craft), [], []
    else:
        sha = craft_commit(craft)
        folders = [root.name for root in setting['roots']]
        before = craft_status(craft, folders)
        changed = [line for line in before if not line.startswith('!! ')]
        if changed:
            raise RunError('the clone\'s plugin folders have changes, so no commit describes what would run:\n'
                           + '\n'.join(changed))
    digest = _load(adapter / 'allowed.py', f'_parity_bridge_allowed_{abs(hash(str(adapter)))}').adapter_digest(adapter)
    if digest is None:
        raise RunError('the adapter digest of the bridge folder is unreadable: one of its files is absent')
    package = cache_module.package_digest()
    store = cache_module.Cache(cache_module.records_folder() if use_cache and part is None else None)
    writer = cache_module.Cache(cache_module.records_folder() if part is None else None)
    base = Path(tempfile.gettempdir())
    with tempfile.TemporaryDirectory(prefix='parity-', dir=base, ignore_cleanup_errors=True) as folder:
        work = Path(folder) / 'run'
        work.mkdir()
        scrubbed = [(craft, '<craft>')]
        if not setting['fixture']:
            craft = own_copy(craft, sha, Path(folder) / 'craft')
            setting = _setting(craft, adapter, entries_module)
            before = craft_status(craft, folders)
            scrubbed.append((craft, '<craft>'))
        scrub = _Scrub([(work, '<run>'), *scrubbed, (Path.home(), '<home>'), (base, '<tmp>')])
        # The adapter's wave is read from its plan given a list of every target, so a run that names entries and
        # caps the wave starts from every target and narrows to the named entries once the wave is read.
        every = selected is None or wave is not None
        run = Run(craft, adapter, work, list(targets) if every else selected, targets=targets, corpora=corpora,
                  roots=setting['roots'], run_id=run_id)
        notes: list[str] = []
        try:
            carried = run.adapter_wave() if wave is not None or (
                selected is None and not setting['fixture']) else None
            if wave is not None and wave > carried:
                raise RunError(f'--wave {wave} is above this adapter\'s wave {carried}: the option only narrows the '
                               'entries the replay chooses')
            if selected is not None and every:
                run.select(selected)
            if selected is None:
                own = 99 if setting['fixture'] else carried  # a fixture root's adapter carries every entry

                def carries(entry: str, spec: classes_module.Spec) -> bool:
                    return spec.wave <= own and (spec.event not in ('PreToolUse', 'PostToolUse')
                                                 or bool(run.row_types(entry)))

                chosen = [entry for entry, spec in targets.items()
                          if carries(entry, spec) and (wave is None or spec.wave <= wave)]
                for entry, spec in targets.items():
                    if entry in chosen:
                        continue
                    if carries(entry, spec):
                        notes.append(f'{entry}: left out by --wave {wave} (an entry of wave {spec.wave}, which this '
                                     'adapter carries)')
                    else:
                        notes.append(f'{entry}: not replayed, since this adapter does not carry it (an adapter of '
                                     f'wave {own})')
                run.select(chosen)
            if part is not None:
                kind, run.uv_slice = part
                run.selected = [entry for entry in run.selected if (entry == UV_ENTRY) == (kind == 'uv')]
                run.rows = [row for row in run.rows if row['entry'] in run.selected]
            keys = {}
            hits = {}
            plugin_keys = [(p.name, p.version, p.digest) for p in run.plugins.values()]
            for entry in run.selected:
                files = [f for c in corpora if entry in c.entries for f in corpus_files(craft, c)]
                keys[entry] = cache_module.key(entry=entry, adapter_digest=digest, plugins=plugin_keys,
                                               opencode_version=VERSION,
                                               corpus_files=files, package_digest=package)
                found = store.lookup(keys[entry], entry)
                if found is not None:
                    hits[entry] = found
            for corpus in corpora:
                chosen = [entry for entry in corpus.entries if entry in run.selected]
                if not chosen or all(entry in hits for entry in chosen):
                    continue
                for entry in chosen:
                    hits.pop(entry, None)  # a corpus that runs judges every entry of it afresh
                started = time.monotonic()
                try:
                    if corpus.kind == 'uv':
                        run.replay_uv()
                    else:
                        run.replay_module(corpus)
                except RunError as error:
                    run.problems.setdefault(corpus.name, []).append(str(error))
                run.elapsed[corpus.name] = round(time.monotonic() - started, 1)
        finally:
            run.close()
        if setting['fixture']:
            after = ''
        else:
            try:
                after = '\n'.join(line for line in craft_status(craft, folders) if line not in set(before))
            except RunError as error:
                after = str(error)
        records = judge_records(run, adapter, digest, sha, hits, after, scrub, accept_change)
        rows = run.rows
    out.mkdir(parents=True, exist_ok=True)
    for entry, record in records.items():
        write_record(out / record_name(entry), record)
        if entry not in hits:
            writer.store(keys[entry], entry, record)
    for note in notes:
        print(note)
    return [records[entry] for entry in targets if entry in records], rows


def state_peers(entry: str, corpora, ran: set[str], judged: dict[str, str], targets: dict) -> list[str]:
    """The verdicts a state entry is judged through: those of the deciding and output entries of its own fixture (a
    corpus that holds it and ran in this run), judged in the run, itself left out."""
    mates = {e for corpus in corpora if entry in corpus.entries and corpus.name in ran for e in corpus.entries}
    return [judged[e] for e in targets if e in mates and e != entry and e in judged
            and ('decision' in targets[e].classes or 'output' in targets[e].classes)]


def judge_records(run: Run, adapter: Path, digest: str, sha: str, hits: dict, after: str, scrub,
                  accept_change: bool = False) -> dict:
    """One record per selected entry: deciding and output entries first, so a state entry reads their verdicts."""
    ran = {corpus.name for corpus in run.corpora if corpus.name in run.elapsed}
    beside = {e for e in run.judged if any(e in c.entries and c.name in ran for c in run.corpora)}
    chosen = [e for e in run.targets if e in run.selected or e in beside]
    order = [e for e in chosen if 'state' not in run.targets[e].classes]
    order += [e for e in chosen if 'state' in run.targets[e].classes]
    judged: dict[str, str] = {}
    records = {}
    for entry in order:
        spec = run.targets[entry]
        plugin = run.plugins[entry.split('/')[0]]
        check = None
        if spec.acceptance_check:
            check = {'name': spec.acceptance_check, 'record': find_live_record(spec.acceptance_check)}
        if entry in hits:
            record = cache_module.hit_record(hits[entry], craft_collection_sha=sha, run_id=run.run_id)
            record['elapsed_s'] = 0.0
            if check is not None:
                record['acceptance_check'] = check
            judged[entry] = record['verdict']
            records[entry] = record
            continue
        names = [c.name for c in run.corpora if entry in c.entries]
        skips = dict.fromkeys(convert.SKIPS, 0)
        for name in names:
            for key, value in run.skips.get(name, {}).items():
                skips[key] = skips.get(key, 0) + value
        peers = state_peers(entry, run.corpora, ran, judged, run.targets)
        pre_passed = all(verdict == 'pass' for verdict in peers) if peers else None
        acceptance = (check['name'], check['record']) if check is not None else None
        sliced = entry == UV_ENTRY and run.uv_slice[1] > 1  # the counts of a slice are no whole run's
        previous = None if sliced else previous_counts(adapter, record_name(entry), plugin)
        result = judge(entry, run.calls.get(entry, []), skips, listed_rows=list(LISTED_ROWS),
                       pinned=None if sliced else pinned_counts(adapter, record_name(entry), plugin),
                       pre_passed=pre_passed,
                       classes=spec.classes, acceptance=acceptance, previous=previous,
                       accept_change=accept_change, loss_rows=list(LOSS_ROWS))
        # A loss row's command and the refusal in its reason may name the run's folders: the record keeps the
        # placeholders, as its problems do, and a temporary folder a test made gets one stable name.
        result['listed_rows'] = [{key: stable_temp(scrub(value)) if isinstance(value, str) else value
                                  for key, value in row.items()} for row in result['listed_rows']]
        problems = [p for name in names for p in run.problems.get(name, [])]
        problems += run.enforcement.get((plugin.name, spec.event), []) + result['problems']
        if after:
            problems.append(f'the clone\'s plugin folders changed during the run:\n{after}')
        judged[entry] = 'fail' if problems else 'pass'
        record = {'craft_collection_sha': sha, 'plugin': plugin.name, 'plugin_version': plugin.version,
                  'hooks_digest': plugin.digest, 'opencode_version': run.plan_version, 'table_row': run.plan_version,
                  'adapter_digest': digest, 'counts': result['counts'], 'listed_rows': result['listed_rows'],
                  'elapsed_s': round(sum(run.elapsed.get(name, 0.0) for name in names), 1),
                  'parity_classes': list(spec.classes), 'run_id': run.run_id, 'verdict': judged[entry]}
        if sliced:
            record['slice'] = '/'.join(map(str, run.uv_slice))
        if check is not None:
            record['acceptance_check'] = check
        if previous is not None and accept_change and shrunk(result['counts'], previous):
            record['accepted_count_change'] = {'previous_counts': previous}
        if problems:
            record['problems'] = [scrub(problem) for problem in problems]
        if entry in run.selected:
            records[entry] = record
    return records


def write_adapter(adapter: Path, records: list[dict], rows: list[dict], wave: int | None = None) -> None:
    parity = adapter / 'allowed' / 'parity'
    parity.mkdir(parents=True, exist_ok=True)
    names = {row['parity_record'] for row in rows}
    for path in parity.glob('*.json'):
        if path.name not in names:
            path.unlink()
    by_name = {record_name(row['entry']): record for row, record in zip(rows, records)}
    for row in rows:
        write_record(parity / row['parity_record'], by_name[row['parity_record']])
    write_list(adapter / 'allowed' / 'opencode.toml', list_text(rows, wave))


def wave_number(text: str) -> int:
    try:
        number = int(text)
    except ValueError:
        number = 0
    if number < 1:
        raise argparse.ArgumentTypeError(f'a wave is a whole number from 1: {text!r}')
    return number


def main(argv: list[str] | None = None) -> int:
    from . import __doc__ as doc
    parser = argparse.ArgumentParser(prog='python -m toolframe.bridge.parity', description=(doc or '').split('\n')[0])
    parser.add_argument('--craft', required=True, help='the craft-collection clone whose hook scripts run, or a '
                                                       f'fixture root holding {CASES}')
    parser.add_argument('--adapter', required=True, help='the bridge folder whose plugin and runner are replayed')
    parser.add_argument('--out', required=True, help='the folder the parity records are written to')
    parser.add_argument('--write', action='store_true',
                        help='on a passing run, also write the records and the list rows into the adapter folder')
    parser.add_argument('--entry', action='append', default=[], help='replay only this entry (repeatable)')
    parser.add_argument('--part', type=part_name, default=None,
                        help="run a part of the default selection, its list still whole: `uv-K/N`, slice K of N of the "
                             "uv rule's calls, or `rest`, every other entry; not with --entry or --write")
    parser.add_argument('--no-cache', action='store_true', help='reuse no cached record; every entry is replayed')
    parser.add_argument('--wave', type=wave_number, default=None,
                        help="replay and write only the entries of this wave and earlier ones; it only narrows: a "
                             "wave above the adapter's own is refused, and with --write so is a current list holding "
                             'an entry of a later wave, whose row the write would remove')
    parser.add_argument('--accept-count-change', action='store_true',
                        help='at a new plugin version or hooks digest, accept replayed calls that dropped, skip '
                             'classes that grew or listed calls that rose beside the previous record; the record '
                             'names the previous counts')
    args = parser.parse_args(argv)
    if args.write and args.entry:
        print('--write writes the whole list, so it replays every entry: leave --entry out', file=sys.stderr)
        return 2
    if args.part and (args.write or args.entry):
        print('--part runs some of the default selection, so it goes with neither --entry nor --write', file=sys.stderr)
        return 2
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(encoding='utf-8', errors='replace')  # a problem may quote any text a test sends
    sys.dont_write_bytecode = True
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'  # no bytecode in the clone's hook folders, on either side
    craft, adapter = Path(args.craft).resolve(), Path(args.adapter).resolve()
    try:
        records, rows = replay(craft, adapter, Path(args.out), args.entry or None, use_cache=not args.no_cache,
                               accept_change=args.accept_count_change, wave=args.wave, keep_rows=args.write,
                               part=args.part)
    except RunError as error:
        message = str(error)
        print(f'the parity replay cannot run: {message}', file=sys.stderr)
        return 2
    passed = bool(records) and all(record['verdict'] == 'pass' for record in records)
    for record, row in zip(records, rows):
        counts = ', '.join(f'{key} {value}' for key, value in record['counts'].items())
        cached = f'; reused from {record["cached_from"]["record"]}' if record.get('cached_from') else ''
        print(f'{row["parity_record"]}: {record["verdict"]} ({counts}; {record["elapsed_s"]} s{cached})')
        for problem in record.get('problems', []):
            print(f'  {problem}')
    if args.write and passed:
        write_adapter(adapter, records, rows, args.wave)
        print(f'wrote {len(rows)} rows and their records into {adapter / "allowed"}')
    return 0 if passed else 1


COUNT_KEYS = COUNTS
