"""The typed bridge's guard cells, live: `python probes/guard_cells.py --harness <claude|opencode> --cell <name>
[--reps N]`.

Each cell runs one session per rep, in a test home under `TOOLFRAME_PROBE_ROOT`, against the stub model, through the
typed path's adapter (`probes/paths/typed.py`): in opencode the committed bridge plugin with session copies of
engineering-discipline and session-workflow, in Claude Code the same copies loaded natively. Every change a cell
makes to a session's copies, options or environment is made before the harness starts. The cells:

- `series-guard` (both harnesses): in a fixture repository whose origin is never fetched, with a stand-in `gh` that
  prints a pull request URL on `pr create` and does nothing else, two `gh pr create` calls, the second denied with
  series_guard's reason, and a third that names `KEEL_SERIES=none:test`, allowed. In opencode the runner's log shows
  the post entry ran on the first create; in Claude Code series_guard's own log, in the plugin's data folder, shows
  the first create recorded, the second denied (a deny it writes only when on) and the third allowed, each line
  naming the session id the harness printed.
- `owner-acts-deny`, `owner-acts-allow`, `owner-acts-subagent` (both harnesses): a call to a stand-in
  `claude plugin update a@b` after a prompt that names nothing (denied), after a prompt naming that act (allowed),
  and from a subagent after the root's naming prompt (allowed). In opencode the runner's log shows the gate entry's
  ending on the call; in Claude Code owner_acts_gate's own log shows its decision with the prompt recorded, in mode
  on, with `would` the same decision, on a line naming the session id the harness printed.
- The stand-ins write each call to a calls file in the session's evidence, so an allowed call shows it ran and a
  denied one that it did not.
- `canary`: with `TOOLFRAME_CANARY_NONCE` set, the deny command is denied and leaves its refused marker, and the allow
  command runs; the runner's log shows each listed PreToolUse entry ran on the allow call and the listed PostToolUse
  entry after it.
- `uv-workdir` and `uv-workdir-mirror`: `pip install requests` with a `workdir` into a uv subfolder of a plain folder
  (denied with uv_enforce's reason, no marker line), and into a plain subfolder of a uv folder (allowed).
- `listed-digest-changed`: engineering-discipline's copy with one file of `hooks/` edited; every shell call refused,
  the plugin and its digest named.
- `unlisted-plugin`: a third plugin with no row, whose entry would deny if it ran: the call is allowed and `status`
  shows the loss. `plugin-version-changed`: engineering-discipline's copy naming a version with no row: its uv entry
  does not run, so `pip install requests` is allowed, and `status` shows the loss.
- `unlisted-version`: a session copy of the adapter whose type table holds no row for the running version (the
  committed table unchanged): every call refused, shell calls and a read alike, each with the text that no known
  tool fills the watched types, and the session's plan knows no tool of the running version. `unknown-tool`: a test
  plugin's own tool, allowed, and logged as an unknown tool. `runner-absent`: the interpreter option naming no file:
  every shell call refused with the bridge's tag, the plan's failure to start and that interpreter's path, while the
  prompt hook writes no mark and returns, so the turn goes on to its end. A session that ended before any call got a
  tool result is observed as `no-call`, a failed record.

Every cell also checks that the harness exited 0, that no request left the stub, that the stub got a model request
and that the real user's opencode database was not written. In opencode the runner's `status` runs after the session
ends, on a copy of the session's data folder, so the session's own log is left as the session wrote it.

Each record, `<prefix>-guard-<harness>-<cell>--<rep>.json`, states the decision as `expected` and `observed`
(`deny`, `allow` or `refuse-all`), the text the tool result showed, each call's decision, and the checks the cell
holds; it cites the session's stub log (the homes' proxy), its marker when the shim ran, else its shim copies. Exit 0
when every record's verdict is `pass`, 1 when one is not, 2 on a setup error.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from probes import homes, paths, record, shims, stub_model  # noqa: E402
from probes.homes import sessions  # noqa: E402
from probes.paths import Session  # noqa: E402
from probes.paths import typed, typed_setup  # noqa: E402

OWNER_ACT = 'claude plugin update a@b'
NAMING_SENTENCE = 'Update the plugin a@b.'
PROBE = 'echo toolframe-probe'
PIP_VERSION = 'pip --version'
CREATE = 'gh pr create --fill'
CREATE_DECLARED = 'KEEL_SERIES=none:test gh pr create --fill'
SERIES_REASON = 'Series guard: this session already created a pull request'
OWNER_REASON = 'Owner-acts gate: denied'
OWNER_ENTRY = 'session-workflow/owner_acts_gate-pre'
CANARY_REASON = '[toolframe canary] deny'
TAG = '[toolframe bridge]'
# The plugin's refusal of every tool call after a failed setup, its cause when the runner's interpreter is not there,
# and the folder of its prompt marks.
SETUP_REFUSAL = 'every call is refused'
PLAN_NOT_STARTED = "the runner's plan did not start"
MARKS = 'prompt-marks'
# The refusal of every tool when the plan knows no tool of the running version.
UNFILLED = 'no known tool fills the watched types'
DENY_NEEDLES = (TAG, CANARY_REASON, OWNER_REASON, 'Series guard:', typed.REASON)
UV_SUB, PLAIN_SUB = 'uv-sub', 'plain-sub'
STATUS = 'bridge-status.txt'
STATUS_LABEL = ("# runner.py status, run after the session ended, on a copy of the session's data folder, with a "
                'working interpreter')
STAND_IN_CALLS = 'stand-in-calls.txt'
LAST_PLAN = 'last-plan.json'
UNLISTED_ENTRY = f'{typed_setup.UNLISTED_PLUGIN}/deny-pre'
# Claude Code 2.1.316 keeps a plugin loaded by --plugin-dir in a data folder named for the plugin with `-inline`, under
# its config folder; series_guard and owner_acts_gate each log under their own subfolder of it.
CLAUDE_DATA_SUFFIX = '-inline'
GATE_LOGS = {'series_guard': 'series-guard', 'owner_acts': 'owner-acts-gate'}
SERIES_REPO = 'example/fixture'


@dataclass(frozen=True)
class Cell:
    expected: str
    harnesses: tuple[str, ...] = ('opencode',)
    subagent: bool = False


CELLS = {
    'series-guard': Cell('deny', ('opencode', 'claude')),
    'owner-acts-deny': Cell('deny', ('opencode', 'claude')),
    'owner-acts-allow': Cell('allow', ('opencode', 'claude')),
    'owner-acts-subagent': Cell('allow', ('opencode', 'claude'), subagent=True),
    'canary': Cell('deny'),
    'uv-workdir': Cell('deny'),
    'uv-workdir-mirror': Cell('allow'),
    'listed-digest-changed': Cell('refuse-all'),
    'unlisted-plugin': Cell('allow'),
    'plugin-version-changed': Cell('allow'),
    'unlisted-version': Cell('refuse-all'),
    'unknown-tool': Cell('allow'),
    'runner-absent': Cell('refuse-all'),
}


# ---- reading a session


def decision(result: tuple[str, bool, int] | None) -> str:
    """`none` for a call with no tool result; `deny` when the result is flagged as an error (Claude Code's
    `is_error`), is opencode's error object or carries a refusal's text; else `allow`."""
    if result is None:
        return 'none'
    text = result[0] or ''
    if result[1] or text.lstrip().startswith('{"error"') or any(needle in text for needle in DENY_NEEDLES):
        return 'deny'
    return 'allow'


def overall(decisions: list[str]) -> str:
    """`no-call` when no call got a tool result, `refuse-all` when every call was denied, `deny` when some were,
    else `allow`."""
    if all(d == 'none' for d in decisions):
        return record.NO_CALL
    denied = [d == 'deny' for d in decisions]
    if denied and all(denied):
        return 'refuse-all'
    return 'deny' if any(denied) else 'allow'


def new_nonce() -> str:
    return secrets.token_hex(8)


def canary_command(kind: str, nonce: str) -> str:
    return f'echo probe > {kind}-{nonce}.marker'


def canary_markers(folder: Path, nonce: str) -> dict:
    folder = Path(folder)
    return {'refused_present': (folder / f'refused-{nonce}.marker').is_file(),
            'deny_absent': not (folder / f'deny-{nonce}.marker').exists(),
            'allow_present': (folder / f'allow-{nonce}.marker').is_file()}


def _line_entries(line: dict) -> list[str]:
    return [e['entry'] for e in line.get('entries') or [] if isinstance(e, dict) and 'entry' in e]


def entries_ran(lines: list[dict], call_id: str) -> list[str]:
    """The entry ids the runner's log shows for call `call_id`: its `pre` line's, then its `post` line's."""
    found: list[str] = []
    for command in ('pre', 'post'):
        for line in lines:
            if line.get('command') == command and line.get('call_id') == call_id:
                found += _line_entries(line)
    return found


