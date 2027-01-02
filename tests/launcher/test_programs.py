"""The programs the launcher runs are found by absolute path, never in the current folder or inside a root.

Every test here runs with `NoDefaultCurrentDirectoryInExePath` removed from this test process's environment, as on
a Windows account that never set it: with it set, Windows skips the current folder and the defect stays hidden.
"""

from __future__ import annotations

import io
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.launcher.helpers import repo
from tests.launcher.planted import plant, ran
from tests.launcher.test_plan import GIT_BASH, Scratch
from tests.launcher.test_session_additions import python_plugin
from toolframe.launcher import programs, pyenv, run, setup
from toolframe.launcher.policy import Refused

pytestmark = pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it')
VARIABLE = 'NoDefaultCurrentDirectoryInExePath'


@pytest.fixture(autouse=True)
def no_variable(monkeypatch):
    monkeypatch.delenv(VARIABLE, raising=False)


@pytest.fixture
def s(tmp_path):
    return Scratch(tmp_path)


def real_uv() -> Path:
    found = shutil.which('uv', path=os.environ.get('PATH'))
    if found is None or not os.path.isabs(found):
        pytest.skip('uv is not on an absolute PATH entry')
    return Path(found)


def synced(root: Path, environ: dict) -> Path:
    """A Python plugin at `root`, synced by uv (which writes its uv.lock)."""
    python_plugin(root)
    done = subprocess.run([str(real_uv()), 'sync', '--project', str(root)],
                          env={**environ, 'UV_PYTHON_DOWNLOADS': 'never'}, capture_output=True, text=True,
                          timeout=300, stdin=subprocess.DEVNULL, check=False)
    assert done.returncode == 0, done.stderr
    assert (root / 'uv.lock').is_file()
    return root


@pytest.mark.skipif(os.name != 'nt', reason='only Windows looks for a program in the current folder')
def test_this_process_would_look_in_the_current_folder():
    import _winapi

    assert VARIABLE not in os.environ
    assert _winapi.NeedCurrentDirectoryForExePath('uv') is True


# ---- the current folder


def test_the_synced_check_never_runs_a_uv_planted_in_the_current_folder(s, monkeypatch, marker_exe):
    root = synced(s.roots[0], s.environ)
    planted = s.tmp / 'cwd'
    plant(planted, marker_exe)
    monkeypatch.chdir(planted)
    try:
        pyenv.check_synced(root, dict(s.environ))
    except Refused:
        pass
    assert ran(planted) == []


def test_a_start_never_runs_a_git_planted_in_the_working_folder(s, monkeypatch, marker_exe):
    # The test profile's homes find their own uv copy by a search of their own, so no uv is planted here; the
    # command-line cell (test_planted_live) plants all four.
    plant(s.work, marker_exe, names=('git', 'rg', 'bash'))
    monkeypatch.chdir(s.work)
    try:
        # In this process the variable stays removed, so the test homes' own search may name the planted folder;
        # then the start refuses, which is also no planted program run.
        s.plan(s.test_policy())
    except Refused:
        pass
    assert ran(s.work) == []


def test_a_real_start_never_runs_a_program_planted_in_its_repository(s, monkeypatch, marker_exe):
    work = repo(s.tmp / 'daily' / 'r', s.environ, remote='https://forge.invalid/r.git')
    synced(s.roots[0], s.environ)
    plant(work, marker_exe)
    s.environ['PATH'] = os.pathsep.join(['.', s.environ['PATH']])
    monkeypatch.chdir(work)
    with pytest.raises(Refused, match='a program the session starts by name'):
        s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=work)
    assert ran(work) == []


def test_setup_never_runs_or_names_a_program_planted_in_the_current_folder(tmp_path, monkeypatch, marker_exe):
    from tests.launcher.test_setup import Owner

    owner = Owner(tmp_path, python_plugin='gamma')
    planted = tmp_path / 'cwd'
    plant(planted, marker_exe, names=('git', 'uv', 'opencode'))
    real_uv()
    monkeypatch.chdir(planted)
    try:
        setup.run(owner.base, environ=owner.environ, pins=owner.pins, python=owner.python, opencode_bin=None,
                  out=io.StringIO(), source=str(owner.source))
    finally:
        assert ran(planted) == []
    named = owner.policy()['opencode_bin']
    assert named.startswith(setup.FILL_IN) or (os.path.isabs(named) and not Path(named).is_relative_to(planted)), named


# ---- a program inside a root


def test_a_git_inside_a_root_refuses_the_start(s, marker_exe):
    work = repo(s.tmp / 'daily' / 'r', s.environ, remote='https://forge.invalid/r.git')
    bin_folder = s.tmp / 'daily' / 'bin'
    plant(bin_folder, marker_exe, names=('git',))
    s.environ['PATH'] = os.pathsep.join([str(bin_folder), s.environ['PATH']])
    with pytest.raises(Refused, match=r'git.*inside the root'):
        s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=work)
    assert ran(bin_folder) == []


def test_a_uv_inside_a_root_refuses_the_start(s, marker_exe):
    work = repo(s.tmp / 'daily' / 'r', s.environ, remote='https://forge.invalid/r.git')
    synced(s.roots[0], s.environ)
    bin_folder = s.tmp / 'daily' / 'bin'
    plant(bin_folder, marker_exe, names=('uv',))
    s.environ['PATH'] = os.pathsep.join([str(bin_folder), s.environ['PATH']])
    with pytest.raises(Refused, match=r'uv.*inside the root'):
        s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=work)
    assert ran(bin_folder) == []


