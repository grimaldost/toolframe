"""The `toolframe` command: a build system and one console command with `setup`, `run`, `record-policy` and
`status`; `status` writes no bytecode; and every command runs from PowerShell and from Git Bash once the package is
installed with `uv tool install` into scratch tool folders."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from tests.launcher.helpers import ROOT, plugin_root, write_policy

INSTALLATION = Path(__file__).resolve().parents[2]
COMMANDS = ('setup', 'run', 'record-policy', 'status')
GIT_BASH = Path(r'C:\Program Files\Git\bin\bash.exe')


def clean_env(**extra) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in ('PYTHONDONTWRITEBYTECODE', 'PYTHONPYCACHEPREFIX', 'PYTHONPATH')}
    env.update(extra)
    return env


def status_env(tmp: Path, **extra) -> dict:
    """`clean_env` for a `status` run: its profile folder a scratch one, so the default `--policy`
    (`~/opencode-daily/policy/policy.toml`) is never the owner's real policy."""
    profile = tmp / 'status-profile'
    profile.mkdir(parents=True, exist_ok=True)
    return clean_env(USERPROFILE=str(profile), HOME=str(profile), **extra)


# ---- item: the build system and the console command


def test_the_project_has_a_build_system_and_the_toolframe_console_command():
    data = tomllib.loads((INSTALLATION / 'pyproject.toml').read_text(encoding='utf-8'))
    assert data['build-system']['build-backend'] == 'hatchling.build'
    assert data['project']['scripts'] == {'toolframe': 'toolframe.cli:main'}


