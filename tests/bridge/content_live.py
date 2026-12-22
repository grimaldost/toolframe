"""Live checks of the plugin's content delivery in opencode 2.2.5 test homes, against the stub model.

Run as `python -m tests.bridge.content_live` from the repository root, with the probes' shared environment set
(`TOOLFRAME_CRAFT_COLLECTION`, `TOOLFRAME_PROBE_ROOT`, `TOOLFRAME_RECORDS`, `TOOLFRAME_OPENCODE_BIN`,
`TOOLFRAME_PYTHON`); pytest does not collect it. It writes one probe record per check under
`TOOLFRAME_RECORDS/<task>/`, the task being the probe root's last segment up to its first `-` read in upper case,
and each record's evidence beside it under `sessions/`.

Two homes, each a test home under the probe root whose opencode starts with every home, configuration, data,
temporary, `APPDATA`, `LOCALAPPDATA` and `HOMEDRIVE`/`HOMEPATH` folder inside it, and its provider the stub:

- `four-plugins`: copies of the four craft-collection plugins under one parent folder. One `opencode run` session
  loads every plugin skill by id, runs one shell command and one subagent; then `opencode serve` runs the
  session-workflow command `anchor` with `close --stale` through the server API.
- `fixture`: a copy of `tests/fixtures/content_plugin` as the only plugin root. One session runs shell commands,
  calls both MCP servers' tools and hands a task to the fixture's agent.

Each home points the adapter at a scratch list inside it, holding the rows of the entries its sessions exercise
(session-workflow's prompt entry of the owner-acts gate, in the first home). Before and after the whole run the
owner's four real opencode folders are read (names, sizes, modification times) and compared, with the shared-memory
file's exception for the owner's capture runs.
"""

from __future__ import annotations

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
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from probes import homes, record, shims, stub_model
from probes.paths import typed_setup
from tests.bridge import helpers
from toolframe.bridge import content, entries

REPO = helpers.REPO
PACKAGE = REPO / 'toolframe' / 'bridge' / 'opencode'
FIXTURE = REPO / 'tests' / 'fixtures' / 'content_plugin'
CRAFT_PLUGINS = ('engineering-discipline', 'experiment-discipline', 'humblepowers', 'session-workflow')
PROMPT_ENTRY = 'session-workflow/owner_acts_gate-prompt'
AGENT_MODELS = {'sonnet': 'stub/stub-model'}
SERVER_USER = 'opencode'
SHELL_VARS = 'echo "root=[${CLAUDE_PLUGIN_ROOT:-unset}] data=[${CLAUDE_PLUGIN_DATA:-unset}]"'
SETTINGS = homes.settings()
TASK = SETTINGS.probe_root.name.split('-')[0].upper()
PREFIX = TASK.lower()
RECORDS = SETTINGS.records / TASK
RUN = SETTINGS.probe_root / 'live' / homes.new_id('content')
# The log of the owner's capture runs, whose usage sampling opens the real database read-only and so changes only
# its shared-memory file; unset or unreadable, every change of that file fails.
CAPTURE_LOG = Path(os.environ['TOOLFRAME_CAPTURE_LOG']) if os.environ.get('TOOLFRAME_CAPTURE_LOG') else None


def git_head(folder: Path) -> str:
    return subprocess.run(['git', '-C', str(folder), 'rev-parse', 'HEAD'], capture_output=True, text=True,
                          check=True).stdout.strip()


def rel(path: Path) -> str:
    return Path(path).resolve().relative_to(SETTINGS.records.resolve()).as_posix()


def slashed(path) -> str:
    return str(path).replace('\\', '/')


def same_path(a: str, b: str) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


# ---- the owner's real opencode folders


def owner_folders() -> dict[str, Path]:
    profile = Path(os.environ['USERPROFILE'])
    return {'config': profile / '.config' / 'opencode', 'data': profile / '.local' / 'share' / 'opencode',
            'state': profile / '.local' / 'state' / 'opencode', 'cache': profile / '.cache' / 'opencode'}


def read_owner_folders() -> dict[str, dict]:
    found: dict[str, dict] = {}
    for kind, folder in owner_folders().items():
        entries_found = {}
        if folder.exists():
            for path in sorted(folder.rglob('*')):
                stat = path.stat()
                entries_found[path.relative_to(folder).as_posix()] = (
                    None if path.is_dir() else stat.st_size, stat.st_mtime_ns)
        found[kind] = entries_found
    return found


