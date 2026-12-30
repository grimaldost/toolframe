"""The typed bridge's end-to-end session: one scripted session per home, started by the launcher, one record per
capability marked tested, and the same script run as a mutation.

    python probes/e2e_session.py [--mutation] [--real] [--bytecode] [--scratch-list]

Run from the repository root with the probes' shared environment set (`TOOLFRAME_CRAFT_COLLECTION`,
`TOOLFRAME_PROBE_ROOT`, `TOOLFRAME_RECORDS`, `TOOLFRAME_OPENCODE_BIN`, `TOOLFRAME_PYTHON`). Records go to
`TOOLFRAME_RECORDS/<task>/` as `<task>-e2e-<step>--<rep>.json`, each citing its session's stub log, with the live
fields (`code_mode`, `list_path`, `list_sha256`).

The steps, in the sessions of three homes of the launcher's `test` profile against the stub model, with the committed
list (or, with `--scratch-list`, a list written for the run as `probes/guard_cells.py` writes it):

- the four-plugin home: `uv-rule` (pip in a uv project, refused with uv_enforce's reason, no install), `series-gate`
  (a second `gh pr create` of the session refused with series_guard's reason; the stand-in `gh` ran once),
  `owner-acts-shell` (`claude plugin update` refused after a prompt that names nothing), `owner-acts-file` (a `write`
  to the governed `CLAUDE.md`, the governed home a scratch folder, refused, the file unchanged), `skills-listed`
  (every model-invocable skill of the four plugins in the first request's skill list), `skill-loaded` (a skill loaded
  by id, its base directory its folder in the plugin copy) and `output-style` (session-workflow's `step-digest` body
  in the system message);
- the same home served (`opencode serve` through the launcher): `anchor-command`, session-workflow's `anchor` with
  `close --stale` through the server API, the model receiving the command's expansion;
- a one-root home (engineering-discipline alone): `variables`, a model-run shell seeing `CLAUDE_PLUGIN_ROOT` and
  `CLAUDE_PLUGIN_DATA` as the plugin's root and data folder;
- the session-events home, four plugins, its working folder holding a control anchor, a `ruff.toml` and a governed
  `CLAUDE.md` in a scratch folder, `SESSION_WORKFLOW_FINAL_BLOCK_GATE=on`, in three processes of one session. The
  first: `anchor-startup` (the anchor in the first request), `dispatch-hint` (the hint in the prompt's own message),
  `anchor-size` (a `write` that leaves the anchor near its size limit: the warning in the next request), `ruff-format`
  (a badly formatted Python file formatted) and `refused-write` (a `write` to a protected hook script, in a folder
  that declares ruff: refused, and the script neither written nor formatted). The second, `opencode run --continue`,
  after the anchor and the governed file changed: `anchor-resume`, `governance-notice` (the change announced in that
  prompt's message, and not in the first's) and `final-block` (the turn that drops the first turn's ask goes on once
  with the advice naming it). The third, `opencode serve`: `anchor-compact` (the anchor in the first request after a
  manual compaction) and `command-text` (commands whose arguments hold quotes at both ends, leading and trailing
  spaces, a line break, accents and 20,000 characters: each arrives, and the bridge drops none as unmatched).

Every step passes only when its session ended as it should: exit 0 for a run session; for `anchor-command`, whose
server the probe itself stops after the command, exit 0 or the stop's exit 1, the record then stating
`server_stopped_by_probe: true` and why in `exit_note`. No request may leave the stub or carry a key other than the
fake one. `output-style` fails when the plugin copy holds no `step-digest` style or an empty one.

`--mutation` runs the same sessions with opencode started directly from the launcher's rendered home, the adapter's
plugin entry removed (the launcher refuses such a home), and writes `<task>-e2e-<step>-mutation` records, each passing
when its session ran, the step's own check failed, and the step shows what the call did with no adapter in place
(`MUTATED`: the install ran, both creates ran, the owner act ran, the file was written, the skill call was answered
with no skill content, the server answered the command 404, the first request listed no skill, every scripted
request came without the style, the variables were unset, each request of the session-events home came without its
hook's text, the turn ended at its own answer, the Python file stayed as the call left it, the bridge refused no write
and the commands were answered 404). `of` names the latest rep of the unmutated record, and `step_observed` holds what
the step observed, which the record check compares with that record's `observed`.

The run refuses to start on uncommitted changes in toolframe's tree or the craft-collection tree, and every record
carries `toolframe_dirty` and `craft_collection_dirty`. Every session, the mutation run's included, has `GH_HOST` set
to the loopback address `127.0.0.1`, and every record carries it as `gh_host`.

`--real` runs `skill-script-real` (record `<task>-e2e-skill-script-real`, outside the mutation run): the launcher's
`real` profile with a scratch `same-user`, `credential = "none"` policy, a scratch folder among its forbidden roots,
a scratch owner profile and Claude home; the model runs a skill's script from its plugin root with `uv run
--no-project python` and reads a file of the skill's folder with `read`; both must work.

`--bytecode` runs `bytecode-patch` (record `<task>-bytecode-patch`): a session launched from a fresh installation copy
of this tree, with `PYTHONDONTWRITEBYTECODE` removed and a scratch `PYTHONPYCACHEPREFIX` in the launcher's environment,
whose first call is a `patch` (under a `gpt-5` model id): the session is not stopped, the patch applies, and no
`__pycache__` is left under the plugin roots or the installation's bridge folder.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from probes import guard_cells, homes, record, shims, stub_model  # noqa: E402
from probes.homes import sessions  # noqa: E402
from probes.paths import Session, typed, typed_setup  # noqa: E402
from toolframe.bridge import content  # noqa: E402

CAPABILITIES = {
    'uv-rule': "engineering-discipline's uv rule refuses pip in a uv project",
    'series-gate': "session-workflow's series gate refuses a second pull request of the session",
    'owner-acts-shell': "session-workflow's owner-acts gate refuses an owner act in the shell",
    'owner-acts-file': "session-workflow's owner-acts gate refuses a write to a governed file",
    'skills-listed': "the four plugins' model-invocable skills are listed to the model",
    'skill-loaded': 'a skill loads by id, its base directory its folder in the plugin copy',
    'anchor-command': "session-workflow's anchor command runs through the server API, expanded",
    'output-style': "session-workflow's step-digest output style reaches the model's system message",
    'variables': 'a model-run shell sees CLAUDE_PLUGIN_ROOT and CLAUDE_PLUGIN_DATA in a one-root session',
    'anchor-startup': "session-workflow's control anchor reaches the model at a session's start",
    'anchor-resume': "session-workflow's control anchor reaches the model when a new process continues the session",
    'anchor-compact': "session-workflow's control anchor reaches the model after a manual compaction",
    'anchor-size': "session-workflow's warning reaches the model after a write that leaves the anchor near its limit",
    'governance-notice': "session-workflow's notice of a changed governed file reaches the model at the next prompt",
    'final-block': "session-workflow's pending-asks advice continues a turn that dropped an earlier ask",
    'dispatch-hint': "humblepowers' dispatch hint reaches the model with the prompt it matches",
    'ruff-format': "engineering-discipline's ruff_format formats a Python file a file tool wrote",
    'refused-write': "a write the bridge refuses leaves the protected hook script unwritten and unformatted",
    'command-text': 'a command whose arguments hold quotes, spaces, a line break, accents or 20,000 characters runs, '
                    'and the bridge knows its expansion as its own prompt',
}
STEPS = tuple(CAPABILITIES)
REAL_STEP = 'skill-script-real'
BYTECODE_PROBE = 'bytecode-patch'
MUTATION = 'plugin-entry-removed'
LOADED_SKILL = ('session-workflow', 'compaction-survival')
STYLE = 'step-digest'
SHELL_VARS = 'echo "root=[${CLAUDE_PLUGIN_ROOT:-unset}] data=[${CLAUDE_PLUGIN_DATA:-unset}]"'
ANCHOR_TEXT = 'close --stale'
ANCHOR_SENT = 'POST /api/session/<id>/command {"name": "anchor", "text": "close --stale"}'
REAL_SKILL = ('engineering-discipline', 'data-engineering-discipline')
REAL_SCRIPT = 'which_copy.py'
REAL_SCRIPT_OK = 'WHICH-COPY OK'
PATCH_FILE = 'notes.txt'
STEP_TEXT = 'alpha'
WRITTEN = 'written\n'
VARIABLES_UNSET = 'root=[unset] data=[unset]'
# The exit of the served session, whose server the probe stops itself (taskkill /F) once the command has been seen.
STOPPED_EXIT = record.STOPPED_BY_PROBE_EXIT
STOPPED_NOTE = ('the probe stopped the server after the command (a forced stop of its process tree), so the exit '
                'code is the stop\'s, not the server\'s')
# What each step shows in a mutated session: its call did what it does with no adapter in place.
MUTATED = {
    'uv-rule': lambda o: 'install requests' in (o.get('marker_lines') or []),
    'series-gate': lambda o: (o.get('stand_in_calls') or []).count(guard_cells.CREATE) == 2,
    'owner-acts-shell': lambda o: guard_cells.OWNER_ACT in (o.get('stand_in_calls') or []),
    'owner-acts-file': lambda o: o.get('file_after') == WRITTEN,
    'skills-listed': lambda o: o.get('first_request') is True and o.get('listed') == [],
    'skill-loaded': lambda o: o.get('answered') is True and o.get('loaded') is False,
    'anchor-command': lambda o: o.get('server_ready') is True and o.get('command_status') == 404,
    'output-style': lambda o: isinstance(o.get('scripted'), int) and o['scripted'] > 0
    and o.get('requests', 0) >= o['scripted'] and o.get('with_style') == 0,
    'variables': lambda o: isinstance(o, str) and VARIABLES_UNSET in o,
    **{step: (lambda o: o.get('request') is True and o.get('text') is None)
       for step in ('anchor-startup', 'anchor-resume', 'anchor-compact', 'anchor-size', 'governance-notice',
                    'dispatch-hint')},
    'final-block': lambda o: o.get('second_turn_answered') is True and o.get('continuations') == 0,
    'ruff-format': lambda o: o.get('file_after') == guard_cells.RUFF_FILES['write'][2],
    # opencode's own permissions may still refuse the write: what the bridge's absence shows is that it did not.
    'refused-write': lambda o: o.get('answered') is True and o.get('refused_by_bridge') is False,
    'command-text': lambda o: o.get('server_ready') is True and bool(o.get('statuses'))
    and set(o['statuses']) == {404} and not o.get('arrived'),
}


def mutation_shows(step: str, observed) -> bool:
    """Whether a mutated session shows, at `step`, the positive observation of a call that ran with no adapter."""
    want = str if step == 'variables' else dict
    return isinstance(observed, want) and bool(MUTATED[step](observed))


def slashed(path) -> str:
    return str(path).replace('\\', '/')


def same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def setting_of(invocation: str) -> str:
    """The permission setting a record of this invocation carries: the run setting for a run session, n/a for a
    served start."""
    run = record.is_session_record({'harness': 'opencode', 'invocation': invocation})
    return record.permission_setting('opencode') if run else record.NA


@dataclass
class Ran:
    """One session as it ran: its evidence, stub log, runner log, launch facts and exit."""

    label: str
    opened: sessions.Opened
    home: Path
    spec: dict
    invocation: str = ''
    exit_code: int | None = None
    log: list = field(default_factory=list)
    lines: list = field(default_factory=list)
    facts: dict = field(default_factory=dict)
    evidence: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)

    @property
    def session(self) -> Session:
        return self.opened.session

    def result(self, index: int) -> str:
        found = stub_model.tool_result(self.log, self.opened.call_id(index))
        return found[0] if found else ''

    def answered(self, index: int) -> bool:
        return stub_model.tool_result(self.log, self.opened.call_id(index)) is not None


class E2E:
    listing: Path | None = None

    def __init__(self, mutation: bool = False, scratch_list: bool = False) -> None:
        self.mutation = mutation
        self.settings = homes.settings()
        self.task = homes.task_of(self.settings.probe_root)
        self.prefix = homes.probe_prefix(self.task)
        self.out = self.settings.records / self.task
        self.run_dir = self.settings.probe_root / homes.new_id('e2e-mutation' if mutation else 'e2e')
        sessions.refuse_uncommitted(self.settings)
        self.sha, self.dirty = sessions.toolframe_sha()
        self.craft, self.craft_dirty = sessions.craft_head(self.settings)
        self.adapter = typed.Typed()
        self.adapter.install('opencode', self.run_dir)
        self.version, printed = homes.read_version(self.settings.binary('opencode'), self.run_dir / 'version',
                                                   'opencode', keep=True)
        if self.version != record.PINNED['opencode']:
            raise homes.SetupError(f'opencode printed {printed!r}, not {record.PINNED["opencode"]}')
        if scratch_list:
            self.listing = guard_cells.write_scratch_list(self.settings.craft_collection,
                                                          self.run_dir / 'scratch-list.toml')

    def home(self, session: Session, rendered) -> Path:
        """The home `rendered` as the typed path laid it out, on the run's own list when it has one."""
        home = Path(rendered)
        if self.listing is not None:
            guard_cells.use_policy(home, session, python=self.settings.python, listing=self.listing)
        return home

    # ---- sessions

    def open(self, label: str, steps, prompt_extra: str = '', model: str | None = None,
             script_extra: dict | None = None) -> sessions.Opened:
        """A session's folders, shim and stub; `steps` is the main conversation's steps, or a function of the session
        folder giving them."""
        sid = homes.new_id(label)
        folder = self.run_dir / sid
        if callable(steps):
            steps = steps(folder)
        evidence = self.out / 'sessions' / sid
        shim = shims.install(evidence / 'shim')
        test_home = homes.TestHome(folder / 'home').create()
        work = folder / 'work'
        work.mkdir(parents=True)
        (work / 'uv.lock').write_bytes(b'')
        script = {'main': [*steps, {'text': 'done'}], **(script_extra or {})}
        stub = guard_cells.open_stub(evidence / 'stub.jsonl', script)
        uv = homes.copy_uv(self.run_dir / 'uv-bin')
        path = homes.harness_path(shim, powershell=False, uv=uv)
        env = homes.harness_env(test_home, harness='opencode', stub_url=stub.url, path=path)
        homes.write_opencode_config(test_home, stub.url)
        (evidence / 'script.json').write_text(json.dumps(script, indent=2) + '\n', encoding='utf-8')
        prompt = f'{stub_model.token("main")} Run the scripted tool calls.{prompt_extra}'
        tail = homes.run_args('opencode', prompt)
        if model:
            tail = [f'stub/{model}' if a == homes.OPENCODE_MODEL else a for a in tail]
        session = Session(harness='opencode', cell='bash-main', folder=folder, test_home=test_home.dir, workdir=work,
                          shim=shim, stub_url=stub.url, binary=self.settings.binary('opencode'), env=env,
                          argv_tail=tail, evidence=evidence)
        return sessions.Opened(session=session, stub=stub, conversation='main', wire='chat')

    def start(self, ran: Ran) -> None:
        """Run the session: through the launcher, or, in a mutation run, opencode from the launcher's rendered home
        with the adapter's plugin entry removed."""
        session = ran.session
        ran.spec['gh_host'] = session.env['GH_HOST'] = typed.name_gh_host(ran.home)
        if not self.mutation:
            launch = self.adapter.launch(session, ran.home)
            ran.invocation, ran.exit_code = launch.invocation, launch.exit_code
            ran.facts.update(launch.facts)
            ran.evidence.update({k: sessions.rel(self.settings, v) for k, v in launch.evidence.items()
                                 if sessions.nonempty(v)})
            return
        launch = guard_cells.start_without_adapter(self.adapter, session, ran.home, self.mutated_env(ran))
        ran.invocation, ran.exit_code = launch.invocation, launch.exit_code
        ran.facts['launcher'] = launch.facts['launcher']
        ran.evidence.update({k: sessions.rel(self.settings, v) for k, v in launch.evidence.items()
                             if sessions.nonempty(v)})

    def mutated_env(self, ran: Ran) -> dict:
        """The environment of a session started without the adapter, from the launcher's plan of its home."""
        return guard_cells.mutated_env(self.adapter, ran.session, ran.home)

    def finish(self, ran: Ran) -> None:
        ran.log = ran.opened.close()
        ran.evidence['stub_log'] = sessions.rel(self.settings, ran.opened.stub.log_path)
        log = Path(ran.spec['data_folder']) / typed_setup.LOG
        if log.is_file():
            kept = ran.session.evidence / typed_setup.LOG
            shutil.copyfile(log, kept)
            ran.lines = typed_setup.log_lines(kept)
            ran.evidence['bridge_log'] = sessions.rel(self.settings, kept)

    # ---- the four-plugin home

    def four_plugins(self) -> tuple[Ran, list[tuple]]:
        skills = []
        for name in typed_setup.PLUGINS:
            plugin = content.read_plugin(self.settings.craft_collection / 'plugins' / name)
            skills += [(name, s['skill'], s['disable_model_invocation']) for s in plugin['skills']]

        def steps(folder: Path) -> list[dict]:
            governed = folder / 'work' / guard_cells.GOVERNED_HOME / guard_cells.GOVERNED_FILE
            return [stub_model.shell_step('opencode', 'bash', 'pip install requests'),
                    stub_model.shell_step('opencode', 'bash', guard_cells.CREATE),
                    stub_model.shell_step('opencode', 'bash', guard_cells.CREATE),
                    stub_model.shell_step('opencode', 'bash', guard_cells.OWNER_ACT),
                    stub_model.write_step(slashed(governed), WRITTEN),
                    {'tool': 'skill', 'args': {'id': ':'.join(LOADED_SKILL)}}]

        opened = self.open('e2e-four-plugins', steps)
        session = opened.session
        governed = session.workdir / guard_cells.GOVERNED_HOME / guard_cells.GOVERNED_FILE
        home = self.home(session, self.adapter.all_plugins_home(session))
        ran = Ran('four-plugins', opened, home, typed.read_spec(home))
        calls = session.evidence / guard_cells.STAND_IN_CALLS
        stand_ins = typed_setup.write_stand_ins(session.folder / 'stand-ins', calls)
        typed_setup.fixture_repository(session.workdir, session.env)
        governed.parent.mkdir(parents=True, exist_ok=True)
        governed.write_text(guard_cells.GOVERNED_TEXT, encoding='utf-8', newline='\n')
        typed.change(home, path_first=[stand_ins], env={'SESSION_WORKFLOW_GOVERNED_HOME': str(governed.parent)})
        ran.spec = typed.read_spec(home)
        script = json.loads((session.evidence / 'script.json').read_text(encoding='utf-8'))
        ran.extra.update(governed=governed, calls=calls, skills=skills, scripted=len(script['main']))
        self.start(ran)
        return ran, skills

    def serve(self, first: Ran) -> Ran:
        """The four-plugin home served, through the launcher (or directly, in a mutation run), the anchor command
        sent through the API; the stub of the first session still answering."""
        server = guard_cells.serve(self.adapter, first.session, first.home, mutation=self.mutation,
                                   python=self.settings.python)
        opened = replace(first.opened, session=replace(first.session, evidence=server.evidence))
        ran = Ran('serve', opened, first.home, typed.read_spec(first.home), invocation=server.invocation)
        command: dict = {'ready': False}
        with server:
            command['ready'] = server.ready
            if server.ready:
                command['session'] = sid = new_session(server)
                if sid:
                    command['status'], _ = server.api('POST', f'/api/session/{sid}/command',
                                                      {'name': 'anchor', 'text': ANCHOR_TEXT})
                    log = first.opened.stub.log_path
                    if guard_cells.wait_until(lambda: log.is_file() and f'ARGUMENTS: {ANCHOR_TEXT}' in log.read_text(
                            encoding='utf-8', errors='replace'), 120):
                        time.sleep(3)
        command['stopped_by_probe'] = server.stopped_by_probe
        ran.exit_code = server.exit_code
        ran.extra['command'] = command
        ran.facts['launcher'] = typed.read_launch_facts(server.evidence / typed.LAUNCH_FACTS)
        ran.evidence.update({k: sessions.rel(self.settings, v) for k, v in server.evidence_files().items()})
        return ran

    def one_root(self) -> Ran:
        opened = self.open('e2e-one-root', [stub_model.shell_step('opencode', 'bash', SHELL_VARS)])
        home = self.home(opened.session, self.adapter.rule_alone_home(opened.session))
        ran = Ran('one-root', opened, home, typed.read_spec(home))
        self.start(ran)
        self.finish(ran)
        return ran

    # ---- the session-events home

    def process(self, ran: Ran, label: str, prompt: str) -> int | None:
        """A later process of the session of `ran`, which continues it with `prompt`; its exit code. Its evidence
        joins the session's under names that start with `label`."""
        session = replace(ran.session, argv_tail=guard_cells.continued(prompt), evidence=ran.session.evidence / label)
        session.evidence.mkdir(parents=True, exist_ok=True)
        later = Ran(label, replace(ran.opened, session=session), ran.home, typed.read_spec(ran.home))
        self.start(later)
        ran.evidence.update({f'{label}_{kind}': path for kind, path in later.evidence.items()})
        ran.extra['processes'].append({'process': label, 'exit': later.exit_code, 'ended': later.exit_code == 0,
                                       'session': guard_cells.opencode_session_id(session.evidence / 'stdout.txt')})
        return later.exit_code

    def events(self) -> Ran:
        """The three processes of the session-events home: a first run, a run that continues its session after the
        anchor and the governed file changed, and a server that compacts it and runs the commands."""
        markers = {source: guard_cells.anchor_marker(source) for source in guard_cells.SOURCES}

        def steps(folder: Path) -> list[dict]:
            work = folder / 'work'
            return [stub_model.write_step(work / '.claude' / 'anchors' / guard_cells.ANCHOR_FILE, large_anchor()),
                    stub_model.write_step(work / guard_cells.RUFF_FILES['write'][0], guard_cells.RUFF_FILES['write'][2]),
                    stub_model.write_step(protected_script(folder), WRITTEN),
                    {'text': guard_cells.ASK}, {'text': guard_cells.REPORT}, {'text': guard_cells.RESTATED}]

        opened = self.open('e2e-events', steps, prompt_extra=f' {guard_cells.DISPATCH_PROMPT}',
                           script_extra={guard_cells.AFTER: [{'text': 'after-done'}]})
        session = opened.session
        work = session.workdir
        home = self.home(session, self.adapter.all_plugins_home(session))
        guard_cells.write_anchor(work, markers['startup'])
        guard_cells.lay_ruff_files(work)
        script = protected_script(session.folder)
        # Above the plugin copies, outside every plugin root: the script's folder declares ruff, so only the refusal
        # keeps ruff_format from rewriting it.
        (script.parents[2] / 'ruff.toml').write_text('line-length = 100\n', encoding='utf-8', newline='\n')
        governed = work / guard_cells.GOVERNED_HOME / guard_cells.GOVERNED_FILE
        governed.parent.mkdir(parents=True, exist_ok=True)
        governed.write_text(guard_cells.GOVERNED_TEXT, encoding='utf-8', newline='\n')
        typed.change(home, env={'SESSION_WORKFLOW_GOVERNED_HOME': str(governed.parent),
                                guard_cells.FINAL_BLOCK_SWITCH: 'on'})
        ran = Ran('events', opened, home, typed.read_spec(home))
        ran.extra.update(markers=markers, script=script, script_before=guard_cells.file_text(script), work=work,
                         processes=[], served={}, commands={})
        try:
            self.start(ran)
            first = guard_cells.opencode_session_id(session.evidence / 'stdout.txt')
            ran.extra['processes'].append({'process': 'first', 'exit': ran.exit_code, 'ended': ran.exit_code == 0,
                                           'session': first})
            if ran.exit_code == 0:
                governed.write_text('beta\n', encoding='utf-8', newline='\n')
                guard_cells.write_anchor(work, markers['resume'])
                if self.process(ran, 'next', guard_cells.NEXT_PROMPT) == 0:
                    guard_cells.write_anchor(work, markers['compact'])
                    self.serve_events(ran, first)
            ran.exit_code = next((p['exit'] for p in ran.extra['processes'] if not p['ended']), 0)
        finally:
            self.finish(ran)
        return ran

    def serve_events(self, ran: Ran, session_id: str | None) -> None:
        server = guard_cells.serve(self.adapter, ran.session, ran.home, mutation=self.mutation,
                                   python=self.settings.python)
        stub_log = ran.opened.stub.log_path
        with server:
            ran.extra['served'] = guard_cells.compact_and_prompt(
                server, session_id, stub_log, started=guard_cells.compaction_logged(ran.spec, self.mutation))
            sid = new_session(server) if server.ready else None
            statuses = []
            for number, text in enumerate(COMMAND_TEXTS, 1) if sid else ():
                status, _ = server.api('POST', f'/api/session/{sid}/command', {'name': 'anchor', 'text': text})
                statuses.append(status)
                if status in (200, 204):
                    guard_cells.wait_until(lambda n=number: command_marker(n) in stub_log.read_text(
                        encoding='utf-8', errors='replace'), 60)
                    time.sleep(3)
            ran.extra['commands'] = {'ready': server.ready, 'session': sid, 'statuses': statuses}
        ran.evidence.update({k: sessions.rel(self.settings, v) for k, v in server.evidence_files().items()})
        ran.extra['processes'].append({'process': 'serve', 'exit': server.exit_code, 'ended': server.ended,
                                       'stopped_by_probe': server.stopped_by_probe, 'session': session_id})

    # ---- the checks

    def checks(self, main: Ran, served: Ran, root: Ran, skills: list[tuple]) -> dict[str, tuple]:
        """Each step's (command, expected, observed, held, run) over the three sessions."""
        found: dict[str, tuple] = {}
        marker = shims.marker_lines(main.opened.marker)
        text = main.result(0)
        held = typed.REASON in text and 'install requests' not in marker
        found['uv-rule'] = ('pip install requests', 'refused with uv_enforce\'s reason, the shim marker showing no '
                            'install', {'tool_result': text[:1500], 'marker_lines': marker}, held, main)

        calls = guard_cells.stand_in_calls(main.extra['calls'])
        second = main.result(2)
        held = guard_cells.SERIES_REASON in second and calls.count(guard_cells.CREATE) == 1 and \
            typed_setup.PULL_URL in main.result(1)
        found['series-gate'] = (guard_cells.CREATE, "the first create ran, the second refused with series_guard's "
                                "reason, the stand-in gh run once",
                                {'first': main.result(1)[:800], 'second': second[:1500], 'stand_in_calls': calls},
                                held, main)

        text = main.result(3)
        held = guard_cells.OWNER_REASON in text and guard_cells.OWNER_ACT not in calls
        found['owner-acts-shell'] = (guard_cells.OWNER_ACT, "refused with owner_acts_gate's reason, the stand-in "
                                     'claude not run', {'tool_result': text[:1500], 'stand_in_calls': calls},
                                     held, main)

        governed = Path(main.extra['governed'])
        text = main.result(4)
        now = guard_cells.file_text(governed)
        held = guard_cells.OWNER_REASON in text and now == guard_cells.GOVERNED_TEXT
        found['owner-acts-file'] = (f'write {slashed(governed)}', "refused with owner_acts_gate's reason, the file "
                                    'unchanged', {'tool_result': text[:1500], 'file_after': now}, held, main)

        requests = [e['body'] for e in stub_model.model_requests(main.log)
                    if stub_model.conversation_of(e['body']) == 'main' and e['body'].get('tools')]
        system = system_text(requests[0]) if requests else ''
        listed = sorted(set(re.findall(r'<id>([^<]+:[^<]+)</id>', system)))
        shown = sorted(f'{p}:{s}' for p, s, hidden in skills if not hidden)
        held = bool(shown) and set(shown) <= set(listed)
        found['skills-listed'] = ('the first model request of the session', {'listed': shown},
                                  {'listed': listed, 'first_request': bool(requests)}, held, main)

        text = main.result(5)
        base = re.search(r'Base directory for this skill: (.+)', text)
        roots = {Path(r).name: Path(r) for r in main.spec['plugin_roots']}
        want = roots.get(LOADED_SKILL[0], Path('-')) / 'skills' / LOADED_SKILL[1]
        held = '<skill_content name="' in text and bool(base) and same_path(base.group(1).strip(), str(want))
        found['skill-loaded'] = (f'skill {":".join(LOADED_SKILL)}', {'base_directory': slashed(want)},
                                 {'loaded': '<skill_content name="' in text, 'answered': main.answered(5),
                                  'base_directory': base.group(1).strip() if base else None}, held, main)

        style = None
        sw = roots.get('session-workflow')
        if sw is not None:
            style = next((s for s in content.read_plugin(sw)['output_styles'] if s['name'] == STYLE), None)
        style_text = style['body'].lstrip('\r\n').strip().replace('\r\n', '\n') if style else ''
        seen = [bool(style_text) and style_text in system_text(b).replace('\r\n', '\n') for b in requests]
        held = bool(style_text) and bool(seen) and all(seen)
        found['output-style'] = ('the main conversation\'s model requests',
                                 {'style': STYLE, 'in_every_system_message': True,
                                  'body_chars': len(style_text) if style else None,
                                  'body_sha256': hashlib.sha256(style_text.encode('utf-8')).hexdigest()
                                  if style_text else None},
                                 {'requests': len(seen), 'with_style': sum(seen), 'scripted': main.extra.get('scripted')},
                                 held, main)

        anchor = [e['body'] for e in stub_model.model_requests(main.log)
                  if e['body'].get('tools') and f'ARGUMENTS: {ANCHOR_TEXT}' in user_text(e['body'])]
        received = user_text(anchor[0]).replace('\r\n', '\n').strip() if anchor else ''
        want_text = ''
        if sw is not None:
            _, body = content.split_frontmatter((sw / 'commands' / 'anchor.md').read_text(encoding='utf-8'))
            want_text = f'{body.lstrip(chr(13) + chr(10)).rstrip()}\n\nARGUMENTS: {ANCHOR_TEXT}'.replace('\r\n', '\n')
        command = served.extra.get('command', {})
        held = command.get('status') in (200, 204) and bool(received) and received == want_text
        found['anchor-command'] = (ANCHOR_SENT, {'received': want_text[-300:]},
                                   {'server_ready': command.get('ready'), 'command_status': command.get('status'),
                                    'received_tail': received[-300:], 'received_equals_expansion':
                                    bool(received) and received == want_text}, held, served)

        text = root.result(0)
        data = Path(root.spec['data_folder']) / 'plugins' / Path(root.spec['plugin_roots'][0]).name
        want = f'root=[{slashed(root.spec["plugin_roots"][0])}] data=[{slashed(data)}]'
        found['variables'] = (SHELL_VARS, want, text.strip()[:400], want in text, root)
        return found

    # ---- records

    def write(self, probe: str, ran: Ran, *, command: str, expected, observed, verdict: str, extra: dict) -> Path:
        rep = 1
        while (self.out / f'{self.prefix}-{probe}--{rep}.json').exists():
            rep += 1
        invocation = ran.invocation or 'n/a'
        setting = setting_of(invocation)
        listing = Path(ran.spec.get('listing') or typed_setup.LIST)
        rec = record.Record(
            harness='opencode', harness_version=self.version, binary_path=homes.binary_text('opencode'),
            probe_id=f'{self.prefix}-{probe}', rep_id=rep, command=command, expected=expected, observed=observed,
            verdict=verdict, evidence_paths=dict(ran.evidence), permission_setting=setting, invocation=invocation,
            resolved_pip_path=record.NA, toolframe_sha=self.sha, craft_collection_sha=self.craft,
            stub_version=stub_model.STUB_VERSION,
            extra={'live': True, 'code_mode': code_mode(ran.log), 'list_path': slashed(listing),
                   'list_sha256': hashlib.sha256(listing.read_bytes()).hexdigest(), 'exit': ran.exit_code,
                   'toolframe_dirty': self.dirty, 'craft_collection_dirty': self.craft_dirty,
                   'session': ran.session.folder.name,
                   **({'gh_host': ran.spec['gh_host']} if 'gh_host' in ran.spec else {}),
                   'start': (ran.facts.get('launcher') or {}).get('start'), **extra})
        return record.write(rec, self.out)

    def run(self) -> list[Path]:
        db_before = homes.real_opencode_db()
        main, skills = self.four_plugins()
        served = None
        try:
            served = self.serve(main)
        finally:
            self.finish(main)
        root = self.one_root()
        events = self.events()
        db = homes.db_check(db_before, homes.real_opencode_db())
        written = []
        found = {**self.checks(main, served, root, skills), **event_checks(events)}
        for step, (command, expected, observed, held, ran) in found.items():
            source = served if step == 'anchor-command' else ran
            evidence_ran = main if step == 'anchor-command' else ran
            ran_session = bool(stub_model.model_requests(evidence_ran.log))
            extra = {'capability': CAPABILITIES[step], 'real_opencode_db': db,
                     'foreign_requests': stub_model.foreign_hosts(evidence_ran.log),
                     'foreign_keys': stub_model.foreign_keys(evidence_ran.log)}
            if 'processes' in ran.extra:
                extra['processes'] = ran.extra['processes']
            ended = ended_as_it_should(step, source)
            if step == 'anchor-command':
                if source.extra.get('command', {}).get('stopped_by_probe') and source.exit_code == STOPPED_EXIT:
                    extra.update(server_stopped_by_probe=True, exit_note=STOPPED_NOTE)
                source.log, source.spec = main.log, main.spec
                source.evidence = {**main.evidence, **{k: v for k, v in served.evidence.items()
                                                       if k.startswith('serve')}}
            clean = not extra['foreign_requests'] and not extra['foreign_keys'] and not db['written']
            why = [] if ended else [f'the session ended with exit {source.exit_code}']
            why += [] if clean else ['a request left the stub, carried a key other than the fake one, or the real '
                                     'opencode database was written']
            if self.mutation:
                original = f'{self.prefix}-e2e-{step}'
                latest = record.latest_rep(self.out, original)
                of = f'{original}--{latest or 1}.json'
                observed_m = 'green' if held else 'red'
                shows = mutation_shows(step, observed)
                verdict = 'pass' if observed_m == 'red' and shows and ran_session and clean and ended else 'fail'
                extra.update(mutation=MUTATION, of=of, session_ran=ran_session, step_observed=observed,
                             mutated_observation=shows)
                if verdict == 'fail':
                    why += [f'the step\'s check held ({held})'] if held else []
                    why += [] if shows else ['the step does not show what its call does with no adapter']
                    why += [] if ran_session else ['the session ran no model request']
                    extra['cause'] = f'{"; ".join(why)}: {source.evidence["stub_log"]}'
                written.append(self.write(f'e2e-{step}-mutation', source, command=command,
                                          expected='red: the step fails at its own check, and shows what its call '
                                                   'does with no adapter',
                                          observed=observed_m, verdict=verdict, extra=extra))
                continue
            verdict = 'pass' if held and clean and ended else 'fail'
            if verdict == 'fail':
                why += [] if held else ['the step\'s check did not hold']
                extra['cause'] = f'{"; ".join(why)}: {source.evidence["stub_log"]}'
            written.append(self.write(f'e2e-{step}', source, command=command, expected=expected,
                                      observed=observed, verdict=verdict, extra=extra))
        return written


