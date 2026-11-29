"""Run the content probes: `python probes/content/run.py [--only <probe id> ...]`.

Six questions about opencode 2.2.5 and a plugin package that carries skills, commands and agents, each answered by
sessions in test homes against the local stub model, and each written as one record under
`TOOLFRAME_RECORDS/<task>/`:

- `p2-listing`: whether opencode lists the package's content by itself, or needs the entry or a config entry;
- `p2-double-load`: whether a skill loads twice when it also sits under a `.claude/skills` root of the test home
  (the one probe that leaves OPENCODE_DISABLE_CLAUDE_CODE_SKILLS out, so it also reads the real user's skill
  folders, read only, and records the names that reached the session);
- `p2-git-install`: install by a Git `::path:` specifier pinned to a commit of a local bare repository, through a
  `file://` URL;
- `p2-local-install`: install by a local-path config entry;
- `p2-update-check`: what `plugin check` and `plugin update` report;
- `p2-resources`: how a skill reaches its scripts and resources, for the skill folders of the pinned clone that use
  the plugin folder variable.

The test plugin package (`package/`) is copied into each session's folder; its entry reports what opencode lists
into a folder named by TOOLFRAME_PROBE_OUT. Exits 0 when no record failed, 1 when one failed, 2 on a setup error.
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
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from probes import homes, record, shims, stub_model  # noqa: E402
from probes.content import analysis  # noqa: E402
from probes.homes import sessions  # noqa: E402

HERE = Path(__file__).resolve().parent
PACKAGE = HERE / 'package'
PACKAGE_ID = 'toolframe-probe-content'
SKILL, COMMAND, AGENT = 'probe-skill', 'probe-command', 'probe-agent'
SUBFOLDER = 'content-package'
SECOND_FILE = 'second.txt'
COMMAND_TEXT = 'probe-command-template'
AGENT_TEXT = 'probe-agent-prompt'
IDENTITY = ('toolframe probe', 'probe@example.invalid')
CLI_TIMEOUT_S = 240
SERVER_WAIT_S = 60
LOAD_WAIT_S = 40
SERVER_USER = 'opencode'
PROBES = ('p2-listing', 'p2-double-load', 'p2-git-install', 'p2-local-install', 'p2-update-check', 'p2-resources')
METHODS = {
    'p2-listing': 'probe_listing',
    'p2-double-load': 'probe_double_load',
    'p2-git-install': 'probe_git_install',
    'p2-local-install': 'probe_local_install',
    'p2-update-check': 'probe_update_check',
    'p2-resources': 'probe_resources',
}
# Words with which a message says that a `file:` URL was refused, rather than that an install failed for another cause.
REFUSAL_WORDS = ('refus', 'not allowed', 'unsupported', 'disallow', 'not permitted', 'blocked', 'denied', 'disabled')


# ---- the local bare repository the Git install probe installs from


@dataclass
class Repo:
    """A repository of the test package in a subfolder, and its bare clone, which is what a specifier names."""

    work: Path
    bare: Path
    sha: str
    config: Path

    def specifier(self, ref: str | None = None) -> str:
        return analysis.git_specifier(self.bare, ref or self.sha, SUBFOLDER)


def _git(args: list[str], cwd: Path, config: Path) -> str:
    env = {**os.environ, 'GIT_CONFIG_GLOBAL': str(config), 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_TERMINAL_PROMPT': '0'}
    command = ['git', '-c', f'user.name={IDENTITY[0]}', '-c', f'user.email={IDENTITY[1]}',
               '-c', 'commit.gpgsign=false', '-c', 'core.autocrlf=false', *args]
    done = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def make_repo(base: Path, package: Path = PACKAGE) -> Repo:
    """A repository under `base` whose one commit holds `package` in the subfolder `SUBFOLDER`, and a bare clone of
    it. Nothing is pushed anywhere: the clone is made with `git clone --bare` and has no remote."""
    base = Path(base)
    base.mkdir(parents=True)
    config = base / 'gitconfig'
    config.write_bytes(b'')
    work = base / 'work'
    work.mkdir()
    _git(['init', '-q', '-b', 'main'], work, config)
    shutil.copytree(package, work / SUBFOLDER, ignore=shutil.ignore_patterns('__pycache__'))
    _git(['add', '-A'], work, config)
    _git(['commit', '-q', '-m', 'test plugin package'], work, config)
    sha = _git(['rev-parse', 'HEAD'], work, config)
    bare = base / 'bare.git'
    _git(['clone', '-q', '--bare', str(work), str(bare)], base, config)
    # The clone remembers the working repository as its origin; the bare repository needs no remote.
    _git(['remote', 'remove', 'origin'], bare, config)
    return Repo(work=work, bare=bare, sha=sha, config=config)


def add_commit(repo: Repo) -> str:
    """A second commit in the working repository, brought into the bare one by a fetch from its path; its sha."""
    (repo.work / SUBFOLDER / SECOND_FILE).write_text('second commit\n', encoding='utf-8')
    _git(['add', '-A'], repo.work, repo.config)
    _git(['commit', '-q', '-m', 'second commit'], repo.work, repo.config)
    sha = _git(['rev-parse', 'HEAD'], repo.work, repo.config)
    _git(['fetch', '-q', str(repo.work), 'main:main'], repo.bare, repo.config)
    return sha


# ---- evidence, verdicts and small rules


def merge_evidence(parts: Iterable[Mapping[str, object]]) -> dict[str, object]:
    """Evidence dicts merged: a kind with one path keeps it as a string, with several a list (in order, each once)."""
    paths: dict[str, list[str]] = {}
    for part in parts:
        for kind, value in part.items():
            for item in value if isinstance(value, list) else [value]:
                if item not in paths.setdefault(kind, []):
                    paths[kind].append(item)
    return {kind: items[0] if len(items) == 1 else items for kind, items in paths.items()}


def verdict_of(problems: list[str], inconclusive: str | None = None) -> tuple[str, list[str]]:
    """`fail` when a problem was found, `pass` when none was, `inconclusive` when the probe says it could not decide."""
    if inconclusive:
        return 'inconclusive', problems
    return ('fail' if problems else 'pass'), problems


def session_problems(name: str, *, exit_code: int | None, foreign: list[str], db: Mapping) -> list[str]:
    """What is wrong with one session: the harness failed or timed out, a request went to another host, or the real
    opencode database was written."""
    problems = []
    if exit_code is None:
        problems.append(f'{name}: the harness timed out')
    elif exit_code != 0:
        problems.append(f'{name}: the harness exited {exit_code}')
    if foreign:
        problems.append(f'{name}: a request went to another host: {foreign}')
    if db.get('written'):
        problems.append(f'{name}: the real opencode database was written: {db["written"]}')
    return problems


def double_load_evidence(kept: Mapping[str, str], control: str = 'claude-root-only') -> dict[str, object]:
    """What the double-load record cites of the skill lists kept per condition: the control's (the one that shows
    the test skill under the test home's `.claude/skills` root) as `skill_list`, the others, in the order given, as
    `skill_list_conditions`."""
    cited: dict[str, object] = {}
    if control in kept:
        cited['skill_list'] = kept[control]
    others = [path for name, path in kept.items() if name != control]
    if others:
        cited['skill_list_conditions'] = others
    return cited


def update_answer(result: Mapping[str, object]) -> dict[str, object]:
    """What a plugin command step of the update probe answered: the states `plugin check` printed, the versions
    `plugin list` printed, the other output as text, and the installed copies of the package before and after the
    update."""
    answer: dict[str, object] = {'installed_copies': result['installed']}
    for key, value in result['steps'].items():
        if isinstance(value, dict) and 'exit' in value:
            if key.startswith('check'):
                answer[key] = [row['state'] for row in value['check']]
            elif key.startswith('list'):
                answer[key] = [row['version'] for row in value['list']]
            else:
                answer[key] = value.get('output')
    return answer


def real_skill_roots(user_home: Path) -> list[str]:
    """The real user's skill roots that opencode scans, with forward slashes."""
    home = Path(user_home)
    return [
        (home / '.claude' / 'skills').as_posix(),
        (home / '.config' / 'opencode' / 'skills').as_posix(),
        (home / '.agents' / 'skills').as_posix(),
    ]


