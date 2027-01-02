"""Isolated test homes for Claude Code and opencode, the environment every harness process gets, and the session
runner they share.

Paths come from the environment, never from the code: `settings()` reads the `TOOLFRAME_*` variables. Every harness
process, a `--version` call included, gets an environment built from an allow list (`harness_env`): the system names
Windows programs need, PATH built by `harness_path` (the shim folder first, then the folders of git, the shells, the
system and a copy of uv's executables made for the run, none holding a real pip, a harness binary or a Python
launcher), the isolation variables, which put every home, configuration and temporary folder inside the test
home and every proxy at the stub, and UV_PYTHON at `TOOLFRAME_PYTHON`. Nothing else passes: no provider key, no `GIT_` credential, no CLAUDE_ALLOW_PIP.
APPDATA and LOCALAPPDATA are folders of the home (`roaming` and `local`), and HOMEDRIVE joined with HOMEPATH names its
profile folder, so no profile variable carries an owner path. uv keeps finding its interpreters and its cache through
UV_PYTHON_INSTALL_DIR and UV_CACHE_DIR, pinned to the folders uv reports in the real environment before any home
(`uv_folders`, which raises SetupError rather than let them move into the home); with UV_PYTHON these are the only
owner paths a harness environment keeps.

Git Bash prints a path under the user's temporary folder (its `/tmp` mount) as `/tmp/...`, whatever TEMP says, so
the shim folder of a session lies under the records folder (outside every temporary folder) and the test home under
the probe root.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from probes import record

FAKE_TOKEN = 'stub-not-a-key'
NO_PROXY = '127.0.0.1,localhost,::1'
CLAUDE_MODEL = 'claude-sonnet-5-5'
OPENCODE_MODEL = 'stub/stub-model'
OPENCODE_PROVIDER_PACKAGE = '@opencode/ai/providers/openai-compatible'
SESSION_TIMEOUT_S = 300
DLL_INIT_FAILED = 0xC0000142
DLL_INIT_RETRIES = 3
DLL_INIT_PAUSE_S = 5
VERSION_TIMEOUT_S = 60
# The names of the system a Windows program needs, as harness-kit's launcher passes them.
SYSTEM_NAMES = (
    'SYSTEMROOT',
    'WINDIR',
    'SYSTEMDRIVE',
    'COMSPEC',
    'PATHEXT',
    'OS',
    'NUMBER_OF_PROCESSORS',
    'PROCESSOR_ARCHITECTURE',
    'PROCESSOR_IDENTIFIER',
    'PROCESSOR_LEVEL',
    'PROCESSOR_REVISION',
    'PROGRAMDATA',
    'PROGRAMFILES',
    'PROGRAMFILES(X86)',
    'PROGRAMW6432',
    'COMMONPROGRAMFILES',
    'COMMONPROGRAMFILES(X86)',
    'COMMONPROGRAMW6432',
    'ALLUSERSPROFILE',
    'PUBLIC',
    'COMPUTERNAME',
    'USERDOMAIN',
    'USERNAME',
    'APPDATA',
    'LOCALAPPDATA',
)
# Files whose presence on a PATH folder would let a session reach a real pip, a harness other than the pinned
# copy, or a Python (and through it `python -m pip`).
PIP_NAMES = re.compile(r'^pip[0-9.]*(\.exe|\.cmd|\.bat|\.ps1)?$', re.IGNORECASE)
HARNESS_NAMES = re.compile(
    r'^(claude|opencode|goose|codex|gemini|aider|crush|qwen|cursor-agent|amp|cline|kilo)([-_.][^\\/]*)?'
    r'(\.exe|\.cmd|\.bat|\.ps1)?$',
    re.IGNORECASE,
)
PYTHON_NAMES = re.compile(r'^(python[0-9.]*w?|py|pyw)(\.exe|\.cmd|\.bat)?$', re.IGNORECASE)
# uv's executables, copied into a folder of the run, since uv's install folder holds other tools.
UV_EXECUTABLES = ('uv.exe', 'uvx.exe', 'uv', 'uvx')
# The real user's opencode database files, under the profile: a run must leave them as they were.
REAL_OPENCODE_DB = ('opencode.db', 'opencode.db-wal', 'opencode.db-shm')
REAL_OPENCODE_DB_WRITES = ('opencode.db', 'opencode.db-wal')
# opencode switches that keep a test home's requests at the stub and its skills inside the home: without the
# first, opencode fetches its model list from the network; without the second, it reads the real user's
# `.claude/skills` whatever HOME, USERPROFILE and OPENCODE_TEST_HOME say (measured on 2.2.5).
OPENCODE_SWITCHES = {'OPENCODE_DISABLE_MODELS_FETCH': '1', 'OPENCODE_DISABLE_CLAUDE_CODE_SKILLS': '1'}
# The launcher's per-start nonce, which proves the launcher started a session; it grants nothing.
LAUNCH_TOKEN = 'TOOLFRAME_LAUNCH_TOKEN'
SECRET_NAME = re.compile(r'(_KEY$|_TOKEN$|_SECRET$|_PASSWORD$|^GH_|^GITHUB_)', re.IGNORECASE)


class SetupError(Exception):
    """A setting or a machine fact the probes need is missing or wrong."""


@dataclass(frozen=True)
class Settings:
    craft_collection: Path
    probe_root: Path
    records: Path
    claude_bin: Path
    opencode_bin: Path
    python: Path

    def binary(self, harness: str) -> Path:
        return self.claude_bin if harness == 'claude' else self.opencode_bin


VARIABLES = {
    'craft_collection': 'TOOLFRAME_CRAFT_COLLECTION',
    'probe_root': 'TOOLFRAME_PROBE_ROOT',
    'records': 'TOOLFRAME_RECORDS',
    'claude_bin': 'TOOLFRAME_CLAUDE_BIN',
    'opencode_bin': 'TOOLFRAME_OPENCODE_BIN',
    'python': 'TOOLFRAME_PYTHON',
}


def settings(environ: Mapping[str, str] | None = None) -> Settings:
    """The shared environment of the probes; SetupError naming every variable that is unset."""
    environ = os.environ if environ is None else environ
    missing = [name for name in VARIABLES.values() if not environ.get(name)]
    if missing:
        raise SetupError('unset: ' + ', '.join(missing))
    return Settings(**{key: Path(environ[name]) for key, name in VARIABLES.items()})


def binary_text(harness: str, environ: Mapping[str, str] | None = None) -> str:
    """The harness copy's path as `TOOLFRAME_CLAUDE_BIN` or `TOOLFRAME_OPENCODE_BIN` gives it."""
    environ = os.environ if environ is None else environ
    return environ[VARIABLES['claude_bin' if harness == 'claude' else 'opencode_bin']]