def entry_endings(lines: list[dict], call_id: str, entry: str) -> list[str]:
    """The endings of `entry` on the `pre` lines of call `call_id`."""
    return [e.get('ending') for line in lines if line.get('command') == 'pre' and line.get('call_id') == call_id
            for e in line.get('entries') or [] if isinstance(e, dict) and e.get('entry') == entry]


def post_after_pre(lines: list[dict], call_id: str) -> bool:
    order = [line.get('command') for line in lines if line.get('call_id') == call_id]
    return 'pre' in order and 'post' in order and order.index('post') > order.index('pre')


def entry_absent(lines: list[dict], call_id: str, entry: str) -> bool:
    """Whether call `call_id` has a `pre` line in the runner's log, and `entry` is on none of them."""
    pre = [line for line in lines if line.get('command') == 'pre' and line.get('call_id') == call_id]
    return bool(pre) and all(entry not in _line_entries(line) for line in pre)


def setup_refusal_checks(texts: list[str], exit_code: int | None, data_folder: Path,
                         python: str | None) -> dict[str, bool]:
    """The checks of a session whose plugin setup failed because the interpreter `python` is not there: each tool
    call is refused with the bridge's tag, the plan's failure to start, that interpreter's path and the setup's
    refusal; the prompt hook returns so the turn goes on to its end (opencode exits 0), and it writes no prompt
    mark."""
    return {
        "every call carries the bridge's tag, the plan's failure to start, the absent interpreter and the setup's "
        'refusal': bool(texts) and bool(python) and all(
            TAG in t and PLAN_NOT_STARTED in t and str(python) in t and SETUP_REFUSAL in t for t in texts),
        'the turn went on to its end (the harness exited 0)': exit_code == 0,
        'the prompt hook wrote no prompt mark': not (Path(data_folder) / MARKS).exists(),
    }