def snapshot_skill_roots(roots: Iterable[str]) -> dict[str, tuple[int, int]]:
    """Size and modification time of every SKILL.md under the roots: a read, never a write."""
    found: dict[str, tuple[int, int]] = {}
    for root in roots:
        if not Path(root).is_dir():
            continue
        for path in sorted(Path(root).rglob('SKILL.md')):
            try:
                stat = path.stat()
            except OSError:
                continue
            found[path.as_posix()] = (stat.st_size, stat.st_mtime_ns)
    return found


def snapshot_changes(before: Mapping, after: Mapping) -> list[str]:
    """The files whose size or time differ between two snapshots, or that appear in only one."""
    return sorted(name for name in set(before) | set(after) if before.get(name) != after.get(name))


def run_argv(text: str, agent: str | None = None) -> list[str]:
    """The `opencode run` command after the binary, with the permission setting; `--agent` goes before the prompt."""
    argv = homes.run_args('opencode', text)
    if agent:
        argv[-1:] = ['--agent', agent, text]
    return argv


def url_refused(text: str) -> bool:
    """Whether a message says a `file:` URL was refused: it names `file:` and a word of refusal."""
    lower = (text or '').lower()
    return 'file:' in lower and any(word in lower for word in REFUSAL_WORDS)


def install_outcome(*, exit_code: int | None, loaded: bool, text: str) -> str:
    """`installed` when the install exited 0 and the entry loaded, `refused` when opencode refused the URL, else `failed`."""
    if exit_code == 0 and loaded:
        return 'installed'
    if url_refused(text):
        return 'refused'
    return 'failed'


def evidence_env(env: Mapping[str, str]) -> dict[str, str]:
    """A session's environment as kept for evidence: the server password, which a probe makes for its run, hidden."""
    return {name: ('<server-password>' if name == 'OPENCODE_SERVER_PASSWORD' else value) for name, value in env.items()}


# ---- sessions


@dataclass
class Out:
    """One opencode process a probe ran: its command line, its exit and its two output files."""

    label: str
    argv: list[str]
    code: int | None
    seconds: float
    stdout: Path
    stderr: Path
    may_fail: bool = False

    @property
    def invocation(self) -> str:
        return homes.command_line(self.argv)

    @property
    def text(self) -> str:
        return ''.join(p.read_text(encoding='utf-8', errors='replace') for p in (self.stdout, self.stderr) if p.is_file())

    @property
    def out_text(self) -> str:
        return self.stdout.read_text(encoding='utf-8', errors='replace') if self.stdout.is_file() else ''


@dataclass
class Sess:
    """One test home with the stub and the environment of its processes."""

    sid: str
    folder: Path
    evidence: Path
    home: homes.TestHome
    workdir: Path
    pkg: Path
    stub: stub_model.StubServer
    env: dict[str, str]
    report: Path
    config: dict
    outs: list[Out] = field(default_factory=list)
    reports: dict[str, Path] = field(default_factory=dict)
    log: list[dict] = field(default_factory=list)

    @property
    def config_path(self) -> Path:
        return self.home.opencode_config / 'opencode.jsonc'


