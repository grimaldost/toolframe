"""The typed bridge's runner: it runs the listed Claude Code hook entries for opencode, as their plugins publish them.

Run as `<python> -I runner.py <command> --options <options file>`, from this folder, on the standard library only.
`plan`, `pre`, `post` and `prompt` read one JSON object, the envelope, on stdin; `status` reads nothing. Every command
but `status` answers with exactly one JSON object on stdout and exits 0 whenever it answered, the decision being
inside the answer.

- The options file holds the plugin's own options: `plugin_roots` (absolute folders, each holding
  `.claude-plugin/plugin.json` and `hooks/hooks.json`), `data_folder`, `python` (the interpreter this runner runs
  under), `allowed_list` (the list file), and, in test homes only, `test_default_timeout_s` (it replaces the 60 s
  default timeout of an entry that has none) and `test_control` (it switches off the adapter's three refusals: an
  entry's failure, a listed plugin whose digest differs, and the `prompt not recorded` mark, for a paired control).
  `status` and every log line show either option whenever it is set.
- `plan` reads the roots, their versions and hooks digests, the list and the type table, and answers with the
  entries that will run per event and type, the watched types, the known tools of the running opencode version, the
  losses (every entry of a plugin with no row, of a version with no row, or not on the list) and the refusals (the
  types watched by a listed plugin whose digest differs). The running version is the one the envelope gives, which
  the plugin reads from its context; a version with no table row, or none at all, is planned as refusing every call
  of a watched type, since no known tool fills it.
- `pre` builds the PreToolUse payload, applies the canary's rule, checks the listed plugins' digests again, runs every
  listed entry for the call's type at once, and answers one decision: deny when an entry denied or failed, when a
  digest differs, or while the session's prompt mark stands; else none.
- `post` and `prompt` run the listed entries of their event and report the endings, since opencode cannot block
  there. `prompt` writes the session's mark before its entries run and clears it only when every listed
  UserPromptSubmit entry ended 0.
- An envelope whose event is not an object, whose event names no tool (`pre`, `post`), or whose prompt text is not a
  string (`prompt`) breaks the plugin's contract: the call is refused with `[toolframe bridge] the envelope ...` and
  the refusal `failure`, and `prompt` leaves the session's mark.
- `status` prints, for a person, the plan's entries and losses, the unknown tools the log holds, the refusals by
  failure, and the last ending of each entry.

Every command appends one JSON line to `<data_folder>/bridge-log.jsonl`.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

if os.name == 'nt':
    import msvcrt
else:
    import fcntl

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import canary  # noqa: E402
import entries  # noqa: E402
import payload  # noqa: E402
import shell_rule  # noqa: E402
import status  # noqa: E402

TAG = '[toolframe bridge]'
COMMANDS = ('plan', 'pre', 'post', 'prompt', 'status')
TABLE = HERE / 'tables' / 'opencode.toml'
LOG = 'bridge-log.jsonl'
LOG_LOCK = 'bridge-log.lock'
LOG_LOCK_WAIT_S = 10.0
MARKS = 'prompt-marks'
ADAPTER = 'adapter.json'
LAST_PLAN = 'last-plan.json'
EVENTS = {'pre': 'PreToolUse', 'post': 'PostToolUse', 'prompt': 'UserPromptSubmit'}
UNSAFE = re.compile(r'[^A-Za-z0-9_.-]')


# ---- options and the type table


def load_options(path: str) -> dict:
    try:
        options = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise entries.ReadError(f'the options file {path} cannot be read: {error}') from error
    if not isinstance(options, dict):
        raise entries.ReadError(f'the options file {path} holds no object')
    roots = options.get('plugin_roots')
    if not isinstance(roots, list) or not all(isinstance(r, str) and r for r in roots):
        raise entries.ReadError('the option plugin_roots is not a list of folders')
    for name in ('data_folder', 'allowed_list'):
        if not isinstance(options.get(name), str) or not options[name]:
            raise entries.ReadError(f'the option {name} is not set')
    return options


def test_options(options: dict) -> dict:
    found = {}
    value = options.get('test_default_timeout_s')
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        found['test_default_timeout_s'] = value
    if options.get('test_control') is True:
        found['test_control'] = True
    return found


def table_row(version: object) -> dict | None:
    data = tomllib.loads(TABLE.read_text(encoding='utf-8'))
    if data.get('schema') != 1:
        raise entries.ReadError(f'the type table {TABLE.name} is not of schema 1')
    for row in data.get('version', []):
        if isinstance(version, str) and row.get('opencode') == version:
            return row
    return None


# ---- the plan


@dataclass
class Runnable:
    entry: entries.Entry
    plugin: entries.Plugin
    types: list
    timeout_s: float


@dataclass
class Plan:
    ok: bool = True
    error: str = ''
    version: object = None
    version_source: object = None
    row: dict | None = None
    runnable: list = field(default_factory=list)
    losses: list = field(default_factory=list)
    refusals: list = field(default_factory=list)
    unrun: list = field(default_factory=list)  # (event, types) of listed rows that do not run: digest differs
    tests: dict = field(default_factory=dict)

    @property
    def watched(self) -> list:
        found = []
        for types in [r.types for r in self.runnable] + [r['types'] for r in self.refusals]:
            for name in types:
                if name not in found:
                    found.append(name)
        return found

    @property
    def known(self) -> list:
        return list(self.row.get('known', [])) if self.row else []

    @property
    def typed(self) -> dict:
        return dict(self.row.get('typed', {})) if self.row else {}

    @property
    def unfilled(self) -> list:
        filled = {spec.get('profile') for spec in self.typed.values()}
        return [name for name in self.watched if name not in filled]

    def type_of(self, tool: object) -> str | None:
        spec = self.typed.get(tool) if isinstance(tool, str) else None
        return spec.get('profile') if spec else None

    def answer(self) -> dict:
        return {
            'ok': self.ok,
            'harness_version': self.version,
            'harness_version_source': self.version_source,
            'entries': [{'entry': r.entry.id, 'event': r.entry.event, 'types': list(r.types),
                         'timeout_s': r.timeout_s} for r in self.runnable],
            'watched_types': self.watched,
            'known_tools': self.known,
            'unfilled_watched_types': self.unfilled,
            'losses': self.losses,
            'refusals': self.refusals,
            'test_options': self.tests,
            **({'error': self.error} if not self.ok else {}),
        }


def entry_timeout(entry: entries.Entry, tests: dict) -> float:
    if entry.timeout is not None:
        return entry.timeout
    return tests.get('test_default_timeout_s', entries.DEFAULT_TIMEOUT_S)


def build_plan(options: dict, version: object, version_source: object) -> Plan:
    tests = test_options(options)
    plan = Plan(version=version, version_source=version_source, tests=tests)
    control = tests.get('test_control', False)
    try:
        plan.row = table_row(version)
        rows = entries.read_list(Path(options['allowed_list']))
        plugins = [entries.read_plugin(Path(root)) for root in options['plugin_roots']]
    except (entries.ReadError, OSError, ValueError) as error:
        plan.ok, plan.error = False, str(error)
        return plan
    for plugin in plugins:
        named = [row for row in rows if row['plugin'] == plugin.name]
        listed = [row for row in named if row['plugin_version'] == plugin.version]

        def lose(entry: entries.Entry, why: str) -> None:
            plan.losses.append({'plugin': plugin.name, 'version': plugin.version, 'entry': entry.id, 'why': why})

        if not named:
            for entry in plugin.entries:
                lose(entry, 'the plugin has no row on the list')
            continue
        if not listed:
            versions = sorted({row['plugin_version'] for row in named})
            for entry in plugin.entries:
                lose(entry, f'version {plugin.version} has no row on the list (rows name {", ".join(versions)})')
            continue
        differs = [row for row in listed if row['hooks_digest'] != plugin.digest]
        if differs:
            types = []
            for row in listed:
                types += [name for name in row['types'] if name not in types]
            plan.refusals.append({'plugin': plugin.name, 'version': plugin.version, 'digest': plugin.digest,
                                  'listed_digest': differs[0]['hooks_digest'], 'types': types})
            if not control:
                plan.unrun += [(row['event'], list(row['types'])) for row in listed]
        for entry in plugin.entries:
            row = next((row for row in listed if entries.row_matches(row, entry)), None)
            if row is None:
                lose(entry, 'not on the list')
            elif not differs or control:
                plan.runnable.append(Runnable(entry, plugin, list(row['types']), entry_timeout(entry, tests)))
    return plan


# ---- the data folder: log, mark, adapter commit


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _lock(handle: int) -> bool:
    try:
        if os.name == 'nt':
            os.lseek(handle, 0, os.SEEK_SET)
            msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(handle: int) -> None:
    try:
        if os.name == 'nt':
            os.lseek(handle, 0, os.SEEK_SET)
            msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(handle, fcntl.LOCK_UN)
    except OSError:
        pass


def append_log(data: Path, line: dict) -> None:
    """Append one line under the log's lock (byte 0 of `bridge-log.lock`, exclusive), since an append is not atomic
    across processes on Windows; after LOG_LOCK_WAIT_S without the lock, the line is written anyway."""
    try:
        data.mkdir(parents=True, exist_ok=True)
        encoded = (json.dumps(line) + '\n').encode('utf-8')
        lock = os.open(data / LOG_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            deadline = time.monotonic() + LOG_LOCK_WAIT_S
            locked = _lock(lock)
            while not locked and time.monotonic() < deadline:
                time.sleep(0.01)
                locked = _lock(lock)
            try:
                handle = os.open(data / LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
                try:
                    os.write(handle, encoded)
                finally:
                    os.close(handle)
            finally:
                if locked:
                    _unlock(lock)
        finally:
            os.close(lock)
    except OSError:
        pass  # The log is evidence beside the decision; losing a line changes no decision.


def mark_path(data: Path, root_id: object) -> Path | None:
    """The mark's path for a root session, or None when the id names no mark: not a string, or a name that would be
    empty or only dots, which would name the marks folder or one above it."""
    if not isinstance(root_id, str):
        return None
    name = UNSAFE.sub('_', root_id)
    if not name.strip('.'):
        return None
    return data / MARKS / name


NO_MARK = (f'{TAG} the root session id names no prompt mark (it is empty, only dots, or not a string), so the '
           'session\'s prompt record cannot be kept and the call is refused')


def write_mark(data: Path, root_id: object, cause: str) -> None:
    path = mark_path(data, root_id)
    if path is None:
        raise ValueError(NO_MARK)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'time': now(), 'cause': cause}), encoding='utf-8')


def git_commit(folder: Path) -> tuple[str | None, str]:
    """toolframe's commit, read from the git files of the repository holding `folder`, or (None, 'unreadable').

    The commit is read only when `folder` is that repository's `toolframe/bridge`; a bridge folder anywhere else
    records none."""
    for parent in [folder, *folder.parents]:
        dotgit = parent / '.git'
        if dotgit.exists():
            break
    else:
        return None, 'unreadable'
    if os.path.normcase(str(folder)) != os.path.normcase(str(parent / 'toolframe' / 'bridge')):
        # A bridge folder anywhere but toolframe/bridge sits in some other repository, whose commit is not toolframe's.
        return None, 'unreadable'
    try:
        if dotgit.is_file():
            found = re.match(r'gitdir:\s*(.+)', dotgit.read_text(encoding='utf-8').strip())
            gitdir = Path(found.group(1).strip())
            gitdir = gitdir if gitdir.is_absolute() else parent / gitdir
        else:
            gitdir = dotgit
        common = gitdir
        if (gitdir / 'commondir').is_file():
            named = Path((gitdir / 'commondir').read_text(encoding='utf-8').strip())
            common = named if named.is_absolute() else gitdir / named
        head = (gitdir / 'HEAD').read_text(encoding='utf-8').strip()
        sha = head
        if head.startswith('ref:'):
            ref = head[4:].strip()
            sha = None
            for base in (gitdir, common):
                if (base / ref).is_file():
                    sha = (base / ref).read_text(encoding='utf-8').strip()
                    break
            if sha is None and (common / 'packed-refs').is_file():
                for line in (common / 'packed-refs').read_text(encoding='utf-8').splitlines():
                    parts = line.split()
                    if len(parts) == 2 and parts[1] == ref:
                        sha = parts[0]
        if sha and re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', sha):
            return sha, f'the git files of {parent}'
    except (OSError, AttributeError, ValueError):
        pass
    return None, 'unreadable'


def keep_adapter(data: Path) -> dict:
    sha, source = git_commit(HERE)
    kept = {'adapter': sha, 'source': source, 'bridge': str(HERE)}
    try:
        data.mkdir(parents=True, exist_ok=True)
        (data / ADAPTER).write_text(json.dumps(kept), encoding='utf-8')
    except OSError:
        pass
    return kept


def read_adapter(data: Path) -> str | None:
    """The kept commit, read again when it was kept for another bridge folder or cannot be read."""
    try:
        kept = json.loads((data / ADAPTER).read_text(encoding='utf-8'))
        if isinstance(kept, dict) and kept.get('bridge') == str(HERE):
            return kept.get('adapter')
    except (OSError, ValueError):
        pass
    return keep_adapter(data)['adapter']


# ---- the commands


def event_of(envelope: dict) -> dict:
    event = envelope.get('event')
    return event if isinstance(event, dict) else {}


def envelope_problem(command: str, envelope: dict) -> str | None:
    """Why the envelope of a `pre`, `post` or `prompt` cannot be read as the plugin's contract writes it, or None."""
    event = envelope.get('event')
    if not isinstance(event, dict):
        return f'{TAG} the envelope\'s event is not an object, so the call cannot be read'
    if command in ('pre', 'post'):
        tool = event.get('tool')
        if not isinstance(tool, str) or not tool:
            return f'{TAG} the envelope\'s event names no tool, so the call cannot be typed'
        return None
    prompt = event.get('prompt')
    text = prompt.get('text') if isinstance(prompt, dict) else prompt
    if not isinstance(text, str):
        return f'{TAG} the envelope\'s event holds no prompt text, so the prompt cannot be read'
    return None