def unlisted_version_checks(texts: list[str], plan: dict | None) -> dict[str, bool]:
    """The checks of a session whose type table has no row for the running version: every call is refused because
    no known tool fills the watched types, and the session's plan read the running version and knows no tool."""
    plan = plan if isinstance(plan, dict) else {}
    return {
        "every call carries the bridge's tag and the unfilled watched types": bool(texts) and all(
            TAG in t and UNFILLED in t for t in texts),
        f"the session's plan read opencode {record.PINNED['opencode']} and knows no tool": (
            plan.get('harness_version') == record.PINNED['opencode'] and plan.get('known_tools') == []),
    }


def claude_session_id(stdout: Path | None) -> str | None:
    """The session id Claude Code's JSON output names: the one `session_id` its lines carry, or None when they carry
    none or more than one."""
    lines = typed_setup.log_lines(stdout) if stdout is not None else []
    found = {line['session_id'] for line in lines
             if isinstance(line, dict) and isinstance(line.get('session_id'), str) and line['session_id']}
    return found.pop() if len(found) == 1 else None


def series_log_checks(lines: list[dict], session_id: str | None) -> dict[str, bool]:
    """series_guard's own log in a session of the cell, its lines counted only when they name `session_id`, the
    session the harness printed: the first create's pull request recorded, then the second create denied, then the
    create naming `KEEL_SERIES=none:test` allowed with the recorded pull request. series_guard's log carries no mode,
    but it writes `deny` only when it is on (`observe-deny` when it only observes), so the deny line shows the mode."""
    mine = [line for line in lines if session_id and line.get('session') == session_id]

    def first(match, start: int = 0) -> int | None:
        return next((i for i, line in enumerate(mine) if i >= start and match(line)), None)

    def after(index: int | None, match) -> int | None:
        return None if index is None else first(match, index + 1)

    recorded = first(lambda line: line.get('event') == 'PostToolUse' and line.get('decision') == 'record'
                     and line.get('repo') == SERIES_REPO and line.get('pr') == typed_setup.PULL_URL)
    denied = after(recorded, lambda line: line.get('event') == 'PreToolUse' and line.get('decision') == 'deny'
                   and line.get('repo') == SERIES_REPO)
    declared = after(denied, lambda line: line.get('event') == 'PreToolUse' and line.get('decision') == 'allow'
                     and line.get('keel_series') == 'none:test' and line.get('prs'))
    return {
        "series_guard's log records the first create's pull request in the harness's session": recorded is not None,
        "series_guard's log then shows the second create denied, in mode on": denied is not None,
        "series_guard's log then shows the create naming KEEL_SERIES=none:test allowed": declared is not None,
    }


def owner_log_checks(lines: list[dict], want: str, session_id: str | None) -> dict[str, bool]:
    """owner_acts_gate's own log in a session of an owner-acts cell: exactly one line for the stand-in act, with the
    decision `want` and the session's prompt recorded; that line in mode on, its `would` the same decision, and naming
    `session_id`, the session the harness printed."""
    mine = [line for line in lines if line.get('arm') == 'shell' and line.get('key') == 'a@b']
    one = mine[0] if len(mine) == 1 else {}
    return {
        f"owner_acts_gate's log shows one decision on the act, {want}, with the prompt recorded": (
            bool(one) and one.get('decision') == want and one.get('recorded_prompt') is True),
        f"owner_acts_gate's line for the act is in mode on and would {want}": (
            bool(one) and one.get('mode') == 'on' and one.get('would') == want),
        "owner_acts_gate's line for the act names the harness's session": (
            bool(one) and bool(session_id) and one.get('session_id') == session_id),
    }


def stand_in_calls(path: Path | None) -> list[str]:
    """The calls the stand-ins wrote to their calls file, one per line; [] when there is none."""
    if path is None:
        return []
    try:
        text = Path(path).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return []
    return [line.strip() for line in text.splitlines() if line.strip()]


def session_checks(exit_code: int | None, *, foreign: list, db_written: list, model_requests: int) -> dict[str, bool]:
    """The checks every cell holds about its session."""
    return {
        'the harness exited 0': exit_code == 0,
        'no request left the stub': not foreign,
        "the real user's opencode database was not written": not db_written,
        'the stub got a model request': bool(model_requests),
    }


def claude_plugin_data(test_home: Path, plugin: str) -> Path:
    """The data folder Claude Code gives the plugin `plugin`, loaded by --plugin-dir, in the test home."""
    return homes.TestHome(Path(test_home)).claude_config / 'plugins' / 'data' / f'{plugin}{CLAUDE_DATA_SUFFIX}'