class Server:
    """`opencode serve` in a session's test home, reached over HTTP with a password made for the run.

    `load` makes the server load its location: a session and a prompt through the API. Plugin commands (`plugin list`,
    `plugin check`, `plugin update`) see the plugins of a server that has loaded one, so they run with `--server`.
    """

    def __init__(self, content: Content, sess: Sess, label: str = 'serve') -> None:
        self.content, self.sess, self.label = content, sess, label
        self.requests: list[dict] = []
        self.ready = False

    def __enter__(self) -> Server:
        sess = self.sess
        self.password = secrets.token_urlsafe(24)
        sess.env['OPENCODE_SERVER_PASSWORD'] = self.password
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        self.base = f'http://127.0.0.1:{port}'
        token = base64.b64encode(f'{SERVER_USER}:{self.password}'.encode('ascii')).decode('ascii')
        self.auth = f'Basic {token}'
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.argv = [str(self.content.settings.opencode_bin), 'serve', '--hostname', '127.0.0.1', '--port', str(port)]
        self.stdout = sess.evidence / f'{self.label}-stdout.txt'
        self.stderr = sess.evidence / f'{self.label}-stderr.txt'
        self._files = (open(self.stdout, 'wb'), open(self.stderr, 'wb'))
        self.proc = subprocess.Popen(self.argv, stdin=subprocess.DEVNULL, stdout=self._files[0], stderr=self._files[1],
                                     env=dict(sess.env), cwd=str(sess.workdir))
        deadline = time.monotonic() + SERVER_WAIT_S
        while time.monotonic() < deadline and self.proc.poll() is None:
            status, _ = self.api('GET', '/api/session', record_request=False)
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
        for handle in self._files:
            handle.close()
        (self.sess.evidence / f'{self.label}-requests.json').write_text(
            json.dumps(self.requests, indent=2) + '\n', encoding='utf-8')

    def api(self, method: str, path: str, body: dict | None = None, *, record_request: bool = True) -> tuple[int | None, str]:
        data = json.dumps(body).encode('utf-8') if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={'Authorization': self.auth, 'Content-Type': 'application/json'})
        try:
            with self.opener.open(request, timeout=30) as reply:
                status, text = reply.status, reply.read().decode('utf-8', 'replace')
        except urllib.error.HTTPError as error:
            status, text = error.code, error.read().decode('utf-8', 'replace')
        except OSError as error:
            status, text = None, str(error)
        if record_request:
            self.requests.append({'method': method, 'path': path, 'body': body, 'status': status, 'reply': text[:2000]})
        return status, text

    def load(self, text: str = 'go') -> str | None:
        """Make the server load its location: a session and a prompt; returns the session id, None when it failed."""
        status, reply = self.api('POST', '/api/session', {})
        if status != 200:
            return None
        sid = (json.loads(reply).get('data') or {}).get('id')
        since = self.main_requests()
        prompt = f'{stub_model.token("main")} {text}'
        status, _ = self.api('POST', f'/api/session/{sid}/prompt', {'text': prompt})
        if status != 200:
            return None
        self.wait_for_request(since)
        return sid

    def main_requests(self) -> int:
        """How many model requests of the conversation `main` that offered tools the stub has logged."""
        log = stub_model.read_log(self.sess.stub.log_path)
        return sum(1 for e in stub_model.model_requests(log)
                   if stub_model.conversation_of(e['body']) == 'main' and e['body'].get('tools'))

    def wait_for_request(self, since: int) -> bool:
        """Wait until the stub has logged a model request of `main` beyond the `since` it had, then a moment more."""
        deadline = time.monotonic() + LOAD_WAIT_S
        while time.monotonic() < deadline:
            if self.main_requests() > since:
                time.sleep(1.0)
                return True
            time.sleep(0.5)
        return False

    def command(self, sid: str, name: str, text: str) -> int | None:
        """Run the command `name` in the session through the API; the HTTP status, 204 when it was accepted."""
        since = self.main_requests()
        status, _ = self.api('POST', f'/api/session/{sid}/command',
                             {'name': name, 'text': f'{stub_model.token("main")} {text}'})
        self.wait_for_request(since)
        return status

    def cli(self, label: str, args: list[str]) -> Out:
        """An opencode command that talks to this server: `args` and `--server <url>`."""
        return self.content.run_cli(self.sess, label, [*args, '--server', self.base])


# ---- the run


