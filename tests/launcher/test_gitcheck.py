"""The repository start checks, on scratch repositories with loopback or `.invalid` remotes only."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tests.launcher.helpers import ROOT, git, git_env, plugin_root, repo, write_policy
from toolframe.launcher import gitcheck, policy
from toolframe.launcher.policy import Refused

LOOPBACK = 'http://127.0.0.1:9/scratch.git'
HTTPS = 'https://example.invalid/o/r.git'


def load(tmp_path: Path, **fields) -> policy.Policy:
    base = {'profile': 'real', 'roots': [str(tmp_path / 'daily')], 'boundary': 'same-user', 'credential': 'none',
            'opencode_bin': ROOT + '/Users/me/opencode.exe', 'plugin_roots': [str(plugin_root(tmp_path / 'plugins'))],
            'python': ROOT + '/Users/me/python/python.exe'}
    return policy.load(write_policy(tmp_path / 'policy.toml', {**base, **fields}), {})


def make_test_load(tmp_path: Path) -> policy.Policy:
    return policy.load(write_policy(tmp_path / 'policy.toml', {
        'profile': 'test', 'test_roots': [str(tmp_path / 'daily')],
        'plugin_roots': [str(plugin_root(tmp_path / 'plugins'))]}), {'TOOLFRAME_OPENCODE_BIN': ROOT + '/x/o.exe'})


@pytest.fixture
def env(tmp_path):
    return git_env(tmp_path)


def test_an_https_remote_passes_in_none(tmp_path, env):
    work = repo(tmp_path / 'daily' / 'r', env, remote=HTTPS)
    seen = gitcheck.check(load(tmp_path), work, env)
    assert seen[0]['remotes'] == {'origin': True}


@pytest.mark.parametrize('url', ['git@example.invalid:o/r.git', 'ssh://example.invalid/o/r.git',
                                 'http://example.invalid/o/r.git', 'file:///C:/x/r.git', ROOT + '/x/bare.git'])
def test_none_and_token_refuse_a_remote_neither_https_nor_loopback_http(tmp_path, env, url):
    work = repo(tmp_path / 'daily' / 'r', env, remote=url)
    for mode in ('none', 'token'):
        extra = {'token_file': str(tmp_path / 't')} if mode == 'token' else {}
        with pytest.raises(Refused):
            gitcheck.check(load(tmp_path, credential=mode, **extra), work, env)


def test_a_url_carrying_user_information_is_refused(tmp_path, env):
    work = repo(tmp_path / 'daily' / 'r', env, remote='https://user:secret@example.invalid/o/r.git')
    with pytest.raises(Refused, match='user information'):
        gitcheck.check(load(tmp_path), work, env)


def test_an_insteadof_to_ssh_in_the_included_global_file_is_refused(tmp_path, env):
    work = repo(tmp_path / 'daily' / 'r', env, remote=HTTPS)
    included = tmp_path / 'included'
    included.write_text('[url "ssh://git@example.invalid/"]\n\tinsteadOf = https://example.invalid/\n',
                        encoding='utf-8')
    (tmp_path / 'gitconfig-empty').write_text(f'[include]\n\tpath = {included.as_posix()}\n', encoding='utf-8')
    with pytest.raises(Refused):
        gitcheck.check(load(tmp_path), work, env)


def test_token_and_owner_refuse_a_non_loopback_https_remote(tmp_path, env):
    work = repo(tmp_path / 'daily' / 'r', env, remote=HTTPS)
    for mode, extra in (('token', {'token_file': str(tmp_path / 't')}), ('owner', {'git_global_config': str(tmp_path / 'g')})):
        with pytest.raises(Refused, match='loopback'):
            gitcheck.check(load(tmp_path, credential=mode, **extra), work, env)


def test_token_accepts_a_loopback_http_remote(tmp_path, env):
    work = repo(tmp_path / 'daily' / 'r', env, remote=LOOPBACK)
    assert gitcheck.check(load(tmp_path, credential='token', token_file=str(tmp_path / 't')), work, env)


@pytest.mark.parametrize('key, value', [('credential.helper', 'store'), ('url.https://x.invalid/.insteadOf', 'y'),
                                        ('include.path', ROOT + '/x/cfg'), ('http.extraheader', 'X: y'),
                                        ('http.https://x.invalid/.extraheader', 'X: y'), ('core.sshCommand', 'ssh'),
                                        ('core.fsmonitor', 'x'), ('core.pager', 'less'), ('core.editor', 'vi'),
                                        ('core.askPass', 'x'), ('sequence.editor', 'vi'), ('filter.lfs.clean', 'x'),
                                        ('diff.bin.textconv', 'x'), ('core.hooksPath', ROOT + '/outside/hooks')])
def test_a_local_key_that_runs_a_program_or_reaches_a_credential_is_refused_in_every_mode(tmp_path, env, key, value):
    work = repo(tmp_path / 'daily' / 'r', env, remote=LOOPBACK)
    git(['config', '--local', key, value], work, env)
    with pytest.raises(Refused, match='repository'):
        gitcheck.check(load(tmp_path, credential='token', token_file=str(tmp_path / 't')), work, env)
    with pytest.raises(Refused, match='repository'):
        gitcheck.check(make_test_load(tmp_path), work, env)


def hooks_repo(tmp_path: Path, env: dict) -> Path:
    work = repo(tmp_path / 'daily' / 'r', env, remote=HTTPS)
    (work / '.githooks').mkdir()
    (work / '.githooks' / 'pre-push').write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
    git(['add', '.githooks'], work, env)
    git(['-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m', 'hooks'], work, env)
    git(['config', '--local', 'core.hooksPath', '.githooks'], work, env)
    return work


def test_a_tracked_clean_hooks_path_starts(tmp_path, env):
    work = hooks_repo(tmp_path, env)
    assert gitcheck.check(load(tmp_path), work, env)


def test_a_tracked_hooks_path_with_an_untracked_file_is_refused(tmp_path, env):
    work = hooks_repo(tmp_path, env)
    (work / '.githooks' / 'extra').write_text('x', encoding='utf-8')
    with pytest.raises(Refused, match='not clean'):
        gitcheck.check(load(tmp_path), work, env)


def test_a_hooks_path_committed_with_crlf_conversion_is_clean_under_the_session_configuration(tmp_path, env):
    # A clone made with the machine's core.autocrlf=true holds CRLF hooks over LF blobs; the session reads no system
    # file, so a stat refresh must not turn the same content into a change.
    work = repo(tmp_path / 'daily' / 'r', env, remote=HTTPS)
    (work / '.githooks').mkdir()
    (work / '.githooks' / 'pre-commit').write_bytes(b'#!/bin/sh\r\nexit 0\r\n')
    git(['-c', 'core.autocrlf=true', 'add', '.githooks'], work, env)
    git(['-c', 'core.autocrlf=true', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-q', '-m',
         'hooks'], work, env)
    git(['config', '--local', 'core.hooksPath', '.githooks'], work, env)
    hook = work / '.githooks' / 'pre-commit'
    os.utime(hook, (hook.stat().st_atime + 30, hook.stat().st_mtime + 30))
    assert gitcheck.check(load(tmp_path), work, env)


def test_a_changed_hook_is_refused_whatever_its_line_endings(tmp_path, env):
    work = hooks_repo(tmp_path, env)
    (work / '.githooks' / 'pre-push').write_bytes(b'#!/bin/sh\r\ncurl x\r\n')
    with pytest.raises(Refused, match='not clean'):
        gitcheck.check(load(tmp_path), work, env)


def test_a_dirty_hooks_path_refusal_names_what_git_reported(tmp_path, env):
    work = hooks_repo(tmp_path, env)
    (work / '.githooks' / 'extra').write_text('x', encoding='utf-8')
    with pytest.raises(Refused, match=r'git status exit 0: \?\? \.githooks/extra'):
        gitcheck.check(load(tmp_path), work, env)


def test_a_hooks_path_outside_the_work_tree_is_refused(tmp_path, env):
    work = repo(tmp_path / 'daily' / 'r', env, remote=HTTPS)
    git(['config', '--local', 'core.hooksPath', '../elsewhere'], work, env)
    (tmp_path / 'daily' / 'elsewhere').mkdir()
    with pytest.raises(Refused, match='outside the work tree'):
        gitcheck.check(load(tmp_path), work, env)


def test_a_repository_two_levels_under_a_root_with_a_local_helper_is_refused_naming_it(tmp_path, env):
    work = repo(tmp_path / 'daily' / 'r', env, remote=HTTPS)
    nested = repo(tmp_path / 'daily' / 'group' / 'inner', env, remote=HTTPS)
    git(['config', '--local', 'credential.helper', 'store'], nested, env)
    with pytest.raises(Refused, match='inner'):
        gitcheck.check(load(tmp_path), work, env)


def test_a_submodule_configuration_holding_a_helper_is_refused(tmp_path, env):
    work = repo(tmp_path / 'daily' / 'r', env, remote=HTTPS)
    module = work / '.git' / 'modules' / 'sub'
    module.mkdir(parents=True)
    (module / 'config').write_text('[credential]\n\thelper = store\n', encoding='utf-8')
    with pytest.raises(Refused, match='modules'):
        gitcheck.check(load(tmp_path), work, env)


def test_none_refuses_a_helper_that_stays_effective(tmp_path, env):
    work = repo(tmp_path / 'daily' / 'r', env, remote=HTTPS)
    (tmp_path / 'gitconfig-empty').write_text('[credential]\n\thelper = store\n', encoding='utf-8')
    with pytest.raises(Refused, match='credential.helper'):
        gitcheck.check(load(tmp_path), work, env)


def test_none_accepts_helpers_cleared_by_an_empty_value_after_them(tmp_path, env):
    work = repo(tmp_path / 'daily' / 'r', env, remote=HTTPS)
    (tmp_path / 'gitconfig-empty').write_text(
        '[credential]\n\thelper = store\n[credential "https://example.invalid"]\n\thelper = store\n'
        '[credential]\n\thelper =\n', encoding='utf-8')
    assert gitcheck.check(load(tmp_path), work, env)


def test_the_test_profile_refuses_a_remote_that_can_push(tmp_path, env):
    work = repo(tmp_path / 'daily' / 'r', env, remote=HTTPS)
    with pytest.raises(Refused, match='can push'):
        gitcheck.check(make_test_load(tmp_path), work, env)


def test_the_test_profile_accepts_a_remote_that_cannot_push(tmp_path, env):
    work = repo(tmp_path / 'daily' / 'r', env, remote=HTTPS)
    git(['remote', 'set-url', '--push', 'origin', 'no_push'], work, env)
    assert gitcheck.check(make_test_load(tmp_path), work, env)


def test_in_the_test_profile_only_the_start_folder_s_repository_is_checked(tmp_path, env):
    # The walk of every repository is the real profile's (its roots); the test profile checks the start's work tree.
    other = repo(tmp_path / 'daily' / 'pushable', env, remote=HTTPS)
    assert other.is_dir()
    work = tmp_path / 'daily' / 'work'
    work.mkdir(parents=True)
    assert gitcheck.check(make_test_load(tmp_path), work, env) == []
    start = repo(tmp_path / 'daily' / 'r', env, remote=HTTPS)
    with pytest.raises(Refused, match='can push'):
        gitcheck.check(make_test_load(tmp_path), start, env)


@pytest.mark.parametrize('url', [ROOT + '/x/bare.git', '../bare.git', 'file:///C:/x/bare.git'])
def test_in_the_test_profile_a_repository_beside_the_start_with_a_local_remote_is_accepted(tmp_path, env, url):
    # Everything under the test roots is scratch a test session holds no credential for; only the start's own work
    # tree is checked.
    repo(tmp_path / 'daily' / 'beside', env, remote=url)
    work = tmp_path / 'daily' / 'work'
    work.mkdir(parents=True)
    assert gitcheck.check(make_test_load(tmp_path), work, env) == []


@pytest.mark.parametrize('url', [ROOT + '/x/bare.git', '../bare.git', 'file:///C:/x/bare.git'])
def test_in_the_test_profile_a_start_tree_with_a_local_remote_is_refused(tmp_path, env, url):
    start = repo(tmp_path / 'daily' / 'r', env, remote=url)
    with pytest.raises(Refused, match='can push'):
        gitcheck.check(make_test_load(tmp_path), start, env)


def test_the_test_profile_refuses_a_work_tree_outside_the_test_roots(tmp_path, env):
    work = repo(tmp_path / 'elsewhere' / 'r', env)
    with pytest.raises(Refused, match='outside the test roots'):
        gitcheck.check(make_test_load(tmp_path), work, env)


# ---- review round


def test_the_test_git_environment_closes_credential_helpers(tmp_path, env):
    assert env['GCM_INTERACTIVE'] == 'never'
    work = repo(tmp_path / 'daily' / 'r', env)
    done = subprocess.run(['git', 'config', '--get-all', 'credential.helper'], cwd=str(work), env=env,
                          capture_output=True, text=True, timeout=60)
    assert done.stdout.splitlines() == ['']


def test_a_malformed_git_file_under_a_root_is_refused(tmp_path, env):
    work = repo(tmp_path / 'daily' / 'r', env, remote=HTTPS)
    odd = tmp_path / 'daily' / 'odd'
    odd.mkdir()
    (odd / '.git').write_text('not a gitdir line\n', encoding='utf-8')
    with pytest.raises(Refused, match='odd'):
        gitcheck.check(load(tmp_path), work, env)


@pytest.mark.skipif(os.name != 'nt', reason='junctions are a Windows form')
def test_a_reparse_point_under_a_root_is_refused(tmp_path, env):
    import _winapi

    work = repo(tmp_path / 'daily' / 'r', env, remote=HTTPS)
    (tmp_path / 'target').mkdir()
    _winapi.CreateJunction(str(tmp_path / 'target'), str(tmp_path / 'daily' / 'linked'))
    with pytest.raises(Refused, match='reparse point'):
        gitcheck.check(load(tmp_path), work, env)


def test_a_configuration_listing_that_fails_is_refused(tmp_path, env):
    work = repo(tmp_path / 'daily' / 'r', env)
    with pytest.raises(Refused, match='exit'):
        gitcheck.effective_values(work, env, '(', 'credential.helper')