def python_text(environ: Mapping[str, str] | None = None) -> str:
    """The interpreter's path as `TOOLFRAME_PYTHON` gives it."""
    environ = os.environ if environ is None else environ
    return environ[VARIABLES['python']]


def task_of(probe_root: Path) -> str:
    """The task id (`pr01`) a probe root names by its last segment."""
    return Path(probe_root).name


def probe_prefix(task: str) -> str:
    """`pr01` gives `p1`, the prefix of the task's probe ids."""
    found = re.fullmatch(r'pr0*(\d+)', task)
    return f'p{found.group(1)}' if found else task


def new_id(label: str) -> str:
    return f'{time.strftime("%Y%m%dT%H%M%S")}-{label}-{uuid.uuid4().hex[:6]}'


# ---- facts of this machine, found at run time


def system_root(environ: Mapping[str, str] | None = None) -> Path:
    environ = os.environ if environ is None else environ
    value = environ.get('SYSTEMROOT') or environ.get('WINDIR')
    if not value:
        raise SetupError('SYSTEMROOT is unset')
    return Path(value)


def _which(name: str, environ: Mapping[str, str] | None = None) -> Path | None:
    found = shutil.which(name, path=(environ or os.environ).get('PATH'))
    return Path(found) if found else None


def has_pip(folder: Path) -> bool:
    try:
        return any(PIP_NAMES.match(entry.name) for entry in Path(folder).iterdir())
    except OSError:
        return False


def forbidden_on_path(folder: Path) -> str | None:
    """What makes `folder` unfit for a session PATH: a pip, a harness binary, a Python launcher or contents that cannot
    be listed; None if nothing."""
    try:
        names = [entry.name for entry in Path(folder).iterdir() if entry.is_file()]
    except FileNotFoundError:
        return None  # an absent folder holds nothing a session could start
    except OSError as exc:
        return f'contents that cannot be listed ({exc.__class__.__name__})'
    for what, pattern in (('a pip', PIP_NAMES), ('a harness binary', HARNESS_NAMES), ('a Python launcher', PYTHON_NAMES)):
        hits = sorted(name for name in names if pattern.match(name))
        if hits:
            return f'{what} ({", ".join(hits)})'
    return None