@pytest.mark.parametrize('module', ['toolframe.cli', 'toolframe.launcher'])
def test_both_entry_forms_list_every_subcommand(module):
    done = subprocess.run([sys.executable, '-B', '-m', module, '--help'], cwd=str(INSTALLATION),
                          env=clean_env(PYTHONPATH=str(INSTALLATION)), capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    for command in COMMANDS:
        assert command in done.stdout


# ---- item: status writes no bytecode


def copied_package(tmp: Path) -> Path:
    """A copy of the package without bytecode, so a run that wrote bytecode leaves nothing in the worktree."""
    target = tmp / 'install'
    shutil.copytree(INSTALLATION / 'toolframe', target / 'toolframe',
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    return target


def options_file(tmp: Path) -> Path:
    data = tmp / 'data'
    data.mkdir(parents=True)
    path = data / 'bridge-options.json'
    path.write_text(json.dumps({'data_folder': str(data), 'plugin_roots': [], 'allowed_list': str(
        INSTALLATION / 'toolframe' / 'bridge' / 'allowed' / 'opencode.toml')}), encoding='utf-8')
    return path


@pytest.mark.parametrize('module', ['toolframe.cli', 'toolframe.launcher'])
def test_status_runs_from_the_home_and_writes_no_bytecode_in_the_bridge_folder(tmp_path, module):
    install = copied_package(tmp_path)
    home = tmp_path / 'home'
    options_file(home)
    done = subprocess.run([sys.executable, '-m', module, 'status', '--home', str(home)], cwd=str(tmp_path),
                          env=status_env(tmp_path, PYTHONPATH=str(install)), capture_output=True, text=True,
                          timeout=120)
    assert done.returncode == 0, done.stderr
    assert 'toolframe bridge status' in done.stdout
    assert list((install / 'toolframe' / 'bridge').rglob('__pycache__')) == []
    if module == 'toolframe.cli':
        # `-m toolframe.launcher` imports the launcher package before its command line turns bytecode off, so only
        # the console entry keeps the launcher folder clean too.
        assert list((install / 'toolframe' / 'launcher').rglob('__pycache__')) == []


def test_status_names_each_entry_that_is_not_on_the_list_on_a_line_of_its_own(tmp_path):
    """A plugin's entries that the list does not hold (a later wave's, when the list was written with a wave cap) do
    not run, and `toolframe status` shows the owner each of them, one by one."""
    from tests.bridge.helpers import make_plugin, rows_for, standin, write_list

    hooks = {'PreToolUse': [{'matcher': 'Bash', 'hooks': [standin('gate')]}],
             'SessionStart': [{'hooks': [standin('start')]}], 'Stop': [{'hooks': [standin('stop')]}]}
    root = make_plugin(tmp_path / 'roots', 'gates', hooks)
    data = tmp_path / 'data'
    data.mkdir()
    allowed = write_list(tmp_path / 'opencode.toml', rows_for(root, only={'gates/gate-pre'}))
    options = data / 'bridge-options.json'
    options.write_text(json.dumps({'data_folder': str(data), 'plugin_roots': [str(root)],
                                   'allowed_list': str(allowed)}), encoding='utf-8')
    done = subprocess.run([sys.executable, '-B', '-m', 'toolframe.cli', 'status', '--options', str(options)],
                          cwd=str(tmp_path), env=status_env(tmp_path, PYTHONPATH=str(INSTALLATION)),
                          capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    start = lines.index('losses (entries that do not run):')
    section = []
    for line in lines[start + 1:]:
        if not line.startswith('  '):
            break
        section.append(line.strip())
    assert section == ['gates/start-session-start (gates 1.0.0): not on the list',
                       'gates/stop-stop (gates 1.0.0): not on the list'], done.stdout


def test_status_reads_an_options_file_named_directly(tmp_path):
    options = options_file(tmp_path)
    done = subprocess.run([sys.executable, '-B', '-m', 'toolframe.cli', 'status', '--options', str(options)],
                          cwd=str(tmp_path), env=status_env(tmp_path, PYTHONPATH=str(INSTALLATION)),
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert 'toolframe bridge status' in done.stdout


def test_a_status_run_reads_the_policy_under_its_scratch_profile_never_the_owner_s(tmp_path):
    # A policy that is not TOML under the scratch profile's default place: `status` names the policy it read.
    env = status_env(tmp_path, PYTHONPATH=str(INSTALLATION))
    # Checked before anything is written there: the profile folder is a scratch one.
    for name in ('USERPROFILE', 'HOME'):
        assert Path(env.get(name, '')).is_relative_to(tmp_path), (name, env.get(name))
    planted = Path(env['USERPROFILE']) / 'opencode-daily' / 'policy' / 'policy.toml'
    planted.parent.mkdir(parents=True)
    planted.write_text('not toml = = =\n', encoding='utf-8')
    done = subprocess.run([sys.executable, '-B', '-m', 'toolframe.cli', 'status', '--options',
                           str(options_file(tmp_path))], cwd=str(tmp_path), env=env, capture_output=True, text=True,
                          timeout=120)
    assert done.returncode == 0, done.stderr
    assert f'launcher: the policy {planted} cannot be read' in done.stdout, done.stdout


# ---- item: every command from PowerShell and from Git Bash, the package installed with uv tool install


SHELLS = {
    'powershell': (shutil.which('powershell.exe') or shutil.which('pwsh.exe'),
                   lambda exe, line: [exe, '-NoProfile', '-NonInteractive', '-Command', line + '; exit $LASTEXITCODE']),
    'git-bash': (str(GIT_BASH) if GIT_BASH.is_file() else None, lambda exe, line: [exe, '-c', line]),
}


@pytest.fixture(scope='module')
def installed(tmp_path_factory):
    """The package installed by `uv tool install` from a copy of this tree, into scratch tool folders set only on
    that child process; the owner's own uv tool folders are never named."""
    uv = shutil.which('uv')
    if uv is None:
        pytest.skip('uv is not on PATH')
    tmp = tmp_path_factory.mktemp('tool')
    source = tmp / 'source'
    shutil.copytree(INSTALLATION / 'toolframe', source / 'toolframe',
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    for name in ('pyproject.toml', 'README.md'):
        shutil.copy2(INSTALLATION / name, source / name)
    python = os.environ.get('TOOLFRAME_PYTHON') or sys.executable
    env = {**clean_env(), 'UV_TOOL_DIR': str(tmp / 'tools'), 'UV_TOOL_BIN_DIR': str(tmp / 'bin'),
           'UV_PYTHON_DOWNLOADS': 'never'}
    done = subprocess.run([uv, 'tool', 'install', '--offline', '--python', python, str(source)], env=env,
                          capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL)
    assert done.returncode == 0, done.stdout + done.stderr
    exe = tmp / 'bin' / ('toolframe.exe' if os.name == 'nt' else 'toolframe')
    assert exe.is_file(), list((tmp / 'bin').iterdir())
    return {'exe': exe, 'tmp': tmp}


def shell_run(shell: str, line: str, *, cwd: Path, env: dict) -> subprocess.CompletedProcess:
    exe, argv = SHELLS[shell]
    if exe is None:
        pytest.skip(f'{shell} is absent on this machine')
    return subprocess.run(argv(exe, line), cwd=str(cwd), env=env, capture_output=True, text=True, timeout=600,
                          stdin=subprocess.DEVNULL, encoding='utf-8', errors='replace')


def quoted(path: Path) -> str:
    return "'" + str(path).replace('\\', '/') + "'"


def scratch_profile(tmp: Path) -> dict:
    profile = tmp / 'profile'
    profile.mkdir(parents=True, exist_ok=True)
    env = clean_env(USERPROFILE=str(profile), HOME=str(profile), PYTHONDONTWRITEBYTECODE='1',
                    APPDATA=str(profile / 'AppData' / 'Roaming'), LOCALAPPDATA=str(profile / 'AppData' / 'Local'),
                    GIT_TERMINAL_PROMPT='0', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=str(tmp / 'gitconfig'))
    (tmp / 'gitconfig').write_text('[credential]\n\thelper =\n', encoding='utf-8')
    env.pop('CLAUDE_CONFIG_DIR', None)
    return env


def test_the_installed_command_takes_no_module_from_the_folder_it_is_called_in(installed, tmp_path):
    """A daily start is made inside a clone, where a session can leave any file."""
    marker = tmp_path / 'planted-ran.txt'
    clone = tmp_path / 'clone'
    clone.mkdir()
    for name in ('argparse', 'json', 'pathlib', 'tomllib', 'http', 'socketserver'):
        (clone / f'{name}.py').write_text(f'open({str(marker)!r}, "a").close()\n', encoding='utf-8')
    env = scratch_profile(tmp_path)
    done = subprocess.run([str(installed['exe']), 'status', '--policy', str(tmp_path / 'none.toml'), '--home',
                           str(tmp_path / 'none')], cwd=clone, env=env, capture_output=True, text=True, timeout=120)
    assert 'toolframe bridge status' in done.stdout, done.stdout + done.stderr
    assert not marker.exists()
    # The control: the same files do run where Python takes modules from the current folder.
    subprocess.run([sys.executable, '-c', 'import argparse'], cwd=clone, env=env, capture_output=True, timeout=120)
    assert marker.exists()


@pytest.mark.parametrize('shell', sorted(SHELLS))
def test_record_policy_and_run_and_status_run_from_the_shell(installed, shell, tmp_path):
    exe = installed['exe']
    env = scratch_profile(tmp_path)
    probes = tmp_path / 'probes'
    (probes / 'work').mkdir(parents=True)
    plugins = tmp_path / 'plugins'
    policy = write_policy(tmp_path / 'policy.toml', {'profile': 'test', 'test_roots': [str(probes)],
                                                      'plugin_roots': [str(plugin_root(plugins, 'alpha'))],
                                                      'opencode_bin': ROOT + '/Users/me/opencode.exe'})
    done = shell_run(shell, f'& {quoted(exe)} --help' if shell == 'powershell' else f'{quoted(exe)} --help',
                     cwd=tmp_path, env=env)
    assert done.returncode == 0, done.stderr
    assert all(command in done.stdout for command in COMMANDS)

    call = '& ' if shell == 'powershell' else ''
    done = shell_run(shell, f'{call}{quoted(exe)} record-policy --policy {quoted(policy)}', cwd=tmp_path, env=env)
    assert done.returncode == 0, done.stderr
    assert Path(str(policy) + '.sha256').is_file()

    policy.write_text(policy.read_text(encoding='utf-8').replace('run_usd = 1.0', 'run_usd = 2.0'), encoding='utf-8')
    done = shell_run(shell, f'{call}{quoted(exe)} run --policy {quoted(policy)} --home {quoted(tmp_path / "home")}',
                     cwd=probes / 'work', env=env)
    assert done.returncode == 3, done.stdout + done.stderr
    assert 'launcher: refused: the policy file differs from its recorded hash' in done.stderr
    assert 'no terminal' in done.stderr

    home = tmp_path / 'statushome'
    options_file(home)
    done = shell_run(shell, f'{call}{quoted(exe)} status --home {quoted(home)}', cwd=tmp_path, env=env)
    assert done.returncode == 0, done.stderr
    assert 'toolframe bridge status' in done.stdout


def craft_source() -> Path:
    craft = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
    if not craft:
        pytest.skip('TOOLFRAME_CRAFT_COLLECTION is unset: setup clones the plugins from that tree')
    from toolframe.launcher import pins as pins_mod

    commit = pins_mod.load()["commit"]
    found = subprocess.run(['git', '-C', craft, 'cat-file', '-e', f'{commit}^{{commit}}'], capture_output=True)
    if found.returncode != 0:
        pytest.skip('the craft-collection tree under test holds no commit the package pins')
    return Path(craft)


@pytest.mark.parametrize('shell', sorted(SHELLS))
def test_setup_runs_from_the_shell(installed, shell, tmp_path):
    source = craft_source()
    exe = installed['exe']
    env = scratch_profile(tmp_path)
    base = tmp_path / 'daily-use'
    call = '& ' if shell == 'powershell' else ''
    done = shell_run(shell, f'{call}{quoted(exe)} setup --base {quoted(base)} --source {quoted(source)}',
                     cwd=tmp_path, env=env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (base / 'policy' / 'policy.toml').is_file()
    assert 'left to you' in done.stdout


# ---- the installed command writes no bytecode, with no variable set


def test_the_installed_command_writes_no_bytecode_anywhere_in_the_package(installed, tmp_path):
    env = {k: v for k, v in scratch_profile(tmp_path).items() if k.upper() != 'PYTHONDONTWRITEBYTECODE'}
    home = tmp_path / 'statushome'
    options_file(home)
    for args in (['--help'], ['status', '--home', str(home)]):
        done = subprocess.run([str(installed['exe']), *args], cwd=str(tmp_path), env=env, capture_output=True,
                              text=True, timeout=120, stdin=subprocess.DEVNULL, check=False)
        assert done.returncode == 0, done.stderr
    package = [p for p in installed['tmp'].joinpath('tools').rglob('toolframe') if (p / 'cli.py').is_file()]
    assert package, 'the installed package was not found'
    assert [str(p) for p in package[0].rglob('__pycache__')] == []


# ---- run and status default to what setup creates


def test_run_and_status_default_to_the_folders_setup_creates(monkeypatch, tmp_path):
    from toolframe.launcher.__main__ import parser as launcher_parser

    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    monkeypatch.setenv('HOME', str(tmp_path))
    base = tmp_path / 'opencode-daily'
    run = launcher_parser().parse_args(['run'])
    assert Path(run.policy) == base / 'policy' / 'policy.toml' and Path(run.home) == base / 'home'
    status = launcher_parser().parse_args(['status'])
    assert Path(status.home) == base / 'home' and status.options is None
    named = launcher_parser().parse_args(['run', '--policy', ROOT + '/p.toml', '--home', ROOT + '/h', '--', 'run', 'x'])
    assert named.policy == ROOT + '/p.toml' and named.home == ROOT + '/h' and named.opencode_args == ['--', 'run', 'x']