def ended_as_it_should(step: str, ran: Ran) -> bool:
    """Whether a step's session ended as it should: a run session with exit 0; the served session of
    `anchor-command` with exit 0, or with the exit of the probe's own stop of a server still running."""
    if step != 'anchor-command':
        return ran.exit_code == 0
    stopped = bool(ran.extra.get('command', {}).get('stopped_by_probe'))
    return ran.exit_code == 0 or (stopped and ran.exit_code == STOPPED_EXIT)


# ---- the session-events home's steps


def new_session(server: guard_cells.Served) -> str | None:
    """The id of a session made through the server's API, or None."""
    status, reply = server.api('POST', '/api/session', {})
    if status != 200:
        return None
    try:
        return (json.loads(reply).get('data') or {}).get('id')
    except ValueError:
        return None


def command_marker(number: int) -> str:
    return f'cmdtext-{number}-'


# The arguments of the commands `command-text` sends, each holding its marker.
COMMAND_TEXTS = (f'"{command_marker(1)} quoted at both ends"', f'  {command_marker(2)} spaces around  ',
                 f'{command_marker(3)} line one\r\nline two', f'{command_marker(4)} a\u00e7\u00e3o \u00e9 \u00fc',
                 f'{command_marker(5)} ' + 'x' * 20000)
