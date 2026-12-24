"""The typed bridge's end-to-end session: one scripted session per home, started by the launcher, one record per
capability the first wave marks tested, and the same script run as a mutation.

    python probes/e2e_session.py [--mutation] [--real] [--bytecode]

Run from the repository root with the probes' shared environment set (`TOOLFRAME_CRAFT_COLLECTION`,
`TOOLFRAME_PROBE_ROOT`, `TOOLFRAME_RECORDS`, `TOOLFRAME_OPENCODE_BIN`, `TOOLFRAME_PYTHON`). Records go to
`TOOLFRAME_RECORDS/<task>/` as `<task>-e2e-<step>--<rep>.json`, each citing its session's stub log, with the live
fields (`code_mode`, `list_path`, `list_sha256`).

The steps, in three sessions of the launcher's `test` profile against the stub model, with the committed list:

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
  `CLAUDE_PLUGIN_DATA` as the plugin's root and data folder.

Every step passes only when its session ended as it should: exit 0 for a run session; for `anchor-command`, whose
server the probe itself stops after the command, exit 0 or the stop's exit 1, the record then stating
`server_stopped_by_probe: true` and why in `exit_note`. No request may leave the stub or carry a key other than the
fake one. `output-style` fails when the plugin copy holds no `step-digest` style or an empty one.

`--mutation` runs the same sessions with opencode started directly from the launcher's rendered home, the adapter's
plugin entry removed (the launcher refuses such a home), and writes `<task>-e2e-<step>-mutation` records, each passing
when its session ran, the step's own check failed, and the step shows what the call did with no adapter in place
(`MUTATED`: the install ran, both creates ran, the owner act ran, the file was written, the skill call was answered
with no skill content, the server answered the command 404, the first request listed no skill, every scripted
request came without the style, the variables were unset). `of` names the latest rep of the unmutated record, and
`step_observed` holds what the step observed, which the record check compares with that record's `observed`.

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
import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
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
SERVER_USER = 'opencode'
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


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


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
    def __init__(self, mutation: bool = False) -> None:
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
        stub = stub_model.StubServer(evidence / 'stub.jsonl', script).start()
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
        env = self.mutated_env(ran)
        argv = [str(session.binary), *session.argv_tail]
        out, err = session.evidence / 'stdout.txt', session.evidence / 'stderr.txt'
        code, _ = homes.run_process(argv, env=env, cwd=session.workdir, stdout=out, stderr=err)
        ran.invocation, ran.exit_code = homes.command_line(argv), code
        ran.evidence.update({k: sessions.rel(self.settings, v) for k, v in
                             {'harness_stdout': out, 'harness_stderr': err}.items() if sessions.nonempty(v)})

    def mutated_env(self, ran: Ran) -> dict:
        """Plan the launcher's home with the mutation's configuration; the session's environment, without the
        launch token."""
        spec = typed.read_spec(ran.home)
        env_file = ran.session.evidence / 'mutation-env.json'
        spec.update(mutation=MUTATION, env_file=env_file.as_posix())
        typed.write_spec(ran.home, spec)
        child, env, cwd = self.adapter.child(ran.session, ran.home)
        out, err = ran.session.evidence / 'plan-stdout.txt', ran.session.evidence / 'plan-stderr.txt'
        code, _ = homes.run_process(child, env=env, cwd=cwd, stdout=out, stderr=err)
        if code != 0 or not env_file.is_file():
            raise homes.SetupError(f'the launcher plan of the mutation run exited {code}: see {err}')
        ran.facts['launcher'] = typed.read_launch_facts(ran.session.evidence / typed.LAUNCH_FACTS)
        config = Path(spec['opencode_config'])
        if config.is_file():
            shutil.copyfile(config, ran.session.evidence / 'opencode-config-mutated.json')
            ran.evidence['opencode_config'] = sessions.rel(self.settings,
                                                           ran.session.evidence / 'opencode-config-mutated.json')
        return json.loads(env_file.read_text(encoding='utf-8'))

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
        home = Path(self.adapter.all_plugins_home(session))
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
        port = free_port()
        password = secrets.token_urlsafe(24)
        typed.change(first.home, env={'OPENCODE_SERVER_PASSWORD': password})
        evidence = first.session.evidence / 'serve'
        evidence.mkdir(parents=True, exist_ok=True)
        session = replace(first.session, argv_tail=['serve', '--hostname', '127.0.0.1', '--port', str(port)],
                          evidence=evidence)
        opened = replace(first.opened, session=session)
        ran = Ran('serve', opened, first.home, typed.read_spec(first.home))
        if self.mutation:
            env = self.mutated_env(ran)
            argv, cwd = [str(session.binary), *session.argv_tail], session.workdir
            ran.invocation = homes.command_line(argv)
        else:
            argv, env, cwd = self.adapter.child(session, first.home)
            ran.invocation = homes.command_line(typed_setup.launcher_invocation(
                self.settings.python, Path(ran.spec['policy']), Path(ran.spec['launcher_home']), session.argv_tail))
        files = (open(evidence / 'serve-stdout.txt', 'wb'), open(evidence / 'serve-stderr.txt', 'wb'))
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=files[0], stderr=files[1], env=env,
                                cwd=str(cwd))
        base = f'http://127.0.0.1:{port}'
        auth = 'Basic ' + base64.b64encode(f'{SERVER_USER}:{password}'.encode('ascii')).decode('ascii')
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        requests: list[dict] = []

        def api(method: str, path: str, body: dict | None = None, keep: bool = True):
            data = json.dumps(body).encode('utf-8') if body is not None else None
            req = urllib.request.Request(base + path, data=data, method=method,
                                         headers={'Authorization': auth, 'Content-Type': 'application/json'})
            try:
                with opener.open(req, timeout=60) as reply:
                    status, text = reply.status, reply.read().decode('utf-8', 'replace')
            except urllib.error.HTTPError as error:
                status, text = error.code, error.read().decode('utf-8', 'replace')
            except OSError as error:
                status, text = None, str(error)
            if keep:
                requests.append({'method': method, 'path': path, 'body': body, 'status': status,
                                 'reply': text[:4000]})
            return status, text

        command: dict = {'ready': False}
        try:
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline and proc.poll() is None:
                status, _ = api('GET', '/api/session', keep=False)
                if status == 200:
                    command['ready'] = True
                    break
                time.sleep(0.5)
            if command['ready']:
                status, reply = api('POST', '/api/session', {})
                sid = None
                if status == 200:
                    try:
                        sid = (json.loads(reply).get('data') or {}).get('id')
                    except ValueError:
                        sid = None
                command['session'] = sid
                if sid:
                    status, _ = api('POST', f'/api/session/{sid}/command', {'name': 'anchor', 'text': ANCHOR_TEXT})
                    command['status'] = status
                    deadline = time.monotonic() + 120
                    while time.monotonic() < deadline:
                        log = first.opened.stub.log_path
                        if log.is_file() and f'ARGUMENTS: {ANCHOR_TEXT}' in log.read_text(encoding='utf-8',
                                                                                           errors='replace'):
                            time.sleep(3)
                            break
                        time.sleep(0.5)
        finally:
            command['stopped_by_probe'] = proc.poll() is None
            homes._kill_tree(proc)
            try:
                proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                pass
            for handle in files:
                handle.close()
        (evidence / 'serve-requests.json').write_text(json.dumps(requests, indent=2) + '\n', encoding='utf-8')
        ran.exit_code = proc.returncode
        ran.extra['command'] = command
        ran.facts['launcher'] = typed.read_launch_facts(evidence / typed.LAUNCH_FACTS)
        for name in ('serve-stdout.txt', 'serve-stderr.txt', 'serve-requests.json'):
            if sessions.nonempty(evidence / name):
                ran.evidence[name.replace('-', '_').replace('.', '_')] = sessions.rel(self.settings, evidence / name)
        return ran

    def one_root(self) -> Ran:
        opened = self.open('e2e-one-root', [stub_model.shell_step('opencode', 'bash', SHELL_VARS)])
        home = Path(self.adapter.rule_alone_home(opened.session))
        ran = Ran('one-root', opened, home, typed.read_spec(home))
        self.start(ran)
        self.finish(ran)
        return ran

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
        db = homes.db_check(db_before, homes.real_opencode_db())
        written = []
        for step, (command, expected, observed, held, ran) in self.checks(main, served, root, skills).items():
            source = served if step == 'anchor-command' else ran
            evidence_ran = main if step == 'anchor-command' else ran
            ran_session = bool(stub_model.model_requests(evidence_ran.log))
            extra = {'capability': CAPABILITIES[step], 'real_opencode_db': db,
                     'foreign_requests': stub_model.foreign_hosts(evidence_ran.log),
                     'foreign_keys': stub_model.foreign_keys(evidence_ran.log)}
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
    args = parser.parse_args(argv)
    try:
        e2e = E2E(mutation=args.mutation)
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