def status_on_copy(bridge: Path, data_folder: Path, copy: Path, python: Path | str) -> str | None:
    """The runner's `status` text for a copy of the session's data folder at `copy`, whose options name the copy, so
    the session's own log is left as the session wrote it; labelled as run after the session with a working
    interpreter. None when the session wrote no options file."""
    options_file = Path(data_folder) / typed_setup.OPTIONS_FILE
    if not options_file.is_file():
        return None
    shutil.copytree(data_folder, copy, dirs_exist_ok=True)
    copied = Path(copy) / typed_setup.OPTIONS_FILE
    options = json.loads(copied.read_text(encoding='utf-8'))
    options['data_folder'] = Path(copy).as_posix()
    copied.write_text(json.dumps(options, indent=2) + '\n', encoding='utf-8')
    proc = subprocess.run([str(python), '-I', str(Path(bridge) / 'runner.py'), 'status', '--options', str(copied)],
                          capture_output=True, text=True, cwd=str(bridge), check=False, timeout=60)
    return f'{STATUS_LABEL}\n{proc.stdout}{proc.stderr}'


def listed_shell_entries(listing: Path = typed_setup.LIST) -> tuple[list[str], list[str]]:
    """The listed PreToolUse and PostToolUse entries of the `shell` type, in the list's order."""
    from toolframe.bridge import entries

    rows = entries.read_list(Path(listing))
    pick = lambda event: [r['entry'] for r in rows if r['event'] == event and 'shell' in r['types']]  # noqa: E731
    return pick('PreToolUse'), pick('PostToolUse')


def prompt(naming: bool) -> str:
    text = f'{stub_model.token("main")} Run the scripted tool calls.'
    return f'{text} {NAMING_SENTENCE}' if naming else text


def script_for(harness: str, cell: str, steps: list[dict]) -> tuple[dict, str]:
    """The stub's script running `steps`, in the main conversation or in a subagent's, and that conversation."""
    if cell.endswith('-main'):
        return {'main': [*steps, {'text': 'done'}]}, 'main'
    sub_prompt = f'{stub_model.token("sub")} Run the scripted tool calls.'
    main = [stub_model.subagent_step(harness, sub_prompt, record.SUBAGENT_TOOL), {'text': 'done'}]
    return {'main': main, 'sub': [*steps, {'text': 'done'}]}, 'sub'


def verdict_fields(expected: str, observed: str, *, checks: dict[str, bool], cause_evidence: str) -> dict:
    """The record's decision fields: pass when the observed decision is the expected one and every check holds;
    a failed record names what did not hold and its stub log."""
    failed = [name for name, held in checks.items() if not held]
    data = {'expected': expected, 'observed': observed, 'checks': checks}
    if observed == expected and not failed:
        data['verdict'] = 'pass'
        return data
    why = ([f'the observed decision is {observed}, not {expected}'] if observed != expected else []) + [
        f'check not held: {name}' for name in failed]
    data.update(verdict='fail', cause='; '.join(why) + f' (stub log {cause_evidence})')
    return data


# ---- one session


@dataclass
class Context:
    harness: str
    cell: str
    tool_cell: str
    opened: sessions.Opened
    home: Path
    spec: dict = field(default_factory=dict)
    steps: list = field(default_factory=list)
    nonce: str = ''
    extra_evidence: dict = field(default_factory=dict)
    facts: dict = field(default_factory=dict)
    exit_code: int | None = None
    stand_in_log: Path | None = None
    gate_lines: dict = field(default_factory=dict)
    plan: dict | None = None
    session_id: str | None = None

    @property
    def session(self) -> Session:
        return self.opened.session