def capture_runs() -> list[tuple[datetime, datetime | None, bool, bool]] | None:
    """The owner's capture runs: start, exit (None when not logged), whether the run sampled ccusage, and whether it
    is still running (the last run, with no exit line; a run followed by another start without its exit line ended
    unlogged); None when the log cannot be read."""
    if CAPTURE_LOG is None:
        return None
    try:
        text = CAPTURE_LOG.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    runs: list[list] = []
    # Stamped lines open with `[dd/mm/yyyy HH:MM:SS.ff]`, an hour before ten written ` H`; the command-sample lines
    # carry no stamp.
    stamp = re.compile(r'^\[(\d{2})/(\d{2})/(\d{4}) +(\d{1,2}):(\d{2}):(\d{2})(?:[.,](\d+))?\]')
    for line in text.splitlines():
        if runs and line.startswith('capture: command ccusage-'):
            runs[-1][2] = True
            continue
        found = stamp.match(line)
        if not found:
            continue
        day, month, year, hour, minute, second, fraction = found.groups()
        when = datetime(int(year), int(month), int(day), int(hour), int(minute), int(second),
                        int((fraction or '0').ljust(6, '0')[:6]))
        if 'capture starting' in line:
            runs.append([when, None, False])
        elif runs and 'capture exit=' in line:
            runs[-1][1] = when
    return [(start, end, sampled, end is None and index == len(runs) - 1)
            for index, (start, end, sampled) in enumerate(runs)]


SHM = 'opencode.db-shm'
CAPTURE_WAIT_S = 3 * 3600


class ShmSampler:
    """The owner's shared-memory file's modification time read once a second for the whole run, so a run past ten
    minutes sees every change of it, not only the last one."""

    def __init__(self) -> None:
        self.path = owner_folders()['data'] / SHM
        self.seen: set[int] = set()
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True)

    def read(self) -> None:
        try:
            self.seen.add(self.path.stat().st_mtime_ns)
        except OSError:
            pass

    def loop(self) -> None:
        while not self.stop.is_set():
            self.read()
            self.stop.wait(1)

    def __enter__(self) -> ShmSampler:
        self.read()
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop.set()
        self.thread.join(timeout=5)
        self.read()


def shm_verdict(mtimes: list[int]) -> tuple[list[str], list[str]]:
    """Each changed modification time of the shared-memory file: recorded when it falls inside a capture run that
    sampled ccusage (5 s slack), failing otherwise. A change after a capture start with no exit line yet waits for
    that line, up to CAPTURE_WAIT_S."""
    slack = timedelta(seconds=5)
    deadline = time.monotonic() + CAPTURE_WAIT_S
    while True:
        runs = capture_runs()
        times = [datetime.fromtimestamp(m / 1e9) for m in mtimes]
        open_run = runs is not None and any(
            running and any(start - slack <= when for when in times) for start, _, _, running in runs)
        if not open_run or time.monotonic() > deadline:
            break
        time.sleep(15)
    failing, recorded = [], []
    for when in times:
        inside = runs is not None and any(
            sampled and end is not None and start - slack <= when <= end + slack for start, end, sampled, _ in runs)
        if inside:
            recorded.append(f'data/{SHM} changed at {when.isoformat()}, inside a capture run that sampled ccusage')
        else:
            latest = [run for run in runs or [] if run[0] - slack <= when][-1:]
            unlogged = bool(latest) and latest[0][1] is None and not latest[0][3]
            reason = ('a capture run still had no exit line' if open_run
                      else 'after a capture start whose run logged no exit line' if unlogged
                      else 'outside any capture run sampling ccusage')
            failing.append(f'data/{SHM} changed at {when.isoformat()}, {reason}')
    return failing, recorded


def owner_folder_differences(before: dict, after: dict, shm_seen: set[int]) -> tuple[list[str], list[str]]:
    """The differences that fail, and the shared-memory changes recorded under the capture rule."""
    failing = []
    for kind in before:
        for name in sorted(set(before[kind]) | set(after[kind])):
            if kind == 'data' and name == SHM and name in before[kind] and name in after[kind]:
                continue
            if before[kind].get(name) != after[kind].get(name):
                failing.append(f'{kind}/{name}: {before[kind].get(name)} -> {after[kind].get(name)}')
    shm_before = before['data'].get(SHM)
    shm_after = after['data'].get(SHM)
    if shm_before and shm_after:
        if shm_before[0] != shm_after[0]:
            failing.append(f'data/{SHM}: size {shm_before[0]} -> {shm_after[0]}')
        changed = sorted(m for m in shm_seen | {shm_after[1]} if m != shm_before[1])
        shm_failing, recorded = shm_verdict(changed)
        failing += shm_failing
    else:
        recorded = []
    return failing, recorded


