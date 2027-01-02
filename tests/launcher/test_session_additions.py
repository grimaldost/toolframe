"""What a start adds to the session: the policy's Python first on PATH, the variables the policy's `session_env`
names, and the start refused when a Python plugin's environment is not synced."""

from __future__ import annotations

import base64
import hashlib
import io
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from tests.launcher.helpers import ROOT, repo
from tests.launcher.test_plan import GIT_BASH, Scratch
from toolframe.launcher import policy as policy_mod
from toolframe.launcher import pyenv, setup, watch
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
    git = str(Path(shutil.which('git', path=s.environ['PATH'])).parent)
    s.environ['PATH'] = os.pathsep.join([ROOT + '/one', ROOT + '/two', git])
    found = real_plan(s, python=str(s.tmp / 'py' / 'python.exe'))
    assert path_entries(found.env)[1:] == [ROOT + '/one', ROOT + '/two', git]


# ---- session_env


def test_without_session_env_no_extra_variable_is_copied(s):
    s.environ['ALPHA_HOME'] = ROOT + '/Users/me/alpha'
    found = real_plan(s)
    assert 'ALPHA_HOME' not in found.env


def test_a_name_session_env_lists_is_copied_from_the_launcher_s_environment(s):
    s.environ['ALPHA_HOME'] = ROOT + '/Users/me/alpha'
    found = real_plan(s, session_env=['ALPHA_HOME'])
    assert found.env['ALPHA_HOME'] == ROOT + '/Users/me/alpha'


def test_session_env_is_read_in_the_test_profile_too(s):
    s.environ['ALPHA_HOME'] = ROOT + '/Users/me/alpha'
    found = s.plan(s.test_policy(session_env=['ALPHA_HOME']))
    assert found.env['ALPHA_HOME'] == ROOT + '/Users/me/alpha'


def test_a_listed_name_the_launcher_s_environment_lacks_is_not_set(s):
    found = real_plan(s, session_env=['BETA_HOME'])
    assert 'BETA_HOME' not in found.env


@pytest.mark.parametrize('name', ['OPENAI_API_KEY', 'GH_TOKEN', 'SOME_SECRET', 'DB_PASSWORD', 'GITHUB_TOKEN'])
def test_a_secret_looking_name_in_session_env_refuses_the_start(s, name):
    s.environ[name] = 'scratch-not-a-secret'
    with pytest.raises(Refused, match=f'session_env names {name}.*secret'):
        real_plan(s, session_env=[name])


@pytest.mark.parametrize('name', ['PATH', 'HOME', 'OPENCODE_DB', 'PYTHONPYCACHEPREFIX', 'GIT_CONFIG_GLOBAL',
                                  'TOOLFRAME_LAUNCH_TOKEN', 'OPENCODE_CONFIG_CONTENT'])
def test_a_name_the_launcher_sets_or_drops_in_session_env_refuses_the_start(s, name):
    s.environ[name] = ROOT + '/Users/me/x'
    with pytest.raises(Refused, match=f'session_env names {name}'):
        real_plan(s, session_env=[name])


@pytest.mark.parametrize('value', [['1BAD'], ['A B'], 'ALPHA_HOME', [''], [3]])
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


@pytest.mark.skipif(os.name != 'nt', reason='a virtual environment holds links here, which a start refuses for now')
def test_a_python_plugin_synced_by_the_shown_command_is_accepted(s):
    needs_uv()
    root = python_plugin(s.roots[0])
    env = {**s.environ, 'UV_PYTHON_DOWNLOADS': 'never'}
    done = subprocess.run(pyenv.sync_command(root), env=env, capture_output=True, text=True, timeout=300,
                          stdin=subprocess.DEVNULL)
    assert done.returncode == 0, done.stderr
    s.plan(s.test_policy())


@pytest.mark.skipif(os.name != 'nt', reason='a virtual environment holds links here, which a start refuses for now')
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


