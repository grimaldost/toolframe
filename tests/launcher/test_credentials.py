"""Pushes against a loopback authenticated remote under the launcher's environment, in every credential mode and in
the test profile, with fake credential managers first on PATH that leave a marker when called. The machine's Git
Credential Manager is never reachable: the planted configurations name the helper `fakemanager`, which only the fake
answers, and every environment carries GIT_CONFIG_NOSYSTEM or a scratch system file, a scratch global file and the
empty helper reset."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.launcher.helpers import OWNER, TOKEN, LoopbackGitServer, git, repo
from tests.launcher.test_plan import GIT_BASH, Scratch

pytestmark = pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it')


@pytest.fixture
def setup(tmp_path):
    s = Scratch(tmp_path)
    server = LoopbackGitServer(tmp_path / 'server')
    fake = tmp_path / 'fake-bin'
    fake.mkdir()
    marker = tmp_path / 'credential-manager-called.txt'
    for name in ('git-credential-manager', 'git-credential-fakemanager'):
        (fake / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{marker.as_posix()}"\nexit 0\n', encoding='utf-8',
                                 newline='\n')
    owner_helper = tmp_path / 'owner-helper.sh'
    owner_helper.write_text(f'#!/bin/sh\ntest "$1" = get || exit 0\necho username={OWNER[0]}\necho password={OWNER[1]}\n',
                            encoding='utf-8', newline='\n')
    # none and token include a global file naming the manager first; owner mode uses the owner's global helpers by
    # design, so its global file names only the owner's helper, and the manager sits in the scratch system file.
    (tmp_path / 'global').write_text(
        f'[credential]\n\thelper = fakemanager\n\thelper = "!sh \\"{owner_helper.as_posix()}\\""\n', encoding='utf-8')
    (tmp_path / 'owner-global').write_text(f'[credential]\n\thelper = "!sh \\"{owner_helper.as_posix()}\\""\n',
                                           encoding='utf-8')
    (tmp_path / 'system').write_text('[credential]\n\thelper = fakemanager\n\thelper = manager-not-used\n',
                                     encoding='utf-8')
    (tmp_path / 'token.txt').write_text(TOKEN + '\n', encoding='utf-8')
    yield s, server, fake, marker
    server.stop()


def push(work: Path, env: dict, fake: Path, ref: str) -> subprocess.CompletedProcess:
    env = {**env, 'PATH': str(fake) + ';' + env['PATH']}
    for name in ('GIT_CONFIG_GLOBAL',):
        assert Path(env[name]).is_file()
    assert env.get('GIT_CONFIG_NOSYSTEM') == '1' or Path(env['GIT_CONFIG_SYSTEM']).is_file()
    return subprocess.run(['git', 'push', 'origin', f'HEAD:refs/heads/{ref}'], cwd=str(work), env=env,
                          capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)


@pytest.mark.parametrize('mode, pushed', [('none', False), ('token', True), ('owner', True)])
def test_a_push_in_each_credential_mode_never_calls_a_credential_manager(setup, mode, pushed):
    s, server, fake, marker = setup
    work = repo(s.tmp / 'daily' / 'r', s.environ, remote=server.url)
    fields = {'hosts': ['127.0.0.1'], 'git_global_config': str(s.tmp / 'global')}
    if mode == 'token':
        fields['token_file'] = str(s.tmp / 'token.txt')
    if mode == 'owner':
        fields.update(git_system_config=str(s.tmp / 'system'), git_global_config=str(s.tmp / 'owner-global'))
    found = s.plan(s.real_policy(credential=mode, **fields), home=s.tmp / 'realhome', workdir=work)
    done = push(work, found.env, fake, f'feature-{mode}')
    assert not marker.exists(), marker.read_text(encoding='utf-8')
    assert (done.returncode == 0) is pushed, done.stderr
    users = [entry['user'] for entry in server.log if entry['user']]
    assert users == ([] if not pushed else ['x-access-token'] * len(users) if mode == 'token' else [OWNER[0]] * len(users))


def test_a_push_in_the_test_profile_never_calls_a_credential_manager(setup):
    s, server, fake, marker = setup
    found = s.plan(s.test_policy())
    work = s.work
    git(['init', '-q', '-b', 'main', str(work)], work, s.environ)
    git(['-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '--allow-empty', '-m', 'x'], work,
        s.environ)
    git(['remote', 'add', 'origin', server.url], work, s.environ)
    done = push(work, found.env, fake, 'feature-test')
    assert not marker.exists(), marker.read_text(encoding='utf-8')
    assert done.returncode != 0
    assert not any(entry['user'] for entry in server.log)