# ---- a test home


@dataclass
class Home:
    label: str
    folder: Path
    home: homes.TestHome
    work: Path
    roots: list[Path]
    data: Path
    listing: Path
    evidence: Path
    stub: stub_model.StubServer | None = None
    env: dict = field(default_factory=dict)
    config: dict = field(default_factory=dict)
    runs: list = field(default_factory=list)

    @property
    def config_path(self) -> Path:
        return self.home.opencode_config / 'opencode.jsonc'


def config_folders(home: Home) -> list[Path]:
    return [home.home.opencode_config, home.home.xdg / 'config']


def snapshot(folders: list[Path]) -> dict[str, list]:
    found = {}
    for folder in folders:
        for path in sorted(Path(folder).rglob('*')):
            stat = path.stat()
            found[slashed(path)] = [None if path.is_dir() else stat.st_size, stat.st_mtime_ns]
    return found


def scratch_rows(roots: list[Path], wanted: set[str]) -> list[dict]:
    rows = []
    for root in roots:
        plugin = entries.read_plugin(root)
        for entry in plugin.entries:
            if entry.id in wanted:
                rows.append({'entry': entry.id, 'plugin': plugin.name, 'plugin_version': plugin.version,
                             'hooks_digest': plugin.digest, 'event': entry.event, 'matcher': entry.matcher,
                             'command': entry.command, 'args': entry.args, 'types': [],
                             'parity_record': 'scratch-list-no-record.json'})
    return rows


def open_home(label: str, plugins: list[tuple[str, Path | None]], script: dict, wanted: set[str]) -> Home:
    sid = homes.new_id(label)
    folder = RUN / sid
    test_home = homes.TestHome(folder / 'home').create()
    for sub in ('roaming', 'local'):
        (test_home.dir / sub).mkdir()
    work = folder / 'work'
    work.mkdir(parents=True)
    parent = folder / 'plugins'
    roots = []
    for name, source in plugins:
        if source is None:
            typed_setup.copy_plugin(SETTINGS.craft_collection, name, parent / name)
        else:
            shutil.copytree(source, parent / name, ignore=shutil.ignore_patterns('__pycache__'))
        roots.append(parent / name)
    data = test_home.dir / 'bridge-data'
    listing = helpers.write_list(test_home.dir / 'list' / 'opencode.toml', scratch_rows(roots, wanted))
    evidence = RECORDS / 'sessions' / sid
    evidence.mkdir(parents=True)
    home = Home(label, folder, test_home, work, roots, data, listing, evidence)
    home.stub = stub_model.StubServer(evidence / 'stub.jsonl', script).start()
    shim = shims.install(folder / 'shim')
    uv = homes.copy_uv(RUN / 'uv-bin')
    path = homes.harness_path(shim, powershell=False, uv=uv)
    profile = test_home.profile
    extra = {'APPDATA': str(test_home.dir / 'roaming'), 'LOCALAPPDATA': str(test_home.dir / 'local'),
             'HOMEDRIVE': profile.drive, 'HOMEPATH': str(profile)[len(profile.drive):]}
    home.env = homes.harness_env(test_home, harness='opencode', stub_url=home.stub.url, path=path, extra=extra)
    options = typed_setup.options(roots, data, Path(homes.python_text()), listing)
    options['agent_models'] = AGENT_MODELS
    home.config = homes.opencode_config(home.stub.url, {'plugins': [typed_setup.plugin_entry(PACKAGE, options)]})
    home.config_path.write_text(json.dumps(home.config, indent=2) + '\n', encoding='utf-8')
    shutil.copy2(home.config_path, evidence / 'opencode.jsonc')
    shutil.copy2(listing, evidence / 'scratch-list.toml')
    (evidence / 'script.json').write_text(json.dumps(script, indent=2) + '\n', encoding='utf-8')
    return home