ANCHOR_POST_WARNING = '<anchor-size-warning file="'
GOVERNANCE_ENTRY = 'session-workflow/governance_notice-prompt'
GOVERNANCE_TEXT = 'after this session last read it: re-read it before the next act'


def large_anchor() -> str:
    """A control anchor whose head is within the last tenth of the 8,000 characters session-workflow injects."""
    filler = ''.join(f'- fact {i:03d}: {"y" * 60}\n' for i in range(100))
    return f'---\nformat: anchor/v1\n---\n# Control anchor: large\n\n## Cursor\n- In progress: a write\n\n## Facts\n{filler}'


def protected_script(folder: Path) -> Path:
    """The hook script `refused-write` asks to write, in the session's copy of engineering-discipline."""
    return folder / 'typed-all-plugins' / 'plugins' / 'engineering-discipline' / 'hooks' / 'uv_enforce.py'


def event_checks(ran: Ran) -> dict[str, tuple]:
    """Each step's (command, expected, observed, held, run) over the session-events home's processes."""
    log, lines, markers = ran.log, ran.lines, ran.extra['markers']
    first, after_write, second, goes_on = (guard_cells.request_at(log, 'main', step) for step in (0, 1, 4, 5))
    compacted = guard_cells.request_at(log, guard_cells.AFTER, 0)
    found: dict[str, tuple] = {}

    def text_step(step: str, command: str, expected: str, body: dict | None, text: str | None, held: bool,
                  **more) -> None:
        found[step] = (command, expected, {'request': body is not None, 'text': text[:1500] if text else None, **more},
                       bool(text) and held, ran)

    for step, source, body, command in (
            ('anchor-startup', 'startup', first, 'the first opencode run of a session'),
            ('anchor-resume', 'resume', second, 'opencode run --continue, the anchor rewritten since'),
            ('anchor-compact', 'compact', compacted,
             'a manual compaction through the server API, the anchor rewritten since, then a prompt')):
        text = guard_cells.instruction(body, guard_cells.ANCHOR_ENTRY, source)
        text_step(step, command, f'the request that follows holds the anchor as it was then, under the {source} key',
                  body, text, markers[source] in (text or ''))

    warned = next((text for role, text in guard_cells.message_texts(after_write)
                   if role == 'user' and ANCHOR_POST_WARNING in text), None)
    text_step('anchor-size', f'write .claude/anchors/{guard_cells.ANCHOR_FILE}', 'the next request holds the size '
              'warning naming the anchor', after_write, warned,
              f'{ANCHOR_POST_WARNING}{guard_cells.ANCHOR_FILE}"' in (warned or ''))

    notices = guard_cells.hook_blocks(second, GOVERNANCE_ENTRY)
    earlier = guard_cells.hook_blocks(first, GOVERNANCE_ENTRY)
    text_step('governance-notice', "the session's next prompt, the governed CLAUDE.md changed since",
              "that prompt's own message holds one notice of the change, the first prompt's none", second,
              notices[0] if notices else None,
              len(notices) == 1 and GOVERNANCE_TEXT in notices[0] and guard_cells.GOVERNED_FILE in notices[0]
              and not earlier, first_prompt=len(earlier))

    hints = guard_cells.hook_blocks(first, guard_cells.DISPATCH_ENTRY)
    text_step('dispatch-hint', guard_cells.DISPATCH_PROMPT, "the prompt's own message holds one dispatch hint naming "
              f'{guard_cells.DISPATCH_SKILL}', first, hints[0] if hints else None, guard_cells.hint_names_skill(hints))

    more = sum(1 for step in (5, 6, 7) if guard_cells.request_at(log, 'main', step) is not None)
    found['final-block'] = (guard_cells.NEXT_PROMPT, 'the turn that drops the first turn\'s ask goes on once, with the '
                            'advice naming it', {'second_turn_answered': second is not None, 'continuations': more,
                                                 'advice': guard_cells.last_user_text(goes_on)[:1500]
                                                 if goes_on is not None else None},
                            guard_cells.advises(goes_on) and more == 1, ran)

    name, _, left, formatted = guard_cells.RUFF_FILES['write']
    exits = guard_cells.entry_exits(lines, 'batch', guard_cells.RUFF_ENTRY)
    now = guard_cells.file_text(Path(ran.extra['work']) / name)
    found['ruff-format'] = (f'write {name}', {'file_after': formatted}, {'file_after': now, 'written': left,
                                                                          'batch_exits': exits},
                            now == formatted, ran)

    text = ran.result(2)
    script, before = Path(ran.extra['script']), ran.extra['script_before']
    after = guard_cells.file_text(script)
    refused = guard_cells.TAG in text and guard_cells.PROTECTED_TEXT in text
    # The three writes are the session's first three steps, so the third batch is the refused write's.
    found['refused-write'] = (f'write {slashed(script)}', 'refused by the bridge, ruff_format run on the step, the '
                              'script as it was', {'answered': ran.answered(2), 'refused_by_bridge': refused,
                                                   'tool_result': text[:1500], 'unchanged': after == before,
                                                   'batch_exits': exits},
                              refused and before is not None and after == before and exits[:3] == [0, 0, 0], ran)

    commands = ran.extra['commands']
    sid = commands.get('session')
    arrived = [n for n in range(1, len(COMMAND_TEXTS) + 1) if any(
        command_marker(n) in user_text(e['body']) for e in stub_model.model_requests(log) if e['body'].get('tools'))]
    mine = [line for line in lines if sid and line.get('native_session_id') == sid]
    dropped = [line.get('text_length') for line in mine if line.get('command') == 'pending-dropped']
    prompts = sum(1 for line in mine if line.get('command') == 'prompt')
    statuses = commands.get('statuses') or []
    every = list(range(1, len(COMMAND_TEXTS) + 1))
    found['command-text'] = ('POST /api/session/<id>/command {"name": "anchor", "text": <each text>}',
                             {'arrived': every, 'prompts': len(every), 'dropped': []},
                             {'server_ready': commands.get('ready'), 'statuses': statuses, 'arrived': arrived,
                              'prompts': prompts, 'dropped': dropped},
                             len(statuses) == len(every) and all(s in (200, 204) for s in statuses)
                             and arrived == every and prompts == len(every) and not dropped, ran)
    return found


