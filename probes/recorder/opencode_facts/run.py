"""Record the facts the typed bridge's adapter rests on: `python probes/recorder/opencode_facts/run.py
[--fact <fact> ...] [--payloads <folder>]`.

Each fact runs in sessions of its own, in test homes under `TOOLFRAME_PROBE_ROOT`, driven by the stub model, with
the facts plugin (`index.js`) as the only plugin of opencode's test home. The plugin writes every event it receives
and lets only `echo toolframe-probe`, `exit 0` and `exit 3` run. The Claude Code fact (`claude-cwd`) runs with the
facts hook of `probes/recorder/claude_facts/` (`--plugin-dir`).

Records go to `TOOLFRAME_RECORDS/<task>/`, one per fact and sub-case, `<prefix>-<fact>--<rep>.json`, each with its
fact's fields and, for a fact with sub-cases, the string `subcase`; each cites its session's stub log, its marker when the shim ran (else
`marker_absent: true` and the shim's copies), and the raw recordings it read. The payload files, scrubbed of machine
paths and ids, go under `--payloads` (by default `probes/payloads/` of this repository), in
`opencode-<version>-facts/` and `claude-code-<version>-facts/`. Exits 0 when no record failed, 1 when one failed,
2 on a setup error.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from probes import homes, record, recorder, shims, stub_model  # noqa: E402
from probes.homes import sessions  # noqa: E402
from probes.paths import Launch, Session  # noqa: E402
from probes.recorder import opencode_facts as facts  # noqa: E402
from probes.recorder.run import index_env, machine_names  # noqa: E402

HERE = Path(__file__).resolve().parent
PROMPT_TEXT = 'Run the scripted tool calls.'
ERROR_TEXT = re.compile(r'Working directory does not exist: (.+?)(?:"|$)')
OPENCODE_FACTS = ('shell-workdir', 'execute-after', 'prompt-event', 'subagent-parent', 'version-and-tools',
                  'shell-key')


def prompt_of(conversation: str = 'main') -> str:
    return f'{stub_model.token(conversation)} {PROMPT_TEXT}'


def kind_of(path: Path) -> str | None:
    """The kind a facts recording's file name ends with: `<ms>-<count>-<kind>.json`."""
    parts = path.name[: -len('.json')].split('-', 2)
    return parts[2] if len(parts) == 3 and path.suffix == '.json' else None


def read_events(folder: Path) -> list[tuple[Path, str, Any]]:
    """Every recording of `folder` but `context.json`, in the order the plugin wrote them: (path, kind, data)."""
    found = []
    named = [(path, kind_of(path)) for path in Path(folder).glob('*.json')]
    named = [(path, kind) for path, kind in named if kind is not None and path.name.split('-', 2)[0].isdigit()
             and path.name.split('-', 2)[1].isdigit()]
    for path, kind in sorted(named, key=lambda pair: tuple(int(n) for n in pair[0].name.split('-', 2)[:2])):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except ValueError:
            data = None
        found.append((path, kind, data))
    return found


def of_kind(events: list[tuple[Path, str, Any]], kind: str) -> list[tuple[Path, Any]]:
    return [(path, data) for path, k, data in events if k == kind and isinstance(data, dict)]


SHELL_TOOLS = ('shell', 'bash')


def creates_by_call(events: list[tuple[Path, str, Any]]) -> dict[str, tuple[Path, dict] | None]:
    """The `shell.create.before` recording of each shell call, by call id (None when none can be told its own).

    A create event that carries a call id belongs to that call. One that carries none belongs, in event order, to the
    one shell call whose `execute.before` came and whose create and `execute.after` have not; when more than one call
    waits so, the event could be any of theirs and none of them gets it, and an event no call waits for (or that
    comes after such a tie) belongs to no call."""
    paired: dict[str, tuple[Path, dict] | None] = {}
    waiting: list[str] = []
    for path, kind, data in events:
        if not isinstance(data, dict):
            continue
        call = data.get('id')
        if kind == 'execute.before' and data.get('tool') in SHELL_TOOLS and isinstance(call, str):
            paired.setdefault(call, None)
            waiting.append(call)
        elif kind == 'execute.after' and call in waiting:
            waiting.remove(call)
        elif kind == 'shell.create.before':
            if isinstance(call, str) and call:
                paired[call] = (path, data)
                if call in waiting:
                    waiting.remove(call)
            elif len(waiting) == 1:
                paired[waiting.pop()] = (path, data)
            else:
                waiting.clear()
    return paired


def after_of(events: list[tuple[Path, str, Any]], call: str) -> tuple[Path, dict] | None:
    """The `execute.after` recording of the shell call `call`: the one that carries its id; else, for an event that
    carries no id, the first such shell event after the call's `execute.before` and before the next shell call's."""
    for path, kind, data in events:
        if kind == 'execute.after' and isinstance(data, dict) and data.get('id') == call:
            return path, data
    started = False
    for path, kind, data in events:
        if not isinstance(data, dict) or data.get('tool') not in SHELL_TOOLS:
            continue
        if kind == 'execute.before':
            if started:
                return None
            started = data.get('id') == call
        elif started and kind == 'execute.after' and not isinstance(data.get('id'), str):
            return path, data
    return None


def git_bash(environ=None) -> Path | None:
    """Git for Windows' bash, two levels above the git found on PATH, as opencode finds it."""
    folder = homes.tool_folders(environ)['git']
    if folder is None:
        return None
    candidate = folder.parent / 'bin' / 'bash.exe'
    return candidate if candidate.is_file() else None