def run_cli(home: Home, label: str, args: list[str], timeout: float = 600) -> dict:
    out, err = home.evidence / f'{label}-stdout.txt', home.evidence / f'{label}-stderr.txt'
    argv = [str(SETTINGS.opencode_bin), *args]
    code, seconds = homes.run_process(argv, env=home.env, cwd=home.work, stdout=out, stderr=err, timeout=timeout)
    done = {'label': label, 'argv': homes.command_line(argv), 'exit': code, 'seconds': seconds}
    home.runs.append(done)
    return done


def finish(home: Home) -> list[dict]:
    home.stub.stop()
    stub_model.ensure_log(home.stub.log_path)
    for name in ('bridge-log.jsonl', 'content-options.json', 'bridge-options.json'):
        if (home.data / name).is_file():
            shutil.copy2(home.data / name, home.evidence / name)
    (home.evidence / 'runs.json').write_text(json.dumps(home.runs, indent=2) + '\n', encoding='utf-8')
    names = sorted(home.env)
    (home.evidence / 'env-names.json').write_text(json.dumps(names, indent=2) + '\n', encoding='utf-8')
    return stub_model.read_log(home.stub.log_path)


class Server:
    """`opencode serve` in a home, reached over HTTP on loopback with a password made for the run."""

    def __init__(self, home: Home) -> None:
        self.home = home
        self.requests: list[dict] = []

    def __enter__(self) -> Server:
        home = self.home
        password = secrets.token_urlsafe(24)
        self.env = dict(home.env, OPENCODE_SERVER_PASSWORD=password)
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        self.base = f'http://127.0.0.1:{port}'
        token = base64.b64encode(f'{SERVER_USER}:{password}'.encode('ascii')).decode('ascii')
        self.auth = f'Basic {token}'
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.argv = [str(SETTINGS.opencode_bin), 'serve', '--hostname', '127.0.0.1', '--port', str(port)]
        self.files = (open(home.evidence / 'serve-stdout.txt', 'wb'), open(home.evidence / 'serve-stderr.txt', 'wb'))
        self.proc = subprocess.Popen(self.argv, stdin=subprocess.DEVNULL, stdout=self.files[0], stderr=self.files[1],
                                     env=self.env, cwd=str(home.work))
        self.ready = False
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline and self.proc.poll() is None:
            status, _ = self.api('GET', '/api/session', keep=False)
            if status == 200:
                self.ready = True
                break
            time.sleep(0.5)
        return self

    def __exit__(self, *exc) -> None:
        homes._kill_tree(self.proc)
        try:
            self.proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            pass
        for handle in self.files:
            handle.close()
        (self.home.evidence / 'serve-requests.json').write_text(json.dumps(self.requests, indent=2) + '\n',
                                                                encoding='utf-8')

    def api(self, method: str, path: str, body: dict | None = None, *, keep: bool = True):
        data = json.dumps(body).encode('utf-8') if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={'Authorization': self.auth, 'Content-Type': 'application/json'})
        try:
            with self.opener.open(request, timeout=60) as reply:
                status, text = reply.status, reply.read().decode('utf-8', 'replace')
        except urllib.error.HTTPError as error:
            status, text = error.code, error.read().decode('utf-8', 'replace')
        except OSError as error:
            status, text = None, str(error)
        if keep:
            self.requests.append({'method': method, 'path': path, 'body': body, 'status': status,
                                  'reply': text[:4000]})
        return status, text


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


def tool_names(body: dict) -> list[str]:
    return [str((t.get('function') or t).get('name')) for t in body.get('tools') or [] if isinstance(t, dict)]


def tool_description(body: dict, name: str) -> str:
    for tool in body.get('tools') or []:
        function = tool.get('function') or tool
        if function.get('name') == name:
            return str(function.get('description') or '')
    return ''


def agent_requests(log: list[dict], conversation: str) -> list[dict]:
    return [entry['body'] for entry in stub_model.model_requests(log)
            if stub_model.conversation_of(entry['body']) == conversation and entry['body'].get('tools')]


def code_mode(log: list[dict]) -> str:
    offered = stub_model.offered_tools(log, 'main')
    return 'on' if 'execute' in offered else 'off'


# ---- records