def shell_answer(envelope: dict, kind: str | None) -> str | None:
    if kind != 'shell':
        return None
    inputs = envelope.get('shell_inputs')
    inputs = inputs if isinstance(inputs, dict) else {}
    return shell_rule.program(envelope.get('harness_version'), inputs.get('config_shell'), inputs.get('env_shell'))


def jobs_for(plan: Plan, event_name: str, kind: str | None, data: Path, body: dict, cwd: object) -> list[dict]:
    text = json.dumps(body).encode('utf-8')
    env = dict(os.environ)
    process_cwd = cwd if isinstance(cwd, str) and Path(cwd).is_dir() else None
    chosen = [r for r in plan.runnable if r.entry.event == event_name
              and (event_name == 'UserPromptSubmit' or (kind is not None and kind in r.types))]
    return [{'entry': r.entry, 'root': r.plugin.root, 'data': data / 'plugins' / r.plugin.name, 'payload': text,
             'env': env, 'cwd': process_cwd, 'timeout_s': r.timeout_s} for r in chosen]


def unrun_listed(plan: Plan, event_name: str, kind: str | None) -> bool:
    return any(event == event_name and (event_name == 'UserPromptSubmit' or kind in types)
               for event, types in plan.unrun)


def log_line(plan: Plan | None, command: str, envelope: dict, *, call_id=None, tool=None, kind=None, endings=(),
             decision=None, refusals=(), tests: dict | None = None) -> dict:
    event = event_of(envelope)
    return {'time': now(), 'source': 'runner', 'command': command, 'native_session_id': event.get('sessionID'),
            'root_session_id': payload.session_id(envelope) if event else None,
            'root_lookup': envelope.get('root_lookup') if event else None, 'call_id': call_id, 'tool': tool,
            'type': kind, 'entries': list(endings), 'decision': decision,
            'losses': plan.losses if plan else [], 'refusals': list(refusals),
            'test_options': plan.tests if plan else (tests or {})}