@pytest.mark.skipif(os.name != 'nt', reason='the planted programs are .cmd files')
def test_a_program_is_resolved_from_absolute_path_entries_only(tmp_path, monkeypatch):
    from toolframe.launcher import programs

    planted = tmp_path / 'cwd'
    plant(planted, None, names=('tool',))
    elsewhere = tmp_path / 'bin'
    plant(elsewhere, None, names=('tool',))
    monkeypatch.chdir(planted)
    found = programs.resolve('tool', {'PATH': os.pathsep.join(['.', '', 'relative', str(elsewhere)]),
                                      'PATHEXT': '.EXE;.CMD'})
    assert found == elsewhere / 'tool.cmd'
    with pytest.raises(Refused, match='not on PATH'):
        programs.resolve('tool', {'PATH': '.', 'PATHEXT': '.CMD'})


# ---- the variable, in the launcher and in the session


@pytest.mark.parametrize('profile', ['test', 'real'])
@pytest.mark.parametrize('given', [None, '0'])
def test_the_session_environment_carries_the_variable_fixed_at_1(s, profile, given):
    if given is not None:
        s.environ[VARIABLE] = given
    if profile == 'test':
        env = s.plan(s.test_policy()).env
    else:
        env = s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=s.tmp / 'daily').env
    assert [v for k, v in env.items() if k.upper() == VARIABLE.upper()] == ['1']


def test_the_command_line_sets_the_variable_in_its_own_process_at_entry(tmp_path):
    from toolframe.launcher.__main__ import main

    # record-policy of a test policy starts no process and reaches no module that sets the variable itself.
    path = Scratch(tmp_path).test_policy()
    assert main(['record-policy', '--policy', str(path)]) == 0
    assert os.environ.get(VARIABLE) == '1'


# ---- opencode's own runtime looks in the folder it starts a program in: such files refuse the start


@pytest.mark.parametrize('name', ['rg.exe', 'git.cmd', 'uv.bat', 'bash.exe', 'node.com',
                                  *(['GIT.EXE'] if os.name == 'nt' else [])])
def test_a_file_named_like_a_program_in_the_working_folder_refuses_the_start(s, name):
    (s.work / name).write_text('stand-in\n', encoding='utf-8')
    with pytest.raises(Refused, match='a program the session starts by name'):
        s.plan(s.test_policy())


def test_a_file_named_like_a_program_at_the_work_tree_top_refuses_a_start_below_it(s):
    work = repo(s.work / 'r', s.environ)
    (work / 'sub').mkdir()
    (work / 'git.exe').write_text('stand-in\n', encoding='utf-8')
    with pytest.raises(Refused, match=r'git\.exe is named like git'):
        s.plan(s.test_policy(), workdir=work / 'sub')


def test_a_file_named_like_a_program_one_folder_down_does_not_refuse(s):
    work = repo(s.work / 'r', s.environ)
    (work / 'tools').mkdir()
    (work / 'tools' / 'rg.exe').write_text('stand-in\n', encoding='utf-8')
    (work / 'git.txt').write_text('not a program\n', encoding='utf-8')
    s.plan(s.test_policy(), workdir=work)


def test_a_file_named_like_a_program_appearing_in_a_session_folder_stops_the_session(s):
    from toolframe.launcher import run

    work = repo(s.work / 'r', s.environ)
    (work / 'sub').mkdir()
    found = s.plan(s.test_policy(), workdir=work / 'sub')
    watch = run.watched(found)
    assert watch.check() is None
    (work / 'rg.exe').write_text('stand-in\n', encoding='utf-8')
    assert 'rg.exe' in (watch.check() or '') and 'appeared' in watch.check()


# ---- uvx, which engineering-discipline's formatter runs and whose absence the hook keeps to itself


def formatting_session(s, *, uvx: bool):
    """A planned session whose PATH holds uv (copied from the one folder that has it), with uvx beside it or not, and a
    plugin root that carries the formatter."""
    tools = s.tmp / 'uv-folder'
    tools.mkdir()
    ending = '.exe' if os.name == 'nt' else ''
    for name in ('uv', *(['uvx'] if uvx else [])):
        (tools / f'{name}{ending}').write_bytes(b'')
        (tools / f'{name}{ending}').chmod(0o755)
    kept = [p for p in s.environ['PATH'].split(os.pathsep) if p and not (Path(p) / f'uv{ending}').is_file()]
    s.environ['PATH'] = os.pathsep.join([str(tools), *kept])
    found = s.plan(s.test_policy())
    assert programs.resolve('uv', found.env)
    hook = Path(found.policy.plugin_roots[0]) / 'hooks' / 'ruff_format.py'
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text('', encoding='utf-8')
    return found, hook


def test_a_start_with_no_uvx_says_that_no_python_file_will_be_formatted(s):
    found, _ = formatting_session(s, uvx=False)
    assert [line for line in run.notices(found) if 'uvx' in line] == [
        "launcher: loss: no uvx on the session's PATH, so no Python file a session writes is formatted: the hook "
        'ruff_format runs `uvx ruff` and says nothing when it is absent (uv\'s installer puts uvx beside uv)']


def test_a_start_with_uvx_or_with_no_formatter_says_nothing_about_it(s):
    found, hook = formatting_session(s, uvx=True)
    assert [line for line in run.notices(found) if 'uvx' in line] == []
    hook.unlink()
    found.env = {**found.env, 'PATH': ''}
    assert [line for line in run.notices(found) if 'uvx' in line] == []