def hand_built_wheel(folder: Path, name: str) -> Path:
    """A wheel of one empty module, zipped by hand, so uv installs it with no build backend and no network."""
    files = {f'{name}/__init__.py': b'',
             f'{name}-0.1.0.dist-info/METADATA': f'Metadata-Version: 2.1\nName: {name}\nVersion: 0.1.0\n'.encode(),
             f'{name}-0.1.0.dist-info/WHEEL': b'Wheel-Version: 1.0\nGenerator: hand\nRoot-Is-Purelib: true\n'
                                              b'Tag: py3-none-any\n'}
    record = ''.join(f'{path},sha256={base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()},'
                     f'{len(data)}\n' for path, data in files.items())
    folder.mkdir(parents=True, exist_ok=True)
    wheel = folder / f'{name}-0.1.0-py3-none-any.whl'
    with zipfile.ZipFile(wheel, 'w') as archive:
        for path, data in files.items():
            archive.writestr(path, data)
        archive.writestr(f'{name}-0.1.0.dist-info/RECORD', record + f'{name}-0.1.0.dist-info/RECORD,,\n')
    return wheel


def plugin_with_a_dev_group(root: Path, wheel: Path) -> Path:
    """A Python plugin with a `dev` dependency group, whose MCP server is a script run by `uv run --project`."""
    (root / 'pyproject.toml').write_text(
        '[project]\nname = "%s"\nversion = "0.1.0"\nrequires-python = ">=3.12"\ndependencies = []\n\n'
        '[dependency-groups]\ndev = ["devonly"]\n\n[tool.uv]\npackage = false\n\n'
        '[tool.uv.sources]\ndevonly = { path = "%s" }\n' % (root.name, wheel.as_posix()), encoding='utf-8')
    (root / 'server.py').write_text('print("server up")\n', encoding='utf-8')
    return root


def stamps(root: Path) -> dict[str, tuple[int, int]]:
    return {p.relative_to(root).as_posix(): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(root.rglob('*')) if p.is_file()}


def test_a_plugin_server_started_by_uv_run_leaves_the_prepared_environment_as_it_was(s):
    # convoy and mantis-research start their MCP server with `uv run --project <root>`, which syncs the default
    # groups first: an environment prepared without the `dev` group gained it at the session's first start, and
    # the watch stopped the session.
    needs_uv()
    root = plugin_with_a_dev_group(s.roots[0], hand_built_wheel(s.tmp / 'wheels', 'devonly'))
    env = {**s.environ, 'UV_PYTHON_DOWNLOADS': 'never', 'UV_OFFLINE': '1'}
    assert setup.sync([root], env, io.StringIO()) == [root]
    pyenv.check_synced(root, env)
    before, stamped = watch.snapshot([root], []), stamps(root)
    started = subprocess.run([shutil.which('uv', path=env['PATH']), 'run', '--project', root.as_posix(), 'python',
                              (root / 'server.py').as_posix()], env=env, cwd=s.work, capture_output=True,
                             text=True, timeout=300, stdin=subprocess.DEVNULL, check=False)
    assert started.returncode == 0, started.stderr
    assert started.stdout.strip() == 'server up'
    assert watch.difference(before, watch.snapshot([root], [])) is None, started.stderr
    assert stamps(root) == stamped, started.stderr
    pyenv.check_synced(root, env)


def test_an_environment_prepared_without_the_dev_group_refuses_the_start(s):
    """`uv sync --no-dev` leaves what `uv run --project` would complete at the session's first start, writing into the
    plugin's folder: the start refuses it and shows the command that prepares it whole."""
    needs_uv()
    root = plugin_with_a_dev_group(s.roots[0], hand_built_wheel(s.tmp / 'wheels', 'devonly'))
    env = {**s.environ, 'UV_PYTHON_DOWNLOADS': 'never', 'UV_OFFLINE': '1'}
    uv = shutil.which('uv', path=env['PATH'])
    subprocess.run([uv, 'sync', '--no-dev', '--project', root.as_posix()], env=env, capture_output=True, timeout=300,
                   check=True, stdin=subprocess.DEVNULL)
    assert (root / '.venv' / 'pyvenv.cfg').is_file() and (root / 'uv.lock').is_file()
    with pytest.raises(Refused, match='not synced') as caught:
        pyenv.check_synced(root, env)
    assert pyenv.shown_command(root) in str(caught.value)
    assert setup.sync([root], env, io.StringIO()) == [root]
    pyenv.check_synced(root, env)