def run_plan(options: dict, envelope: dict, data: Path) -> dict:
    plan = build_plan(options, envelope.get('harness_version'), envelope.get('harness_version_source'))
    keep_adapter(data)
    answer = plan.answer()
    try:
        (data / LAST_PLAN).write_text(json.dumps(answer), encoding='utf-8')
    except OSError:
        pass
    append_log(data, log_line(plan, 'plan', envelope, refusals=plan.refusals))
    return answer


def run_pre(options: dict, envelope: dict, data: Path) -> dict:
    event = event_of(envelope)
    plan = build_plan(options, envelope.get('harness_version'), envelope.get('harness_version_source'))
    tool, call_id = event.get('tool'), event.get('id')
    kind = plan.type_of(tool)
    control = plan.tests.get('test_control', False)

    def finish(decision: str, reasons: list, endings: list, refusals: list) -> dict:
        append_log(data, log_line(plan, 'pre', envelope, call_id=call_id, tool=tool, kind=kind, endings=endings,
                                  decision=decision, refusals=refusals))
        return {'decision': decision, 'reasons': reasons, 'entries': endings, 'refusals': refusals}

    problem = envelope_problem('pre', envelope)
    if problem:
        return finish('deny', [problem], [], ['failure'])
    if not plan.ok:
        return finish('deny', [f'{TAG} the plan failed: {plan.error}'], [], ['failure'])
    if plan.row is None and plan.watched:
        return finish('deny', [f'{TAG} opencode {plan.version} has no row in the type table, so no known tool fills '
                               f'the watched types {", ".join(plan.watched)}'], [], ['failure'])
    typed = plan.typed.get(tool) if kind else None
    if kind == 'shell':
        # With no string command the payload would carry no profile, and the gates would find no call to judge.
        raw_input = event.get('input')
        field_name = (typed or {}).get('command_field', 'command')
        if not isinstance(raw_input, dict) or not isinstance(raw_input.get(field_name), str):
            return finish('deny', [f"{TAG} the shell call's command cannot be read"], [], ['failure'])
    body = payload.pre_tool_use(envelope, typed=typed, shell=shell_answer(envelope, kind), adapter=read_adapter(data))
    tool_input = event.get('input') if isinstance(event.get('input'), dict) else {}
    if kind == 'shell' and canary.denies(tool_input.get('command'), body.get('cwd')):
        return finish('deny', [canary.REASON], [], ['canary'])
    if kind is None:
        return finish('none', [], [], [])
    differs = [r for r in plan.refusals if kind in r['types']]
    if differs and not control:
        reasons = [f'{TAG} {r["plugin"]} {r["version"]}: its hooks digest {r["digest"]} is not the listed '
                   f'{r["listed_digest"]}, so calls of the types its listed entries watch are refused until the '
                   'parity test admits it' for r in differs]
        return finish('deny', reasons, [], ['digest'])
    endings = entries.run_all(jobs_for(plan, 'PreToolUse', kind, data, body, envelope.get('agent_folder')))
    reasons, refusals = [], []
    for ending in endings:
        if ending['ending'] in ('deny', 'ask'):
            reasons.append(ending['reason'])
        elif ending['ending'] == 'failure' and not control:
            reasons.append(f'{TAG} {ending["entry"]} {ending["reason"]}')
            if 'failure' not in refusals:
                refusals.append('failure')
    mark = mark_path(data, payload.session_id(envelope))
    if kind in plan.watched and mark is None:
        reasons.append(NO_MARK)
        if 'failure' not in refusals:
            refusals.append('failure')
    elif kind in plan.watched and mark.exists() and not control:
        try:
            cause = json.loads(mark.read_text(encoding='utf-8')).get('cause', '')
        except (OSError, ValueError, AttributeError):
            cause = 'the mark cannot be read'
        reasons.append(f'{TAG} prompt not recorded: the last prompt of this session did not run every listed '
                       f'UserPromptSubmit entry to exit 0 ({cause}), so calls of watched types are refused until a '
                       'later prompt is recorded')
        refusals.append('mark')
    return finish('deny' if reasons else 'none', reasons, endings, refusals)