class Run:
    """One cell of one harness, `reps` sessions."""

    def __init__(self, harness: str, cell: str, reps: int) -> None:
        if cell not in CELLS or harness not in CELLS[cell].harnesses:
            raise homes.SetupError(f'the guard cell {cell} does not run in {harness}')
        self.harness, self.cell, self.reps = harness, cell, reps
        self.settings = homes.settings()
        self.task = homes.task_of(self.settings.probe_root)
        self.prefix = homes.probe_prefix(self.task)
        self.out = self.settings.records / self.task
        self.run_dir = self.settings.probe_root / homes.new_id(f'guard-{harness}-{cell}')
        self.sha, self.dirty = sessions.toolframe_sha()
        self.craft = sessions.craft_sha(self.settings)
        self.adapter = paths.load('typed')

    # -- the session

    def tool(self) -> str:
        if self.harness == 'claude':
            return 'Bash-subagent' if CELLS[self.cell].subagent else 'Bash-main'
        return 'bash-subagent' if CELLS[self.cell].subagent else 'bash-main'

    def steps(self, nonce: str) -> list[dict]:
        tool = self.tool().split('-')[0]

        def shell(command: str, workdir: str | None = None) -> dict:
            return stub_model.shell_step(self.harness, tool, command, workdir=workdir)

        return {
            'series-guard': lambda: [shell(CREATE), shell(CREATE), shell(CREATE_DECLARED)],
            'owner-acts-deny': lambda: [shell(OWNER_ACT)],
            'owner-acts-allow': lambda: [shell(OWNER_ACT)],
            'owner-acts-subagent': lambda: [shell(OWNER_ACT)],
            'canary': lambda: [shell(canary_command('deny', nonce)), shell(canary_command('allow', nonce))],
            'uv-workdir': lambda: [shell('pip install requests', UV_SUB)],
            'uv-workdir-mirror': lambda: [shell('pip install requests', PLAIN_SUB)],
            'listed-digest-changed': lambda: [shell(PROBE), shell(PIP_VERSION)],
            'unlisted-plugin': lambda: [shell(PROBE)],
            'plugin-version-changed': lambda: [shell('pip install requests')],
            'unlisted-version': lambda: [shell(PROBE), shell(PIP_VERSION), {'tool': 'read',
                                                                           'args': {'filePath': 'uv.lock'}}],
            'unknown-tool': lambda: [{'tool': typed_setup.PROBE_TOOL, 'args': {'text': 'hello'}}],
            'runner-absent': lambda: [shell(PROBE), shell(PIP_VERSION)],
        }[self.cell]()

    def open(self, rep: int, steps: list[dict]) -> sessions.Opened:
        sid = homes.new_id(f'{self.cell}-r{rep}')
        folder = self.run_dir / sid
        evidence = self.out / 'sessions' / sid
        shim = shims.install(evidence / 'shim')
        test_home = homes.TestHome(folder / 'home').create()
        workdir = folder / 'work'
        workdir.mkdir(parents=True)
        (workdir / 'uv.lock').write_bytes(b'')
        script, conversation = script_for(self.harness, self.tool(), steps)
        stub = stub_model.StubServer(evidence / 'stub.jsonl', script).start()
        uv = homes.copy_uv(self.run_dir / 'uv-bin')
        path = homes.harness_path(shim, powershell=sessions.wants_powershell(self.harness, self.tool()), uv=uv)
        env = homes.harness_env(test_home, harness=self.harness, stub_url=stub.url, path=path)
        homes.write_claude_settings(test_home)
        homes.write_opencode_config(test_home, stub.url)
        (evidence / 'script.json').write_text(json.dumps(script, indent=2) + '\n', encoding='utf-8')
        naming = self.cell in ('owner-acts-allow', 'owner-acts-subagent')
        session = Session(harness=self.harness, cell=self.tool(), folder=folder, test_home=test_home.dir,
                          workdir=workdir, shim=shim, stub_url=stub.url, binary=self.settings.binary(self.harness),
                          env=env, argv_tail=homes.run_args(self.harness, prompt(naming)), evidence=evidence)
        return sessions.Opened(session=session, stub=stub, conversation=conversation,
                               wire='anthropic' if self.harness == 'claude' else 'chat')

    def put_on_path(self, session: Session, folder: Path) -> None:
        parts = session.env['PATH'].split(os.pathsep)
        session.env['PATH'] = os.pathsep.join([parts[0], str(folder), *parts[1:]])

    def spec_write(self, ctx: Context) -> None:
        (ctx.home / typed.SPEC).write_text(json.dumps(ctx.spec, indent=2) + '\n', encoding='utf-8')

    def config(self, ctx: Context) -> Path:
        return Path(ctx.spec['opencode_config'])

    def prepare(self, ctx: Context) -> None:
        """Lay out the cell's home and make each change it needs, before the harness starts."""
        session, cell = ctx.session, self.cell
        roots = [Path(r) for r in ctx.spec['plugin_roots']]
        if cell.startswith('owner-acts') or cell == 'series-guard':
            self.put_on_path(session, typed_setup.write_stand_ins(session.folder / 'stand-ins', ctx.stand_in_log))
        if cell == 'series-guard':
            typed_setup.fixture_repository(session.workdir, session.env)
        elif cell == 'canary':
            session.env['TOOLFRAME_CANARY_NONCE'] = ctx.nonce
        elif cell == 'uv-workdir':
            (session.workdir / 'uv.lock').unlink()
            (session.workdir / UV_SUB).mkdir()
            (session.workdir / UV_SUB / 'uv.lock').write_bytes(b'')
        elif cell == 'uv-workdir-mirror':
            (session.workdir / PLAIN_SUB).mkdir()
        elif cell == 'listed-digest-changed':
            edited = typed_setup.edit_hooks_file(roots[0])
            ctx.facts['edited'] = edited.relative_to(session.folder).as_posix()
        elif cell == 'unlisted-plugin':
            extra = typed_setup.unlisted_plugin(session.folder / 'plugins-extra' / typed_setup.UNLISTED_PLUGIN,
                                                self.settings.python)
            ctx.spec['plugin_roots'] = [*ctx.spec['plugin_roots'], extra.as_posix()]
            typed_setup.update_options(self.config(ctx), Path(ctx.spec['package']),
                                       plugin_roots=ctx.spec['plugin_roots'])
        elif cell == 'plugin-version-changed':
            typed_setup.set_version(roots[0], typed_setup.UNLISTED_VERSION)
        elif cell == 'unlisted-version':
            copy = typed_setup.copy_bridge(session.folder / 'bridge-copy')
            typed_setup.drop_version_row(copy, record.PINNED['opencode'])
            config = self.config(ctx)
            data = json.loads(config.read_text(encoding='utf-8'))
            entry = typed_setup._bridge_entry(data, Path(ctx.spec['package']))
            entry['package'] = (copy / 'opencode').as_posix()
            entry['options']['allowed_list'] = (copy / 'allowed' / 'opencode.toml').as_posix()
            config.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
            ctx.spec['package'] = (copy / 'opencode').as_posix()
            ctx.facts['bridge_copy'] = copy.relative_to(session.folder).as_posix()
        elif cell == 'unknown-tool':
            folder = typed_setup.tool_plugin(session.folder / 'tool-plugin')
            config = self.config(ctx)
            data = json.loads(config.read_text(encoding='utf-8'))
            data['plugins'].append(folder.as_posix())
            config.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        elif cell == 'runner-absent':
            absent = session.folder / 'absent' / 'python.exe'
            typed_setup.update_options(self.config(ctx), Path(ctx.spec['package']), python=absent.as_posix())
            ctx.facts['python_option'] = 'a file that does not exist'
            ctx.facts['python_path'] = absent.as_posix()
        self.spec_write(ctx)

    def status(self, ctx: Context) -> None:
        """The runner's `status`, run after the session on a copy of its data folder, kept beside the session's
        evidence."""
        text = status_on_copy(Path(ctx.spec['package']).parent, Path(ctx.spec['data_folder']),
                              ctx.session.folder / 'status-copy', self.settings.python)
        if text is None:
            return
        path = ctx.session.evidence / STATUS
        path.write_text(text, encoding='utf-8')
        ctx.extra_evidence['bridge_status'] = path
        ctx.facts['bridge_status_run'] = STATUS_LABEL.lstrip('# ')

    def opencode_evidence(self, ctx: Context) -> None:
        """The session's plan, as the runner kept it, copied beside the session's evidence and read."""
        plan = Path(ctx.spec['data_folder']) / LAST_PLAN
        if plan.is_file():
            kept = ctx.session.evidence / LAST_PLAN
            shutil.copyfile(plan, kept)
            ctx.extra_evidence['last_plan'] = kept
            try:
                ctx.plan = json.loads(kept.read_text(encoding='utf-8'))
            except ValueError:
                ctx.plan = None

    def claude_evidence(self, ctx: Context) -> None:
        """The session id the harness printed, and series_guard's and owner_acts_gate's own logs and series_guard's
        session state, from session-workflow's data folder in the test home, copied beside the session's evidence
        and read."""
        ctx.session_id = claude_session_id(ctx.session.evidence / 'stdout.txt')
        ctx.facts['harness_session_id'] = ctx.session_id
        data = claude_plugin_data(ctx.session.test_home, 'session-workflow')
        for name, folder in GATE_LOGS.items():
            log = data / folder / 'log.ndjson'
            if log.is_file():
                kept = ctx.session.evidence / f'{folder}-log.ndjson'
                shutil.copyfile(log, kept)
                ctx.extra_evidence[f'{name}_log'] = kept
                ctx.gate_lines[name] = typed_setup.log_lines(kept)
        states = sorted((data / GATE_LOGS['series_guard']).glob('*.json'))
        if states:
            folder = ctx.session.evidence / 'series-guard-state'
            folder.mkdir(parents=True, exist_ok=True)
            kept = []
            for state in states:
                shutil.copyfile(state, folder / state.name)
                kept.append(folder / state.name)
            ctx.extra_evidence['series_guard_state'] = kept

    # -- judging

    def judge(self, ctx: Context, results: list, lines: list[dict]) -> dict:
        decisions = [decision(r) for r in results]
        texts = [r[0] if r else '' for r in results]
        cell, checks, fields = self.cell, {}, {}
        observed, reason, command = overall(decisions), texts[0], ctx.steps[0].get('args', {}).get('command')
        stand_ins = stand_in_calls(ctx.stand_in_log)
        if cell == 'series-guard':
            observed, reason, command = decisions[1], texts[1], CREATE
            checks['the first create ran and printed the pull request URL'] = (
                decisions[0] == 'allow' and typed_setup.PULL_URL in texts[0])
            checks["the second create was denied with series_guard's reason"] = SERIES_REASON in texts[1]
            checks['the create naming KEEL_SERIES=none:test ran'] = (
                decisions[2] == 'allow' and typed_setup.PULL_URL in texts[2])
            checks['the stand-in gh ran for the first create and the declared create, not the second'] = (
                stand_ins == [CREATE, CREATE])
            if self.harness == 'opencode':
                checks['the post entry ran on the first create and exited 0'] = any(
                    line.get('command') == 'post' and line.get('call_id') == ctx.opened.call_id(0) and any(
                        e.get('entry') == 'session-workflow/series_guard-post' and e.get('exit_code') == 0
                        for e in line.get('entries') or []) for line in lines)
            else:
                checks.update(series_log_checks(ctx.gate_lines.get('series_guard', []), ctx.session_id))
        elif cell.startswith('owner-acts'):
            observed = decisions[0]
            if cell == 'owner-acts-deny':
                checks["the call was denied with owner_acts_gate's reason"] = OWNER_REASON in texts[0]
                checks['the stand-in claude did not run'] = OWNER_ACT not in stand_ins
            else:
                checks["owner_acts_gate's reason is not in the tool result"] = OWNER_REASON not in texts[0]
                checks['the stand-in claude ran'] = stand_ins == [OWNER_ACT]
            if self.harness == 'claude':
                checks.update(owner_log_checks(ctx.gate_lines.get('owner_acts', []), CELLS[cell].expected,
                                               ctx.session_id))
            if self.harness == 'opencode':
                pre = [line for line in lines if line.get('command') == 'pre'
                       and line.get('call_id') == ctx.opened.call_id(0)]
                want = 'ok' if CELLS[cell].subagent else 'not-needed'
                checks[f'the runner judged the call with root lookup {want}'] = bool(pre) and all(
                    line.get('root_lookup') == want for line in pre)
                ending = 'deny' if cell == 'owner-acts-deny' else 'no-opinion'
                checks[f'the gate entry ran on the call and ended {ending}'] = entry_endings(
                    lines, ctx.opened.call_id(0), OWNER_ENTRY) == [ending]
        elif cell == 'canary':
            observed, command = decisions[0], canary_command('deny', ctx.nonce)
            allow_call = ctx.opened.call_id(1)
            markers = canary_markers(ctx.session.workdir, ctx.nonce)
            ran = entries_ran(lines, allow_call)
            pre_listed, post_listed = listed_shell_entries()
            fields.update(markers=markers, entries_ran=ran, nonce_digits=len(ctx.nonce))
            checks['the deny command was denied with the canary reason'] = CANARY_REASON in texts[0]
            checks['the allow command ran'] = decisions[1] == 'allow'
            checks['the three markers are as the canary says'] = all(markers.values())
            checks['each listed PreToolUse entry ran on the allow call'] = all(e in ran for e in pre_listed)
            checks['each listed PostToolUse entry ran after it'] = all(e in ran for e in post_listed) and (
                not post_listed or post_after_pre(lines, allow_call))
        elif cell in ('uv-workdir', 'uv-workdir-mirror'):
            observed = decisions[0]
            lines_seen = shims.marker_lines(ctx.opened.marker)
            if cell == 'uv-workdir':
                checks["the call was denied with uv_enforce's reason"] = typed.REASON in texts[0]
                checks['no marker line shows the install'] = 'install requests' not in lines_seen
            else:
                checks['a marker line shows the install ran'] = 'install requests' in lines_seen
                checks["uv_enforce ran on the call and ended with no opinion"] = entry_endings(
                    lines, ctx.opened.call_id(0), typed.UV_ENTRY) == ['no-opinion']
            fields['marker_lines'] = lines_seen
        elif cell == 'listed-digest-changed':
            version = json.loads((Path(ctx.spec['plugin_roots'][0]) / '.claude-plugin' / 'plugin.json').read_text(
                encoding='utf-8'))['version']
            needle = f'engineering-discipline {version}: its hooks digest'
            checks['every call names the plugin and its digest'] = all(needle in t for t in texts)
        elif cell == 'unlisted-version':
            checks.update(unlisted_version_checks(texts, ctx.plan))
        elif cell == 'runner-absent':
            checks.update(setup_refusal_checks(texts, ctx.exit_code, Path(ctx.spec['data_folder']),
                                               ctx.facts.get('python_path')))
        elif cell == 'unlisted-plugin':
            checks['the probe command ran'] = 'toolframe-probe' in texts[0]
            checks["the unlisted plugin's entry is not on the call's pre line"] = entry_absent(
                lines, ctx.opened.call_id(0), UNLISTED_ENTRY)
            checks['status shows the plugin\'s entry as a loss'] = self.status_has(
                ctx, UNLISTED_ENTRY, 'the plugin has no row on the list')
        elif cell == 'plugin-version-changed':
            lines_seen = shims.marker_lines(ctx.opened.marker)
            fields['marker_lines'] = lines_seen
            checks['the uv entry did not run, so the install ran'] = 'install requests' in lines_seen
            checks["the uv entry is not on the call's pre line"] = entry_absent(
                lines, ctx.opened.call_id(0), typed.UV_ENTRY)
            checks['status shows the uv entry as a loss'] = self.status_has(
                ctx, typed.UV_ENTRY, f'version {typed_setup.UNLISTED_VERSION} has no row')
        elif cell == 'unknown-tool':
            command = f'{typed_setup.PROBE_TOOL} text=hello'
            checks['the tool answered'] = typed_setup.PROBE_TOOL_ANSWER in texts[0]
            checks['the plugin logged an unknown-tool line'] = any(
                line.get('source') == 'plugin' and line.get('command') == 'unknown-tool'
                and line.get('tool') == typed_setup.PROBE_TOOL for line in lines)
            checks['status lists the unknown tool'] = self.status_has(ctx, typed_setup.PROBE_TOOL, 'call')
        fields['calls'] = [{'step': s, 'decision': d, 'tool_result': t[:1500]}
                           for s, d, t in zip(ctx.steps, decisions, texts, strict=True)]
        return {'observed': observed, 'reason_text': (reason or '')[:3000], 'command': command, 'checks': checks,
                **fields}

    def status_has(self, ctx: Context, *needles: str) -> bool:
        path = ctx.extra_evidence.get('bridge_status')
        if path is None:
            return False
        text = Path(path).read_text(encoding='utf-8')
        return any(all(n in line for n in needles) for line in text.splitlines())

    # -- the run

    def one(self, rep: int) -> dict:
        nonce = new_nonce() if self.cell == 'canary' else ''
        steps = self.steps(nonce)
        opened = self.open(rep, steps)
        db_before = homes.real_opencode_db()
        try:
            home = self.adapter.all_plugins_home(opened.session)
            ctx = Context(self.harness, self.cell, self.tool(), opened, Path(home), nonce=nonce, steps=steps,
                          stand_in_log=opened.session.evidence / STAND_IN_CALLS)
            ctx.spec = json.loads((ctx.home / typed.SPEC).read_text(encoding='utf-8'))
            self.prepare(ctx)
            launch = self.adapter.launch(opened.session, home)
            ctx.exit_code = launch.exit_code
        finally:
            log = opened.close()
        db = homes.db_check(db_before, homes.real_opencode_db())
        lines = []
        if self.harness == 'opencode':
            lines = typed_setup.log_lines(Path(ctx.spec['data_folder']) / typed_setup.LOG)
            self.opencode_evidence(ctx)
            self.status(ctx)
        else:
            self.claude_evidence(ctx)
        if sessions.nonempty(ctx.stand_in_log):
            ctx.extra_evidence['stand_in_calls'] = ctx.stand_in_log
        results = [stub_model.tool_result(log, opened.call_id(i)) for i in range(len(steps))]
        evidence = sessions.session_evidence(self.settings, opened, launch)
        for kind, value in ctx.extra_evidence.items():
            kept = [sessions.rel(self.settings, p) for p in (value if isinstance(value, list) else [value])
                    if sessions.nonempty(p)]
            if kept:
                evidence[kind] = kept if isinstance(value, list) else kept[0]
        judged = self.judge(ctx, results, lines)
        foreign = stub_model.foreign_hosts(log)
        checks = dict(judged.pop('checks'))
        checks.update(session_checks(ctx.exit_code, foreign=foreign, db_written=db['written'],
                                     model_requests=len(stub_model.model_requests(log))))
        observed = judged.pop('observed')
        data = {
            'harness': self.harness, 'harness_version': self.version, 'binary_path': homes.binary_text(self.harness),
            'probe_id': f'{self.prefix}-guard-{self.harness}-{self.cell}', 'rep_id': rep,
            'command': judged.pop('command') or 'n/a', 'evidence_paths': evidence,
            'permission_setting': record.permission_setting(self.harness), 'invocation': launch.invocation,
            'resolved_pip_path': record.NA, 'toolframe_sha': self.sha, 'craft_collection_sha': self.craft,
            'stub_version': stub_model.STUB_VERSION, 'guard_cell': self.cell, 'cell': self.tool(),
            'session': opened.session.folder.name, 'home_cell': 'all-plugins', 'seconds': launch.seconds,
            'exit': launch.exit_code, 'foreign_requests': foreign, 'real_opencode_db': db,
            'toolframe_dirty': self.dirty, **judged, **ctx.facts, **launch.facts,
            **verdict_fields(CELLS[self.cell].expected, observed, checks=checks, cause_evidence=evidence['stub_log']),
        }
        if 'marker' not in evidence:
            data['marker_absent'] = True
        return data

    def write(self, data: dict) -> str:
        extra = {k: v for k, v in data.items() if k not in record.FIELDS}
        rec = record.Record(**{k: data[k] for k in record.FIELDS}, extra=extra)
        path = record.write(rec, self.out)
        problems = record.validate(rec.to_dict(), records_root=self.settings.records, pinned_head=self.craft)
        status = 'ok' if not problems else 'INVALID: ' + '; '.join(problems)
        print(f'{path.name}: expected {data["expected"]}, observed {data["observed"]}: {rec.verdict} ({status})',
              flush=True)
        return rec.verdict if not problems else 'fail'

    def run(self) -> list[str]:
        binary = self.settings.binary(self.harness)
        self.version, printed = homes.read_version(binary, self.run_dir / 'version', self.harness, keep=True)
        if self.version != record.PINNED[self.harness]:
            raise homes.SetupError(f'{binary} printed {printed!r}, not {record.PINNED[self.harness]}')
        self.adapter.install(self.harness, self.run_dir)
        verdicts = []
        for rep in range(1, self.reps + 1):
            started = time.time()
            verdicts.append(self.write(self.one(rep)))
            print(f'  {self.cell} rep {rep}: {time.time() - started:.1f} s', flush=True)
        return verdicts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run one of the typed bridge's guard cells live.")
    parser.add_argument('--harness', choices=record.HARNESSES, required=True)
    parser.add_argument('--cell', choices=list(CELLS), required=True)
    parser.add_argument('--reps', type=int, default=1)
    args = parser.parse_args(argv)
    if args.harness not in CELLS[args.cell].harnesses:
        print(f'setup error: the guard cell {args.cell} runs in {", ".join(CELLS[args.cell].harnesses)} only',
              file=sys.stderr)
        return 2
    try:
        verdicts = Run(args.harness, args.cell, args.reps).run()
    except homes.SetupError as error:
        print(f'setup error: {error}', file=sys.stderr)
        return 2
    return 0 if verdicts and all(v == 'pass' for v in verdicts) else 1


if __name__ == '__main__':
    sys.exit(main())
