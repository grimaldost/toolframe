"""The typed bridge's guard cells, live: `python probes/guard_cells.py --harness <claude|opencode> --cell <name>
[--reps N]`.

Each cell runs one session per rep, in a test home under `TOOLFRAME_PROBE_ROOT`, against the stub model, through the
typed path's adapter (`probes/paths/typed.py`): in opencode the committed bridge plugin with session copies of
engineering-discipline and session-workflow, in Claude Code the same copies loaded natively. Every change a cell
makes to a session's copies, options or environment is made before the harness starts. The cells:

- `series-guard` (opencode): in a fixture repository whose origin is never fetched, with a stand-in `gh` that prints
  a pull request URL on `pr create` and does nothing else, two `gh pr create` calls, the second denied with
  series_guard's reason, and a third that names `KEEL_SERIES=none:test`, allowed.
- `owner-acts-deny`, `owner-acts-allow`, `owner-acts-subagent` (both harnesses): a call to a stand-in
  `claude plugin update a@b` after a prompt that names nothing (denied), after a prompt naming that act (allowed),
  and from a subagent after the root's naming prompt (allowed).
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
  committed table unchanged): every call refused. `unknown-tool`: a test plugin's own tool, allowed, and logged as an
  unknown tool. `runner-absent`: the interpreter option naming no file: every shell call refused with the bridge's
  tag and the setup's refusal, while the prompt hook writes no mark and returns, so the turn goes on to its end. A
  session that ended before any call got a tool result is observed as `no-call`, a failed record.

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
# The plugin's refusal of every tool call after a failed setup, and the folder of its prompt marks.
SETUP_REFUSAL = 'every call is refused'
MARKS = 'prompt-marks'
DENY_NEEDLES = (TAG, CANARY_REASON, OWNER_REASON, 'Series guard:', typed.REASON)
UV_SUB, PLAIN_SUB = 'uv-sub', 'plain-sub'
STATUS = 'bridge-status.txt'


@dataclass(frozen=True)
class Cell:
    expected: str
    harnesses: tuple[str, ...] = ('opencode',)
    subagent: bool = False


CELLS = {
    'series-guard': Cell('deny'),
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
    """`none` for a call with no tool result; `deny` when the result is opencode's error object or carries a
    refusal's text; else `allow`."""
    if result is None:
        return 'none'
    text = result[0] or ''
    if text.lstrip().startswith('{"error"') or any(needle in text for needle in DENY_NEEDLES):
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