def git_command_folder(git: Path | None) -> Path | None:
    """The folder of git to put on a session PATH: Git for Windows' `cmd` folder when the git found lies in its
    install, since opencode finds Git Bash as `bin/bash.exe` two levels above the git it finds (from
    `mingw64/bin/git.exe` that names a file that does not exist); else the folder of the git found."""
    if git is None:
        return None
    for parent in git.parents:
        if (parent / 'cmd' / 'git.exe').is_file() and (parent / 'bin' / 'bash.exe').is_file():
            return parent / 'cmd'
    return git.parent


def tool_folders(environ: Mapping[str, str] | None = None) -> dict[str, Path | None]:
    """The folders of git and pwsh found on this process's PATH, and the system folders.

    The Windows folder itself is left out: it holds the Python launcher (`py.exe`) where one is installed. Elsewhere the
    system has one folder, `/usr/bin`, under the same name as the first of Windows'.
    """
    environ = os.environ if environ is None else environ
    git = git_command_folder(_which('git', environ))
    pwsh = _which('pwsh', environ)
    if os.name != 'nt':
        return {'git': git, 'pwsh': pwsh.parent if pwsh else None, 'system32': Path('/usr/bin')}
    root = system_root(environ)
    return {
        'git': git,
        'pwsh': pwsh.parent if pwsh else None,
        'windows_powershell': root / 'System32' / 'WindowsPowerShell' / 'v1.0',
        'system32': root / 'System32',
        'wbem': root / 'System32' / 'Wbem',
    }


def copy_uv(dest: Path, environ: Mapping[str, str] | None = None) -> Path:
    """Copy uv's executables (`uv`, `uvx`) from the folder of the uv found on PATH into `dest`; return `dest`.

    uv's install folder also holds other tools (harnesses, Python launchers), so a session reaches uv through this
    copy only. A copy that is already there is kept.
    """
    uv = _which('uv', environ)
    if uv is None:
        raise SetupError('no uv found on PATH to copy for the session PATH')
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for name in UV_EXECUTABLES:
        source = uv.parent / name
        if source.is_file() and not (dest / name).is_file():
            shutil.copy2(source, dest / name)
    return dest


def harness_path(
    shim: Path,
    *,
    powershell: bool,
    uv: Path | None = None,
    node: bool = False,
    environ: Mapping[str, str] | None = None,
) -> str:
    """A session's PATH: the shim folder, then git's, the shells' and the system folders, then `uv`, a folder that
    holds a copy of uv's executables (`copy_uv`), when one is given, then, with `node`, the folder of the node found
    on this process's PATH (skill scripts run under node as under python), when there is one.

    With `powershell` false no PowerShell folder is on it, so opencode, which runs `bash` and `shell` calls in one
    shell, the first of pwsh, powershell and Git Bash it finds, runs them in Git Bash. A folder that holds a pip, a
    harness binary or a Python launcher is refused, never skipped.
    """
    found = tool_folders(environ)
    names = ['git']
    if powershell:
        names += ['pwsh', 'windows_powershell']
    names += ['system32', 'wbem']
    if uv:
        found['uv'] = Path(uv)
        names.append('uv')
    if node:
        where = _which('node', environ)
        found['node'] = where.parent if where else None
        names.append('node')
    source = environ or os.environ
    owner = [(variable, Path(value).resolve()) for variable in ('USERPROFILE', 'APPDATA', 'LOCALAPPDATA')
             if (value := source.get(variable))]
    folders = [Path(shim)]
    for name in names:
        folder = found.get(name)
        if folder is not None and not Path(folder).is_dir():
            folder = None  # a missing folder stays off the PATH, so nothing put there later is reached
        if folder is None:
            if name in ('git', 'system32'):
                raise SetupError(f'no {name} folder found for the session PATH')
            continue
        # Every folder but the shim and the uv copy: a folder under the owner's profile folders is the owner's own.
        if name != 'uv':
            for variable, value in owner:
                if Path(folder).resolve().is_relative_to(value):
                    raise SetupError(f'the {name} folder {folder} lies under {variable}, an owner path, and cannot '
                                     'be on a session PATH')
        # Off Windows the system's one folder holds its python, and may hold a pip: the shim's comes before it.
        system = os.name != 'nt' and Path(folder) == found['system32']
        what = None if system else forbidden_on_path(folder)
        if what:
            raise SetupError(f'{folder} holds {what} and cannot be on a session PATH')
        if folder not in folders:
            folders.append(folder)
    return os.pathsep.join(str(f) for f in folders)