def test_a_plugin_without_a_pyproject_needs_no_environment(s):
    s.plan(s.test_policy())
    assert not (s.roots[0] / '.venv').exists()


# ---- session_env is a closed list: <NAME>_HOME of a plugin of plugin_roots


def named_plugins(s: Scratch, *names: str) -> None:
    from tests.launcher.helpers import plugin_root

    s.roots = [plugin_root(s.plugins, name) for name in names]


@pytest.mark.parametrize('name', ['FATHOM_HOME', 'CONVOY_HOME', 'MANTIS_HOME', 'MANTIS_RESEARCH_HOME'])
def test_the_home_variable_of_a_listed_plugin_is_copied(s, name):
    named_plugins(s, 'fathom', 'convoy', 'mantis-research')
    s.environ[name] = ROOT + '/Users/me/x'
    assert real_plan(s, session_env=[name]).env[name] == ROOT + '/Users/me/x'


@pytest.mark.parametrize('name', ['FATHOM_HOME', 'RESEARCH_HOME', 'MANTIS_RESEARCH_X_HOME', 'ALPHA_HOMES'])
def test_a_home_variable_of_no_listed_plugin_refuses_the_start(s, name):
    named_plugins(s, 'alpha', 'mantis-research')
    s.environ[name] = ROOT + '/Users/me/x'
    with pytest.raises(Refused, match=f'session_env names {name}'):
        real_plan(s, session_env=[name])


@pytest.mark.parametrize('name', ['SSH_AUTH_SOCK', 'PYTHONPATH', 'PYTHONHOME', 'UV_PROJECT_ENVIRONMENT',
                                  'UV_PYTHON_INSTALL_DIR', 'UV_INDEX_URL', 'SESSION_WORKFLOW_OWNER_ACTS_GATE',
                                  'SESSION_WORKFLOW_SERIES_GUARD', 'GCM_CREDENTIAL_STORE', 'NODE_OPTIONS',
                                  'NODE_TLS_REJECT_UNAUTHORIZED', 'SSL_CERT_FILE', 'GIT_SSH'])
@pytest.mark.parametrize('profile', ['test', 'real'])
def test_a_name_outside_the_closed_list_refuses_the_start(s, name, profile):
    s.environ[name] = ROOT + '/Users/me/x'
    with pytest.raises(Refused, match=f'session_env names {name}'):
        if profile == 'real':
            real_plan(s, session_env=[name])
        else:
            s.plan(s.test_policy(session_env=[name]))


def test_a_plugin_home_name_the_launcher_already_sets_refuses_the_start(s):
    # A plugin named `xdg-config` puts XDG_CONFIG_HOME on the closed list; the owner's value must not replace the
    # isolated home's.
    named_plugins(s, 'xdg-config')
    s.environ['XDG_CONFIG_HOME'] = ROOT + '/Users/me/x'
    with pytest.raises(Refused, match='session_env names XDG_CONFIG_HOME, which the launcher sets itself'):
        real_plan(s, session_env=['XDG_CONFIG_HOME'])


# ---- the secret-name pattern, for session_env and for the environment check