def run_post(options: dict, envelope: dict, data: Path) -> dict:
    event = event_of(envelope)
    plan = build_plan(options, envelope.get('harness_version'), envelope.get('harness_version_source'))
    tool, call_id = event.get('tool'), event.get('id')
    kind = plan.type_of(tool)
    endings: list = []
    clean = plan.ok
    problem = envelope_problem('post', envelope)
    if problem:
        append_log(data, log_line(plan, 'post', envelope, call_id=call_id, tool=tool, kind=kind,
                                  refusals=['failure']))
        return {'entries': [], 'clean': False, 'reasons': [problem], 'refusals': ['failure']}
    if plan.ok and kind is not None:
        typed = plan.typed.get(tool)
        body = payload.post_tool_use(envelope, typed=typed, shell=shell_answer(envelope, kind),
                                     adapter=read_adapter(data))
        endings = entries.run_all(jobs_for(plan, 'PostToolUse', kind, data, body, envelope.get('agent_folder')))
        clean = all(e['exit_code'] == 0 for e in endings) and not unrun_listed(plan, 'PostToolUse', kind)
    append_log(data, log_line(plan, 'post', envelope, call_id=call_id, tool=tool, kind=kind, endings=endings))
    return {'entries': endings, 'clean': clean}


def run_prompt(options: dict, envelope: dict, data: Path) -> dict:
    event = event_of(envelope)
    root_id = payload.session_id(envelope)
    if mark_path(data, root_id) is None:
        append_log(data, log_line(None, 'prompt', envelope, call_id=event.get('messageID'), refusals=['failure'],
                                  tests=test_options(options)))
        return {'entries': [], 'clean': False, 'reasons': [NO_MARK], 'refusals': ['failure']}
    write_mark(data, root_id, 'the prompt entries were running')
    plan = build_plan(options, envelope.get('harness_version'), envelope.get('harness_version_source'))
    problem = envelope_problem('prompt', envelope)
    if problem:
        write_mark(data, root_id, problem)
        append_log(data, log_line(plan, 'prompt', envelope, call_id=event.get('messageID'), refusals=['failure']))
        return {'entries': [], 'clean': False, 'reasons': [problem], 'refusals': ['failure']}
    endings: list = []
    clean = False
    cause = f'the plan failed: {plan.error}'
    if plan.ok:
        body = payload.user_prompt_submit(envelope, adapter=read_adapter(data))
        endings = entries.run_all(jobs_for(plan, 'UserPromptSubmit', None, data, body, envelope.get('agent_folder')))
        unrun = unrun_listed(plan, 'UserPromptSubmit', None)
        clean = all(e['exit_code'] == 0 for e in endings) and not unrun
        failed = [f'{e["entry"]} {e["reason"] or e["ending"]}' for e in endings if e['exit_code'] != 0]
        cause = '; '.join(failed + (['a listed plugin whose digest differs did not run'] if unrun else []))
    if clean:
        mark_path(data, root_id).unlink(missing_ok=True)  # an id that names no mark returned above
    else:
        write_mark(data, root_id, cause)
    append_log(data, log_line(plan, 'prompt', envelope, call_id=event.get('messageID'), endings=endings))
    return {'entries': endings, 'clean': clean}