def setup_refusal_checks(texts: list[str], exit_code: int | None, data_folder: Path) -> dict[str, bool]:
    """The checks of a session whose plugin setup failed: each tool call is refused with the bridge's tag and the
    setup's refusal, the prompt hook returns so the turn goes on to its end (opencode exits 0), and the prompt hook
    writes no prompt mark."""
    return {
        "every call carries the bridge's tag and the setup's refusal": bool(texts) and all(
            TAG in t and SETUP_REFUSAL in t for t in texts),
        'the turn went on to its end (the harness exited 0)': exit_code == 0,
        'the prompt hook wrote no prompt mark': not (Path(data_folder) / MARKS).exists(),
    }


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
            'unlisted-version': lambda: [shell(PROBE), shell(PIP_VERSION)],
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
            self.put_on_path(session, typed_setup.write_stand_ins(session.folder / 'stand-ins'))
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
        self.spec_write(ctx)

    def status(self, ctx: Context) -> None:
        """The runner's `status` for the session's data folder, kept beside the session's evidence."""
        bridge = Path(ctx.spec['package']).parent
        options_file = Path(ctx.spec['data_folder']) / typed_setup.OPTIONS_FILE
        if not options_file.is_file():
            return
        proc = subprocess.run([str(self.settings.python), '-I', str(bridge / 'runner.py'), 'status', '--options',
                               str(options_file)], capture_output=True, text=True, cwd=str(bridge), check=False,
                              timeout=60)
        path = ctx.session.evidence / STATUS
        path.write_text(proc.stdout + proc.stderr, encoding='utf-8')
        ctx.extra_evidence['bridge_status'] = path

    # -- judging

    def judge(self, ctx: Context, results: list, lines: list[dict]) -> dict:
        decisions = [decision(r) for r in results]
        texts = [r[0] if r else '' for r in results]
        cell, checks, fields = self.cell, {}, {}
        observed, reason, command = overall(decisions), texts[0], ctx.steps[0].get('args', {}).get('command')
        if cell == 'series-guard':
            observed, reason, command = decisions[1], texts[1], CREATE
            checks['the first create ran and printed the pull request URL'] = (
                decisions[0] == 'allow' and typed_setup.PULL_URL in texts[0])
            checks["the second create was denied with series_guard's reason"] = SERIES_REASON in texts[1]
            checks['the create naming KEEL_SERIES=none:test ran'] = (
                decisions[2] == 'allow' and typed_setup.PULL_URL in texts[2])
            checks['the post entry ran on the first create and exited 0'] = any(
                line.get('command') == 'post' and line.get('call_id') == ctx.opened.call_id(0) and any(
                    e.get('entry') == 'session-workflow/series_guard-post' and e.get('exit_code') == 0
                    for e in line.get('entries') or []) for line in lines)
        elif cell.startswith('owner-acts'):
            observed = decisions[0]
            if cell == 'owner-acts-deny':
                checks["the call was denied with owner_acts_gate's reason"] = OWNER_REASON in texts[0]
            else:
                checks["owner_acts_gate's reason is not in the tool result"] = OWNER_REASON not in texts[0]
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
            fields['marker_lines'] = lines_seen
        elif cell == 'listed-digest-changed':
            version = json.loads((Path(ctx.spec['plugin_roots'][0]) / '.claude-plugin' / 'plugin.json').read_text(
                encoding='utf-8'))['version']
            needle = f'engineering-discipline {version}: its hooks digest'
            checks['every call names the plugin and its digest'] = all(needle in t for t in texts)
        elif cell == 'unlisted-version':
            checks["every call carries the bridge's tag"] = bool(texts) and all(TAG in t for t in texts)
        elif cell == 'runner-absent':
            checks.update(setup_refusal_checks(texts, ctx.exit_code, Path(ctx.spec['data_folder'])))
        elif cell == 'unlisted-plugin':
            checks['the probe command ran'] = 'toolframe-probe' in texts[0]
            checks['status shows the plugin\'s entry as a loss'] = self.status_has(
                ctx, f'{typed_setup.UNLISTED_PLUGIN}/deny-pre', 'the plugin has no row on the list')
        elif cell == 'plugin-version-changed':
            lines_seen = shims.marker_lines(ctx.opened.marker)
            fields['marker_lines'] = lines_seen
            checks['the uv entry did not run, so the install ran'] = 'install requests' in lines_seen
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
            ctx = Context(self.harness, self.cell, self.tool(), opened, Path(home), nonce=nonce, steps=steps)
            ctx.spec = json.loads((ctx.home / typed.SPEC).read_text(encoding='utf-8'))
            self.prepare(ctx)
            launch = self.adapter.launch(opened.session, home)
            ctx.exit_code = launch.exit_code
        finally:
            log = opened.close()
        db = homes.db_check(db_before, homes.real_opencode_db())
        lines = []
        if self.harness == 'opencode':
            self.status(ctx)
            lines = typed_setup.log_lines(Path(ctx.spec['data_folder']) / typed_setup.LOG)
        results = [stub_model.tool_result(log, opened.call_id(i)) for i in range(len(steps))]
        evidence = sessions.session_evidence(self.settings, opened, launch)
        for kind, path in ctx.extra_evidence.items():
            if sessions.nonempty(path):
                evidence[kind] = sessions.rel(self.settings, path)
        judged = self.judge(ctx, results, lines)
        foreign = stub_model.foreign_hosts(log)
        checks = dict(judged.pop('checks'))
        checks['no request left the stub'] = not foreign
        checks["the real user's opencode database was not written"] = not db['written']
        checks['the stub got a model request'] = bool(stub_model.model_requests(log))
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