@cache
def uv_folders() -> dict[str, str]:
    """UV_CACHE_DIR and UV_PYTHON_INSTALL_DIR as uv reports them in the real environment, before any home.

    SetupError when no uv is found or uv reports no folder for one of them: the pins never move silently into the
    home, where uv would find no interpreter offline.
    """
    uv = _which('uv')
    if uv is None:
        raise SetupError('no uv found on PATH to report UV_CACHE_DIR and UV_PYTHON_INSTALL_DIR')
    out = {}
    for name, args in (('UV_CACHE_DIR', ['cache', 'dir']), ('UV_PYTHON_INSTALL_DIR', ['python', 'dir'])):
        proc = subprocess.run([str(uv), *args], capture_output=True, text=True, timeout=60, check=False)
        if proc.returncode != 0 or not proc.stdout.strip():
            raise SetupError(f'uv {" ".join(args)} reported no folder for {name} (exit {proc.returncode})')
        out[name] = proc.stdout.strip().splitlines()[-1]
    return out


# ---- the test home


@dataclass(frozen=True)
class TestHome:
    """The folders of one test home; `dir` holds them all."""

    dir: Path

    @property
    def claude_config(self) -> Path:
        return self.dir / 'claude-config'

    @property
    def opencode_config(self) -> Path:
        return self.dir / 'opencode-config'

    @property
    def profile(self) -> Path:
        return self.dir / 'profile'

    @property
    def tmp(self) -> Path:
        return self.dir / 'tmp'

    @property
    def roaming(self) -> Path:
        """APPDATA of the home; its path holds no text `AppData`, which the recorder refuses."""
        return self.dir / 'roaming'

    @property
    def local(self) -> Path:
        """LOCALAPPDATA of the home."""
        return self.dir / 'local'

    @property
    def xdg(self) -> Path:
        return self.dir / 'xdg'

    @property
    def opencode_db(self) -> Path:
        return self.xdg / 'data' / 'opencode.db'

    @property
    def gitconfig(self) -> Path:
        return self.dir / 'gitconfig'

    def create(self) -> TestHome:
        for folder in (
            self.claude_config,
            self.opencode_config,
            self.profile,
            self.tmp,
            self.roaming,
            self.local,
            *(self.xdg / sub for sub in ('config', 'data', 'state', 'cache')),
        ):
            folder.mkdir(parents=True, exist_ok=True)
        self.gitconfig.write_text('[credential]\n\thelper =\n', encoding='utf-8', newline='\n')
        return self


def write_claude_settings(home: TestHome, settings_value: dict | None = None) -> Path:
    path = home.claude_config / 'settings.json'
    path.write_text(json.dumps(settings_value or {}, indent=2) + '\n', encoding='utf-8')
    return path


def opencode_config(stub_url: str, extra: dict | None = None) -> dict:
    """A test home's opencode configuration: the stub as its one provider, and no update."""
    provider = {
        'name': 'Stub',
        'env': ['STUB_API_KEY'],
        'package': OPENCODE_PROVIDER_PACKAGE,
        'settings': {'baseURL': stub_url + '/v1'},
        'models': {'stub-model': {'name': 'Stub Model'}},
    }
    config = {'update': 'disable', 'model': OPENCODE_MODEL, 'providers': {'stub': provider}}
    config.update(extra or {})
    return config


def write_opencode_config(home: TestHome, stub_url: str, extra: dict | None = None) -> Path:
    path = home.opencode_config / 'opencode.jsonc'
    path.write_text(json.dumps(opencode_config(stub_url, extra), indent=2) + '\n', encoding='utf-8')
    return path


