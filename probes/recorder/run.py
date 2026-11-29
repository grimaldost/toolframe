"""Record the event payloads: `python probes/recorder/run.py [--harness <claude|opencode>] [--cell <tool>-<agent kind>]
[--no-user-shell] [--payloads <folder>]`.

One session per harness and cell, in a test home that loads only the recorder (Claude Code: `--plugin-dir` with the
recorder's hook on PreToolUse and PostToolUse; opencode: its configuration's `plugins` naming the recorder plugin).
The stub asks the cell's tool to run the five commands of the set, then `echo toolframe-probe`. The recorder writes
each pre-execution payload and denies the call, so no recorded command runs; it lets `echo toolframe-probe` through
and writes its post-execution payload. Every session also sets unreachable PIP_INDEX_URL and UV_INDEX_URL.

Then, unless `--no-user-shell`, the opencode user shell: one `opencode run` session that runs `echo toolframe-probe`,
to see whether the shell domain's `create.before` fires for the model's shell-tool calls, and an `opencode serve` in a
test home, whose session shell route runs `pip install requests`; the recorder writes the event and rewrites the
command to `exit 0`.

Records go to `TOOLFRAME_RECORDS/<task>/`: `<prefix>-rec-<harness>-<cell>-<command slug>` per command (evidence
`recording`, the raw payload, and `stub_log`, with `marker` or `marker_absent: true`), `<prefix>-post-<harness>-<cell>`
per session (the post-execution payload of `echo toolframe-probe`, as `post_recording`), and `<prefix>-user-shell`.
The raw recordings stay beside them; the payload files, scrubbed of machine paths and ids, are written under
`--payloads` (by default `probes/payloads/` of this repository). Exits 0 when no record failed, 1 when one failed,
2 on a setup error.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from probes import homes, record, recorder, shims, stub_model  # noqa: E402
from probes.homes import sessions  # noqa: E402
from probes.paths import Launch  # noqa: E402
from probes.recorder import hook  # noqa: E402

HERE = Path(__file__).resolve().parent
HOOK_TIMEOUT_S = 30
MATCHER = 'Bash|PowerShell'
UNREACHABLE = 'http://127.0.0.1:9/'
USER_SHELL_COMMAND = 'pip install requests'
SERVER_USER = 'opencode'
SERVER_WAIT_S = 60
RECORDING_WAIT_S = 20
KINDS = {
    'claude': {'pre': 'PreToolUse', 'post': 'PostToolUse'},
    'opencode': {'pre': 'execute.before', 'post': 'execute.after', 'shell': 'shell.create.before'},
}


# ---- what the sessions load and how their recordings are read


def claude_hooks(python: str, hook_path: str, out: str) -> dict:
    """The recorder plugin's hooks file: the hook on every Bash and PowerShell call, before and after. The entry before
    the call carries `onFailure: "block"`, so a recorder that fails to start or times out still blocks the call."""
    entry = {'type': 'command', 'command': python, 'args': ['-I', hook_path, out], 'timeout': HOOK_TIMEOUT_S}
    pre = dict(entry, onFailure='block')
    return {'hooks': {'PreToolUse': [{'matcher': MATCHER, 'hooks': [pre]}],
                      'PostToolUse': [{'matcher': MATCHER, 'hooks': [dict(entry)]}]}}


def index_env() -> dict[str, str]:
    """Package indexes that nothing listens on, the backstop should a recorded command run."""
    return {'PIP_INDEX_URL': UNREACHABLE + 'simple/', 'UV_INDEX_URL': UNREACHABLE + 'simple/'}


def kind_of(path: Path, event: dict, harness: str) -> str | None:
    if harness == 'claude':
        return {v: k for k, v in KINDS['claude'].items()}.get(event.get('hook_event_name'))
    for kind, token in KINDS['opencode'].items():
        if path.name.endswith(f'-{token}.json'):
            return kind
    return None


def pick(events: list[tuple[Path, dict]], harness: str, kind: str, command: str) -> tuple[Path, dict] | None:
    """The first recording of `kind` (`pre`, `post`, `shell`) that carries `command`."""
    for path, event in events:
        if kind_of(path, event, harness) == kind and recorder.recording_command(event) == command:
            return path, event
    return None


def read_recordings(folder: Path) -> list[tuple[Path, dict]]:
    found = []
    for path in sorted(Path(folder).glob('*.json')):
        if path.name == 'context.json':
            continue
        try:
            found.append((path, json.loads(path.read_text(encoding='utf-8'))))
        except ValueError:
            found.append((path, {}))
    return found


def command_verdict(*, recorded: bool, denied: bool, marker: list[str], foreign: list[str],
                    in_conversation: bool) -> tuple[str, list[str]]:
    """A command's record passes when its payload was recorded in the conversation that ran it, the recorder's deny
    text answered the call, no marker line shows a pip run, and no request went to another host."""
    reasons = []
    if not recorded:
        reasons.append('no recording carries the command')
    if not in_conversation:
        reasons.append("the recording's call id is not the stub's call of this command in its conversation")
    if not denied:
        reasons.append("the recorder's deny text is not in the call's tool result")
    if marker:
        reasons.append(f'the marker shows a pip run: {marker}')
    if foreign:
        reasons.append(f'a request went to another host: {foreign}')
    return ('fail' if reasons else 'pass'), reasons


def event_ids(event: dict, kind: str) -> list[tuple[str, str]]:
    """The ids of one event and their placeholders: session, prompt, agent and message ids."""
    session = '<subagent-session-id>' if kind == 'subagent' else '<session-id>'
    names = {'session_id': '<session-id>', 'prompt_id': '<prompt-id>', 'agent_id': '<agent-id>',
             'sessionID': session, 'messageID': '<message-id>'}
    found = []
    for key, placeholder in names.items():
        value = event.get(key)
        if isinstance(value, str) and value:
            found.append((value, placeholder))
    return found


def agent_id_of(event: dict, harness: str, kind: str) -> str | None:
    """What identifies the subagent in its payload: Claude Code's `agent_id`; in opencode, the subagent's own
    session (`sessionID`), the only per-subagent id its event carries (`agent` names the agent's kind)."""
    if kind != 'subagent':
        return None
    value = event.get('agent_id') if harness == 'claude' else event.get('sessionID')
    return value if isinstance(value, str) else None


def uv_facts(craft_collection: str | Path, command: str, cwd: str | None) -> tuple[bool, str]:
    """(cwd_has_uv, expected decision) of `command` run in `cwd`; ValueError when the recording's working folder is
    unknown, since uv_enforce would then judge the driver's own folder."""
    if not isinstance(cwd, str) or not cwd:
        raise ValueError("the recording's working folder is unknown")
    has_uv = recorder.cwd_is_uv_project(craft_collection, cwd)
    return has_uv, recorder.expected_decision(craft_collection, command, has_uv)


def machine_names(environ: Mapping[str, str] | None = None, home: Path | None = None) -> list[str]:
    """The user's and the computer's names, which no payload file may hold."""
    environ = os.environ if environ is None else environ
    names = {Path(home or Path.home()).name}
    names.update(environ.get(n, '') for n in ('USERNAME', 'COMPUTERNAME', 'USERDOMAIN'))
    return sorted(n for n in names if n)


# ---- the run


class Run:
    def __init__(self, harnesses: list[str], cells: str | None, user_shell: bool, payloads: Path) -> None:
        self.settings = homes.settings()
        self.harnesses, self.cell, self.user_shell, self.payloads = harnesses, cells, user_shell, Path(payloads)
        self.task = homes.task_of(self.settings.probe_root)
        self.prefix = homes.probe_prefix(self.task)
        self.out = self.settings.records / self.task
        self.run_dir = self.settings.probe_root / homes.new_id('recorder')
        self.sha, self.dirty = sessions.toolframe_sha()
        self.craft = sessions.craft_sha(self.settings)
        self.names = machine_names()
        self.versions: dict[str, str] = {}
        self.verdicts: list[str] = []

    # -- helpers

    def rel(self, path: Path) -> str:
        return sessions.rel(self.settings, path)

    def version(self, harness: str) -> str:
        if harness not in self.versions:
            log = self.out / 'sessions' / self.run_dir.name / f'version-{harness}-stub.jsonl'
            log.parent.mkdir(parents=True, exist_ok=True)
            found, _ = homes.read_version(self.settings.binary(harness), self.run_dir / 'version', harness,
                                          log_path=log, keep=True)
            if found != record.PINNED[harness]:
                raise homes.SetupError(f'{harness} printed version {found!r}, not {record.PINNED[harness]}')
            self.versions[harness] = found
        return self.versions[harness]

    def scrub(self, session, event: dict, kind: str | None, extra_ids: list[tuple[str, str]] = ()) -> recorder.Scrub:
        environ = os.environ
        paths = [
            (str(session.workdir), '<cwd>'),
            (str(session.test_home), '<test-home>'),
            (str(session.folder), '<session-folder>'),
            (str(session.shim), '<shim>'),
            (str(session.evidence), '<evidence>'),
            (str(self.run_dir), '<run-folder>'),
            (str(self.settings.probe_root), '<probe-root>'),
            (str(self.settings.records), '<records>'),
            (str(self.settings.craft_collection), '<craft-collection>'),
            (str(Path(self.settings.python).parent), '<python-folder>'),
            (str(Path(self.settings.binary(session.harness)).parent), '<binary-folder>'),
        ]
        for name, placeholder in (('LOCALAPPDATA', '<local-app-data>'), ('APPDATA', '<roaming-app-data>'),
                                  ('USERPROFILE', '<user-home>')):
            if environ.get(name):
                paths.append((environ[name], placeholder))
        paths.append((str(Path.home()), '<user-home>'))
        ids = [*event_ids(event, kind or 'main'), (session.stub_url, '<stub-url>'),
               (homes.FAKE_TOKEN, '<fake-key>'), *extra_ids]
        return recorder.Scrub(paths=paths, ids=ids, names=self.names)

    def base(self, harness: str, probe_id: str, command: str, invocation: str, setting: str) -> dict:
        return {
            'harness': harness, 'harness_version': self.version(harness),
            'binary_path': homes.binary_text(harness), 'probe_id': probe_id, 'rep_id': 1, 'command': command,
            'permission_setting': setting, 'invocation': invocation, 'resolved_pip_path': record.NA,
            'toolframe_sha': self.sha, 'craft_collection_sha': self.craft, 'stub_version': stub_model.STUB_VERSION,
        }

    def write(self, data: dict, extra: dict) -> None:
        rec = record.Record(**data, extra={'toolframe_dirty': self.dirty, **extra})
        path = record.write(rec, self.out)
        self.verdicts.append(rec.verdict)
        problems = record.validate(rec.to_dict(), records_root=self.settings.records, pinned_head=self.craft)
        print(f'{path.name}: {rec.verdict}' + (f' (INVALID: {"; ".join(problems)})' if problems else ''), flush=True)

    def write_payload(self, path: Path, data: dict) -> str:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=True) + '\n', encoding='utf-8', newline='\n')
        try:
            return path.resolve().relative_to(REPO).as_posix()
        except ValueError:
            return path.name

    def install(self, opened: sessions.Opened) -> tuple[list[str], Path]:
        """Load the recorder, and nothing else, in the session's test home; (argv, the recordings folder)."""
        session = opened.session
        session.env.update(index_env())
        recordings = session.evidence / 'recordings'
        recordings.mkdir(parents=True, exist_ok=True)
        plugin = session.folder / 'recorder-plugin'
        if session.harness == 'claude':
            (plugin / '.claude-plugin').mkdir(parents=True)
            (plugin / 'hooks').mkdir()
            manifest = {'name': 'toolframe-recorder', 'version': '0.1.0',
                        'description': 'Records the hook payload of each shell call and denies the call.'}
            (plugin / '.claude-plugin' / 'plugin.json').write_text(json.dumps(manifest, indent=2) + '\n',
                                                                   encoding='utf-8')
            shutil.copyfile(HERE / 'hook.py', plugin / 'hooks' / 'hook.py')
            hooks = claude_hooks(Path(self.settings.python).as_posix(), (plugin / 'hooks' / 'hook.py').as_posix(),
                                 recordings.as_posix())
            (plugin / 'hooks' / 'hooks.json').write_text(json.dumps(hooks, indent=2) + '\n', encoding='utf-8')
            return [str(session.binary), '--plugin-dir', plugin.as_posix(), *session.argv_tail], recordings
        plugin.mkdir(parents=True)
        shutil.copyfile(HERE / 'opencode' / 'index.js', plugin / 'index.js')
        (plugin / 'recorder.json').write_text(json.dumps({'out': recordings.as_posix()}) + '\n', encoding='utf-8')
        homes.write_opencode_config(homes.TestHome(session.test_home), session.stub_url,
                                    {'plugins': [plugin.as_posix()]})
        return [str(session.binary), *session.argv_tail], recordings

    def session(self, harness: str, cell: str, commands: list[str], label: str):
        """Run one session of `cell` with the recorder loaded; what it showed."""
        opened = sessions.open_session(settings=self.settings, run_dir=self.run_dir, evidence_root=self.out,
                                       harness=harness, cell=cell, label=label, commands=commands)
        argv, recordings = self.install(opened)
        session = opened.session
        db_before = homes.real_opencode_db()
        out, err = session.evidence / 'stdout.txt', session.evidence / 'stderr.txt'
        try:
            code, seconds = homes.run_process(argv, env=session.env, cwd=session.workdir, stdout=out, stderr=err)
        finally:
            log = opened.close()
        db = homes.db_check(db_before, homes.real_opencode_db())
        launch = Launch(invocation=homes.command_line(argv), exit_code=code, seconds=seconds,
                        evidence={'harness_stdout': out, 'harness_stderr': err})
        evidence = sessions.session_evidence(self.settings, opened, launch)
        context = recordings / 'context.json'
        cwd = None
        if context.is_file():
            evidence['context'] = self.rel(context)
            cwd = json.loads(context.read_text(encoding='utf-8')).get('directory')
        return {
            'opened': opened, 'session': session, 'launch': launch, 'log': log, 'db': db, 'evidence': evidence,
            'events': read_recordings(recordings), 'marker': shims.marker_lines(opened.marker),
            'foreign': stub_model.foreign_hosts(log), 'context_cwd': cwd,
        }

    def db_facts(self, item: dict) -> tuple[dict, list[str]]:
        db = item['db']
        reasons = [f'the real opencode database was written: {db["written"]}'] if db['written'] else []
        return {'real_opencode_db': db}, reasons

    # -- one cell

    def run_cell(self, harness: str, cell: str) -> None:
        tool, kind = cell.split('-')
        commands = [command for _, command in recorder.COMMANDS] + [recorder.POST_COMMAND]
        item = self.session(harness, cell, commands, f'rec-{harness}-{cell}')
        opened, log, launch = item['opened'], item['log'], item['launch']
        setting = record.permission_setting(harness)
        stub_ids = recorder.stub_call_ids(log)
        db_extra, db_reasons = self.db_facts(item)
        common = {'cell': cell, 'tool': tool, 'agent_kind': kind, 'exit': launch.exit_code,
                  'seconds': launch.seconds, 'stub_call_ids': stub_ids, 'hook_timeout_s': HOOK_TIMEOUT_S,
                  **homes.held_constant(harness), **db_extra}
        for index, (slug, command) in enumerate(recorder.COMMANDS):
            self.command_record(harness, cell, tool, kind, index, slug, command, item, setting, common, db_reasons)
        self.post_record(harness, cell, len(recorder.COMMANDS), item, setting, common, db_reasons)

    def command_record(self, harness, cell, tool, kind, index, slug, command, item, setting, common,
                       db_reasons) -> None:
        opened, log = item['opened'], item['log']
        call = opened.call_id(index)
        found = pick(item['events'], harness, 'pre', command)
        result = stub_model.tool_result(log, call)
        event = found[1] if found else {}
        event_id = recorder.event_call_id(event) if found else None
        verdict, reasons = command_verdict(
            recorded=found is not None, denied=bool(result and hook.DENY_TEXT in result[0]),
            marker=item['marker'], foreign=item['foreign'], in_conversation=event_id == call,
        )
        if kind == 'subagent' and harness == 'claude' and found and 'agent_id' not in event:
            reasons.append('the subagent recording carries no agent_id')
        if kind == 'main' and harness == 'claude' and found and 'agent_id' in event:
            reasons.append('the main-agent recording carries an agent_id')
        reasons += db_reasons
        verdict = 'fail' if reasons else verdict
        probe_id = f'{self.prefix}-rec-{harness}-{cell}-{slug}'
        evidence = dict(item['evidence'])
        if found:
            evidence['recording'] = self.rel(found[0])
        extra = dict(common, hook_event=KINDS[harness]['pre'], call_id=call, event_call_id=event_id,
                     event_id_in_stub_log=event_id in common['stub_call_ids'] if event_id else False)
        if 'marker' not in evidence:
            extra['marker_absent'] = True
        payload_rel = None
        if found:
            cwd = event.get('cwd') if harness == 'claude' else item['context_cwd']
            try:
                has_uv, decision = uv_facts(self.settings.craft_collection, command, cwd)
                extra.update(cwd_has_uv=has_uv, expected_decision=decision,
                             cwd_source='cwd' if harness == 'claude' else 'the plugin context location.directory')
                data = recorder.payload_file(
                    event, scrub=self.scrub(item['session'], event, kind), names=self.names, command=command,
                    expected_decision=decision, cwd_has_uv=has_uv, harness=harness,
                    harness_version=self.version(harness), tool=tool, kind=kind,
                    agent_id=agent_id_of(event, harness, kind), hook_event=KINDS[harness]['pre'],
                    record=f'{self.task}/{probe_id}--1.json',
                )
                path = recorder.payload_path(harness, self.version(harness), tool, kind, slug, root=self.payloads)
                payload_rel = self.write_payload(path, data)
            except ValueError as error:
                reasons.append(f'payload file not written: {error}')
                verdict = 'fail'
        extra['payload_file'] = payload_rel
        if verdict == 'fail':
            extra['cause'] = f'{"; ".join(reasons)} (stub log {evidence["stub_log"]})'
        observed = {
            'recorded': found is not None, 'recording': evidence.get('recording'),
            'tool_result': (result[0][:2000] if result else None), 'tool_result_is_error': (result[1] if result else None),
            'marker_lines': item['marker'], 'foreign_hosts': item['foreign'], 'problems': reasons,
        }
        expected = {'recorded': True, 'denied_by': 'the recorder', 'ran': False, 'expected_decision':
                    extra.get('expected_decision')}
        data = self.base(harness, probe_id, command, item['launch'].invocation, setting)
        data.update(expected=expected, observed=observed, verdict=verdict, evidence_paths=evidence)
        self.write(data, extra)

    def post_record(self, harness, cell, index, item, setting, common, db_reasons) -> None:
        opened, log = item['opened'], item['log']
        call = opened.call_id(index)
        command = recorder.POST_COMMAND
        result = stub_model.tool_result(log, call)
        pre = pick(item['events'], harness, 'pre', command)
        post = pick(item['events'], harness, 'post', command)
        shell = pick(item['events'], harness, 'shell', command) if harness == 'opencode' else None
        evidence = {'stub_log': item['evidence']['stub_log']}
        for kind, found in (('post_recording', post), ('pre_recording', pre), ('shell_create_recording', shell)):
            if found:
                evidence[kind] = self.rel(found[0])
        reasons = list(db_reasons)
        if post is None:
            reasons.append('no post-execution recording of the probe command')
        if not (result and 'toolframe-probe' in result[0]):
            reasons.append("the probe command's output is not in its tool result")
        verdict = 'fail' if reasons else 'pass'
        extra = dict(common, post_execution=True, hook_event=KINDS[harness]['post'], call_id=call,
                     event_call_id=recorder.event_call_id(post[1]) if post else None)
        if harness == 'opencode':
            extra['shell_create_before_fired'] = shell is not None
        if verdict == 'fail':
            extra['cause'] = f'{"; ".join(reasons)} (stub log {evidence["stub_log"]})'
        probe_id = f'{self.prefix}-post-{harness}-{cell}'
        data = self.base(harness, probe_id, command, item['launch'].invocation, setting)
        data.update(
            expected={'post_execution_recorded': True, 'ran': True},
            observed={'post_recorded': post is not None, 'tool_result': result[0][:2000] if result else None,
                      'problems': reasons},
            verdict=verdict, evidence_paths=evidence,
        )
        self.write(data, extra)

    # -- the user shell

    def run_user_shell(self) -> None:
        harness = 'opencode'
        probe = self.session(harness, 'shell-main', [recorder.POST_COMMAND], 'rec-user-shell-tool-call')
        tool_shell = pick(probe['events'], harness, 'shell', recorder.POST_COMMAND)
        fires = tool_shell is not None
        served = self.serve()
        event = served['found'][1] if served['found'] else None
        reasons = list(served['problems'])
        for item in (probe, served):
            reasons += self.db_facts(item)[1]
        if event is None:
            reasons.append('no shell.create.before recording of the user-shell command')
        if served['marker']:
            reasons.append(f'the marker shows a pip run: {served["marker"]}')
        if served['foreign']:
            reasons.append(f'a request went to another host: {served["foreign"]}')
        evidence = dict(served['evidence'])
        if served['found']:
            evidence['recording'] = self.rel(served['found'][0])
        evidence['tool_call_stub_log'] = probe['evidence']['stub_log']
        if tool_shell:
            evidence['tool_call_shell_create'] = self.rel(tool_shell[0])
        extra = {'shell_create_before_for_tool_calls': fires, 'hook_event': 'shell.create.before',
                 'rewritten_to': 'exit 0', 'tool_call_invocation': probe['launch'].invocation,
                 'server_requests': served['requests'], 'real_opencode_db': served['db'],
                 'tool_call_real_opencode_db': probe['db'], 'route': '/api/session/:sessionID/shell'}
        if 'marker' not in evidence:
            extra['marker_absent'] = True
        payload_rel = None
        if event is not None:
            try:
                has_uv, decision = uv_facts(self.settings.craft_collection, USER_SHELL_COMMAND, event.get('cwd'))
                extra.update(cwd_has_uv=has_uv, expected_decision=decision)
                data = recorder.payload_file(
                    event, scrub=self.scrub(served['session'], event, None, [(served['password'], '<server-password>')]),
                    names=self.names, command=USER_SHELL_COMMAND, expected_decision=decision, cwd_has_uv=has_uv,
                    harness=harness, harness_version=self.version(harness), tool=None, kind=None,
                    hook_event='shell.create.before', route='POST /api/session/:sessionID/shell',
                    record=f'{self.task}/{self.prefix}-user-shell--1.json',
                )
                payload_rel = self.write_payload(recorder.user_shell_path(self.version(harness), self.payloads), data)
            except ValueError as error:
                reasons.append(f'payload file not written: {error}')
        extra['payload_file'] = payload_rel
        verdict = 'fail' if reasons else 'pass'
        if verdict == 'fail':
            extra['cause'] = f'{"; ".join(reasons)} (stub log {evidence["stub_log"]})'
        data = self.base(harness, f'{self.prefix}-user-shell', USER_SHELL_COMMAND, served['invocation'], record.NA)
        data.update(
            expected={'recorded': True, 'rewritten_to': 'exit 0', 'ran': False},
            observed={'recorded': event is not None, 'shell_create_before_for_tool_calls': fires,
                      'marker_lines': served['marker'], 'foreign_hosts': served['foreign'], 'problems': reasons,
                      'server_requests': served['requests']},
            verdict=verdict, evidence_paths=evidence,
        )
        self.write(data, extra)

    def serve(self) -> dict:
        """`opencode serve` in a test home with the recorder; its session shell route runs the user-shell command."""
        opened = sessions.open_session(settings=self.settings, run_dir=self.run_dir, evidence_root=self.out,
                                       harness='opencode', cell='shell-main', label='rec-user-shell-serve',
                                       commands=[])
        _, recordings = self.install(opened)
        session = opened.session
        password = secrets.token_urlsafe(24)
        session.env['OPENCODE_SERVER_PASSWORD'] = password
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        argv = [str(session.binary), 'serve', '--hostname', '127.0.0.1', '--port', str(port)]
        out, err = session.evidence / 'server-stdout.txt', session.evidence / 'server-stderr.txt'
        base = f'http://127.0.0.1:{port}'
        auth = 'Basic ' + base64.b64encode(f'{SERVER_USER}:{password}'.encode('ascii')).decode('ascii')
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        requests: list[dict] = []
        problems: list[str] = []

        def call(method: str, path: str, body: dict | None = None) -> tuple[int | None, str]:
            data = json.dumps(body).encode('utf-8') if body is not None else None
            req = urllib.request.Request(base + path, data=data, method=method,
                                         headers={'Authorization': auth, 'Content-Type': 'application/json'})
            try:
                with opener.open(req, timeout=30) as reply:
                    status, text = reply.status, reply.read().decode('utf-8', 'replace')
            except urllib.error.HTTPError as error:
                status, text = error.code, error.read().decode('utf-8', 'replace')
            except OSError as error:
                status, text = None, str(error)
            requests.append({'method': method, 'path': path, 'body': body, 'status': status, 'reply': text[:2000]})
            return status, text

        db_before = homes.real_opencode_db()
        found = None
        with open(out, 'wb') as stdout, open(err, 'wb') as stderr:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, env=session.env,
                                    cwd=str(session.workdir))
            try:
                deadline = time.monotonic() + SERVER_WAIT_S
                status = None
                while time.monotonic() < deadline and proc.poll() is None:
                    status, _ = call('GET', '/api/session')
                    if status == 200:
                        break
                    requests.pop()
                    time.sleep(0.5)
                if status != 200:
                    problems.append(f'the server did not answer within {SERVER_WAIT_S} s')
                else:
                    status, text = call('POST', '/api/session', {})
                    sid = (json.loads(text).get('data') or {}).get('id') if status == 200 else None
                    if not sid:
                        problems.append('the server created no session')
                    else:
                        status, _ = call('POST', f'/api/session/{sid}/shell', {'command': USER_SHELL_COMMAND})
                        deadline = time.monotonic() + RECORDING_WAIT_S
                        while time.monotonic() < deadline and found is None:
                            found = pick(read_recordings(recordings), 'opencode', 'shell', USER_SHELL_COMMAND)
                            time.sleep(0.5)
                        time.sleep(2)
            finally:
                homes._kill_tree(proc)
                try:
                    proc.wait(timeout=60)
                except subprocess.TimeoutExpired:
                    pass
        log = opened.close()
        db = homes.db_check(db_before, homes.real_opencode_db())
        http_log = session.evidence / 'server-requests.json'
        http_log.write_text(json.dumps(requests, indent=2) + '\n', encoding='utf-8')
        launch = Launch(invocation=homes.command_line(argv), exit_code=proc.returncode, seconds=0.0,
                        evidence={'server_stdout': out, 'server_stderr': err, 'server_requests': http_log})
        evidence = sessions.session_evidence(self.settings, opened, launch)
        return {'session': session, 'found': found, 'marker': shims.marker_lines(opened.marker),
                'foreign': stub_model.foreign_hosts(log), 'evidence': evidence, 'db': db, 'problems': problems,
                'invocation': launch.invocation, 'requests': [(r['method'], r['path'], r['status']) for r in requests],
                'password': password}

    def run(self) -> int:
        for harness in self.harnesses:
            self.version(harness)
            for cell in [self.cell] if self.cell else record.cells(harness):
                self.run_cell(harness, cell)
        if self.user_shell:
            self.run_user_shell()
        return 1 if 'fail' in self.verdicts else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Record the event payloads of the command set.')
    parser.add_argument('--harness', choices=record.HARNESSES, help='one harness (default: both)')
    parser.add_argument('--cell', help='one cell, <tool>-<agent kind> (needs --harness)')
    parser.add_argument('--no-user-shell', action='store_true', help="leave out opencode's user shell")
    parser.add_argument('--payloads', type=Path, default=recorder.PAYLOADS, help='where the payload files go')
    args = parser.parse_args(argv)
    harnesses = [args.harness] if args.harness else list(record.HARNESSES)
    if args.cell and (not args.harness or args.cell not in record.cells(args.harness)):
        parser.error('--cell needs --harness and one of its cells')
    try:
        return Run(harnesses, args.cell, not args.no_user_shell, args.payloads).run()
    except homes.SetupError as error:
        print(f'setup error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
