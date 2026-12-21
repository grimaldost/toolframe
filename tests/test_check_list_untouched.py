"""`tools/check_list_untouched.py`: a build branch never changes `toolframe/bridge/allowed/`, the list of hook entries
and its parity records, which only an acceptance branch's parity replay rewrites."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1] / 'tools' / 'check_list_untouched.py'


def git(repo: Path, *args: str) -> str:
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid', GIT_COMMITTER_NAME='t',
               GIT_COMMITTER_EMAIL='t@example.invalid')
    return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, text=True,
                          env=env).stdout


def write(repo: Path, rel: str, text: str) -> None:
    (repo / rel).parent.mkdir(parents=True, exist_ok=True)
    (repo / rel).write_text(text, encoding='utf-8')


@pytest.fixture
def repo(tmp_path) -> Path:
    """A repository whose integration branch holds a list, with a task branch cut from it and checked out."""
    folder = tmp_path / 'repo'
    folder.mkdir()
    git(folder, 'init', '-q', '-b', 'main')
    write(folder, 'toolframe/bridge/allowed/opencode.toml', 'schema = 1\n')
    write(folder, 'toolframe/bridge/runner.py', 'one\n')
    git(folder, 'add', '-A')
    git(folder, 'commit', '-q', '-m', 'base')
    git(folder, 'branch', 'integration/wave-1')
    write(folder, 'other.txt', 'main moved on\n')
    git(folder, 'add', '-A')
    git(folder, 'commit', '-q', '-m', 'main moves')
    git(folder, 'checkout', '-q', '-b', 'feat/task', 'integration/wave-1')
    return folder


def check(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, '-B', str(TOOL), *args], cwd=repo, capture_output=True, text=True,
                          encoding='utf-8', timeout=60)


def commit(repo: Path, rel: str, text: str) -> None:
    write(repo, rel, text)
    git(repo, 'add', '-A')
    git(repo, 'commit', '-q', '-m', f'change {rel}')


def test_a_branch_that_leaves_the_list_alone_passes(repo):
    commit(repo, 'toolframe/bridge/runner.py', 'two\n')
    done = check(repo, '--base-from-branch')
    assert done.returncode == 0, done.stdout + done.stderr
    assert 'integration/wave-1' in done.stdout


@pytest.mark.parametrize('rel', ['toolframe/bridge/allowed/opencode.toml',
                                 'toolframe/bridge/allowed/parity/x--y-pre.json'])
def test_a_committed_change_under_the_list_folder_fails_naming_the_file(repo, rel):
    commit(repo, rel, 'changed\n')
    done = check(repo, '--base-from-branch')
    assert done.returncode == 1, done.stdout
    assert rel in done.stdout


def test_an_uncommitted_or_untracked_change_under_the_list_folder_fails(repo):
    write(repo, 'toolframe/bridge/allowed/opencode.toml', 'edited\n')
    assert check(repo, '--base-from-branch').returncode == 1
    git(repo, 'checkout', '--', '.')
    assert check(repo, '--base-from-branch').returncode == 0
    write(repo, 'toolframe/bridge/allowed/parity/new.json', '{}\n')
    done = check(repo, '--base-from-branch')
    assert done.returncode == 1 and 'toolframe/bridge/allowed/parity/new.json' in done.stdout



@pytest.mark.parametrize('committed', [True, False])
def test_a_path_with_non_ascii_letters_under_the_list_folder_fails(repo, committed):
    rel = 'toolframe/bridge/allowed/parity/a\u00e7\u00e3o--pre.json'
    if committed:
        commit(repo, rel, '{}\n')
    else:
        write(repo, rel, '{}\n')
    done = check(repo, '--base-from-branch')
    assert done.returncode == 1, done.stdout + done.stderr
    assert rel in done.stdout


def test_the_base_is_the_integration_branch_even_after_it_moved(repo):
    git(repo, 'checkout', '-q', 'integration/wave-1')
    commit(repo, 'toolframe/bridge/allowed/opencode.toml', 'a landed acceptance rewrote it\n')
    git(repo, 'checkout', '-q', 'feat/task')
    commit(repo, 'toolframe/bridge/runner.py', 'two\n')
    assert check(repo, '--base-from-branch').returncode == 0


def test_a_named_base_is_read_too(repo):
    commit(repo, 'toolframe/bridge/allowed/opencode.toml', 'changed\n')
    assert check(repo, '--base', 'integration/wave-1').returncode == 1
    assert check(repo, '--base', 'HEAD').returncode == 0


def test_a_branch_with_no_integration_branch_behind_it_is_an_error(repo):
    git(repo, 'checkout', '-q', '-b', 'loose', 'main')
    git(repo, 'branch', '-D', 'integration/wave-1')
    done = check(repo, '--base-from-branch')
    assert done.returncode == 2, done.stdout + done.stderr