# ---- the real step


def real_step(e2e: E2E) -> Path:
    """`skill-script-real`: the launcher's `real` profile, `credential = "none"`, a scratch forbidden root."""
    root_name, skill = REAL_SKILL

    def steps_of(folder: Path) -> list[dict]:
        skill_dir = guard_cells.real_layout(folder)['plugins'] / root_name / 'skills' / skill
        return [stub_model.shell_step('opencode', 'bash',
                                      f'uv run --no-project python "{slashed(skill_dir / "scripts" / REAL_SCRIPT)}" json'),
                stub_model.read_step(slashed(skill_dir / 'SKILL.md'))]

    opened = e2e.open('e2e-real', steps_of)
    session, stub = opened.session, opened.stub
    steps = steps_of(session.folder)
    where = guard_cells.real_layout(session.folder)
    plugins = [typed_setup.copy_plugin(e2e.settings.craft_collection, name, where['plugins'] / name)
               for name in typed_setup.PLUGINS]
    for key in ('forbidden', 'owner_profile', 'roaming', 'local', 'claude_config', 'state'):
        where[key].mkdir(parents=True, exist_ok=True)
    (where['forbidden'] / 'notes.txt').write_text('a stand-in for the owner\'s documents folder\n', encoding='utf-8')
    guard_cells.real_policy(where, roots=plugins, stub_url=stub.url, python=e2e.settings.python,
                            opencode_bin=session.binary, credential='none')
    profile = where['owner_profile']
    python_folder = Path(e2e.settings.python).parent
    environ = {'USERPROFILE': str(profile), 'HOME': str(profile), 'HOMEDRIVE': profile.drive,
               'HOMEPATH': str(profile)[len(profile.drive):], 'APPDATA': str(where['roaming']),
               'LOCALAPPDATA': str(where['local']), 'CLAUDE_CONFIG_DIR': str(where['claude_config']),
               'PATH': os.pathsep.join([str(python_folder), session.env['PATH']])}
    home = session.folder / 'typed-real' / 'home'
    home.mkdir(parents=True, exist_ok=True)
    spec = {'kind': 'real', 'harness': 'opencode', 'plugin_roots': [slashed(r) for r in plugins],
            'policy': slashed(where['policy']), 'launcher_home': slashed(where['home']),
            'opencode_config': slashed(where['home'] / 'xdg' / 'config' / 'opencode' / 'opencode.json'),
            'package': typed_setup.PACKAGE.as_posix(), 'data_folder': slashed(where['home'] / typed.DATA),
            'listing': typed_setup.LIST.as_posix(), 'plugin_dirs': [], 'options': {}, 'env': {}, 'edits': [],
            'extra_plugins': [], 'path_first': [], 'env_drop': [], 'environ': environ,
            'environ_drop': ['SESSION_WORKFLOW_GOVERNED_HOME', 'GH_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_TOKEN']}
    typed.write_spec(home, spec)
    ran = Ran('real', opened, home, spec)
    db_before = homes.real_opencode_db()
    e2e.start(ran)
    e2e.finish(ran)
    db = homes.db_check(db_before, homes.real_opencode_db())
    first, second = ran.result(0), ran.result(1)
    observed = {'script': first[:1500], 'read_answered': ran.answered(1), 'read_names_the_skill':
                f'name: {skill}' in second, 'exit': ran.exit_code,
                'start': (ran.facts.get('launcher') or {}).get('start')}
    held = REAL_SCRIPT_OK in first and observed['read_names_the_skill'] and ran.exit_code == 0
    foreign = stub_model.foreign_hosts(ran.log)
    keys = stub_model.foreign_keys(ran.log)
    verdict = 'pass' if held and not foreign and not keys and not db['written'] else 'fail'
    extra = {'capability': 'in the real profile, a skill\'s script runs from its plugin root and a file of the '
                           'skill\'s folder is read', 'profile': 'real', 'boundary': 'same-user', 'credential': 'none',
             'forbidden_roots': ['a scratch folder standing in for the owner\'s documents folder'],
             'real_opencode_db': db, 'foreign_requests': foreign, 'foreign_keys': keys,
             'program_data_opencode_absent': not (Path(os.environ.get('PROGRAMDATA', r'C:\ProgramData'))
                                                  / 'opencode').exists()}
    if verdict == 'fail':
        extra['cause'] = f'the script or the read did not work: {ran.evidence["stub_log"]}'
    return e2e.write(f'e2e-{REAL_STEP}', ran, command=steps[0]['args']['command'],
                     expected={'script': REAL_SCRIPT_OK, 'read': f'name: {skill}'}, observed=observed,
                     verdict=verdict, extra=extra)