def write_record(probe: str, home: Home, *, command: str, invocation: str, expected, observed, verdict: str,
                 evidence: dict, mode: str, **extra) -> Path:
    setting = record.permission_setting('opencode') if 'run' in invocation.split() else record.NA
    rep = 1
    while (RECORDS / f'{PREFIX}-{probe}--{rep}.json').exists():
        rep += 1
    rec = record.Record(
        harness='opencode', harness_version=record.PINNED['opencode'], binary_path=str(SETTINGS.opencode_bin),
        probe_id=f'{PREFIX}-{probe}', rep_id=rep, command=command, expected=expected, observed=observed,
        verdict=verdict, evidence_paths=evidence, permission_setting=setting, invocation=invocation,
        resolved_pip_path=record.NA, toolframe_sha=git_head(REPO), craft_collection_sha=git_head(SETTINGS.craft_collection),
        stub_version=stub_model.STUB_VERSION,
        extra={'live': True, 'code_mode': mode, 'list_path': slashed(home.listing),
               'list_sha256': hashlib.sha256(home.listing.read_bytes()).hexdigest(), 'home': home.label, **extra})
    return record.write(rec, RECORDS)


def evidence_of(home: Home, *names: str) -> dict:
    found = {}
    for name in names:
        path = home.evidence / name
        if path.is_file() and path.stat().st_size:
            found[name.replace('.', '_').replace('-', '_')] = rel(path)
    return found


# ---- the four-plugin home


