"""What a start adds to the session: the policy's Python first on PATH, the variables the policy's `session_env`
names, and the start refused when a Python plugin's environment is not synced."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.launcher.helpers import repo
from tests.launcher.test_plan import GIT_BASH, Scratch
from toolframe.launcher import policy as policy_mod
from toolframe.launcher import pyenv
from toolframe.launcher.policy import Refused

pytestmark = pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it')


@pytest.fixture
def s(tmp_path):
    return Scratch(tmp_path)


def real_plan(s: Scratch, **fields):
    work = repo(s.tmp / 'daily' / 'r', s.environ, remote='http://127.0.0.1:9/r.git')
    return s.plan(s.real_policy(**fields), home=s.tmp / 'realhome', workdir=work)


def path_entries(env: dict) -> list[str]:
    value = next(v for k, v in env.items() if k.upper() == 'PATH')
    return value.split(os.pathsep)


# ---- the policy's python first on the session's PATH


def test_the_folder_of_the_policy_s_python_comes_first_on_the_real_session_s_path(s):
    python = s.tmp / 'py' / 'python.exe'
    found = real_plan(s, python=str(python))
    assert path_entries(found.env)[0] == str(python.parent)


def test_the_rest_of_the_real_session_s_path_is_the_launcher_s(s):
    s.environ['PATH'] = os.pathsep.join(['C:/one', 'C:/two'])
    found = real_plan(s, python=str(s.tmp / 'py' / 'python.exe'))
    assert path_entries(found.env)[1:] == ['C:/one', 'C:/two']


# ---- session_env


def test_without_session_env_no_extra_variable_is_copied(s):
    s.environ['FATHOM_HOME'] = 'C:/Users/me/fathom'
    found = real_plan(s)
    assert 'FATHOM_HOME' not in found.env


def test_a_name_session_env_lists_is_copied_from_the_launcher_s_environment(s):
    s.environ['FATHOM_HOME'] = 'C:/Users/me/fathom'
    found = real_plan(s, session_env=['FATHOM_HOME'])
    assert found.env['FATHOM_HOME'] == 'C:/Users/me/fathom'


def test_session_env_is_read_in_the_test_profile_too(s):
    s.environ['FATHOM_HOME'] = 'C:/Users/me/fathom'
    found = s.plan(s.test_policy(session_env=['FATHOM_HOME']))
    assert found.env['FATHOM_HOME'] == 'C:/Users/me/fathom'


def test_a_listed_name_the_launcher_s_environment_lacks_is_not_set(s):
    found = real_plan(s, session_env=['ABSENT_NAME_FOR_THE_TEST'])
    assert 'ABSENT_NAME_FOR_THE_TEST' not in found.env


@pytest.mark.parametrize('name', ['OPENAI_API_KEY', 'GH_TOKEN', 'SOME_SECRET', 'DB_PASSWORD', 'GITHUB_TOKEN'])
def test_a_secret_looking_name_in_session_env_refuses_the_start(s, name):
    s.environ[name] = 'scratch-not-a-secret'
    with pytest.raises(Refused, match=f'session_env names {name}.*secret'):
        real_plan(s, session_env=[name])


@pytest.mark.parametrize('name', ['PATH', 'HOME', 'OPENCODE_DB', 'PYTHONPYCACHEPREFIX', 'GIT_CONFIG_GLOBAL',
                                  'TOOLFRAME_LAUNCH_TOKEN', 'OPENCODE_CONFIG_CONTENT'])
def test_a_name_the_launcher_sets_or_drops_in_session_env_refuses_the_start(s, name):
    s.environ[name] = 'C:/Users/me/x'
    with pytest.raises(Refused, match=f'session_env names {name}'):
        real_plan(s, session_env=[name])


@pytest.mark.parametrize('value', [['1BAD'], ['A B'], 'FATHOM_HOME', [''], [3]])
def test_session_env_that_is_not_a_list_of_variable_names_is_refused(tmp_path, value):
    from tests.launcher.test_policy import ENV, make_test_policy

    with pytest.raises(Refused, match='session_env'):
        policy_mod.load(make_test_policy(tmp_path, session_env=value), ENV)


# ---- a Python plugin whose environment is not synced


def python_plugin(root: Path) -> Path:
    (root / 'pyproject.toml').write_text('[project]\nname = "%s"\nversion = "0.1.0"\nrequires-python = ">=3.12"\n'
                                         'dependencies = []\n\n[tool.uv]\npackage = false\n' % root.name,
                                         encoding='utf-8')
    return root


def needs_uv():
    if shutil.which('uv') is None:
        pytest.skip('uv is not on PATH')


def test_a_python_plugin_with_no_environment_refuses_the_start_naming_it_and_the_sync_command(s):
    root = python_plugin(s.roots[0])
    with pytest.raises(Refused) as caught:
        s.plan(s.test_policy())
    text = str(caught.value)
    assert 'alpha' in text and 'not synced' in text
    assert pyenv.shown_command(root) in text
    assert not (root / '.venv').exists()


def test_a_python_plugin_synced_by_the_shown_command_is_accepted(s):
    needs_uv()
    root = python_plugin(s.roots[0])
    env = {**s.environ, 'UV_PYTHON_DOWNLOADS': 'never'}
    done = subprocess.run(pyenv.sync_command(root), env=env, capture_output=True, text=True, timeout=300,
                          stdin=subprocess.DEVNULL)
    assert done.returncode == 0, done.stderr
    s.plan(s.test_policy())


def test_a_python_plugin_whose_environment_lags_its_lock_refuses_the_start(s):
    needs_uv()
    root = python_plugin(s.roots[0])
    env = {**s.environ, 'UV_PYTHON_DOWNLOADS': 'never'}
    subprocess.run(pyenv.sync_command(root), env=env, capture_output=True, timeout=300, check=True,
                   stdin=subprocess.DEVNULL)
    # The environment's Python no longer satisfies the project: uv's check reports it out of date.
    text = (root / 'pyproject.toml').read_text(encoding='utf-8').replace('>=3.12', '>=3.99')
    (root / 'pyproject.toml').write_text(text, encoding='utf-8')
    with pytest.raises(Refused, match='not synced'):
        s.plan(s.test_policy())


def test_a_plugin_without_a_pyproject_needs_no_environment(s):
    s.plan(s.test_policy())
    assert not (s.roots[0] / '.venv').exists()