SECRET_NAMES = ['PGPASSWORD', 'MYSQL_PWD', 'APIKEY', 'TOKEN', 'GOOGLE_APPLICATION_CREDENTIALS', 'AWS_ACCESS_KEY_ID',
                'NPM_CONFIG__AUTH', 'DB_PASSWD', 'AWS_SECRET_ACCESS_KEY', 'GITHUB_TOKEN', 'api_key', 'GH_HOST',
                # More secret words, and names that go on after the secret word.
                'PASSPHRASE', 'GPG_PASSPHRASE', 'SSHPASS', 'JWT', 'PRIVATE_KEY_PEM', 'PEM', 'GITHUB_TOKEN_FILE',
                'DB_PASSWORD_PATH', 'OPENAI_API_KEY_FILE', 'HF_TOKEN_PATH', 'AWS_SESSION_TOKEN_EXPIRY']


@pytest.mark.parametrize('name', SECRET_NAMES)
def test_a_secret_name_is_refused_by_the_environment_check(name):
    from toolframe.launcher import render

    with pytest.raises(Refused, match=name):
        render.check_secret_names({name: 'x'}, set())


@pytest.mark.parametrize('name', SECRET_NAMES)
def test_a_secret_name_in_session_env_is_refused_at_load(tmp_path, name):
    from tests.launcher.test_policy import ENV, make_test_policy

    with pytest.raises(Refused, match=f'session_env names {name}.*secret'):
        policy_mod.load(make_test_policy(tmp_path, session_env=[name]), ENV)


def test_the_working_folder_variables_are_not_secrets():
    from toolframe.launcher import render

    render.check_secret_names({'PWD': '/c/Users/me', 'OLDPWD': '/c', 'GH_CONFIG_DIR': 'x', 'PATH': 'x',
                               'NUMBER_OF_PROCESSORS': '8'}, set())


def test_names_that_only_contain_a_secret_word_inside_another_word_are_not_secrets():
    from toolframe.launcher import render

    # GIT_CONFIG_KEY_0 is the command-scope reset the none mode sets; a numbered suffix is no secret word's suffix.
    render.check_secret_names({'GIT_CONFIG_KEY_0': 'credential.helper', 'UV_KEYRING_PROVIDER': 'disabled',
                               'TOKENIZERS_PARALLELISM': 'false', 'GIT_AUTHOR_NAME': 'x', 'GIT_ASKPASS': 'x'}, set())


# ---- the synced check: a lock is required, and the launcher's uv variables are not the session's


@pytest.mark.skipif(os.name != 'nt', reason='a virtual environment holds links here, which a start refuses for now')
def test_a_python_plugin_with_no_lock_refuses_the_start(s):
    needs_uv()
    root = python_plugin(s.roots[0])
    env = {**s.environ, 'UV_PYTHON_DOWNLOADS': 'never'}
    subprocess.run(pyenv.sync_command(root), env=env, capture_output=True, timeout=300, check=True,
                   stdin=subprocess.DEVNULL)
    (root / 'uv.lock').unlink()
    with pytest.raises(Refused, match=r'alpha.*uv\.lock'):
        s.plan(s.test_policy())
    assert not (root / 'uv.lock').exists()


@pytest.mark.skipif(os.name != 'nt', reason='a virtual environment holds links here, which a start refuses for now')
def test_the_synced_check_runs_without_the_launcher_s_uv_variables(s, monkeypatch):
    needs_uv()
    root = python_plugin(s.roots[0])
    env = {**s.environ, 'UV_PYTHON_DOWNLOADS': 'never'}
    subprocess.run(pyenv.sync_command(root), env=env, capture_output=True, timeout=300, check=True,
                   stdin=subprocess.DEVNULL)
    s.environ.update(UV_PROJECT_ENVIRONMENT=str(s.tmp / 'another-venv'), VIRTUAL_ENV=str(s.tmp / 'another-venv'))
    seen = []
    real_run = subprocess.run

    def spy(command, *args, **kwargs):
        if '--check' in command:
            seen.append(kwargs.get('env') or {})
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(pyenv.subprocess, 'run', spy)
    real_plan(s)
    assert seen, 'the synced check did not run'
    for env in seen:
        assert not [k for k in env if k.upper() in ('UV_PROJECT_ENVIRONMENT', 'VIRTUAL_ENV')], sorted(env)