def four_plugins() -> list[Path]:
    probe_skills = []
    for name in CRAFT_PLUGINS:
        plugin = content.read_plugin(SETTINGS.craft_collection / 'plugins' / name)
        probe_skills += [(name, s['skill'], s['disable_model_invocation']) for s in plugin['skills']]
    sub = f'{stub_model.token("sub")} Say done.'
    steps = [{'tool': 'skill', 'args': {'id': f'{plugin}:{skill}'}} for plugin, skill, _ in probe_skills]
    steps += [{'tool': 'shell', 'args': {'command': SHELL_VARS}},
              {'tool': 'subagent', 'args': {'agent': 'general', 'description': 'toolframe probe', 'prompt': sub}},
              {'text': 'done'}]
    script = {'main': steps, 'sub': [{'text': 'sub-done'}]}
    home = open_home('four-plugins', [(name, None) for name in CRAFT_PLUGINS], script, {PROMPT_ENTRY})
    before = snapshot(config_folders(home))
    prompt = f'{stub_model.token("main")} Run the scripted tool calls.'
    run = run_cli(home, 'run', homes.run_args('opencode', prompt))
    command = {'ready': False}
    with Server(home) as server:
        command['ready'] = server.ready
        if server.ready:
            status, reply = server.api('POST', '/api/session', {})
            sid = (json.loads(reply).get('data') or {}).get('id') if status == 200 else None
            command['session'] = sid
            if sid:
                status, _ = server.api('POST', f'/api/session/{sid}/command', {'name': 'anchor', 'text': 'close --stale'})
                command['status'] = status
                deadline = time.monotonic() + 90
                while time.monotonic() < deadline:
                    if 'ARGUMENTS: close --stale' in home.stub.log_path.read_text(encoding='utf-8', errors='replace') \
                            if home.stub.log_path.is_file() else False:
                        time.sleep(3)
                        break
                    time.sleep(0.5)
        serve_argv = homes.command_line(server.argv)
    after = snapshot(config_folders(home))
    log = finish(home)
    mode = code_mode(log)
    stub = evidence_of(home, 'stub.jsonl')
    logs = evidence_of(home, 'bridge-log.jsonl', 'opencode.jsonc', 'scratch-list.toml', 'run-stdout.txt')
    written = []
    roots = {name: root for name, root in zip(CRAFT_PLUGINS, home.roots, strict=True)}

    # The model's skill list.
    main = agent_requests(log, 'main')
    listed = re.findall(r'<id>([^<]+)</id>', system_text(main[0])) if main else []
    shown = sorted(f'{p}:{s}' for p, s, hidden in probe_skills if not hidden)
    hidden = sorted(f'{p}:{s}' for p, s, hidden in probe_skills if hidden)
    observed = {'listed': sorted(i for i in listed if ':' in i), 'hidden_listed': sorted(set(hidden) & set(listed))}
    ok = set(shown) <= set(listed) and not observed['hidden_listed'] and len(probe_skills) == 24
    written.append(write_record(
        'live-skills-listed', home, command=prompt, invocation=run['argv'],
        expected={'listed': shown, 'hidden_listed': []}, observed=observed, verdict='pass' if ok else 'fail',
        evidence={**stub, **logs}, mode=mode, skills=len(probe_skills), hidden=hidden))

    # Every skill loaded by id, hidden ones included, with its base folder in its plugin copy.
    loads, expanded = [], []
    for index, (plugin, skill, hidden_skill) in enumerate(probe_skills):
        result = stub_model.tool_result(log, stub_model.call_id('chat', 'main', index))
        text = result[0] if result else ''
        base = re.search(r'Base directory for this skill: (.+)', text)
        want = roots[plugin] / 'skills' / skill
        loads.append({'id': f'{plugin}:{skill}', 'hidden': hidden_skill, 'loaded': '<skill_content name="' in text,
                      'base_directory': base.group(1).strip() if base else None,
                      'base_in_plugin': bool(base) and same_path(base.group(1).strip(), str(want))})
        expanded.append({'id': f'{plugin}:{skill}', 'unexpanded': [v for v in ('${CLAUDE_PLUGIN_ROOT}',
                                                                                 '${CLAUDE_PLUGIN_DATA}') if v in text],
                         'loaded': bool(text)})
    ok = len(loads) == 24 and all(l['loaded'] and l['base_in_plugin'] for l in loads)
    written.append(write_record(
        'live-skills-loaded', home, command=prompt, invocation=run['argv'],
        expected='every one of the 24 skills loads by id, its base directory its folder in the plugin copy',
        observed=loads, verdict='pass' if ok else 'fail', evidence={**stub, **logs}, mode=mode))

    # No unexpanded plugin variable in a loaded skill body or the command's expansion.
    # The agent's request (it offers tools); opencode's title request quotes the same text and offers none.
    anchor = [entry['body'] for entry in stub_model.model_requests(log)
              if entry['body'].get('tools') and 'ARGUMENTS: close --stale' in user_text(entry['body'])]
    anchor_text = user_text(anchor[0]) if anchor else ''
    ok = all(e['loaded'] and not e['unexpanded'] for e in expanded) and anchor_text and \
        '${CLAUDE_PLUGIN' not in anchor_text
    written.append(write_record(
        'live-bodies-expanded', home, command=prompt, invocation=run['argv'],
        expected='no ${CLAUDE_PLUGIN_ROOT} or ${CLAUDE_PLUGIN_DATA} left in any skill body the model received, nor in '
                 'the command expansion',
        observed={'skills': expanded, 'command_unexpanded': '${CLAUDE_PLUGIN' in anchor_text},
        verdict='pass' if ok else 'fail', evidence={**stub, **logs}, mode=mode))

    # The command through the server API, expanded by Claude Code's rules.
    _, body = content.split_frontmatter((roots['session-workflow'] / 'commands' / 'anchor.md')
                                           .read_text(encoding='utf-8'))
    template = body.lstrip('\r\n').rstrip()
    want = f'{template}\n\nARGUMENTS: close --stale'
    prompt_lines = [line for line in typed_setup.log_lines(home.data / 'bridge-log.jsonl')
                    if line.get('command') == 'prompt' and line.get('source') == 'runner']
    observed = {'server_ready': command.get('ready'), 'command_status': command.get('status'),
                'received_equals_expansion': anchor_text.replace('\r\n', '\n').strip() == want.replace('\r\n', '\n'),
                'received_tail': anchor_text[-200:], 'prompt_entry_ran': any(
                    any(e.get('entry') == PROMPT_ENTRY for e in line.get('entries') or []) for line in prompt_lines)}
    ok = observed['command_status'] in (200, 204) and observed['received_equals_expansion']
    written.append(write_record(
        'live-command-anchor', home, command='POST /api/session/<id>/command {"name": "anchor", "text": "close --stale"}',
        invocation=serve_argv, expected={'received': want}, observed=observed, verdict='pass' if ok else 'fail',
        evidence={**stub, **logs, **evidence_of(home, 'serve-requests.json')}, mode=mode))

    # The output style on every main-agent and subagent request.
    style = next(s for s in content.read_plugin(roots['session-workflow'])['output_styles'] if s['name'] == 'step-digest')
    style_text = style['body'].lstrip('\r\n').strip()
    requests = [('main', b) for b in main] + [('sub', b) for b in agent_requests(log, 'sub')] + \
        [('command', b) for b in anchor]
    seen = [{'conversation': c, 'style_in_system': style_text.replace('\r\n', '\n') in system_text(b).replace('\r\n', '\n')}
            for c, b in requests]
    ok = bool(seen) and all(s['style_in_system'] for s in seen) and any(s['conversation'] == 'sub' for s in seen)
    written.append(write_record(
        'live-output-style', home, command=prompt, invocation=run['argv'],
        expected='the step-digest body in the system message of every main-agent and subagent request',
        observed=seen, verdict='pass' if ok else 'fail', evidence={**stub, **logs}, mode=mode))

    # Several plugin roots: neither variable in a model-run shell command.
    result = stub_model.tool_result(log, stub_model.call_id('chat', 'main', len(probe_skills)))
    text = result[0] if result else ''
    ok = 'root=[unset] data=[unset]' in text
    written.append(write_record(
        'live-plugin-vars-several-roots', home, command=SHELL_VARS, invocation=run['argv'],
        expected='root=[unset] data=[unset]', observed=text.strip()[:400], verdict='pass' if ok else 'fail',
        evidence={**stub, **logs}, mode=mode, plugin_roots=len(home.roots)))
    return written, {'home': home, 'before': before, 'after': after}