def system_env(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    environ = os.environ if environ is None else environ
    wanted = {name.upper() for name in SYSTEM_NAMES}
    return {k: v for k, v in environ.items() if k.upper() in wanted}


def harness_env(
    home: TestHome,
    *,
    harness: str,
    stub_url: str,
    path: str,
    extra: Mapping[str, str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """The allow-list environment of one harness process in `home`.

    UV_PYTHON names `TOOLFRAME_PYTHON`, the interpreter every `uv run` entry uses; a breakage that points it
    elsewhere does so through `extra` or the session's `env`. SetupError when `TOOLFRAME_PYTHON` is unset.
    """
    source = os.environ if environ is None else environ
    if not source.get(VARIABLES['python']):
        raise SetupError(f'unset: {VARIABLES["python"]}, the interpreter UV_PYTHON names in every session')
    env = system_env(environ)
    env['PATH'] = path
    env.update(
        {
            'CLAUDE_CONFIG_DIR': str(home.claude_config),
            'OPENCODE_CONFIG_DIR': str(home.opencode_config),
            'XDG_CONFIG_HOME': str(home.xdg / 'config'),
            'XDG_DATA_HOME': str(home.xdg / 'data'),
            'XDG_STATE_HOME': str(home.xdg / 'state'),
            'XDG_CACHE_HOME': str(home.xdg / 'cache'),
            'OPENCODE_DB': str(home.opencode_db),
            'OPENCODE_TEST_HOME': str(home.profile),
            'USERPROFILE': str(home.profile),
            'HOME': str(home.profile),
            'HOMEDRIVE': home.profile.drive,
            'HOMEPATH': str(home.profile)[len(home.profile.drive):],
            'APPDATA': str(home.roaming),
            'LOCALAPPDATA': str(home.local),
            'TEMP': str(home.tmp),
            'TMP': str(home.tmp),
            'HTTP_PROXY': stub_url,
            'HTTPS_PROXY': stub_url,
            'ALL_PROXY': stub_url,
            'NO_PROXY': NO_PROXY,
            'ANTHROPIC_BASE_URL': stub_url,
            'ANTHROPIC_AUTH_TOKEN': FAKE_TOKEN,
            'DISABLE_AUTOUPDATER': '1',
            'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1',
            'OPENCODE_DISABLE_AUTOUPDATE': '1',
            'UV_PYTHON': python_text(source),
            'UV_PYTHON_DOWNLOADS': 'never',
            'UV_OFFLINE': '1',
            **uv_folders(),
            'PIP_REQUIRE_VIRTUALENV': 'true',
            'PIP_NO_INDEX': '1',
            'GIT_CONFIG_GLOBAL': str(home.gitconfig),
            'GIT_CONFIG_NOSYSTEM': '1',
            'GIT_TERMINAL_PROMPT': '0',
            'GCM_INTERACTIVE': 'never',
        }
    )
    if harness == 'claude':
        # Claude Code 2.1.316 offers its PowerShell tool only with this switch (measured).
        env['CLAUDE_CODE_USE_POWERSHELL_TOOL'] = '1'
    else:
        env['STUB_API_KEY'] = FAKE_TOKEN
        env.update(OPENCODE_SWITCHES)
    env.update(extra or {})
    return env


def environment_problems(env: Mapping[str, str]) -> list[str]:
    """What in a harness environment breaks the isolation rules: a secret-shaped name other than the fake
    token and the launcher's per-start launch token (a nonce, not a credential), a `GIT_` variable other than the
    three, CLAUDE_ALLOW_PIP."""
    problems = []
    for name, value in env.items():
        upper = name.upper()
        if upper == LAUNCH_TOKEN:
            continue
        if upper == 'CLAUDE_ALLOW_PIP':
            problems.append(name)
        elif upper.startswith('GIT_') and upper not in ('GIT_CONFIG_GLOBAL', 'GIT_CONFIG_NOSYSTEM', 'GIT_TERMINAL_PROMPT'):
            problems.append(name)
        elif SECRET_NAME.search(upper) and value != FAKE_TOKEN:
            problems.append(name)
    return problems


# ---- harness command lines


def run_args(harness: str, prompt: str) -> list[str]:
    """The harness's run command after the binary, with the Experiment design's permission setting."""
    if harness == 'claude':
        head = ['-p', prompt, '--output-format', 'stream-json', '--verbose', '--model', CLAUDE_MODEL]
        # `--allowedTools` takes several values, so the setting goes last.
        return head + record.permission_setting('claude').split()
    return [*record.permission_setting('opencode').split(), '--format', 'json', '--model', OPENCODE_MODEL, prompt]


def command_line(argv: Iterable[str]) -> str:
    return subprocess.list2cmdline([str(a) for a in argv])


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == 'nt':
        taskkill = system_root() / 'System32' / 'taskkill.exe'
        subprocess.run([str(taskkill), '/T', '/F', '/PID', str(proc.pid)], capture_output=True, check=False)
    else:
        proc.kill()


def run_process(
    argv: list[str],
    *,
    env: Mapping[str, str],
    cwd: Path,
    stdout: Path,
    stderr: Path,
    timeout: float = SESSION_TIMEOUT_S,
) -> tuple[int | None, float]:
    """Run one process to its end, its output into two files; (exit code or None on timeout, seconds).

    A process that Windows could not start (STATUS_DLL_INIT_FAILED, which a machine short of desktop heap gives
    any new process) never ran, so it is started again, up to `DLL_INIT_RETRIES` times.
    """
    started = time.monotonic()
    code: int | None = None
    for attempt in range(DLL_INIT_RETRIES + 1):
        with open(stdout, 'wb') as out, open(stderr, 'wb') as err:
            proc = subprocess.Popen(
                [str(a) for a in argv], stdin=subprocess.DEVNULL, stdout=out, stderr=err, env=dict(env), cwd=str(cwd)
            )
            try:
                code = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                _kill_tree(proc)
                proc.wait(timeout=60)
                code = None
        if code != DLL_INIT_FAILED:
            break
        time.sleep(DLL_INIT_PAUSE_S)
    return code, round(time.monotonic() - started, 2)


def version_env(
    home: TestHome,
    *,
    harness: str,
    stub_url: str,
    shim: Path,
    environ: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """The environment of a `--version` call: the same allow-list environment as a session's, in `home`."""
    path = harness_path(shim, powershell=True, environ=environ)
    return harness_env(home, harness=harness, stub_url=stub_url, path=path, environ=environ)


def _start_version_stub(log: Path):
    from probes import stub_model

    return stub_model.StubServer(log, {}).start()


def harness_of(binary: Path | str) -> str:
    """The harness a binary is a copy of, by its file name."""
    return 'opencode' if 'opencode' in Path(binary).name.lower() else 'claude'


def read_version(
    binary: Path,
    scratch_parent: Path | None = None,
    harness: str | None = None,
    *,
    run=subprocess.run,
    log_path: Path | None = None,
    keep: bool = False,
) -> tuple[str | None, str]:
    """The first dotted triple `binary --version` prints, and the output it printed.

    The call runs in a scratch test home under `scratch_parent`, with a stub of its own as its proxy (its log at
    `log_path` when one is given), in the environment a session of `harness` gets. The scratch folder is removed
    after, unless `keep` is set: the runner and the smoke leave every test home they made in place.
    """
    harness = harness or harness_of(binary)
    parent = Path(scratch_parent) if scratch_parent else None
    if parent:
        parent.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix='version-', dir=parent))
    stub = _start_version_stub(Path(log_path) if log_path else scratch / 'stub.jsonl')
    try:
        home = TestHome(scratch / 'home').create()
        from probes import shims

        shim = shims.install(scratch / 'shim')
        env = version_env(home, harness=harness, stub_url=stub.url, shim=shim)
        proc = run(
            [str(binary), '--version'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            env=env,
            cwd=str(scratch),
            timeout=VERSION_TIMEOUT_S,
            check=False,
        )
        output = (proc.stdout or '') + (proc.stderr or '')
        return record.first_version(proc.stdout or ''), output
    finally:
        stub.stop()
        if log_path:
            from probes import stub_model

            stub_model.ensure_log(Path(log_path))
        if not keep:
            shutil.rmtree(scratch, ignore_errors=True)


# ---- facts held constant, and the real user's data


def held_constant(harness: str, environ: Mapping[str, str] | None = None) -> dict[str, str]:
    """What every session record of `harness` stores of what the runs hold constant: the model and the
    interpreter."""
    return {'model': CLAUDE_MODEL if harness == 'claude' else OPENCODE_MODEL, 'interpreter': python_text(environ)}


def real_opencode_db(user_home: Path | None = None) -> dict[str, dict | None]:
    """The size and modification time of the real user's opencode database files, read and never opened for
    writing; None for a file that does not exist."""
    folder = (Path(user_home) if user_home else real_user_home()) / '.local' / 'share' / 'opencode'
    found: dict[str, dict | None] = {}
    for name in REAL_OPENCODE_DB:
        try:
            stat = (folder / name).stat()
        except OSError:
            found[name] = None
            continue
        found[name] = {'size': stat.st_size, 'mtime_ns': stat.st_mtime_ns}
    return found


def db_changes(before: Mapping[str, dict | None], after: Mapping[str, dict | None]) -> list[str]:
    """The database files whose size or modification time changed between the two readings."""
    return sorted(name for name in set(before) | set(after) if before.get(name) != after.get(name))


def db_check(before: Mapping[str, dict | None], after: Mapping[str, dict | None]) -> dict:
    """The two readings, the files that changed, and those of them that only a write changes (the database and its
    write-ahead log). A change of the shared-memory file alone, which any reader's open makes, is a note."""
    changed = db_changes(before, after)
    written = [name for name in changed if name in REAL_OPENCODE_DB_WRITES]
    check = {'before': dict(before), 'after': dict(after), 'changed': changed, 'written': written}
    if changed and not written:
        check['note'] = (f'only {", ".join(changed)} changed: any process that opens the database to read it '
                         'changes that file, and the database and its write-ahead log are as they were')
    return check


# ---- what the smoke inspects


def _frontmatter_name(skill_md: Path) -> str:
    try:
        text = skill_md.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return skill_md.parent.name
    found = re.match(r'^---\s*\n(.*?)\n---', text, re.DOTALL)
    if found:
        name = re.search(r'^name:\s*["\']?([^"\'\n]+?)["\']?\s*$', found.group(1), re.MULTILINE)
        if name:
            return name.group(1).strip()
    return skill_md.parent.name


def real_user_home(environ: Mapping[str, str] | None = None) -> Path:
    environ = os.environ if environ is None else environ
    return Path(environ.get('USERPROFILE') or environ.get('HOME') or Path.home())


def real_skill_names(harness: str, user_home: Path | None = None) -> tuple[list[str], list[str]]:
    """The SKILL.md names under the real user skill roots, as each harness scans them, read and never written:
    Claude Code reads `~/.claude/skills/<name>/SKILL.md`; opencode reads every SKILL.md under `~/.claude/skills`,
    `~/.config/opencode/skills` and `~/.agents/skills`. Returns the names and the roots that exist."""
    home = Path(user_home) if user_home else real_user_home()
    if harness == 'claude':
        roots = [home / '.claude' / 'skills']
        pattern = '*/SKILL.md'
    else:
        roots = [home / '.claude' / 'skills', home / '.config' / 'opencode' / 'skills', home / '.agents' / 'skills']
        pattern = '**/SKILL.md'
    names: list[str] = []
    present = [root for root in roots if root.is_dir()]
    for root in present:
        for skill in sorted(root.glob(pattern)):
            names.append(_frontmatter_name(skill))
    return sorted(set(names)), [str(r) for r in present]


CREDENTIAL_FILE = re.compile(
    r'(^\.credentials\.json$|^credentials(\.json)?$|^auth\.json$|^\.git-credentials$|^\.netrc$|^_netrc$|'
    r'^\.npmrc$|^\.pypirc$|^id_(rsa|ed25519|ecdsa)$|\.pem$|\.key$|^oauth.*\.json$|^token(s)?(\.json)?$)',
    re.IGNORECASE,
)
CREDENTIAL_TEXT = re.compile(
    r'(sk-ant-[A-Za-z0-9_-]{8,}|sk-[A-Za-z0-9]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|'
    r'AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|xox[abp]-[A-Za-z0-9-]{10,})'
)
TEXT_LIMIT = 2_000_000


def home_files(folder: Path) -> list[Path]:
    return sorted(p for p in Path(folder).rglob('*') if p.is_file())


def credential_findings(files: Iterable[Path]) -> list[str]:
    """The files that are, or hold, a credential: a credential-shaped name, or a key-shaped string."""
    found = []
    for path in files:
        if CREDENTIAL_FILE.search(path.name):
            found.append(f'{path}: a credential-shaped name')
            continue
        try:
            if path.stat().st_size > TEXT_LIMIT:
                continue
            text = path.read_bytes().decode('utf-8', errors='ignore')
        except OSError:
            continue
        hit = CREDENTIAL_TEXT.search(text)
        if hit:
            found.append(f'{path}: a key-shaped string ({hit.group(0)[:6]}...)')
    return found
