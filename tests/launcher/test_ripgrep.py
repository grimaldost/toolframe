"""ripgrep for opencode's `grep` and `glob` tools: the policy names a copy of `rg.exe` and its SHA-256; a start checks
the copy against the hash and refuses when it changed, puts its folder on the session's PATH ahead of the system
folders, protects it in `real`, and never lets the session's own cache supply one. Without ripgrep a start is not
refused: it says in one line that opencode's search will not work, and `status` says the same.

A copy here is any file: the checks read its bytes, never run it. Scratch folders only."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.launcher.helpers import ROOT
from tests.launcher.test_plan import Scratch, effect
from tests.launcher.test_session_additions import path_entries
from toolframe.launcher import policy as policy_mod
from toolframe.launcher import render, run
from toolframe.launcher.policy import Refused

INSTALLATION = Path(__file__).resolve().parents[2]


@pytest.fixture
def s(tmp_path):
    return Scratch(tmp_path)


def stand_in(folder: Path, content: bytes = b'ripgrep stand-in\n') -> tuple[Path, str]:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'rg.exe'
    path.write_bytes(content)
    return path, hashlib.sha256(content).hexdigest()


def real_plan(s: Scratch, **fields) -> run.Plan:
    return s.plan(s.real_policy(**fields), home=s.tmp / 'realhome', workdir=s.tmp / 'daily')


# ---- the policy's two fields


@pytest.mark.parametrize('profile', ['test', 'real'])
def test_the_policy_names_ripgrep_and_its_sha256_in_both_profiles(s, profile):
    rg, digest = stand_in(s.tmp / 'tools' / 'ripgrep')
    path = (s.test_policy if profile == 'test' else s.real_policy)(ripgrep=str(rg), ripgrep_sha256=digest)
    pol = policy_mod.load(path, s.environ)
    assert pol.ripgrep == rg and pol.ripgrep_sha256 == digest


@pytest.mark.parametrize('fields, reason', [
    ({'ripgrep': ROOT + '/Users/me/tools/ripgrep/rg.exe'}, 'names ripgrep and no ripgrep_sha256'),
    ({'ripgrep_sha256': '0' * 64}, 'names ripgrep_sha256 and no ripgrep'),
    ({'ripgrep': ROOT + '/Users/me/tools/ripgrep/rg.exe', 'ripgrep_sha256': 'ABC'}, '64 lowercase hex'),
    ({'ripgrep': 'tools/rg.exe', 'ripgrep_sha256': '0' * 64}, 'absolute'),
])
def test_ripgrep_without_its_hash_or_with_a_malformed_one_is_refused(s, fields, reason):
    with pytest.raises(Refused, match=reason):
        policy_mod.load(s.test_policy(**fields), s.environ)


# ---- the start checks the copy against the recorded hash


def test_a_start_whose_ripgrep_matches_its_hash_is_accepted(s):
    rg, digest = stand_in(s.tmp / 'tools' / 'ripgrep')
    found = s.plan(s.test_policy(ripgrep=str(rg), ripgrep_sha256=digest))
    assert found.policy.ripgrep == rg


@pytest.mark.parametrize('profile', ['test', 'real'])
def test_a_ripgrep_copy_that_changed_refuses_the_start(s, profile):
    rg, digest = stand_in(s.tmp / 'tools' / 'ripgrep')
    rg.write_bytes(b'another program\n')
    with pytest.raises(Refused, match='ripgrep.*SHA-256'):
        if profile == 'test':
            s.plan(s.test_policy(ripgrep=str(rg), ripgrep_sha256=digest))
        else:
            real_plan(s, ripgrep=str(rg), ripgrep_sha256=digest)


def test_a_ripgrep_copy_that_is_gone_refuses_the_start(s):
    rg, digest = stand_in(s.tmp / 'tools' / 'ripgrep')
    rg.unlink()
    with pytest.raises(Refused, match='ripgrep copy.*cannot be read'):
        s.plan(s.test_policy(ripgrep=str(rg), ripgrep_sha256=digest))


@pytest.mark.parametrize('profile', ['test', 'real'])
def test_a_ripgrep_copy_inside_a_root_refuses_the_start(s, profile):
    if profile == 'test':
        rg, digest = stand_in(s.probes / 'tools')
        with pytest.raises(Refused, match='inside the root'):
            s.plan(s.test_policy(ripgrep=str(rg), ripgrep_sha256=digest))
    else:
        rg, digest = stand_in(s.tmp / 'daily' / 'tools')
        with pytest.raises(Refused, match='inside the root'):
            real_plan(s, ripgrep=str(rg), ripgrep_sha256=digest)


def test_a_ripgrep_copy_inside_the_home_refuses_the_start(s):
    rg, digest = stand_in(s.home / 'xdg' / 'cache' / 'opencode' / 'bin')
    with pytest.raises(Refused, match='inside the home'):
        s.plan(s.test_policy(ripgrep=str(rg), ripgrep_sha256=digest))


# ---- the session's PATH and the protection


def test_the_ripgrep_folder_comes_first_on_the_test_session_s_path(s):
    rg, digest = stand_in(s.tmp / 'tools' / 'ripgrep')
    found = s.plan(s.test_policy(ripgrep=str(rg), ripgrep_sha256=digest))
    assert path_entries(found.env)[0] == str(rg.parent)


def test_the_ripgrep_folder_comes_ahead_of_the_system_folders_on_the_real_session_s_path(s):
    rg, digest = stand_in(s.tmp / 'tools' / 'ripgrep')
    system = os.path.join(os.environ['SYSTEMROOT'], 'System32') if os.name == 'nt' else '/usr/bin'
    s.environ['PATH'] = os.pathsep.join([system, s.environ['PATH']])
    python = s.tmp / 'py' / 'python.exe'
    found = real_plan(s, python=str(python), ripgrep=str(rg), ripgrep_sha256=digest)
    entries = path_entries(found.env)
    # The policy's python stays first; ripgrep's folder comes next, before every folder of the launcher's PATH.
    assert entries[:3] == [str(python.parent), str(rg.parent), system]


def test_the_ripgrep_folder_is_a_protected_path_in_the_real_profile(s):
    rg, digest = stand_in(s.tmp / 'tools' / 'ripgrep')
    found = real_plan(s, ripgrep=str(rg), ripgrep_sha256=digest)
    options = found.config['plugins'][0]['options']
    assert render.posix(rg.parent) in options['protected_paths']
    permissions = found.config['permissions']
    assert effect(permissions, 'edit', rg) == 'deny'
    assert effect(permissions, 'edit', rg.parent / 'git.exe') == 'deny'


def test_a_ripgrep_left_in_the_session_s_own_cache_is_removed_at_start(s):
    rg, digest = stand_in(s.tmp / 'tools' / 'ripgrep')
    cached = s.home / 'xdg' / 'cache' / 'opencode' / 'bin' / 'rg.exe'
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b'left by an earlier session\n')
    for fields in ({}, {'ripgrep': str(rg), 'ripgrep_sha256': digest}):
        cached.write_bytes(b'left by an earlier session\n')
        s.plan(s.test_policy(**fields))
        assert not cached.exists(), fields


# ---- without ripgrep: one line, no refusal


def test_without_ripgrep_the_start_is_not_refused_and_says_search_will_not_work(s):
    s.environ['PATH'] = os.pathsep.join(p for p in s.environ['PATH'].split(os.pathsep)
                                        if not (Path(p) / 'rg.exe').is_file())
    found = s.plan(s.test_policy())
    lines = run.notices(found)
    assert [line for line in lines if 'ripgrep' in line] == [
        "launcher: loss: opencode's grep and glob will not work: the policy names no ripgrep (toolframe setup "
        'copies rg.exe and names it)']


def test_with_ripgrep_the_start_says_nothing_about_search(s):
    rg, digest = stand_in(s.tmp / 'tools' / 'ripgrep')
    found = s.plan(s.test_policy(ripgrep=str(rg), ripgrep_sha256=digest))
    assert [line for line in run.notices(found) if 'ripgrep' in line or 'grep' in line] == []


def options_file(tmp: Path) -> Path:
    data = tmp / 'data'
    data.mkdir(parents=True)
    path = data / 'bridge-options.json'
    path.write_text(json.dumps({'data_folder': str(data), 'plugin_roots': [], 'allowed_list': str(
        INSTALLATION / 'toolframe' / 'bridge' / 'allowed' / 'opencode.toml')}), encoding='utf-8')
    return path


def status(tmp: Path, policy: Path) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k.upper() not in ('PYTHONPATH', 'PATH')}
    env.update(PYTHONPATH=str(INSTALLATION), PATH=str(tmp / 'empty-path'))
    return subprocess.run([sys.executable, '-B', '-m', 'toolframe.cli', 'status', '--options', str(options_file(tmp)),
                           '--policy', str(policy)], cwd=str(tmp), env=env, capture_output=True, text=True,
                          timeout=120, stdin=subprocess.DEVNULL, check=False)


def test_status_says_search_will_not_work_when_the_policy_names_no_ripgrep(s):
    done = status(s.tmp, s.test_policy())
    assert done.returncode == 0, done.stderr
    assert ("launcher: loss: opencode's grep and glob will not work: the policy names no ripgrep" in done.stdout)
    assert 'toolframe bridge status' in done.stdout


def test_status_names_the_ripgrep_copy_and_says_when_a_start_would_refuse_it(s):
    rg, digest = stand_in(s.tmp / 'tools' / 'ripgrep')
    policy = s.test_policy(ripgrep=str(rg), ripgrep_sha256=digest)
    done = status(s.tmp / 'a', policy)
    assert done.returncode == 0, done.stderr
    assert f'launcher: ripgrep: {render.posix(rg)}' in done.stdout.replace('\\', '/')
    assert 'will not work' not in done.stdout and 'refuses' not in done.stdout
    rg.write_bytes(b'changed\n')
    done = status(s.tmp / 'b', policy)
    assert done.returncode == 0, done.stderr
    assert 'differs from the SHA-256 the policy records' in done.stdout and 'a start refuses' in done.stdout


def test_status_and_the_start_agree_on_a_copy_inside_a_root(s):
    # The copy matches its hash, so only the start's other checks can tell that a start refuses it.
    rg, digest = stand_in(s.probes / 'tools')
    policy = s.test_policy(ripgrep=str(rg), ripgrep_sha256=digest)
    with pytest.raises(Refused, match='inside the root') as refused:
        s.plan(policy)
    done = status(s.tmp / 'a', policy)
    assert done.returncode == 0, done.stderr
    (line,) = [line for line in done.stdout.splitlines() if line.startswith('launcher: ripgrep')]
    assert line == f'launcher: ripgrep: {refused.value}; a start refuses'