# ---- the fixture home


def fixture() -> list[Path]:
    sub = f'{stub_model.token("sub")} Review this.'
    script = {
        'main': [
            {'tool': 'shell', 'args': {'command': 'sleep 8; echo waited'}},
            {'tool': 'shell', 'args': {'command': SHELL_VARS}},
            {'tool': 'fixture-file_file_echo', 'args': {'text': 'file'}},
            {'tool': 'fixture-inline_inline_echo', 'args': {'text': 'inline'}},
            {'tool': 'subagent', 'args': {'agent': 'fixture-reviewer', 'description': 'toolframe probe', 'prompt': sub}},
            {'text': 'done'},
        ],
        'sub': [{'text': 'reviewed'}],
    }
    home = open_home('fixture', [('content-fixture', FIXTURE)], script, set())
    root = home.roots[0]
    mcp_log = home.evidence / 'mcp-servers.jsonl'
    for manifest in (root / '.mcp.json', root / '.claude-plugin' / 'plugin.json'):
        data = json.loads(manifest.read_text(encoding='utf-8'))
        servers = data['mcpServers']
        for server in servers.values():
            server['env']['FIXTURE_MCP_LOG'] = str(mcp_log)
        manifest.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    before = snapshot(config_folders(home))
    prompt = f'{stub_model.token("main")} Run the scripted tool calls.'
    run = run_cli(home, 'run', homes.run_args('opencode', prompt))
    after = snapshot(config_folders(home))
    log = finish(home)
    mode = code_mode(log)
    stub = evidence_of(home, 'stub.jsonl')
    logs = evidence_of(home, 'bridge-log.jsonl', 'opencode.jsonc', 'scratch-list.toml', 'run-stdout.txt')
    written = []
    data_folder = home.data / 'plugins' / 'content-fixture'

    # One plugin root: both variables in a model-run shell command.
    result = stub_model.tool_result(log, stub_model.call_id('chat', 'main', 1))
    text = result[0] if result else ''
    want = f'root=[{slashed(root)}] data=[{slashed(data_folder)}]'
    written.append(write_record(
        'live-plugin-vars-one-root', home, command=SHELL_VARS, invocation=run['argv'], expected=want,
        observed=text.strip()[:400], verdict='pass' if want in text else 'fail', evidence={**stub, **logs},
        mode=mode, plugin_roots=1))

    # The fixture's agent offered as a subagent with its mapped tools.
    main = agent_requests(log, 'main')
    subs = agent_requests(log, 'sub')
    description = tool_description(main[0], 'subagent') if main else ''
    offered = tool_names(subs[0]) if subs else []
    observed = {'listed_in_subagent_tool': 'fixture-reviewer:' in description, 'subagent_tools': offered,
                'system_starts_with_body': bool(subs) and 'FIXTURE-REVIEWER-MARKER' in system_text(subs[0]),
                'root_expanded_in_system': bool(subs) and f'The plugin root is {slashed(root)}.' in system_text(subs[0]),
                'temperature': subs[0].get('temperature') if subs else None}
    ok = (observed['listed_in_subagent_tool'] and {'read', 'grep', 'shell'} <= set(offered)
          and set(offered) <= {'read', 'grep', 'shell', 'skill'} and observed['system_starts_with_body']
          and observed['root_expanded_in_system'] and observed['temperature'] == 0.42)
    written.append(write_record(
        'live-agent', home, command=prompt, invocation=run['argv'],
        expected={'subagent_tools': ['grep', 'read', 'shell', 'skill (kept by opencode)'], 'temperature': 0.42},
        observed=observed, verdict='pass' if ok else 'fail', evidence={**stub, **logs}, mode=mode))

    # Both MCP servers' tools offered as <server>_<tool>, their root expanded.
    names = sorted({name for body in main for name in tool_names(body) if name.startswith('fixture-')})
    results = {name: (stub_model.tool_result(log, stub_model.call_id('chat', 'main', index)) or ('',))[0]
               for index, name in ((2, 'fixture-file_file_echo'), (3, 'fixture-inline_inline_echo'))}
    starts = [json.loads(line) for line in mcp_log.read_text(encoding='utf-8').splitlines()] if mcp_log.is_file() else []
    argvs = [entry['argv'] for entry in starts if entry.get('event') == 'start']
    observed = {'offered': names, 'results': {k: v[:200] for k, v in results.items()},
                'server_argv': argvs, 'plugin_root_env': sorted({str(e.get('plugin_root')) for e in starts
                                                                 if e.get('event') == 'start'})}
    want_paths = slashed(root / 'mcp' / 'server.py')
    ok = (names == ['fixture-file_file_echo', 'fixture-inline_inline_echo']
          and 'FIXTURE-MCP-ECHO:file_echo:file mark=from-mcp-json' in results['fixture-file_file_echo']
          and 'FIXTURE-MCP-ECHO:inline_echo:inline mark=from-plugin-json' in results['fixture-inline_inline_echo']
          and len(argvs) >= 2 and all(same_path(a[0], want_paths) for a in argvs))
    written.append(write_record(
        'live-mcp', home, command=prompt, invocation=run['argv'],
        expected={'offered': ['fixture-file_file_echo', 'fixture-inline_inline_echo'], 'server_script': want_paths},
        observed=observed, verdict='pass' if ok else 'fail',
        evidence={**stub, **logs, **evidence_of(home, 'mcp-servers.jsonl')}, mode=mode))
    return written, {'home': home, 'before': before, 'after': after}


