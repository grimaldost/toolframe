"""Test homes: the allow-list environment, the PATH with no real pip, the run command lines."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from probes import homes, record
from tools import check_probe

SPEC_NAMES = (
    'CLAUDE_CONFIG_DIR',
    'OPENCODE_CONFIG_DIR',
    'XDG_CONFIG_HOME',
    'XDG_DATA_HOME',
    'XDG_STATE_HOME',
    'XDG_CACHE_HOME',
    'OPENCODE_DB',
    'OPENCODE_TEST_HOME',
    'USERPROFILE',
    'HOME',
    'TEMP',
    'TMP',
)


def fake_environ(tmp_path: Path) -> dict:
    tools = tmp_path / 'tools'
    for name in ('git', 'pwsh', 'uv'):
        (tools / name).mkdir(parents=True)
        (tools / name / f'{name}.exe').write_bytes(b'MZ')
    sysroot = tmp_path / 'Windows'
    (sysroot / 'System32').mkdir(parents=True)
    return {
        'SYSTEMROOT': str(sysroot),
        'PATH': os.pathsep.join(str(tools / n) for n in ('git', 'pwsh', 'uv')),
        'PATHEXT': '.EXE;.CMD',
        'ANTHROPIC_API_KEY': 'sk-ant-real',
        'GH_TOKEN': 'ghp_x',
        'GIT_ASKPASS': 'x',
        'CLAUDE_ALLOW_PIP': '1',
        'USERNAME': 'me',
        'TOOLFRAME_PYTHON': 'C:/Users/me/uv/python/cpython-3.14.3-windows-x86_64-none/python.exe',
    }


def test_environment_holds_the_isolation_variables_inside_the_home(tmp_path):
    environ = fake_environ(tmp_path)
    home = homes.TestHome(tmp_path / 'home').create()
    path = homes.harness_path(tmp_path / 'shim', powershell=True, environ=environ)
    env = homes.harness_env(home, harness='claude', stub_url='http://127.0.0.1:9', path=path, environ=environ)
    for name in SPEC_NAMES:
        assert Path(env[name]).is_relative_to(home.dir), name
    for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'ANTHROPIC_BASE_URL'):
        assert env[name] == 'http://127.0.0.1:9'
    assert env['NO_PROXY'] == '127.0.0.1,localhost,::1'
    assert env['ANTHROPIC_AUTH_TOKEN'] == homes.FAKE_TOKEN
    assert env['DISABLE_AUTOUPDATER'] == '1' and env['CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC'] == '1'
    assert env['OPENCODE_DISABLE_AUTOUPDATE'] == '1'
    assert env['UV_PYTHON_DOWNLOADS'] == 'never' and env['UV_OFFLINE'] == '1'
    assert env['PIP_REQUIRE_VIRTUALENV'] == 'true' and env['PIP_NO_INDEX'] == '1'
    assert homes.environment_problems(env) == []


def test_environment_drops_every_name_off_the_allow_list(tmp_path):
    environ = fake_environ(tmp_path)
    home = homes.TestHome(tmp_path / 'home').create()
    env = homes.harness_env(home, harness='opencode', stub_url='http://127.0.0.1:9', path='x', environ=environ)
    for name in ('ANTHROPIC_API_KEY', 'GH_TOKEN', 'GIT_ASKPASS', 'CLAUDE_ALLOW_PIP'):
        assert name not in env
    assert {k for k in env if k.startswith('GIT_')} == {'GIT_CONFIG_GLOBAL', 'GIT_CONFIG_NOSYSTEM', 'GIT_TERMINAL_PROMPT'}
    assert {k for k in env if k.startswith('XDG_')} == {
        'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME'
    }


def test_every_session_environment_names_the_interpreter_for_uv_run(tmp_path):
    environ = fake_environ(tmp_path)
    home = homes.TestHome(tmp_path / 'home').create()
    for harness in record.HARNESSES:
        env = homes.harness_env(home, harness=harness, stub_url='http://127.0.0.1:9', path='x', environ=environ)
        assert env['UV_PYTHON'] == environ['TOOLFRAME_PYTHON'], harness
        assert 'TOOLFRAME_PYTHON' not in env


def test_a_breakage_can_still_point_uv_python_elsewhere(tmp_path):
    environ = fake_environ(tmp_path)
    home = homes.TestHome(tmp_path / 'home').create()
    env = homes.harness_env(home, harness='claude', stub_url='http://127.0.0.1:9', path='x', environ=environ,
                            extra={'UV_PYTHON': 'C:/Users/me/absent/python.exe'})
    assert env['UV_PYTHON'] == 'C:/Users/me/absent/python.exe'


def test_a_session_environment_without_the_interpreter_is_a_setup_error(tmp_path):
    environ = fake_environ(tmp_path)
    del environ['TOOLFRAME_PYTHON']
    home = homes.TestHome(tmp_path / 'home').create()
    with pytest.raises(homes.SetupError, match='TOOLFRAME_PYTHON'):
        homes.harness_env(home, harness='opencode', stub_url='http://127.0.0.1:9', path='x', environ=environ)


def test_the_launch_token_is_not_an_isolation_problem():
    assert homes.environment_problems({'TOOLFRAME_LAUNCH_TOKEN': 'ab' * 32}) == []
    assert homes.environment_problems({'OTHER_LAUNCH_TOKEN': 'x'}) == ['OTHER_LAUNCH_TOKEN']


def test_environment_problems_names_what_breaks_isolation():
    env = {'ANTHROPIC_API_KEY': 'sk', 'GIT_ASKPASS': 'x', 'CLAUDE_ALLOW_PIP': '1', 'STUB_API_KEY': homes.FAKE_TOKEN}
    assert sorted(homes.environment_problems(env)) == ['ANTHROPIC_API_KEY', 'CLAUDE_ALLOW_PIP', 'GIT_ASKPASS']


def test_path_starts_with_the_shim_and_can_leave_powershell_out(tmp_path):
    environ = fake_environ(tmp_path)
    shim = tmp_path / 'shim'
    with_ps = homes.harness_path(shim, powershell=True, environ=environ).split(os.pathsep)
    without = homes.harness_path(shim, powershell=False, environ=environ).split(os.pathsep)
    assert with_ps[0] == str(shim) and without[0] == str(shim)
    assert str(tmp_path / 'tools' / 'pwsh') in with_ps
    assert not any('pwsh' in f or 'PowerShell' in f for f in without)
    assert str(tmp_path / 'tools' / 'uv') not in homes.harness_path(shim, powershell=True, environ=environ)


def test_path_can_carry_node_s_folder_and_refuses_one_holding_a_harness(tmp_path):
    environ = fake_environ(tmp_path)
    (tmp_path / 'tools' / 'node').mkdir()
    (tmp_path / 'tools' / 'node' / 'node.exe').write_bytes(b'MZ')
    environ['PATH'] += os.pathsep + str(tmp_path / 'tools' / 'node')
    shim = tmp_path / 'shim'
    assert str(tmp_path / 'tools' / 'node') not in homes.harness_path(shim, powershell=False, environ=environ)
    assert str(tmp_path / 'tools' / 'node') in homes.harness_path(shim, powershell=False, node=True,
                                                                  environ=environ).split(os.pathsep)
    (tmp_path / 'tools' / 'node' / 'claude.cmd').write_bytes(b'@echo')
    with pytest.raises(homes.SetupError, match='harness'):
        homes.harness_path(shim, powershell=False, node=True, environ=environ)


@pytest.mark.parametrize('tool,variable', [('git', 'LOCALAPPDATA'), ('git', 'USERPROFILE'), ('pwsh', 'LOCALAPPDATA'),
                                           ('pwsh', 'USERPROFILE')])
def test_path_refuses_a_git_or_pwsh_folder_under_the_user_s_profile_folders(tmp_path, tool, variable):
    environ = fake_environ(tmp_path)
    environ[variable] = str(tmp_path / 'tools' / tool)
    with pytest.raises(homes.SetupError, match=f'the {tool} folder .* lies under {variable}'):
        homes.harness_path(tmp_path / 'shim', powershell=True, environ=environ)


def test_path_accepts_the_uv_copy_under_the_user_s_profile(tmp_path):
    environ = fake_environ(tmp_path)
    profile = tmp_path / 'profile'
    copy = profile / 'run' / 'uv'
    copy.mkdir(parents=True)
    (copy / 'uv.exe').write_bytes(b'MZ')
    environ['USERPROFILE'] = str(profile)
    path = homes.harness_path(tmp_path / 'shim', powershell=False, uv=copy, environ=environ)
    assert str(copy) in path.split(os.pathsep)


def test_path_leaves_a_missing_folder_off(tmp_path):
    environ = fake_environ(tmp_path)  # its Windows folder has no WindowsPowerShell and no Wbem
    path = homes.harness_path(tmp_path / 'shim', powershell=True, environ=environ).split(os.pathsep)
    assert not any(not Path(folder).exists() for folder in path[1:]), path
    assert not any(folder.lower().endswith('wbem') for folder in path)


def test_path_refuses_a_folder_it_cannot_list(tmp_path, monkeypatch):
    environ = fake_environ(tmp_path)
    real_iterdir = Path.iterdir

    def broken(self):
        if self.name == 'git':
            raise PermissionError('scratch: cannot list')
        return real_iterdir(self)

    monkeypatch.setattr(Path, 'iterdir', broken)
    with pytest.raises(homes.SetupError, match='cannot be listed'):
        homes.harness_path(tmp_path / 'shim', powershell=False, environ=environ)


@pytest.mark.parametrize('variable', ['USERPROFILE', 'APPDATA', 'LOCALAPPDATA'])
def test_path_refuses_a_node_folder_under_the_user_s_profile_folders(tmp_path, variable):
    environ = fake_environ(tmp_path)
    environ[variable] = str(tmp_path / 'user' / variable)
    node = tmp_path / 'user' / variable / 'nodejs'
    node.mkdir(parents=True)
    (node / 'node.exe').write_bytes(b'MZ')
    environ['PATH'] += os.pathsep + str(node)
    with pytest.raises(homes.SetupError, match='node'):
        homes.harness_path(tmp_path / 'shim', powershell=False, node=True, environ=environ)


def test_path_refuses_a_folder_holding_pip(tmp_path):
    environ = fake_environ(tmp_path)
    (tmp_path / 'tools' / 'git' / 'pip3.exe').write_bytes(b'MZ')
    with pytest.raises(homes.SetupError, match='pip'):
        homes.harness_path(tmp_path / 'shim', powershell=True, environ=environ)


@pytest.mark.parametrize(
    'name', ['claude.exe', 'opencode.exe', 'goose.exe', 'codex.cmd', 'python.exe', 'python3.13.exe', 'py.exe',
             'pyw.exe', 'pythonw.exe', 'python3'],
)
def test_path_refuses_a_folder_holding_a_harness_or_a_python_launcher(tmp_path, name):
    environ = fake_environ(tmp_path)
    (tmp_path / 'tools' / 'git' / name).write_bytes(b'MZ')
    with pytest.raises(homes.SetupError, match='cannot be on a session PATH'):
        homes.harness_path(tmp_path / 'shim', powershell=True, environ=environ)


def test_path_holds_no_folder_of_the_windows_root(tmp_path):
    environ = fake_environ(tmp_path)
    (tmp_path / 'Windows' / 'py.exe').write_bytes(b'MZ')
    folders = homes.harness_path(tmp_path / 'shim', powershell=True, environ=environ).split(os.pathsep)
    assert str(tmp_path / 'Windows') not in folders
    assert str(tmp_path / 'Windows' / 'System32') in folders


def test_uv_reaches_the_path_as_a_copy_in_a_folder_of_the_run(tmp_path):
    environ = fake_environ(tmp_path)
    (tmp_path / 'tools' / 'uv' / 'uvx.exe').write_bytes(b'MZx')
    (tmp_path / 'tools' / 'uv' / 'python3.14.exe').write_bytes(b'MZ')
    (tmp_path / 'tools' / 'uv' / 'claude.exe').write_bytes(b'MZ')
    copy = homes.copy_uv(tmp_path / 'run' / 'uv-bin', environ)
    assert sorted(p.name for p in copy.iterdir()) == ['uv.exe', 'uvx.exe']
    assert (copy / 'uvx.exe').read_bytes() == b'MZx'
    folders = homes.harness_path(tmp_path / 'shim', powershell=True, uv=copy, environ=environ).split(os.pathsep)
    assert str(copy) in folders
    assert str(tmp_path / 'tools' / 'uv') not in folders
    no_uv = homes.harness_path(tmp_path / 'shim', powershell=True, environ=environ).split(os.pathsep)
    assert str(tmp_path / 'tools' / 'uv') not in no_uv and str(copy) not in no_uv


def test_version_env_is_the_full_harness_environment(tmp_path):
    environ = fake_environ(tmp_path)
    home = homes.TestHome(tmp_path / 'home').create()
    path = homes.harness_path(tmp_path / 'shim', powershell=True, environ=environ)
    for harness in record.HARNESSES:
        want = homes.harness_env(home, harness=harness, stub_url='http://127.0.0.1:9', path=path, environ=environ)
        got = homes.version_env(home, harness=harness, stub_url='http://127.0.0.1:9', shim=tmp_path / 'shim',
                                environ=environ)
        assert got == want


def _fake_version_run(argv, **kwargs):
    return subprocess.CompletedProcess(argv, 0, stdout='2.2.5 (x)\n', stderr='')


def test_read_version_can_leave_its_test_home_in_place(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, '_start_version_stub', lambda log: _NoStub('http://127.0.0.1:9'))
    monkeypatch.setenv('TOOLFRAME_PYTHON', 'C:/Users/me/python/python.exe')
    homes.read_version(Path('C:/Users/me/bin/opencode.exe'), tmp_path / 'kept', harness='opencode',
                       run=_fake_version_run, keep=True)
    left = list((tmp_path / 'kept').iterdir())
    assert len(left) == 1 and (left[0] / 'home').is_dir()


def test_read_version_removes_its_test_home_by_default(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, '_start_version_stub', lambda log: _NoStub('http://127.0.0.1:9'))
    monkeypatch.setenv('TOOLFRAME_PYTHON', 'C:/Users/me/python/python.exe')
    homes.read_version(Path('C:/Users/me/bin/opencode.exe'), tmp_path / 'gone', harness='opencode',
                       run=_fake_version_run)
    assert list((tmp_path / 'gone').iterdir()) == []


def test_the_runner_and_the_smoke_leave_the_version_test_home(monkeypatch):
    import inspect

    from probes import refusal
    from probes.homes import binaries, smoke

    for module in (refusal, smoke, binaries):
        source = inspect.getsource(module)
        calls = re.findall(r'homes\.read_version\((.*?)\)\n', source, re.DOTALL)
        assert calls, module.__name__
        assert all('keep=True' in call for call in calls), module.__name__


def test_read_version_runs_the_binary_in_the_full_environment(tmp_path, monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen['argv'], seen['env'] = argv, kwargs['env']
        return subprocess.CompletedProcess(argv, 0, stdout='2.2.5 (x)\n', stderr='')

    monkeypatch.setattr(homes, '_start_version_stub', lambda log: _NoStub('http://127.0.0.1:9'))
    monkeypatch.setenv('TOOLFRAME_PYTHON', 'C:/Users/me/python/python.exe')
    version, _ = homes.read_version(Path('C:/Users/me/bin/opencode.exe'), tmp_path, harness='opencode',
                                    run=fake_run)
    assert version == '2.2.5'
    assert seen['argv'][1:] == ['--version']
    env = seen['env']
    for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
        assert env[name] == 'http://127.0.0.1:9'
    for name, value in (('NO_PROXY', homes.NO_PROXY), ('UV_OFFLINE', '1'), ('PIP_NO_INDEX', '1'),
                        ('PIP_REQUIRE_VIRTUALENV', 'true'), ('UV_PYTHON_DOWNLOADS', 'never'),
                        ('OPENCODE_DISABLE_MODELS_FETCH', '1'), ('UV_PYTHON', 'C:/Users/me/python/python.exe')):
        assert env[name] == value, name


class _NoStub:
    def __init__(self, url):
        self.url = url

    def stop(self):
        pass


def test_real_opencode_db_notes_size_and_time(tmp_path):
    folder = tmp_path / '.local' / 'share' / 'opencode'
    folder.mkdir(parents=True)
    (folder / 'opencode.db').write_bytes(b'x' * 10)
    before = homes.real_opencode_db(tmp_path)
    assert set(before) == {'opencode.db', 'opencode.db-wal', 'opencode.db-shm'}
    assert before['opencode.db']['size'] == 10 and before['opencode.db-wal'] is None
    assert homes.db_changes(before, homes.real_opencode_db(tmp_path)) == []
    (folder / 'opencode.db-shm').write_bytes(b'y')
    assert homes.db_changes(before, homes.real_opencode_db(tmp_path)) == ['opencode.db-shm']
    os.utime(folder / 'opencode.db', ns=(1, 1))
    assert 'opencode.db' in homes.db_changes(before, homes.real_opencode_db(tmp_path))


def _db_folder(root):
    folder = root / '.local' / 'share' / 'opencode'
    folder.mkdir(parents=True)
    for name in homes.REAL_OPENCODE_DB:
        (folder / name).write_bytes(b'x')
    return folder


def test_a_change_of_the_shm_file_alone_is_a_note_not_a_write(tmp_path):
    folder = _db_folder(tmp_path)
    before = homes.real_opencode_db(tmp_path)
    os.utime(folder / 'opencode.db-shm', ns=(1, 1))
    check = homes.db_check(before, homes.real_opencode_db(tmp_path))
    assert check['changed'] == ['opencode.db-shm']
    assert check['written'] == []
    assert 'opencode.db-shm' in check['note']


def test_a_change_of_the_database_or_its_wal_is_a_write(tmp_path):
    for name in ('opencode.db', 'opencode.db-wal'):
        root = tmp_path / name
        folder = _db_folder(root)
        before = homes.real_opencode_db(root)
        os.utime(folder / name, ns=(1, 1))
        os.utime(folder / 'opencode.db-shm', ns=(1, 1))
        check = homes.db_check(before, homes.real_opencode_db(root))
        assert check['written'] == [name]
        assert 'note' not in check


def test_no_change_is_neither_a_write_nor_a_note(tmp_path):
    _db_folder(tmp_path)
    before = homes.real_opencode_db(tmp_path)
    check = homes.db_check(before, homes.real_opencode_db(tmp_path))
    assert check == {'before': before, 'after': before, 'changed': [], 'written': []}


def test_held_constant_facts_of_a_session():
    facts = homes.held_constant('claude', {'TOOLFRAME_PYTHON': 'C:/Users/me/py/python.exe'})
    assert facts == {'model': homes.CLAUDE_MODEL, 'interpreter': 'C:/Users/me/py/python.exe'}
    assert homes.held_constant('opencode', {'TOOLFRAME_PYTHON': 'x'})['model'] == homes.OPENCODE_MODEL


def test_run_args_end_in_the_permission_setting():
    claude = homes.run_args('claude', 'go')
    assert ' '.join(claude).endswith(record.permission_setting('claude'))
    assert claude[:2] == ['-p', 'go']
    opencode = homes.run_args('opencode', 'go')
    assert ' '.join(opencode).startswith('run --standalone --auto')
    assert opencode[-1] == 'go'


def test_real_skill_names_as_each_harness_scans_them(tmp_path):
    for rel in ('.claude/skills/top/SKILL.md', '.claude/skills/group/x/nested/SKILL.md', '.agents/skills/a/SKILL.md'):
        path = tmp_path / rel
        path.parent.mkdir(parents=True)
        path.write_text('---\nname: ' + path.parent.name + '-n\n---\nbody\n', encoding='utf-8')
    claude, roots = homes.real_skill_names('claude', tmp_path)
    assert claude == ['top-n'] and len(roots) == 1
    opencode, roots = homes.real_skill_names('opencode', tmp_path)
    assert opencode == ['a-n', 'nested-n', 'top-n'] and len(roots) == 2


def test_credential_findings(tmp_path):
    (tmp_path / 'ok.json').write_text('{"token": "stub-not-a-key"}', encoding='utf-8')
    (tmp_path / '.credentials.json').write_text('{}', encoding='utf-8')
    (tmp_path / 'log.txt').write_text('key sk-ant-abcdefghijklmnop here', encoding='utf-8')
    found = homes.credential_findings(homes.home_files(tmp_path))
    assert len(found) == 2
    assert any('.credentials.json' in f for f in found) and any('log.txt' in f for f in found)


def test_task_and_prefix():
    assert homes.task_of(Path('C:/x/toolframe-probes/pr01')) == 'pr01'
    assert homes.probe_prefix('pr01') == 'p1' and homes.probe_prefix('pr07') == 'p7'


def test_settings_names_every_unset_variable():
    with pytest.raises(homes.SetupError) as info:
        homes.settings({'TOOLFRAME_RECORDS': 'x'})
    for name in homes.VARIABLES.values():
        if name != 'TOOLFRAME_RECORDS':
            assert name in str(info.value)


def test_ancestry_check(tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()
    env = {**os.environ, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': str(tmp_path / 'gitconfig')}
    (tmp_path / 'gitconfig').write_text('[user]\nname = t\nemail = t@example.invalid\n', encoding='utf-8')
    run = lambda *a: subprocess.run(['git', '-C', str(repo), *a], env=env, capture_output=True, text=True, check=True)  # noqa: E731
    run('init', '-q')
    run('commit', '-q', '--allow-empty', '--no-gpg-sign', '-m', 'one')
    sha = run('rev-parse', 'HEAD').stdout.strip()
    assert check_probe.ancestry_errors({'toolframe_sha': sha}, repo) == []
    assert check_probe.ancestry_errors({'toolframe_sha': 'f' * 40}, repo) != []


@pytest.mark.skipif(not os.environ.get('TOOLFRAME_CLAUDE_BIN'), reason='TOOLFRAME_CLAUDE_BIN is unset')
def test_read_version_of_the_claude_copy(tmp_path):
    version, output = homes.read_version(Path(os.environ['TOOLFRAME_CLAUDE_BIN']), tmp_path)
    assert version == record.PINNED['claude'], output


@pytest.mark.skipif(os.name != 'nt', reason='the DLL initialization status is a Windows exit code')
def test_run_process_retries_a_process_that_failed_to_initialize(tmp_path):
    import sys

    flag = tmp_path / 'seen'
    code = (
        'import os, pathlib, sys; p = pathlib.Path(sys.argv[1])\n'
        'if not p.exists():\n    p.write_text("x"); os._exit(-1073741502)\n'
        'print("second")'
    )
    out, err = tmp_path / 'out.txt', tmp_path / 'err.txt'
    exit_code, _ = homes.run_process(
        [sys.executable, '-c', code, str(flag)], env=os.environ, cwd=tmp_path, stdout=out, stderr=err
    )
    assert exit_code == 0
    assert out.read_text().strip() == 'second'


def test_python_text_is_the_variable_as_written():
    value = 'C:/Users/me/python/cpython-3.14.3-x/python.exe'
    assert homes.python_text({'TOOLFRAME_PYTHON': value}) == value


# ---- the profile variables: inside the home, never the owner's


PROFILE_NAMES = ('APPDATA', 'LOCALAPPDATA')


@pytest.mark.parametrize('harness', record.HARNESSES)
def test_appdata_and_localappdata_lie_inside_the_home_with_no_appdata_text(tmp_path, harness):
    environ = {**fake_environ(tmp_path), 'APPDATA': 'C:/Users/me/AppData/Roaming',
               'LOCALAPPDATA': 'C:/Users/me/AppData/Local'}
    home = homes.TestHome(tmp_path / 'home').create()
    env = homes.harness_env(home, harness=harness, stub_url='http://127.0.0.1:9', path='x', environ=environ)
    for name in PROFILE_NAMES:
        assert Path(env[name]).is_relative_to(home.dir), name
        assert Path(env[name]).is_dir(), name
        assert 'appdata' not in Path(env[name]).relative_to(home.dir).as_posix().lower(), name
    assert env['APPDATA'] != env['LOCALAPPDATA']


@pytest.mark.parametrize('harness', record.HARNESSES)
def test_homedrive_joined_with_homepath_names_the_profile_folder(tmp_path, harness):
    environ = {**fake_environ(tmp_path), 'HOMEDRIVE': 'C:', 'HOMEPATH': '\\Users\\me'}
    home = homes.TestHome(tmp_path / 'home').create()
    env = homes.harness_env(home, harness=harness, stub_url='http://127.0.0.1:9', path='x', environ=environ)
    assert env['HOMEDRIVE'] == home.profile.drive
    assert not env['HOMEPATH'].startswith(home.profile.drive)
    assert Path(env['HOMEDRIVE'] + env['HOMEPATH']) == home.profile


def test_uv_folders_raise_when_uv_is_not_found(monkeypatch):
    monkeypatch.setattr(homes, '_which', lambda name, environ=None: None)
    with pytest.raises(homes.SetupError, match='uv'):
        homes.uv_folders.__wrapped__()


def test_uv_folders_raise_when_uv_cannot_report_a_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(homes, '_which', lambda name, environ=None: tmp_path / 'uv.exe')
    monkeypatch.setattr(homes.subprocess, 'run',
                        lambda *a, **k: subprocess.CompletedProcess(a[0], 2, stdout='', stderr='no'))
    with pytest.raises(homes.SetupError, match='UV_CACHE_DIR'):
        homes.uv_folders.__wrapped__()


def test_the_uv_pins_stay_on_the_folders_uv_reports(tmp_path):
    environ = fake_environ(tmp_path)
    home = homes.TestHome(tmp_path / 'home').create()
    env = homes.harness_env(home, harness='opencode', stub_url='http://127.0.0.1:9', path='x', environ=environ)
    for name, value in homes.uv_folders().items():
        assert env[name] == value
    assert set(homes.uv_folders()) == {'UV_CACHE_DIR', 'UV_PYTHON_INSTALL_DIR'}


def test_an_offline_uv_run_in_the_harness_environment_resolves_the_managed_interpreter(tmp_path):
    """`uv run --no-project --python <TOOLFRAME_PYTHON's version>`, offline, with the harness environment less
    UV_PYTHON, resolves the managed interpreter TOOLFRAME_PYTHON names under UV_PYTHON_INSTALL_DIR."""
    python = os.environ.get('TOOLFRAME_PYTHON')
    if not python:
        pytest.skip('TOOLFRAME_PYTHON is unset')
    version = re.search(r'cpython-(\d+\.\d+\.\d+)', python.replace('\\', '/'))
    assert version, python
    home = homes.TestHome(tmp_path / 'home').create()
    uv = homes.copy_uv(tmp_path / 'uv-bin')
    path = homes.harness_path(tmp_path / 'shim', powershell=False, uv=uv)
    env = homes.harness_env(home, harness='opencode', stub_url='http://127.0.0.1:9', path=path)
    env.pop('UV_PYTHON')
    proc = subprocess.run([str(uv / 'uv.exe'), 'run', '--no-project', '--python', version.group(1), '--', 'python',
                           '-I', '-c', 'import sys; print(sys.executable)'], env=env, cwd=str(tmp_path),
                          capture_output=True, text=True, timeout=120, check=False)
    assert proc.returncode == 0, proc.stderr
    found = Path(proc.stdout.strip().splitlines()[-1])
    assert os.path.samefile(found, python)
    assert found.resolve().is_relative_to(Path(env['UV_PYTHON_INSTALL_DIR']).resolve())


# ---- a stand-in child through each opencode start path


STAND_IN = 'import json, os; print(json.dumps(dict(os.environ)))'
CLAUDE_NAMES = {'CLAUDE_CONFIG_DIR', 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC', 'CLAUDE_CODE_USE_POWERSHELL_TOOL'}


def stand_in_child(env: dict, cwd: Path) -> dict:
    """The environment a stand-in child (the toolframe Python printing it, never opencode) receives."""
    python = os.environ.get('TOOLFRAME_PYTHON') or os.sys.executable
    done = subprocess.run([python, '-I', '-c', STAND_IN], env=env, cwd=str(cwd), capture_output=True, text=True,
                          timeout=60, check=False)
    assert done.returncode == 0, done.stderr
    import json

    return json.loads(done.stdout)


def owner_paths(received: dict, allowed: list[Path]) -> list[str]:
    """Names whose value names a path under the owner's real profile folders outside the allowed folders; values are
    compared, never printed."""
    owner = [Path(os.environ[n]) for n in ('USERPROFILE', 'APPDATA', 'LOCALAPPDATA') if os.environ.get(n)]
    found = []
    for name, value in received.items():
        if name.startswith('UV_'):
            continue
        for part in re.split(r'[;,]', value):
            if not part or not re.match(r'^[A-Za-z]:[\\/]', part):
                continue
            path = Path(part)
            if any(path.is_relative_to(o) for o in owner) and not any(path.is_relative_to(a) for a in allowed):
                found.append(name)
    return found


def test_a_stand_in_child_of_the_session_runner_gets_exactly_the_allow_list(tmp_path):
    if not os.environ.get('TOOLFRAME_PYTHON'):
        pytest.skip('TOOLFRAME_PYTHON is unset')
    home = homes.TestHome(tmp_path / 'home').create()
    path = homes.harness_path(tmp_path / 'shim', powershell=False, uv=homes.copy_uv(tmp_path / 'uv-bin'))
    env = homes.harness_env(home, harness='opencode', stub_url='http://127.0.0.1:9', path=path)
    received = stand_in_child(env, tmp_path)
    assert set(received) - {'SYSTEMROOT'} <= set(env) | {'SYSTEMROOT'}
    assert {k for k in received if k.upper().startswith('CLAUDE_')} <= CLAUDE_NAMES
    assert homes.environment_problems(received) == []
    assert owner_paths(received, [tmp_path, Path(os.environ.get('TOOLFRAME_RECORDS', tmp_path))]) == []


def test_a_stand_in_child_of_the_launcher_s_test_profile_gets_the_allow_list_and_the_launcher_s_names(tmp_path):
    if not os.environ.get('TOOLFRAME_PYTHON'):
        pytest.skip('TOOLFRAME_PYTHON is unset')
    from tests.launcher.helpers import plugin_root, write_policy
    from toolframe.launcher import programs, render, run, token

    if not run.GIT_BASH.is_file():
        pytest.skip('Git Bash is not installed where the launcher fixes it')
    probes = tmp_path / 'probes'
    (probes / 'work').mkdir(parents=True)
    policy = write_policy(tmp_path / 'policy.toml', {
        'profile': 'test', 'test_roots': [str(probes)], 'opencode_bin': 'C:/x/opencode.exe',
        'plugin_roots': [str(plugin_root(tmp_path / 'plugins', 'demo'))]})
    found = run.plan(policy, tmp_path / 'home', probes / 'work', [], dict(os.environ))
    received = stand_in_child(found.env, probes / 'work')
    stand_in = homes.TestHome(tmp_path / 'home' / 'test-home')
    allow = set(homes.harness_env(stand_in, harness='opencode', stub_url='http://127.0.0.1:9', path='x'))
    launcher = {token.ENV, 'SHELL', 'TMPDIR', 'PYTHONDONTWRITEBYTECODE', *render.LAYERS_OFF, *render.WATCHER_OFF,
                *render.OPENCODE_SWITCHES, programs.VARIABLE.upper()}
    assert set(received) - {'SYSTEMROOT'} == (allow | launcher) - {'OPENCODE_CONFIG_DIR'} - {'SYSTEMROOT'}
    assert {k for k in received if k.upper().startswith('CLAUDE_')} <= CLAUDE_NAMES
    assert homes.environment_problems(received) == []
    assert owner_paths(received, [tmp_path, Path(os.environ.get('TOOLFRAME_RECORDS', tmp_path))]) == []
    for name in ('APPDATA', 'LOCALAPPDATA', 'USERPROFILE', 'HOME', 'TEMP'):
        assert Path(received[name]).is_relative_to(tmp_path / 'home'), name


def test_a_test_home_resets_credential_helpers_and_keeps_the_credential_manager_quiet(tmp_path):
    home = homes.TestHome(tmp_path / 'home').create()
    assert home.gitconfig.read_text(encoding='utf-8') == '[credential]\n\thelper =\n'
    env = homes.harness_env(home, harness='opencode', stub_url='http://127.0.0.1:9', path='x')
    assert env['GCM_INTERACTIVE'] == 'never'