def run_status(options_path: str) -> str:
    try:
        options = load_options(options_path)
    except entries.ReadError as error:
        return f'toolframe bridge status\nthe options cannot be read: {error}\n'
    data = Path(options['data_folder'])
    try:
        last = json.loads((data / LAST_PLAN).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        last = {}
    plan = build_plan(options, last.get('harness_version'), last.get('harness_version_source'))
    try:
        lines = [json.loads(line) for line in (data / LOG).read_text(encoding='utf-8').splitlines() if line.strip()]
    except (OSError, ValueError):
        lines = []
    text = status.render(plan.answer(), lines, options_path=options_path, planned=bool(last),
                         adapter=read_adapter(data))
    append_log(data, log_line(plan, 'status', {}))
    return text


FAILED_ANSWERS = {
    'plan': lambda error: {'ok': False, 'error': error, 'harness_version': None, 'entries': [], 'watched_types': [],
                           'known_tools': [], 'unfilled_watched_types': [], 'losses': [], 'refusals': [],
                           'test_options': {}},
    'pre': lambda error: {'decision': 'deny', 'reasons': [f'{TAG} the runner failed: {error}'], 'entries': [],
                          'refusals': ['failure']},
    'post': lambda error: {'entries': [], 'clean': False},
    'prompt': lambda error: {'entries': [], 'clean': False},
}


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[0] not in COMMANDS or argv[1] != '--options':
        print(f'usage: runner.py <{"|".join(COMMANDS)}> --options <options file>', file=sys.stderr)
        return 2
    command, options_path = argv[0], argv[2]
    # No command search of this process, or of an entry it starts, looks in the current folder.
    os.environ[entries.NO_CWD_SEARCH] = '1'
    if command == 'status':
        sys.stdout.write(run_status(options_path))
        return 0
    try:
        options = load_options(options_path)
        envelope = json.loads(sys.stdin.read())
        if not isinstance(envelope, dict):
            raise ValueError('the envelope is not a JSON object')
        data = Path(options['data_folder'])
        handler = {'plan': run_plan, 'pre': run_pre, 'post': run_post, 'prompt': run_prompt}[command]
        answer = handler(options, envelope, data)
    except Exception as error:  # noqa: BLE001 - every failure is answered, so the plugin can refuse on it.
        answer = FAILED_ANSWERS[command](f'{type(error).__name__}: {error}')
    sys.stdout.write(json.dumps(answer) + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