class Content:
    def __init__(self, only: list[str] | None = None) -> None:
        self.settings = homes.settings()
        self.only = list(only) if only else list(PROBES)
        self.task = homes.task_of(self.settings.probe_root)
        self.prefix = homes.probe_prefix(self.task)
        self.out = self.settings.records / self.task
        self.run_dir = self.settings.probe_root / homes.new_id('content')
        self.sha, self.dirty = sessions.toolframe_sha()
        self.craft = sessions.craft_sha(self.settings)
        self.verdicts: list[str] = []
        self.invalid = 0
        self._version: str | None = None

    # -- helpers

    def rel(self, path: Path) -> str:
        return sessions.rel(self.settings, path)

    @property
    def version(self) -> str:
        if self._version is None:
            log = self.out / 'sessions' / self.run_dir.name / 'version-stub.jsonl'
            log.parent.mkdir(parents=True, exist_ok=True)
            found, _ = homes.read_version(self.settings.opencode_bin, self.run_dir / 'version', 'opencode',
                                          log_path=log, keep=True)
            if found != record.PINNED['opencode']:
                raise homes.SetupError(f'opencode printed version {found!r}, not {record.PINNED["opencode"]}')
            self._version = found
        return self._version

    def open(
        self,
        label: str,
        *,
        steps: list[dict] | None = None,
        register: Iterable[str] = (),
        plugin_root: Path | None = None,
        skills_switch_off: bool = True,
        package: bool = True,
        plugins: list | None = None,
        prepare: Callable[[Sess, dict], None] | None = None,
    ) -> Sess:
        """A test home with the stub and its environment. `plugins` is the config's plugin list (by default the
        package's own folder when `package` is set); `prepare(sess, config)` lays out whatever else the condition
        needs and may change the config before it is written."""
        sid = homes.new_id(label)
        folder = self.run_dir / sid
        evidence = self.out / 'sessions' / sid
        evidence.mkdir(parents=True)
        home = homes.TestHome(folder / 'home').create()
        workdir = folder / 'work'
        workdir.mkdir(parents=True)
        (workdir / 'uv.lock').write_bytes(b'')
        pkg = folder / 'pkg'
        if package:
            shutil.copytree(PACKAGE, pkg, ignore=shutil.ignore_patterns('__pycache__'))
        shim = shims.install(folder / 'shim')
        script = {'main': [*(steps or []), {'text': 'done'}]}
        stub = stub_model.StubServer(evidence / 'stub.jsonl', script).start()
        try:
            uv = homes.copy_uv(self.run_dir / 'uv-bin')
            path = homes.harness_path(shim, powershell=False, uv=uv)
            # The entry writes into the session's own folder under the probe root; `collect` copies it into the
            # evidence folder under the records afterwards.
            report = folder / 'report'
            extra = {'TOOLFRAME_PROBE_OUT': report.as_posix()}
            if register:
                extra['TOOLFRAME_PROBE_REGISTER'] = ','.join(register)
            if plugin_root:
                extra['TOOLFRAME_PROBE_PLUGIN_ROOT'] = Path(plugin_root).as_posix()
            env = homes.harness_env(home, harness='opencode', stub_url=stub.url, path=path, extra=extra)
            if not skills_switch_off:
                # The one probe that needs a `.claude/skills` root read: the switch removes every `.claude` root.
                env.pop('OPENCODE_DISABLE_CLAUDE_CODE_SKILLS')
            config = homes.opencode_config(stub.url)
            chosen = plugins if plugins is not None else ([pkg.as_posix()] if package else [])
            if chosen:
                config['plugins'] = chosen
            sess = Sess(sid=sid, folder=folder, evidence=evidence, home=home, workdir=workdir, pkg=pkg, stub=stub,
                        env=env, report=report, config=config)
            (evidence / 'script.json').write_text(json.dumps(script, indent=2) + '\n', encoding='utf-8')
            if prepare:
                prepare(sess, config)
            sess.config_path.write_text(json.dumps(config, indent=2) + '\n', encoding='utf-8')
        except BaseException:
            stub.stop()
            raise
        return sess

    def run_cli(self, sess: Sess, label: str, args: list[str], timeout: float = CLI_TIMEOUT_S,
                may_fail: bool = False) -> Out:
        """Run the opencode copy with `args` in the session's home; the output goes to the evidence folder. A command
        that `may_fail` is one whose failure is itself what the probe observes."""
        out, err = sess.evidence / f'{label}-stdout.txt', sess.evidence / f'{label}-stderr.txt'
        argv = [str(self.settings.opencode_bin), *args]
        code, seconds = homes.run_process(argv, env=sess.env, cwd=sess.workdir, stdout=out, stderr=err, timeout=timeout)
        done = Out(label=label, argv=argv, code=code, seconds=seconds, stdout=out, stderr=err, may_fail=may_fail)
        sess.outs.append(done)
        self.collect(sess, label)
        return done

    def prompt(self, sess: Sess, label: str, text: str = 'Run it.', agent: str | None = None,
               may_fail: bool = False) -> Out:
        """`opencode run` with the permission setting, one prompt that names the stub's conversation `main`."""
        return self.run_cli(sess, label, run_argv(f'{stub_model.token("main")} {text}', agent), may_fail=may_fail)

    def collect(self, sess: Sess, label: str) -> Path | None:
        """Keep a copy of what the entry reported so far, under the label of the command that made it."""
        if not sess.report.is_dir():
            return None
        target = sess.evidence / f'{label}-report'
        shutil.copytree(sess.report, target, dirs_exist_ok=True)
        sess.reports[label] = target
        return target

    def finish(self, sess: Sess) -> list[dict]:
        sess.stub.stop()
        stub_model.ensure_log(sess.stub.log_path)
        sess.log = stub_model.read_log(sess.stub.log_path)
        return sess.log

    def session_evidence(self, sess: Sess) -> dict[str, object]:
        """What a record of this session cites: its stub log, its environment, its script, every non-empty output of
        the processes it ran and the copies of what the entry reported."""
        env_path = sess.evidence / 'env.json'
        env_path.write_text(json.dumps(evidence_env(sess.env), indent=2, sort_keys=True) + '\n', encoding='utf-8')
        found: dict[str, object] = {'stub_log': self.rel(sess.stub.log_path), 'environment': self.rel(env_path)}
        script = sess.evidence / 'script.json'
        if sessions.nonempty(script):
            found['stub_script'] = self.rel(script)
        for out in sess.outs:
            for kind, path in ((f'{out.label}_stdout', out.stdout), (f'{out.label}_stderr', out.stderr)):
                if sessions.nonempty(path):
                    found[kind] = self.rel(path)
        for extra in sorted(sess.evidence.glob('*-server-*')) + sorted(sess.evidence.glob('*-requests.json')):
            if sessions.nonempty(extra):
                found[extra.stem] = self.rel(extra)
        for label, folder in sess.reports.items():
            for path in sorted(folder.glob('*.json')):
                if sessions.nonempty(path):
                    found[f'{label}_{path.stem}'] = self.rel(path)
        return found

    def listing_of(self, sess: Sess, label: str) -> tuple[dict | None, str | None]:
        """The listing the entry made while the command `label` ran: the one made when a model request was built, or
        else the one made during setup."""
        folder = sess.reports.get(label)
        if folder is None:
            return None, None
        for when in ('context', 'setup'):
            listing = analysis.read_listing(folder, when)
            if listing is not None:
                return listing, when
        return None, None

    def setup_note(self, sess: Sess, label: str) -> dict | None:
        folder = sess.reports.get(label)
        try:
            return json.loads((folder / 'setup.json').read_text(encoding='utf-8')) if folder else None
        except (OSError, ValueError):
            return None

    def tool_text(self, sess: Sess, index: int) -> tuple[str, bool] | None:
        found = stub_model.tool_result(sess.log, stub_model.call_id('chat', 'main', index))
        return (found[0], found[1]) if found else None

    # -- records

    def base(self, probe_id: str, command: str, invocation: str, setting: str) -> dict:
        return {
            'harness': 'opencode', 'harness_version': self.version, 'binary_path': homes.binary_text('opencode'),
            'probe_id': probe_id, 'rep_id': 1, 'command': command, 'permission_setting': setting,
            'invocation': invocation, 'resolved_pip_path': record.NA, 'toolframe_sha': self.sha,
            'craft_collection_sha': self.craft, 'stub_version': stub_model.STUB_VERSION,
        }

    def emit(self, probe_id: str, *, command: str, invocation: str, session_driven: bool, expected, observed,
             verdict: str, evidence: Mapping, extra: Mapping, problems: list[str]) -> None:
        setting = record.permission_setting('opencode') if session_driven else record.NA
        data = self.base(probe_id, command, invocation, setting)
        extra = {'toolframe_dirty': self.dirty, **extra}
        if verdict == 'fail':
            cited = [v for value in evidence.values() for v in (value if isinstance(value, list) else [value])]
            extra['cause'] = f'{"; ".join(problems)} (stub log {cited[0] if cited else "none"})'
        data.update(expected=expected, observed=observed, verdict=verdict, evidence_paths=dict(evidence))
        rec = record.Record(**data, extra=extra)
        path = record.write(rec, self.out)
        self.verdicts.append(verdict)
        found = record.validate(rec.to_dict(), records_root=self.settings.records, pinned_head=self.craft)
        if found:
            self.invalid += 1
        print(f'{path.name}: {verdict}' + (f' (INVALID: {"; ".join(found)})' if found else ''), flush=True)

    def group_check(self, sessions_: list[Sess], before: Mapping) -> tuple[dict, list[str]]:
        """The problems of a group of sessions and the check of the real opencode database after them."""
        db = homes.db_check(before, homes.real_opencode_db())
        problems: list[str] = []
        for sess in sessions_:
            for out in sess.outs:
                if not out.may_fail:
                    problems += session_problems(f'{sess.sid} {out.label}', exit_code=out.code, foreign=[], db={})
            problems += session_problems(sess.sid, exit_code=0, foreign=stub_model.foreign_hosts(sess.log), db={})
        problems += session_problems('group', exit_code=0, foreign=[], db=db)
        return db, problems

    # -- p2-listing

    def probe_listing(self) -> None:
        steps = [{'tool': 'skill', 'args': {'id': SKILL}}]
        before = homes.real_opencode_db()

        def copy_content(sess: Sess, config: dict, root: Path) -> None:
            for kind in ('skills', 'commands', 'agents'):
                shutil.copytree(sess.pkg / kind, root / kind)

        conditions = [
            ('package-only', {}, None),
            ('skills-config', {}, lambda s, c: c.__setitem__('skills', [(s.pkg / 'skills').as_posix()])),
            ('entry-registers', {'register': ['skills', 'commands', 'agents']}, None),
            ('config-directory', {}, lambda s, c: copy_content(s, c, s.home.opencode_config)),
            ('project-opencode-folder', {}, lambda s, c: copy_content(s, c, s.workdir / '.opencode')),
        ]
        results, flags, sesss, problems = [], {}, [], []
        for name, options, prepare in conditions:
            sess = self.open(f'listing-{name}', steps=steps, register=options.get('register', ()), prepare=prepare)
            sesss.append(sess)
            out = self.prompt(sess, 'run')
            if name in ('entry-registers', 'config-directory'):
                self.prompt(sess, 'agent-run', agent=AGENT)
                with Server(self, sess, 'serve') as server:
                    sid = server.load() if server.ready else None
                    command_status = server.command(sid, COMMAND, 'hello') if sid else None
            else:
                command_status = None
            self.finish(sess)
            listing, when = self.listing_of(sess, 'run')
            seen = {
                'skills': bool(analysis.entries(listing, 'skills', SKILL)),
                'commands': bool(analysis.entries(listing, 'commands', COMMAND)),
                'agents': bool(analysis.entries(listing, 'agents', AGENT)),
            }
            flags[name] = seen
            first = self.tool_text(sess, 0)
            offered = analysis.offered_skill_ids(sess.log, 'main')
            result = {
                'condition': name, 'exit': out.code, 'listing_made_at': when, 'listed': seen,
                'skill_paths': [analysis.norm_path(str(e.get('path', ''))) for e in analysis.entries(listing, 'skills', SKILL)],
                'skill_in_prompt_list': SKILL in offered,
                'subagent_in_tool_description': AGENT in analysis.offered_subagents(sess.log, 'main'),
                'skill_tool_result': analysis.parse_skill_result(first[0]) if first else None,
                'plugin_listed': bool(analysis.entries(listing, 'plugins', PACKAGE_ID)),
            }
            if name in ('entry-registers', 'config-directory'):
                result['agent_used'] = {'prompt_in_system_message': analysis.any_system_holds(sess.log, 'main', AGENT_TEXT)}
                result['command_used'] = {
                    'api_status': command_status,
                    'template_reached_model': analysis.log_holds(sess.log, 'main', COMMAND_TEXT),
                }
            if listing is None:
                problems.append(f'{name}: the entry wrote no listing')
            if seen['skills'] and not result['skill_in_prompt_list']:
                problems.append(f'{name}: the skill is in the listing and not in the prompt\'s skill list')
            results.append(result)
        db, more = self.group_check(sesss, before)
        problems += more
        by = analysis.listed_by(flags)
        alone = analysis.lists_by_itself(flags)
        verdict, problems = verdict_of(problems)
        evidence = merge_evidence(self.session_evidence(s) for s in sesss)
        first_run = sesss[0].outs[0]
        self.emit(
            'p2-listing', command='n/a', invocation=first_run.invocation, session_driven=True,
            expected={'question': 'does opencode list the package\'s skills, commands and agents by itself, or does it '
                                  'need the entry or a config entry',
                      'prediction': 'content folders of a package are not scanned: each kind is listed only when the '
                                    'entry registers it or a config entry or config directory names it'},
            observed={'conditions': results, 'package_folder_alone_lists': alone, 'listed_by': by,
                      'needs_entry_or_config': not any(alone.values()), 'problems': problems},
            verdict=verdict, evidence=evidence,
            extra={'conditions': [c[0] for c in conditions], 'listed_by': by, 'package_folder_alone_lists': alone,
                   'real_opencode_db': db}, problems=problems,
        )

    # -- p2-double-load

    def probe_double_load(self) -> None:
        """The package's test skill also sits under the test home's `.claude/skills` root, with the switch that
        removes every `.claude` root left out; opencode then also reads the real user's skill folders, read only."""
        steps = [{'tool': 'skill', 'args': {'id': SKILL}}]
        user_home = homes.real_user_home()
        roots = real_skill_roots(user_home)
        snapshot = snapshot_skill_roots(roots)
        before = homes.real_opencode_db()

        def claude_root(sess: Sess, config: dict) -> None:
            base = sess.home.profile / '.claude'
            for kind in ('skills', 'commands', 'agents'):
                shutil.copytree(sess.pkg / kind, base / kind)

        def with_skills_config(sess: Sess, config: dict) -> None:
            claude_root(sess, config)
            config['skills'] = [(sess.pkg / 'skills').as_posix()]

        def with_config_directory(sess: Sess, config: dict) -> None:
            claude_root(sess, config)
            shutil.copytree(sess.pkg / 'skills', sess.home.opencode_config / 'skills')

        conditions = [
            ('claude-root-only', (), claude_root),
            ('claude-root-and-skills-config', (), with_skills_config),
            ('claude-root-and-entry', ('skills',), claude_root),
            ('claude-root-and-config-directory', (), with_config_directory),
        ]
        results, sesss, problems, lists, leaked = [], [], [], {}, set()
        for name, register, prepare in conditions:
            sess = self.open(f'double-{name}', steps=steps, register=register, prepare=prepare, skills_switch_off=False)
            sesss.append(sess)
            out = self.prompt(sess, 'run')
            self.finish(sess)
            listing, when = self.listing_of(sess, 'run')
            offered = analysis.offered_skill_ids(sess.log, 'main')
            loads = analysis.count_loads(listing, offered, SKILL)
            home_root = analysis.norm_path(str(sess.home.profile / '.claude' / 'skills'))
            found_under_root = [p for p in loads['paths'] if analysis.under(p, home_root)]
            leaked_here = analysis.leaked_real_skills(listing, roots)
            leaked.update(leaked_here)
            first = self.tool_text(sess, 0)
            results.append({
                'condition': name, 'exit': out.code, 'listing_made_at': when, 'loads': loads,
                'test_skill_found_under_test_home_claude_root': bool(found_under_root),
                'winning_paths': loads['paths'], 'real_skills_reached': len(leaked_here),
                'claude_root_commands_listed': bool(analysis.entries(listing, 'commands', COMMAND)),
                'claude_root_agents_listed': bool(analysis.entries(listing, 'agents', AGENT)),
                'skill_tool_result': analysis.parse_skill_result(first[0]) if first else None,
            })
            if listing is None:
                problems.append(f'{name}: the entry wrote no listing')
            else:
                kept = sess.evidence / 'skill-list.json'
                kept.write_text(json.dumps(analysis.skill_list(listing, name), indent=2) + '\n', encoding='utf-8')
                lists[name] = self.rel(kept)
        control = results[0]
        if not control['test_skill_found_under_test_home_claude_root']:
            problems.append("claude-root-only: the test skill was not found under the test home's .claude/skills root")
        changed = snapshot_changes(snapshot, snapshot_skill_roots(roots))
        db, more = self.group_check(sesss, before)
        problems += more
        verdict, problems = verdict_of(problems)
        twice = any(r['loads']['twice'] for r in results)
        evidence = merge_evidence(self.session_evidence(s) for s in sesss)
        evidence.update(double_load_evidence(lists))
        self.emit(
            'p2-double-load', command='n/a', invocation=sesss[0].outs[0].invocation, session_driven=True,
            expected={'question': "does a skill load twice when it also sits under the test home's .claude/skills root",
                      'prediction': 'one entry per skill id, whichever sources name it'},
            observed={'conditions': results, 'loads_twice': twice, 'real_skills_reached': len(leaked),
                      'real_skill_files_changed_during_probe': len(changed), 'problems': problems},
            verdict=verdict, evidence=evidence,
            extra={'claude_skills_switch': 'off', 'leaked_real_skills': sorted(leaked), 'loads_twice': twice,
                   'real_skill_roots_read': [r for r in roots if Path(r).is_dir()], 'real_skill_files_changed': changed,
                   'real_opencode_db': db}, problems=problems,
        )

    # -- the installs

    def loaded_facts(self, sess: Sess, label: str) -> dict:
        """What the entry reported of itself and of its plugin entry in the listing made while `label` ran."""
        listing, when = self.listing_of(sess, label)
        note = self.setup_note(sess, label)
        plugin = (analysis.entries(listing, 'plugins', PACKAGE_ID) or [None])[0]
        directory = (note or {}).get('directory')
        return {
            'entry_ran': note is not None, 'listing_made_at': when, 'plugin_source': (plugin or {}).get('source'),
            'plugin_state': (plugin or {}).get('state'), 'installed_in': directory,
            'installed_under_test_home': bool(directory) and analysis.under(directory, str(sess.home.dir)),
            'content_folder_present': bool(directory) and (Path(directory) / 'skills' / SKILL / 'SKILL.md').is_file(),
            'skill_paths': [analysis.norm_path(str(e.get('path', ''))) for e in analysis.entries(listing, 'skills', SKILL)],
            'options_seen_by_entry': (note or {}).get('options'),
        }

    # -- p2-git-install

    def probe_git_install(self) -> None:
        repo = make_repo(self.run_dir / 'git-install')
        spec = repo.specifier()
        problems = [f'specifier: {p}' for p in analysis.specifier_problems(spec)]
        steps = [{'tool': 'skill', 'args': {'id': SKILL}}]
        everything = ('skills', 'commands', 'agents')
        before = homes.real_opencode_db()
        # By `plugin add`, which installs and writes the global configuration, then a session.
        added = self.open('git-plugin-add', steps=steps, register=everything, package=False)
        add_out = self.run_cli(added, 'plugin-add', ['plugin', 'add', spec], may_fail=True)
        written = json.loads(added.config_path.read_text(encoding='utf-8')).get('plugins', [])
        run_out = self.prompt(added, 'run', may_fail=True) if add_out.code == 0 else None
        self.finish(added)
        facts_add = self.loaded_facts(added, 'run') if run_out else {'entry_ran': False}
        outcome_add = install_outcome(exit_code=add_out.code, loaded=facts_add['entry_ran'], text=add_out.text)
        # By a config entry, with no `plugin add`: the install happens when the session starts.
        entry = self.open('git-config-entry', steps=steps, register=everything, package=False, plugins=[spec])
        entry_out = self.prompt(entry, 'run', may_fail=True)
        self.finish(entry)
        facts_entry = self.loaded_facts(entry, 'run')
        outcome_entry = install_outcome(exit_code=entry_out.code, loaded=facts_entry['entry_ran'], text=entry_out.text)
        for name, facts, outcome in (('plugin add', facts_add, outcome_add), ('config entry', facts_entry, outcome_entry)):
            source = facts.get('plugin_source') or {}
            if outcome == 'installed':
                if source.get('type') != 'package' or source.get('version') != repo.sha:
                    problems.append(f'{name}: the plugin entry names source {source}, not the pinned commit')
                if not facts.get('installed_under_test_home'):
                    problems.append(f'{name}: the package was installed outside the test home')
                if not facts.get('content_folder_present'):
                    problems.append(f'{name}: the installed package has no skills folder')
        refused = 'refused' in (outcome_add, outcome_entry) and 'installed' not in (outcome_add, outcome_entry)
        if not refused:
            for name, outcome in (('plugin add', outcome_add), ('config entry', outcome_entry)):
                if outcome != 'installed':
                    problems.append(f'{name}: the install ended {outcome}')
        if add_out.code == 0 and spec not in written:
            problems.append('plugin add: the specifier is not in the configuration it wrote')
        db, more = self.group_check([added, entry], before)
        problems += more
        note = 'opencode refused the file:// URL, so the install question stays inconclusive' if refused else None
        verdict, problems = verdict_of(problems, inconclusive=note)
        evidence = merge_evidence([self.session_evidence(added), self.session_evidence(entry)])
        self.emit(
            'p2-git-install', command=f'opencode plugin add {spec}', invocation=entry_out.invocation, session_driven=True,
            expected={'question': 'does opencode install a package from a commit of a local bare repository through a '
                                  'Git ::path: specifier and a file:// URL, with no request leaving the test home',
                      'prediction': 'the package installs under the test home, its entry loads, its source is the pinned commit'},
            observed={'plugin_add': {'exit': add_out.code, 'outcome': outcome_add,
                                     'configuration_holds_specifier': spec in written, 'output': add_out.text[:1500],
                                     'session': facts_add},
                      'config_entry': {'exit': entry_out.code, 'outcome': outcome_entry, 'session': facts_entry},
                      'commit': repo.sha, 'problems': problems, **({'note': note} if note else {})},
            verdict=verdict, evidence=evidence,
            extra={'install_specifier': spec, 'pinned_commit': repo.sha, 'real_opencode_db': db}, problems=problems,
        )

    # -- p2-local-install

    def probe_local_install(self) -> None:
        steps = [{'tool': 'skill', 'args': {'id': SKILL}}]
        before = homes.real_opencode_db()
        sesss, problems = [], []

        def abs_path(sess: Sess, config: dict) -> None:
            config['plugins'] = [sess.pkg.as_posix()]

        def relative_to_config(sess: Sess, config: dict) -> None:
            shutil.copytree(sess.pkg, sess.home.opencode_config / 'pkg')
            config['plugins'] = ['./pkg']

        def relative_to_work(sess: Sess, config: dict) -> None:
            shutil.copytree(sess.pkg, sess.workdir / 'pkg')
            config['plugins'] = ['./pkg']

        def object_form(sess: Sess, config: dict) -> None:
            config['plugins'] = [{'package': sess.pkg.as_posix(), 'options': {'strict': True}}]

        forms = {}
        for name, prepare in (('absolute-path', abs_path), ('relative-to-config-folder', relative_to_config),
                              ('relative-to-working-folder', relative_to_work), ('object-form-with-options', object_form)):
            sess = self.open(f'local-{name}', steps=steps, register=('skills',), prepare=prepare)
            sesss.append(sess)
            out = self.prompt(sess, 'run', may_fail=name == 'relative-to-working-folder')
            self.finish(sess)
            facts = self.loaded_facts(sess, 'run')
            facts['exit'] = out.code
            forms[name] = facts
        add = self.open('local-plugin-add', package=True, plugins=[])
        sesss.append(add)
        add_out = self.run_cli(add, 'plugin-add', ['plugin', 'add', add.pkg.as_posix()], timeout=120, may_fail=True)
        self.finish(add)
        added_config = json.loads(add.config_path.read_text(encoding='utf-8')).get('plugins', [])
        absolute = forms['absolute-path']
        source = absolute.get('plugin_source') or {}
        if not absolute['entry_ran'] or source.get('type') != 'local':
            problems.append(f'absolute-path: the entry did not load as a local plugin ({source})')
        db, more = self.group_check(sesss, before)
        problems += more
        verdict, problems = verdict_of(problems)
        evidence = merge_evidence(self.session_evidence(s) for s in sesss)
        first = sesss[0].outs[0]
        local_forms = {
            'absolute_path': absolute['entry_ran'],
            'relative_to_config_folder': forms['relative-to-config-folder']['entry_ran'],
            'relative_to_working_folder': forms['relative-to-working-folder']['entry_ran'],
            'object_form_with_options': forms['object-form-with-options']['entry_ran'],
            'options_reach_the_entry': (forms['object-form-with-options'].get('options_seen_by_entry') or {}).get('strict') is True,
            'plugin_add_accepts_a_folder': add_out.code == 0 and bool(added_config),
        }
        self.emit(
            'p2-local-install', command='n/a', invocation=first.invocation, session_driven=True,
            expected={'question': 'does opencode load a package named by a local-path entry of its configuration',
                      'prediction': 'an absolute path loads; `plugin add` takes npm and Git specifiers only'},
            observed={'forms': forms, 'plugin_add_of_a_folder': {'exit': add_out.code, 'output': add_out.text[:800],
                                                                  'configuration_plugins': added_config},
                      'local_forms': local_forms, 'problems': problems},
            verdict=verdict, evidence=evidence, extra={'local_forms': local_forms, 'real_opencode_db': db}, problems=problems,
        )

    # -- p2-update-check

    def update_scenario(self, name: str, plugins: list | None, repo: Repo | None) -> dict:
        """Load the location on a server whose configuration names `plugins` (the test package's own folder when it is
        None) and run the plugin commands against it; with a repository, again after a second commit."""
        sess = self.open(f'update-{name}', package=plugins is None, plugins=plugins)
        steps: dict[str, dict] = {}
        installed: dict[str, list[dict]] = {}
        with Server(self, sess, 'serve') as server:
            sid = server.load() if server.ready else None
            steps['loaded'] = {'server_ready': server.ready, 'session': bool(sid)}

            def cli(label: str, args: list[str]) -> dict:
                done = server.cli(f'info-{label}', args)
                return {'exit': done.code, 'output': done.text.strip()[:800],
                        'list': analysis.parse_plugin_list(done.out_text),
                        'check': analysis.parse_plugin_check(done.out_text)}

            steps['list'] = cli('list', ['plugin', 'list'])
            steps['check'] = cli('check', ['plugin', 'check'])
            if repo is not None:
                steps['second_commit'] = add_commit(repo)
                steps['check_after_commit'] = cli('check-after-commit', ['plugin', 'check'])
            installed['before_update'] = analysis.installed_copies(sess.home.dir, PACKAGE_ID, SECOND_FILE)
            steps['update'] = cli('update', ['plugin', 'update'])
            steps['list_after_update'] = cli('list-after-update', ['plugin', 'list'])
            steps['check_after_update'] = cli('check-after-update', ['plugin', 'check'])
            installed['after_update'] = analysis.installed_copies(sess.home.dir, PACKAGE_ID, SECOND_FILE)
        self.finish(sess)
        return {'sess': sess, 'steps': steps, 'installed': installed}

    def probe_update_check(self) -> None:
        before = homes.real_opencode_db()
        pinned = make_repo(self.run_dir / 'update-pinned')
        branch = make_repo(self.run_dir / 'update-branch')
        runs = {
            'pinned-commit': self.update_scenario('pinned', [pinned.specifier()], pinned),
            'branch': self.update_scenario('branch', [branch.specifier('main')], branch),
            'local-folder': self.update_scenario('local', None, None),
        }
        problems = []
        sesss = [r['sess'] for r in runs.values()]
        for name, result in runs.items():
            loaded = result['steps']['loaded']
            if not loaded['server_ready'] or not loaded['session']:
                problems.append(f'{name}: the server did not load a session')
        for name in ('pinned-commit', 'branch'):
            if not runs[name]['steps']['list']['list']:
                problems.append(f'{name}: plugin list showed no plugin of the loaded location')
        db, more = self.group_check(sesss, before)
        problems += more
        verdict, problems = verdict_of(problems)
        evidence = merge_evidence(self.session_evidence(s) for s in sesss)
        answers = {name: update_answer(result) for name, result in runs.items()}
        first = next(o for r in runs.values() for o in r['sess'].outs if o.label == 'info-check')
        self.emit(
            'p2-update-check', command='opencode plugin check', invocation=first.invocation, session_driven=False,
            expected={'question': 'what do `plugin check` and `plugin update` report for a plugin pinned to a commit, '
                                  'one that follows a branch, and a local folder',
                      'prediction': 'a pinned commit is always current; a branch reports an update after a new commit '
                                    'and `plugin update` brings its file into the installed folder; a local folder '
                                    'is not a package plugin'},
            observed={'answers': answers, 'runs': {n: r['steps'] for n, r in runs.items()},
                      'commits': {'pinned': pinned.sha, 'branch': branch.sha}, 'problems': problems},
            verdict=verdict, evidence=evidence, extra={'answers': answers, 'real_opencode_db': db}, problems=problems,
        )

    # -- p2-resources

    def probe_resources(self) -> None:
        craft = Path(self.settings.craft_collection)
        folders = analysis.skill_folders(craft)
        plugins = sorted({f.split('/')[1] for f in folders})
        resources = self.run_dir / 'resources'
        originals = []
        for plugin in plugins:
            target = resources / 'plugins' / plugin / 'skills'
            shutil.copytree(craft / 'plugins' / plugin / 'skills', target, ignore=shutil.ignore_patterns('__pycache__'))
            originals.append(target)
        collisions = analysis.name_collisions(originals)
        root = resources / 'merged'
        for source in originals:
            for skill in sorted(source.iterdir()):
                if skill.is_dir() and not (root / 'skills' / skill.name).exists():
                    shutil.copytree(skill, root / 'skills' / skill.name)
        ids = [f.rsplit('/', 1)[-1] for f in folders]
        paths: dict[str, list[str]] = {}
        scripts: dict[str, list[str]] = {}
        for skill in ids:
            texts, naming = [], []
            for file in sorted((root / 'skills' / skill).rglob('*')):
                if not file.is_file():
                    continue
                try:
                    text = file.read_text(encoding='utf-8')
                except (OSError, UnicodeDecodeError):
                    continue
                if file.suffix == '.md':
                    texts.append(text)
                elif analysis.VARIABLE in text:
                    naming.append(file.relative_to(root / 'skills' / skill).as_posix())
            paths[skill] = analysis.variable_paths('\n'.join(texts))
            scripts[skill] = naming
        before = homes.real_opencode_db()

        def skills_dir(sess: Sess, config: dict) -> None:
            config['skills'] = [(root / 'skills').as_posix()]

        echo = {'tool': 'shell', 'args': {'command': 'echo "[${CLAUDE_PLUGIN_ROOT}]"'}}
        steps_a = [{'tool': 'skill', 'args': {'id': skill}} for skill in ids] + [echo]
        plain = self.open('resources-no-hook', steps=steps_a, prepare=skills_dir)
        plain_out = self.prompt(plain, 'run')
        self.finish(plain)
        checks = [(skill, path) for skill in ids for path in paths[skill]]
        steps_b = [echo] + [
            {'tool': 'shell', 'args': {'command': f'test -e "{path}" && echo present || echo absent'}} for _, path in checks
        ]
        hooked = self.open('resources-with-hook', steps=steps_b, prepare=skills_dir, plugin_root=root)
        hooked_out = self.prompt(hooked, 'run')
        self.finish(hooked)
        problems = []
        if len(folders) != 8:
            problems.append(f'{len(folders)} skill folders use the plugin folder variable, not 8')
        per_skill = []
        for index, skill in enumerate(ids):
            text = self.tool_text(plain, index)
            parsed = analysis.parse_skill_result(text[0]) if text else {'loaded': False}
            if not parsed.get('loaded'):
                problems.append(f'{skill}: the skill did not load ({parsed})')
            base = parsed.get('base_directory')
            per_skill.append({
                'folder': folders[index], 'id': skill, 'loaded': bool(parsed.get('loaded')),
                'base_directory_is_the_skill_folder': bool(base) and analysis.norm_path(base) == analysis.norm_path(str(root / 'skills' / skill)),
                'files_listed': len(parsed.get('files', [])), 'relative_paths_note': parsed.get('relative_paths_note'),
                'plugin_folder_variable_left_unexpanded': parsed.get('plugin_folder_variable'),
                'scripts_naming_the_variable': scripts[skill], 'paths': [],
            })
        results = {}
        for position, (skill, path) in enumerate(checks, start=1):
            text = self.tool_text(hooked, position)
            shell_said = text[0].strip().splitlines()[0] if text and text[0].strip() else None
            facts = analysis.reach(path, root, skill)
            facts['present_in_shell_with_hook'] = shell_said == 'present'
            facts['shell_said'] = shell_said
            if (shell_said == 'present') != facts['by_plugin_root']:
                problems.append(f'{skill}: the shell and the folder disagree on {path}')
            results.setdefault(skill, []).append(facts)
        for entry in per_skill:
            entry['paths'] = results.get(entry['id'], [])
        no_hook = self.tool_text(plain, len(ids))
        with_hook = self.tool_text(hooked, 0)
        expected_root = Path(root).as_posix()
        variable_without = (no_hook[0].strip() if no_hook else None)
        variable_with = (with_hook[0].strip() if with_hook else None)
        if variable_with != f'[{expected_root}]':
            problems.append(f'with the entry\'s shell hook the variable printed {variable_with!r}, not [{expected_root}]')
        all_paths = [p for entry in per_skill for p in entry['paths']]
        sibling = sum(1 for p in all_paths if not p['in_own_folder'])
        db, more = self.group_check([plain, hooked], before)
        problems += more
        verdict, problems = verdict_of(problems)
        evidence = merge_evidence([self.session_evidence(plain), self.session_evidence(hooked)])
        self.emit(
            'p2-resources', command='n/a', invocation=plain_out.invocation, session_driven=True,
            expected={'question': 'how does a skill reach its scripts and resources in opencode, for the skill folders that '
                                  'use the plugin folder variable',
                      'prediction': 'opencode hands the skill its base directory and leaves the variable unexpanded; the '
                                    'variable is set only by a hook of the entry'},
            observed={'skills': per_skill, 'variable_in_the_shell_without_hook': variable_without,
                      'variable_in_the_shell_with_the_entry_hook': variable_with,
                      'paths_checked': len(all_paths), 'paths_present_by_the_plugin_root': sum(p['by_plugin_root'] for p in all_paths),
                      'paths_into_a_sibling_skill': sibling,
                      'skill_names_in_more_than_one_plugin': collisions, 'plugins_merged': plugins, 'problems': problems},
            verdict=verdict, evidence=evidence,
            extra={'skill_folders': folders, 'merged_root_is_one_package': not collisions, 'real_opencode_db': db},
            problems=problems,
        )

    # -- the run

    def run(self) -> int:
        self.version
        for probe in PROBES:
            if probe in self.only:
                getattr(self, METHODS[probe])()
        return 1 if ('fail' in self.verdicts or self.invalid) else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='Run the content probes of opencode 2.2.5.')
    parser.add_argument('--only', action='append', choices=PROBES, help='one probe (repeatable; default: all six)')
    args = parser.parse_args(argv)
    try:
        return Content(args.only).run()
    except homes.SetupError as error:
        print(f'setup error: {error}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