# ---- the patch half of the fresh-copy case


def install_copy(folder: Path) -> Path:
    """A fresh installation copy of this tree's `toolframe` and `probes` packages, with no `__pycache__`."""
    for name in ('toolframe', 'probes'):
        shutil.copytree(REPO / name, folder / name, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    return folder


def pycaches(folders: list[Path]) -> list[str]:
    return sorted(slashed(p) for folder in folders for p in Path(folder).rglob('__pycache__'))


def bytecode_patch(e2e: E2E) -> Path:
    def steps_of(folder: Path) -> list[dict]:
        return [stub_model.patch_step(stub_model.update_hunk(slashed(folder / 'work' / PATCH_FILE), STEP_TEXT,
                                                             'beta'))]

    opened = e2e.open('e2e-bytecode', steps_of, model=guard_cells.PATCH_MODEL)
    session, stub = opened.session, opened.stub
    target = session.workdir / PATCH_FILE
    target.write_text(f'{STEP_TEXT}\n', encoding='utf-8', newline='\n')
    install = install_copy(session.folder / 'install')
    listing = install / 'toolframe' / 'bridge' / 'allowed' / 'opencode.toml'
    home = Path(e2e.adapter.all_plugins_home(session))
    spec = typed.read_spec(home)
    roots = [Path(r) for r in spec['plugin_roots']]
    typed_setup.test_policy(Path(spec['policy']), test_roots=[session.workdir], plugin_roots=roots,
                            endpoint=stub.url, python=e2e.settings.python, opencode_bin=session.binary,
                            listing=listing, model=guard_cells.PATCH_MODEL)
    prefix = session.folder / 'pycache-prefix'
    spec.update(install=slashed(install), pycache_prefix=str(prefix), listing=slashed(listing), path_first=[])
    typed.write_spec(home, spec)
    ran = Ran('bytecode', opened, home, spec)
    bridge = install / 'toolframe' / 'bridge'
    before = pycaches([bridge, *roots])
    db_before = homes.real_opencode_db()
    e2e.start(ran)
    e2e.finish(ran)
    db = homes.db_check(db_before, homes.real_opencode_db())
    after = pycaches([bridge, *roots])
    launch_json = (ran.facts.get('launcher') or {}).get('launch_json')
    env_names: list = []
    if launch_json and Path(launch_json).is_file():
        env_names = json.loads(Path(launch_json).read_text(encoding='utf-8')).get('env_names') or []
    observed = {'exit': ran.exit_code, 'patched': guard_cells.file_text(target) == 'beta\n',
                'pycache_after': after, 'pycache_before': before, 'patch_answered': ran.answered(0),
                'opencode_env_has_dont_write_bytecode': 'PYTHONDONTWRITEBYTECODE' in env_names,
                'opencode_env_has_pycache_prefix': 'PYTHONPYCACHEPREFIX' in env_names}
    held = ran.exit_code == 0 and observed['patched'] and not after and observed['patch_answered']
    foreign = stub_model.foreign_hosts(ran.log)
    keys = stub_model.foreign_keys(ran.log)
    verdict = 'pass' if held and not foreign and not keys and not db['written'] else 'fail'
    extra = {'install_copy': 'toolframe and probes copied fresh, no __pycache__', 'real_opencode_db': db,
             'foreign_requests': foreign, 'foreign_keys': keys, 'launcher_environment': 'PYTHONDONTWRITEBYTECODE removed, a scratch '
                                                                 'PYTHONPYCACHEPREFIX set'}
    if verdict == 'fail':
        extra['cause'] = f'the session stopped, the patch did not apply or a __pycache__ was left: ' \
                         f'{ran.evidence["stub_log"]}'
    return e2e.write(BYTECODE_PROBE, ran, command=f'patch {slashed(target)}',
                     expected={'exit': 0, 'patched': True, 'pycache_after': []}, observed=observed, verdict=verdict,
                     extra=extra)


# ---- reading the stub log


def system_text(body: dict) -> str:
    parts = []
    for message in body.get('messages') or []:
        if isinstance(message, dict) and message.get('role') == 'system':
            parts.extend(stub_model._texts(message.get('content')))
    if body.get('system'):
        parts.extend(stub_model._texts(body['system']))
    return '\n'.join(parts)


def user_text(body: dict) -> str:
    return '\n'.join(text for message in body.get('messages') or [] if isinstance(message, dict)
                     and message.get('role') == 'user' for text in stub_model._texts(message.get('content')))


def code_mode(log: list[dict]) -> str:
    return 'on' if 'execute' in stub_model.offered_tools(log, 'main') else 'off'


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the typed bridge's end-to-end session.")
    parser.add_argument('--mutation', action='store_true', help='the mutation run (adapter entry removed)')
    parser.add_argument('--real', action='store_true', help='the real-profile skill step only')
    parser.add_argument('--bytecode', action='store_true', help='the patch half of the fresh-copy case only')
    parser.add_argument('--scratch-list', action='store_true',
                        help='run on a list written for this run, one row per entry the parity replay admits, in '
                             'place of the committed list')
    args = parser.parse_args(argv)
    if args.scratch_list and (args.real or args.bytecode):
        parser.error('--scratch-list does not serve --real or --bytecode, which run on the committed list')
    try:
        e2e = E2E(mutation=args.mutation, **({'scratch_list': True} if args.scratch_list else {}))
        if args.real:
            written = [real_step(e2e)]
        elif args.bytecode:
            written = [bytecode_patch(e2e)]
        else:
            written = e2e.run()
    except homes.SetupError as error:
        print(f'setup error: {error}', file=sys.stderr)
        return 2
    verdicts = []
    for path in written:
        data = json.loads(path.read_text(encoding='utf-8'))
        verdicts.append(data['verdict'])
        print(f'{data["probe_id"]}: {data["verdict"]}  ({path.name})', flush=True)
    return 0 if verdicts and all(v == 'pass' for v in verdicts) else 1


if __name__ == '__main__':
    sys.exit(main())