def run_checks(written: list[Path]) -> None:
    homes_seen = []
    for check in (four_plugins, fixture):
        found, seen = check()
        written += found
        homes_seen.append(seen)
    # Nothing written to opencode's configuration folders by either home's sessions.
    first = homes_seen[0]['home']
    changes = {seen['home'].label: sorted(k for k in set(seen['before']) | set(seen['after'])
                                          if seen['before'].get(k) != seen['after'].get(k))
               for seen in homes_seen}
    path = first.evidence / 'config-folders.json'
    path.write_text(json.dumps({seen['home'].label: {'before': seen['before'], 'after': seen['after']}
                                for seen in homes_seen}, indent=2) + '\n', encoding='utf-8')
    log = stub_model.read_log(first.stub.log_path)
    written.append(write_record(
        'live-config-untouched', first, command='the sessions of both homes',
        invocation=first.runs[0]['argv'], expected={label: [] for label in changes}, observed=changes,
        verdict='pass' if not any(changes.values()) else 'fail', evidence={'config_folders': rel(path)},
        mode=code_mode(log)))


def main() -> int:
    RECORDS.mkdir(parents=True, exist_ok=True)
    RUN.mkdir(parents=True, exist_ok=True)
    owner_before = read_owner_folders()
    written: list[Path] = []
    error = None
    sampler = ShmSampler()
    try:
        with sampler:
            run_checks(written)
    except BaseException as caught:  # the owner's folders are read after a failed run too
        error = caught
    finally:
        owner_after = read_owner_folders()
        failing, recorded = owner_folder_differences(owner_before, owner_after, sampler.seen)
        report = {'failing': failing, 'recorded': recorded, 'records': [rel(p) for p in written],
                  'error': None if error is None else repr(error)}
        (RUN / 'owner-folders.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
        print(json.dumps({'owner_folders_failing': failing, 'owner_folders_recorded': recorded}))
    if error is not None:
        raise error
    for path in written:
        verdict = json.loads(path.read_text(encoding='utf-8'))['verdict']
        print(f'{rel(path)}: {verdict}')
    return 1 if failing else 0


if __name__ == '__main__':
    sys.exit(main())
