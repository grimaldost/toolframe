"""Test homes: the allow-list environment, the PATH with no real pip, the run command lines."""

from __future__ import annotations

import os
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
    }


def test_environment_holds_the_spec_variables_inside_the_home(tmp_path):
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
    assert str(tmp_path / 'tools' / 'uv') not in homes.harness_path(shim, powershell=True, uv=False, environ=environ)


def test_path_refuses_a_folder_holding_pip(tmp_path):
    environ = fake_environ(tmp_path)
    (tmp_path / 'tools' / 'git' / 'pip3.exe').write_bytes(b'MZ')
    with pytest.raises(homes.SetupError, match='pip'):
        homes.harness_path(tmp_path / 'shim', powershell=True, environ=environ)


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