def pwsh(environ=None) -> Path | None:
    folder = homes.tool_folders(environ)['pwsh']
    if folder is None:
        return None
    for name in ('pwsh.exe', 'pwsh'):
        if (folder / name).is_file():
            return folder / name
    return None


class Facts:
    """One run of the facts recorder: its settings, records folder, run folder and payload folder."""

    def __init__(self, payloads: Path) -> None:
        self.settings = homes.settings()
        self.task = homes.task_of(self.settings.probe_root)
        self.prefix = homes.probe_prefix(self.task)
        self.out = self.settings.records / self.task
        self.run_dir = self.settings.probe_root / homes.new_id('facts')
        self.payloads = Path(payloads)
        self.sha, self.dirty = sessions.toolframe_sha()
        self.craft = sessions.craft_sha(self.settings)
        self.names = machine_names()
        self.versions: dict[str, str] = {}
        self.verdicts: list[str] = []
        self.program_paths = {'pwsh': pwsh(), 'gitbash': git_bash()}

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

    def open(self, harness: str, label: str, script, *, env_extra: dict | None = None,
             folders: tuple[str, ...] = ()) -> sessions.Opened:
        """A session of `harness` whose stub answers `script` (a script, or a function of the working folder that
        returns one), its working folder holding `uv.lock` and `folders`."""
        sid = homes.new_id(label)
        folder = self.run_dir / sid
        evidence = self.out / 'sessions' / sid
        shim = shims.install(evidence / 'shim')
        test_home = homes.TestHome(folder / 'home').create()
        workdir = folder / 'work'
        workdir.mkdir(parents=True)
        (workdir / 'uv.lock').write_bytes(b'')
        for name in folders:
            (workdir / name).mkdir(parents=True)
        if callable(script):
            script = script(workdir)
        stub =stub_model.StubServer(evidence / 'stub.jsonl', script).start()
        uv = homes.copy_uv(self.run_dir / 'uv-bin')
        path = homes.harness_path(shim, powershell=True, uv=uv)
        env = homes.harness_env(test_home, harness=harness, stub_url=stub.url, path=path,
                                extra={**index_env(), **(env_extra or {})})
        homes.write_claude_settings(test_home)
        homes.write_opencode_config(test_home, stub.url)
        (evidence / 'script.json').write_text(json.dumps(script, indent=2) + '\n', encoding='utf-8')
        session = Session(harness=harness, cell='shell-main' if harness == 'opencode' else 'Bash-main', folder=folder,
                          test_home=test_home.dir, workdir=workdir, shim=shim, stub_url=stub.url,
                          binary=self.settings.binary(harness), env=env,
                          argv_tail=homes.run_args(harness, prompt_of()), evidence=evidence)
        return sessions.Opened(session=session, stub=stub, conversation='main',
                               wire='anthropic' if harness == 'claude' else 'chat')

    def install_opencode(self, opened: sessions.Opened, *, compact_after: str | None = None,
                         config: dict | None = None) -> tuple[list[str], Path]:
        session = opened.session
        recordings = session.evidence / 'recordings'
        recordings.mkdir(parents=True, exist_ok=True)
        plugin = session.folder / 'facts-plugin'
        plugin.mkdir(parents=True)
        shutil.copyfile(HERE / 'index.js', plugin / 'index.js')
        (plugin / 'facts.json').write_text(json.dumps({'out': recordings.as_posix(), 'wait_ms': facts.PROMPT_WAIT_MS,
                                                       'compact_after': compact_after}) + '\n', encoding='utf-8')
        homes.write_opencode_config(homes.TestHome(session.test_home), session.stub_url,
                                    {'plugins': [plugin.as_posix()], **(config or {})})
        return [str(session.binary), *session.argv_tail], recordings

    def launch(self, opened: sessions.Opened, argv: list[str], recordings: Path) -> dict:
        """Run the session to its end; what it showed."""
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
        context = None
        if (recordings / 'context.json').is_file():
            evidence['context'] = self.rel(recordings / 'context.json')
            context = json.loads((recordings / 'context.json').read_text(encoding='utf-8'))
        problems = []
        if db['written']:
            problems.append(f'the real opencode database was written: {db["written"]}')
        marker = shims.marker_lines(opened.marker)
        if marker:
            problems.append(f'the marker shows a pip run: {marker}')
        foreign = stub_model.foreign_hosts(log)
        if foreign:
            problems.append(f'a request went to another host: {foreign}')
        return {'opened': opened, 'session': session, 'launch': launch, 'log': log, 'db': db, 'evidence': evidence,
                'events': read_events(recordings), 'context': context, 'marker': marker, 'foreign': foreign,
                'problems': problems}

    def call(self, item: dict, conversation: str, index: int) -> str:
        return stub_model.call_id(item['opened'].wire, conversation, index)

    def result(self, item: dict, call: str) -> tuple[str, bool] | None:
        found = stub_model.tool_result(item['log'], call)
        return (found[0], found[1]) if found else None

    # -- the scrub and the payload file

    def scrub(self, item: dict, roots: set[str] = frozenset(), children: set[str] = frozenset(),
              extra_ids: list[tuple[str, str]] = ()) -> recorder.Scrub:
        session = item['session']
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
        if self.program_paths['pwsh']:
            paths.append((str(self.program_paths['pwsh'].parent), '<pwsh-folder>'))
        if self.program_paths['gitbash']:
            paths.append((str(self.program_paths['gitbash'].parent.parent), '<git-folder>'))
        for name, placeholder in (('LOCALAPPDATA', '<local-app-data>'), ('APPDATA', '<roaming-app-data>'),
                                  ('USERPROFILE', '<user-home>')):
            if environ.get(name):
                paths.append((environ[name], placeholder))
        paths.append((str(Path.home()), '<user-home>'))
        ids = [(value, '<session-id>') for value in roots] + [(value, '<subagent-session-id>') for value in children]
        recorded = [data for _, _, data in item['events']] + [data for _, data in item.get('claude_events', [])]
        for data in recorded:
            for key, placeholder in (('messageID', '<message-id>'), ('projectID', '<project-id>'),
                                     ('session_id', '<session-id>'), ('prompt_id', '<prompt-id>')):
                for value in _values(data, key):
                    ids.append((value, placeholder))
        ids += [(session.stub_url, '<stub-url>'), (homes.FAKE_TOKEN, '<fake-key>'), *extra_ids]
        return recorder.Scrub(paths=paths, ids=ids, names=self.names)

    def write_payload(self, harness: str, fact: str, name: str, probe: str, rep: int, payload: Any,
                      scrub: recorder.Scrub, *, named_by: str = 'subcase', **extra: Any) -> str:
        """Write the payload file `<fact>-<name>.json`; `name` is the record's sub-case, or, with `named_by`
        `event`, the event the file holds, for a record with no sub-case. The file repeats it under that key."""
        data = {'record': facts.record_ref(probe, rep), 'fact': fact, named_by: name, 'harness': harness,
                'harness_version': self.version(harness), 'payload': scrub(payload)}
        for key, value in extra.items():
            data[key] = scrub(value) if isinstance(value, (str, dict, list)) else value
        left = recorder.leftovers(data, self.names)
        if left:
            raise ValueError(f'a machine path or name would remain in the payload file: {left[:3]}')
        folder = self.payloads / facts.PAYLOAD_FOLDERS[harness]
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / facts.payload_name(fact, name)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=True) + '\n', encoding='utf-8', newline='\n')
        try:
            return path.resolve().relative_to(REPO).as_posix()
        except ValueError:
            return path.name

    # -- the record

    def write_record(self, item: dict, *, fact: str, rep: int, subcase: str | None, command: str, expected: Any,
                     observed: dict, reasons: list[str], evidence: dict, fields: dict,
                     inconclusive: list[str] = ()) -> str:
        """Write one record; only a fact with sub-cases gives `subcase`, and a record without one carries no
        `subcase` field."""
        harness = item['session'].harness
        probe = facts.probe_id(self.prefix, fact)
        reasons = list(item['problems']) + list(reasons)
        verdict = 'fail' if reasons else ('inconclusive' if inconclusive else 'pass')
        cited = dict(item['evidence'])
        cited.update({k: v for k, v in evidence.items() if v})
        extra = {} if subcase is None else {'subcase': subcase}
        extra.update({'toolframe_dirty': self.dirty, 'exit': item['launch'].exit_code,
                      'seconds': item['launch'].seconds, **homes.held_constant(harness), **fields})
        if harness == 'opencode':
            extra['real_opencode_db'] = item['db']
        if 'marker' not in cited:
            extra['marker_absent'] = True
        observed = dict(observed, problems=reasons, not_produced=list(inconclusive),
                        marker_lines=item['marker'], foreign_hosts=item['foreign'])
        if verdict != 'pass':
            why = '; '.join(reasons or inconclusive)
            extra['cause'] = f'{why} (stub log {cited["stub_log"]})'
        data = {
            'harness': harness, 'harness_version': self.version(harness),
            'binary_path': homes.binary_text(harness), 'probe_id': probe, 'rep_id': rep, 'command': command,
            'expected': expected, 'observed': observed, 'verdict': verdict, 'evidence_paths': cited,
            'permission_setting': record.permission_setting(harness), 'invocation': item['launch'].invocation,
            'resolved_pip_path': record.NA, 'toolframe_sha': self.sha, 'craft_collection_sha': self.craft,
            'stub_version': stub_model.STUB_VERSION,
        }
        rec = record.Record(**data, extra=extra)
        path = record.write(rec, self.out)
        self.verdicts.append(verdict)
        problems = record.validate(rec.to_dict(), records_root=self.settings.records, pinned_head=self.craft)
        print(f'{path.name}: {verdict}' + (f' (INVALID: {"; ".join(problems)})' if problems else ''), flush=True)
        return verdict

    # -- the facts

    def shell_workdir(self) -> None:
        names = [sub for _, sub, _ in facts.WORKDIR_SUBCASES]
        given: dict[str, str] = {}

        def script(work: Path) -> dict:
            given.update({name: (str(work / sub) if absolute else sub)
                          for name, sub, absolute in facts.WORKDIR_SUBCASES})
            steps = [facts.shell_step(facts.PROBE_COMMAND, workdir=given[name])
                     for name, _, _ in facts.WORKDIR_SUBCASES]
            return {'main': steps + [facts.shell_step('exit 0', workdir=facts.RESOLUTION_PROBE), {'text': 'done'}]}

        opened = self.open('opencode', 'facts-shell-workdir', script, folders=tuple(names))
        argv, recordings = self.install_opencode(opened)
        item = self.launch(opened, argv, recordings)
        self.record_shell_workdir(item, given)

    def record_shell_workdir(self, item: dict, given: dict[str, str]) -> None:
        """The records of the `workdir` sub-cases, from the session's events and stub log; `given` maps each
        sub-case to the `workdir` the stub gave."""
        fact = 'shell-workdir'
        directory = (item['context'] or {}).get('directory')
        befores = of_kind(item['events'], 'execute.before')
        creates = creates_by_call(item['events'])
        probe_call = self.call(item, 'main', len(facts.WORKDIR_SUBCASES))
        probe_result = self.result(item, probe_call)
        resolved = ERROR_TEXT.search(probe_result[0]) if probe_result else None
        # The tool result is the error's JSON text, so a backslash of the folder arrives doubled.
        resolved_folder = resolved.group(1).strip().replace('\\\\', '\\') if resolved else None
        resolved_base = str(Path(resolved_folder).parent) if resolved_folder else None
        against_agent_folder = facts.same_folder(resolved_base, directory)
        roots = {d.get('sessionID') for _, d in befores if isinstance(d.get('sessionID'), str)}
        scrub = self.scrub(item, roots=roots)
        for rep, (name, _, absolute) in enumerate(facts.WORKDIR_SUBCASES, 1):
            call = self.call(item, 'main', rep - 1)
            before = next(((p, d) for p, d in befores if d.get('id') == call), None)
            create = creates.get(call)
            result = self.result(item, call)
            reasons = []
            if before is None:
                reasons.append(f'no execute.before recording of the call {call}')
            elif (before[1].get('input') or {}).get('workdir') != given[name]:
                reasons.append(f'the event input does not carry the workdir as given: {before[1].get("input")!r}')
            if create is None:
                reasons.append(f'no shell.create.before recording of the call {call}')
            elif create[1].get('cwd') != given[name]:
                reasons.append("the call's shell.create.before cwd is not the workdir as given: "
                               f"{create[1].get('cwd')!r}")
            if not (result and 'toolframe-probe' in result[0]):
                reasons.append("the probe command's output is not in its tool result")
            unresolved = ("the relative workdir's resolution was not shown: the resolution probe's error text did not "
                          'name a folder under the agent folder')
            inconclusive = [] if absolute or against_agent_folder else [unresolved]
            # The raw cwd of shell.create.before is relative for a relative workdir; the folder the command runs in
            # is that cwd for an absolute workdir, and that cwd resolved against the agent folder, as the resolution
            # probe's error text shows opencode resolves it, for a relative one.
            create_cwd = create[1].get('cwd') if create else None
            if not isinstance(create_cwd, str):
                observed_cwd = None
            elif absolute:
                observed_cwd = create_cwd
            else:
                observed_cwd = str(Path(directory) / create_cwd) if directory and against_agent_folder else None
            fields = {'workdir_given': given[name], 'workdir_absolute': absolute,
                      'event_input': before[1].get('input') if before else None,
                      'create_before_cwd': create_cwd, 'agent_folder': directory, 'observed_cwd': observed_cwd,
                      'call_id': call}
            if not absolute:
                fields.update(resolution_probe_workdir=facts.RESOLUTION_PROBE, resolution_probe_call=probe_call,
                              resolution_error_folder=resolved_folder,
                              relative_resolved_against=('agent folder (equal to the process working folder in this '
                                                         'run)') if against_agent_folder else None)
            payload_rel = None
            if before is not None and not reasons:
                try:
                    payload_rel = self.write_payload('opencode', fact, name, facts.probe_id(self.prefix, fact), rep,
                                                     before[1], scrub, hook_event='execute.before',
                                                     agent_folder=directory, observed_cwd=observed_cwd,
                                                     create_before_cwd=create_cwd)
                except ValueError as error:
                    reasons.append(f'payload file not written: {error}')
            fields['payload_file'] = payload_rel
            observed = {'event_input': fields['event_input'], 'create_before_cwd': create_cwd,
                        'tool_result': result[0][:2000] if result else None, 'observed_cwd': observed_cwd}
            if not absolute:
                observed['resolution_probe_result'] = probe_result[0][:2000] if probe_result else None
            self.write_record(item, fact=fact, rep=rep, subcase=name, command=facts.PROBE_COMMAND,
                              expected={'input_carries_workdir': True, 'create_before_cwd': 'recorded'},
                              observed=observed, reasons=reasons, inconclusive=inconclusive, fields=fields,
                              evidence={'recording': self.rel(before[0]) if before else None,
                                        'shell_create_recording': self.rel(create[0]) if create else None})

    def execute_after(self) -> None:
        steps = [facts.shell_step(**args) for _, args in facts.EXECUTE_AFTER_SUBCASES] + [{'text': 'done'}]
        opened = self.open('opencode', 'facts-execute-after', {'main': steps})
        argv, recordings = self.install_opencode(opened)
        item = self.launch(opened, argv, recordings)
        self.record_execute_after(item)

    def record_execute_after(self, item: dict) -> None:
        fact = 'execute-after'
        errors = {d.get('id'): (p, d.get('text')) for p, d in of_kind(item['events'], 'execute.after.error')}
        befores = of_kind(item['events'], 'execute.before')
        roots = {d.get('sessionID') for _, d in befores if isinstance(d.get('sessionID'), str)}
        scrub = self.scrub(item, roots=roots)
        directory = (item['context'] or {}).get('directory')
        for rep, (name, args) in enumerate(facts.EXECUTE_AFTER_SUBCASES, 1):
            call = self.call(item, 'main', rep - 1)
            after = after_of(item['events'], call)
            seen = facts.execute_after_facts(after[1]) if after else {
                'status': None, 'exit_code_in_event': False, 'exit_code': None, 'id_present': False,
                'event_call_id': None}
            result = self.result(item, call)
            reasons = []
            if after is None:
                reasons.append(f'no execute.after recording of the shell call {call}')
            elif seen['id_present'] and seen['event_call_id'] != call:
                reasons.append(f'the execute.after event carries the id {seen["event_call_id"]}, not the call {call}')
            want_status = 'error' if name == 'error' else 'completed'
            if after is not None and seen['status'] != want_status:
                reasons.append(f'the event status is {seen["status"]!r}, not {want_status}')
            if after is not None and (after[1].get('input') or {}).get('command') != args['command']:
                reasons.append('the event carries another command')
            if name != 'error' and seen['exit_code_in_event'] and seen['exit_code'] != int(args['command'].split()[1]):
                reasons.append(f'the event names the exit code {seen["exit_code"]}')
            error_file, error_text = errors.get(call, (None, None))
            fields = {'exit_code_in_event': seen['exit_code_in_event'], 'id_present': seen['id_present'],
                      'status': seen['status'], 'exit_code': seen['exit_code'],
                      'event_call_id': seen['event_call_id'], 'call_id': call, 'error_text': error_text,
                      'exit_code_fields': ['result.output.exit', 'result.metadata.exit']}
            payload_rel = None
            if after is not None and not reasons:
                try:
                    payload_rel = self.write_payload('opencode', fact, name, facts.probe_id(self.prefix, fact), rep,
                                                     after[1], scrub, hook_event='execute.after',
                                                     agent_folder=directory, error_text=error_text)
                except ValueError as error:
                    reasons.append(f'payload file not written: {error}')
            fields['payload_file'] = payload_rel
            observed = {'status': seen['status'], 'exit_code': seen['exit_code'], 'id': seen['event_call_id'],
                        'result': after[1].get('result') if after else None,
                        'error': after[1].get('error') if after else None, 'error_text': error_text,
                        'tool_result': result[0][:2000] if result else None}
            self.write_record(item, fact=fact, rep=rep, subcase=name, command=args['command'],
                              expected={'status': want_status, 'recorded': True}, observed=observed,
                              reasons=reasons, fields=fields,
                              evidence={'recording': self.rel(after[0]) if after else None,
                                        'error_recording': self.rel(error_file) if error_file else None})

    def prompt_event(self) -> None:
        main = [facts.shell_step(facts.PROBE_COMMAND, background=True),
                stub_model.subagent_step('opencode', prompt_of('sub'), record.SUBAGENT_TOOL),
                facts.shell_step(facts.PROBE_COMMAND), {'text': 'done'}]
        opened = self.open('opencode', 'facts-prompt-event', {'main': main, 'sub': [{'text': 'done'}]})
        compact_call = stub_model.call_id(opened.wire, 'main', 2)
        argv, recordings = self.install_opencode(opened, compact_after=compact_call)
        item = self.launch(opened, argv, recordings)
        self.record_prompt_event(item)

    def record_prompt_event(self, item: dict) -> None:
        fact = 'prompt-event'
        befores = of_kind(item['events'], 'execute.before')
        root = next((d.get('sessionID') for _, d in befores if d.get('id') == self.call(item, 'main', 0)), None)
        prompts = of_kind(item['events'], 'prompt')
        timings = {d.get('messageID'): (p, d) for p, d in of_kind(item['events'], 'prompt.timing')}
        typed = next(((p, d) for p, d in prompts if d.get('sessionID') == root), None)
        children = [(p, d) for p, d in prompts if d.get('sessionID') != root]
        typed_text = ((typed[1].get('prompt') or {}).get('text')) if typed else None
        given = prompt_of()
        timing = timings.get(typed[1].get('messageID')) if typed else None
        start, end = (timing[1].get('start'), timing[1].get('end')) if timing else (None, None)
        times = facts.prompt_request_times(item['log'], stub_model.token('main'))
        untyped = facts.untyped_messages(item['log'])
        compacts = of_kind(item['events'], 'compact')
        extra = facts.extra_root_prompts([d for _, d in prompts], root, typed[1].get('messageID')) if typed else []
        fires = facts.fires_for_untyped(untyped, extra)
        waited = facts.awaited(start, end, times)
        is_quoted = facts.quoted(typed_text, given)
        reasons, inconclusive = [], []
        if typed is None:
            reasons.append('no prompt event of the root session')
        if timing is None:
            reasons.append("no start and end times of the typed prompt's hook")
        if typed is not None and typed_text not in (given, f'"{given}"'):
            reasons.append(f'the prompt text is neither the given text nor it in quotes: {typed_text!r}')
        if waited == 'not-observed':
            inconclusive.append('no model request carrying the prompt was seen after the hook ran')
        if fires == 'not-observed':
            inconclusive.append('no root-session message the person did not type was seen')
        child_ids = {d.get('sessionID') for _, d in children if isinstance(d.get('sessionID'), str)}
        scrub = self.scrub(item, roots={root} if root else set(), children=child_ids)
        directory = (item['context'] or {}).get('directory')
        payload_rels = []
        if typed is not None and not reasons:
            try:
                probe = facts.probe_id(self.prefix, fact)
                # One record with no sub-case: each file is named by the event it holds.
                payload_rels.append(self.write_payload('opencode', fact, 'typed', probe, 1, typed[1], scrub,
                                                       named_by='event', hook_event='session prompt',
                                                       agent_folder=directory, given_prompt=given, quoted=is_quoted))
                if children:
                    payload_rels.append(self.write_payload('opencode', fact, 'child', probe, 1, children[0][1], scrub,
                                                           named_by='event', hook_event='session prompt',
                                                           agent_folder=directory, given_prompt=prompt_of('sub')))
                else:
                    reasons.append("no prompt event of the subagent's session")
            except ValueError as error:
                reasons.append(f'payload file not written: {error}')
        fields = {
            'fires_for_untyped': fires,
            'untyped_cases_tried': [kind for kind, _ in facts.UNTYPED],
            'untyped_seen': untyped,
            'untyped_compaction_asked': [d for _, d in compacts],
            'extra_root_prompts': extra,
            'quoted': is_quoted,
            'awaited_before_model': waited,
            'hook_wait_ms': facts.PROMPT_WAIT_MS,
            'hook_start_ms': start, 'hook_end_ms': end,
            'prompt_request_times_s': times,
            'first_prompt_request_s': min(times) if times else None,
            'given_prompt': given, 'prompt_text': typed_text,
            'root_session_prompts': sum(1 for _, d in prompts if d.get('sessionID') == root),
            'child_prompts': [((d.get('prompt') or {}).get('text')) for _, d in children],
            'payload_files': payload_rels,
        }
        observed = {k: fields[k] for k in ('prompt_text', 'quoted', 'hook_start_ms', 'hook_end_ms',
                                           'prompt_request_times_s', 'untyped_seen', 'extra_root_prompts',
                                           'child_prompts')}
        self.write_record(item, fact=fact, rep=1, subcase=None, command=facts.PROBE_COMMAND,
                          expected={'typed_prompt_recorded': True, 'hook_wait_ms': facts.PROMPT_WAIT_MS},
                          observed=observed, reasons=reasons, inconclusive=inconclusive, fields=fields,
                          evidence={'recording': self.rel(typed[0]) if typed else None,
                                    'prompt_timing': self.rel(timing[0]) if timing else None,
                                    'child_prompt_recording': self.rel(children[0][0]) if children else None,
                                    'compaction_recording': self.rel(compacts[0][0]) if compacts else None})

    def subagent_parent(self) -> None:
        main = [stub_model.subagent_step('opencode', prompt_of('sub'), record.SUBAGENT_TOOL), {'text': 'done'}]
        sub = [facts.shell_step(facts.PROBE_COMMAND), {'text': 'done'}]
        opened = self.open('opencode', 'facts-subagent-parent', {'main': main, 'sub': sub})
        argv, recordings = self.install_opencode(opened)
        item = self.launch(opened, argv, recordings)
        self.record_subagent_parent(item)

    def record_subagent_parent(self, item: dict) -> None:
        fact = 'subagent-parent'
        befores = of_kind(item['events'], 'execute.before')
        root = next((d.get('sessionID') for _, d in befores if d.get('id') == self.call(item, 'main', 0)), None)
        call = self.call(item, 'sub', 0)
        child = next(((p, d) for p, d in befores if d.get('id') == call), None)
        lookups = of_kind(item['events'], 'lookup')
        lookup = next(((p, d) for p, d in lookups if child and d.get('id') == call), None)
        parent = lookup[1].get('parentID') if lookup else None
        found = isinstance(parent, str) and parent == root and root is not None
        reasons = []
        if child is None:
            reasons.append(f"no execute.before recording of the subagent's call {call}")
        elif child[1].get('sessionID') == root:
            reasons.append("the subagent's call carries the root session's id")
        if lookup is None:
            reasons.append("no lookup of the subagent's session")
        result = self.result(item, call)
        if not (result and 'toolframe-probe' in result[0]):
            reasons.append("the probe command's output is not in its tool result")
        child_id = child[1].get('sessionID') if child else None
        scrub = self.scrub(item, roots={root} if root else set(), children={child_id} if child_id else set())
        payload_rel = None
        if child is not None and lookup is not None and not reasons:
            try:
                # One record with no sub-case: the file is named by the event it holds, the subagent's call's.
                payload_rel = self.write_payload('opencode', fact, 'child-call', facts.probe_id(self.prefix, fact), 1,
                                                 child[1], scrub, named_by='event', hook_event='execute.before',
                                                 agent_folder=(item['context'] or {}).get('directory'),
                                                 session_info=lookup[1].get('info'),
                                                 lookup='ctx.session.get({ sessionID })')
            except ValueError as error:
                reasons.append(f'payload file not written: {error}')
        fields = {'parent_id_found': found, 'lookup_ms': lookup[1].get('ms') if lookup else None,
                  'parent_is_root': found, 'root_session_id': root, 'child_session_id': child_id,
                  'parent_id': parent, 'lookup_mechanism': 'ctx.session.get({ sessionID }) in execute.before',
                  'lookup_error': lookup[1].get('error') if lookup else None, 'payload_file': payload_rel,
                  'call_id': call}
        self.write_record(item, fact=fact, rep=1, subcase=None, command=facts.PROBE_COMMAND,
                          expected={'parent_id_found': True}, observed={'lookup': lookup[1] if lookup else None,
                                                                        'root_session_id': root},
                          reasons=reasons, fields=fields,
                          evidence={'recording': self.rel(child[0]) if child else None,
                                    'lookup_recording': self.rel(lookup[0]) if lookup else None})

    def keep_opencode_config(self, item: dict) -> None:
        """Copy the session's test-home opencode config into its evidence folder, cited as `opencode_config`."""
        session = item['session']
        source = homes.TestHome(session.test_home).opencode_config / 'opencode.jsonc'
        copy = Path(session.evidence) / 'opencode-config.jsonc'
        shutil.copyfile(source, copy)
        item['evidence']['opencode_config'] = self.rel(copy)

    def version_and_tools(self) -> None:
        """Two sessions: one in a test home rendered with harness-kit's switches, which every field but the Code
        Mode on list reads, and one in a home with Code Mode on and no switch, as the other facts' homes have it."""
        script = {'main': [facts.shell_step(facts.PROBE_COMMAND), {'text': 'done'}]}
        opened = self.open('opencode', 'facts-version-and-tools', script)
        argv, recordings = self.install_opencode(opened, config=facts.SWITCHES)
        item = self.launch(opened, argv, recordings)
        self.keep_opencode_config(item)
        opened_on = self.open('opencode', 'facts-version-and-tools-code-mode-on', script)
        argv_on, recordings_on = self.install_opencode(opened_on)
        item_on = self.launch(opened_on, argv_on, recordings_on)
        self.keep_opencode_config(item_on)
        self.record_version_and_tools(item, code_mode_on=item_on)

    def record_version_and_tools(self, item: dict, *, code_mode_on: dict) -> None:
        """The record of the version and the offered tools: `item` is the session whose home carries harness-kit's
        switches, `code_mode_on` the session whose home has Code Mode on and no switch."""
        fact = 'version-and-tools'
        context = item['context'] or {}
        printed = self.version('opencode')
        readable, mechanism = facts.version_readable(context, printed)
        offered = stub_model.offered_tools(item['log'], 'main')
        offered_on = stub_model.offered_tools(code_mode_on['log'], 'main')
        tools = of_kind(item['events'], 'tools')
        context_tools = of_kind(item['events'], 'context.tools')
        reasons = [f'the Code Mode on session: {problem}' for problem in code_mode_on['problems']]
        if not context:
            reasons.append("no context.json: the plugin's setup wrote nothing")
        if not offered:
            reasons.append('no model request offered tools')
        switched_off_offered = [tool for tool in facts.SWITCHED_OFF if tool in offered]
        for tool in switched_off_offered:
            reasons.append(f'{tool} is offered although the home switches it off')
        if not offered_on:
            reasons.append('no model request offered tools in the Code Mode on session')
        listed = tools[0][1] if tools else {}
        session_tools = context_tools[0][1].get('tools') if context_tools else None
        fields = {
            'version_readable': readable, 'version_mechanism': mechanism,
            'context_version': (context.get('app') or {}).get('version'), 'printed_version': printed,
            'offered_tools': offered,
            'offered_tools_source': 'the tools of the first model request in the stub log, in a test home rendered '
                                    "with every switch harness-kit's homes apply",
            'switched_off': list(facts.SWITCHED_OFF),
            'switches_setting': facts.SWITCHES,
            'offered_tools_code_mode_on': offered_on,
            'offered_tools_code_mode_on_setting': facts.CODE_MODE_ON,
            'plugin_tool_list': listed.get('ids'), 'plugin_tool_list_names': listed.get('names'),
            'plugin_tool_list_mechanism': 'await ctx.tool.list() in execute.before (ids)',
            'session_context_tools': session_tools,
            'session_context_tools_mechanism': "ctx.session.hook('context') event.tools (keys)",
            'session_context_tools_equal_offered': sorted(session_tools or []) == sorted(offered),
            'plugin_tool_list_equal_offered': sorted(listed.get('ids') or []) == sorted(offered),
            'executable_path_readable': isinstance(context.get('exec_path'), str),
        }
        payload_rel = None
        if context and not reasons:
            try:
                # One record with no sub-case: the file is named by what it holds, the plugin's context at setup.
                payload_rel = self.write_payload(
                    'opencode', fact, 'context', facts.probe_id(self.prefix, fact), 1,
                    {'app': context.get('app'), 'ctx_keys': context.get('ctx_keys'), 'tool_list': listed,
                     'session_context_tools': session_tools}, self.scrub(item), named_by='event',
                    hook_event='plugin setup', offered_tools=offered, switched_off=list(facts.SWITCHED_OFF),
                    switches_setting=facts.SWITCHES, offered_tools_code_mode_on=offered_on)
            except ValueError as error:
                reasons.append(f'payload file not written: {error}')
        fields['payload_file'] = payload_rel
        on_evidence = code_mode_on['evidence']
        self.write_record(item, fact=fact, rep=1, subcase=None, command=facts.PROBE_COMMAND,
                          expected={'version': printed, 'switched_off': list(facts.SWITCHED_OFF),
                                    'switched_off_offered': []},
                          observed={'app': context.get('app'), 'offered_tools': offered,
                                    'switched_off_offered': switched_off_offered,
                                    'offered_tools_code_mode_on': offered_on,
                                    'plugin_tool_list': listed.get('ids'), 'session_context_tools': session_tools},
                          reasons=reasons, fields=fields,
                          evidence={'tools_recording': self.rel(tools[0][0]) if tools else None,
                                    'context_tools_recording': self.rel(context_tools[0][0]) if context_tools
                                    else None,
                                    'opencode_config': item['evidence'].get('opencode_config'),
                                    'code_mode_on_opencode_config': on_evidence.get('opencode_config'),
                                    'code_mode_on_stub_log': on_evidence.get('stub_log'),
                                    'code_mode_on_environment': on_evidence.get('environment'),
                                    'code_mode_on_harness_stdout': on_evidence.get('harness_stdout'),
                                    'code_mode_on_marker': on_evidence.get('marker'),
                                    'code_mode_on_shim_pip': on_evidence.get('shim_pip'),
                                    'code_mode_on_shim_pip_cmd': on_evidence.get('shim_pip_cmd')})

    def shell_key(self) -> None:
        if not all(self.program_paths.values()):
            raise homes.SetupError(f'the shell programs were not all found: {self.program_paths}')
        rep = 0
        for config, where, program in facts.SHELL_KEY_CONFIGS:
            path = str(self.program_paths[program])
            steps = [facts.shell_step(facts.PROBE_COMMAND, tool=tool) for tool in facts.SHELL_KEY_TOOLS]
            env_extra = {'SHELL': path} if where == 'env' else None
            opened = self.open('opencode', f'facts-shell-key-{config}', {'main': steps + [{'text': 'done'}]},
                               env_extra=env_extra)
            if where == 'project':
                project = opened.session.workdir / '.opencode'
                project.mkdir()
                (project / 'opencode.jsonc').write_text(json.dumps({'shell': path}, indent=2) + '\n',
                                                        encoding='utf-8')
            argv, recordings = self.install_opencode(opened, config={'shell': path} if where == 'global' else None)
            item = self.launch(opened, argv, recordings)
            rep = self.record_shell_key(item, rep, config, where, path)

    def record_shell_key(self, item: dict, rep: int, config: str, where: str, path: str) -> int:
        """The records of one configuration's `shell` call and `bash` call, the first with rep id `rep + 1`; the
        last rep id written."""
        fact = 'shell-key'
        context = item['context'] or {}
        befores = of_kind(item['events'], 'execute.before')
        creates = creates_by_call(item['events'])
        roots = {d.get('sessionID') for _, d in befores if isinstance(d.get('sessionID'), str)}
        scrub = self.scrub(item, roots=roots)
        for index, tool in enumerate(facts.SHELL_KEY_TOOLS):
            rep += 1
            name = f'{config}-{tool}-call'
            call = self.call(item, 'main', index)
            before = next(((p, d) for p, d in befores if d.get('id') == call), None)
            create = creates.get(call)
            result = self.result(item, call)
            reasons = []
            if before is None:
                reasons.append(f'no execute.before recording of the call {call}')
            if create is None:
                reasons.append(f'no shell.create.before recording of the call {call}')
            if not (result and 'toolframe-probe' in result[0]):
                reasons.append("the probe command's output is not in its tool result")
            named = create[1].get('shell') if create else None
            fields = {
                'program': named, 'program_name': facts.program_name(named), 'configured': path,
                'configured_program': facts.program_name(path), 'configured_where': where, 'call_tool': tool,
                'event_tool': before[1].get('tool') if before else None,
                'matches_configured': facts.program_name(named) == facts.program_name(path),
                'plugin_env_shell': context.get('env_shell'),
                'plugin_shell_key': context.get('shell_key'),
                'plugin_reads': {
                    'SHELL': 'process.env.SHELL in the plugin process',
                    'shell_key': 'read by the plugin from the config files (OPENCODE_CONFIG_DIR/opencode.jsonc '
                                 'and <ctx.location.directory>/.opencode/opencode.jsonc); the plugin context '
                                 'has no config domain (ctx_keys)',
                },
                'shell_key_resolution': facts.SHELL_KEY_RESOLUTION,
                'shell_key_resolution_why': 'the plugin context has no config domain (ctx_keys), so a plugin cannot '
                                            'read the key opencode resolved; it can only parse config files itself',
                'sources_read': list(facts.SHELL_KEY_SOURCES_READ),
                'sources_not_measured': list(facts.SHELL_KEY_SOURCES_NOT_MEASURED),
                'resolved_program_readable': dict(facts.RESOLVED_PROGRAM_READABLE),
                'ctx_keys': context.get('ctx_keys'), 'call_id': call,
            }
            payload_rel = None
            if create is not None and not reasons:
                try:
                    payload_rel = self.write_payload('opencode', fact, name, facts.probe_id(self.prefix, fact),
                                                     rep, create[1], scrub, hook_event='shell.create.before',
                                                     agent_folder=context.get('directory'), call_tool=tool,
                                                     configured=path, configured_where=where)
                except ValueError as error:
                    reasons.append(f'payload file not written: {error}')
            fields['payload_file'] = payload_rel
            self.write_record(item, fact=fact, rep=rep, subcase=name, command=facts.PROBE_COMMAND,
                              expected={'program_named': True}, observed={'program': named,
                                                                          'tool_result': result[0][:2000] if result
                                                                          else None},
                              reasons=reasons, fields=fields,
                              evidence={'recording': self.rel(create[0]) if create else None,
                                        'pre_recording': self.rel(before[0]) if before else None})
        return rep

    def run(self, wanted: list[str]) -> int:
        self.version('opencode')
        for fact in OPENCODE_FACTS:
            if fact in wanted:
                getattr(self, fact.replace('-', '_'))()
        return 1 if 'fail' in self.verdicts else 0


def _values(node: Any, key: str):
    if isinstance(node, dict):
        for k, v in node.items():
            if k == key and isinstance(v, str) and v:
                yield v
            else:
                yield from _values(v, key)
    elif isinstance(node, list):
        for item in node:
            yield from _values(item, key)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Record the opencode facts the typed bridge rests on.')
    parser.add_argument('--fact', action='append', choices=OPENCODE_FACTS, help='one fact (default: all)')
    parser.add_argument('--payloads', type=Path, default=recorder.PAYLOADS, help='where the payload files go')
    args = parser.parse_args(argv)
    try:
        return Facts(args.payloads).run(args.fact or list(OPENCODE_FACTS))
    except homes.SetupError as error:
        print(f'setup error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
