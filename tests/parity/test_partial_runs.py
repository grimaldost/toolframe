"""Replays of part of the corpus, or with one thing of the run changed: a result entry replayed alone, judged through
the decisions its fixture drives, and runs that must fail: a result entry whose fixture's decisions fail, a file
written under an ignored path of a plugin folder during the run, and a stand-in opencode whose version differs from
the one the plugin's plan reports."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.parity.conftest import BRIDGE, run_parity, run_parity_patched
from toolframe.bridge.parity import engine

pytestmark = pytest.mark.committed_list

PLUGINS = ('engineering-discipline', 'session-workflow')


def test_a_result_entry_replayed_alone_is_judged_through_its_fixture_s_decisions(craft, tmp_path):
    result = run_parity(craft, BRIDGE, tmp_path / 'out', '--entry', 'session-workflow/series_guard-post')
    assert result['code'] == 0, result['stdout'][-3000:]
    assert sorted(result['records']) == ['session-workflow--series_guard-post.json']
    assert result['records']['session-workflow--series_guard-post.json']['verdict'] == 'pass'


def test_a_result_entry_whose_fixture_decisions_fail_fails(craft, tmp_path):
    result = run_parity_patched(DENY_ALL, craft, BRIDGE, tmp_path / 'out',
                                '--entry', 'session-workflow/series_guard-post')
    assert result['code'] != 0, result['stdout'][-3000:]
    post = result['records']['session-workflow--series_guard-post.json']
    assert post['verdict'] == 'fail'
    assert any('did not pass' in problem for problem in post['problems']), post['problems']


# Every PreToolUse call's opencode side reads as a deny, so the fixture's decisions differ from Claude Code's.
DENY_ALL = '''
real_ending = parity.Instance.ending
def ending(self, event_name, entry, kind, *, call_id=None, lines=None):
    found, note = real_ending(self, event_name, entry, kind, call_id=call_id, lines=lines)
    if event_name == 'PreToolUse' and found is not None:
        found = {**found, 'ending': 'deny', 'reason': 'denied by the test'}
    return found, note
parity.Instance.ending = ending
'''


def git(folder: Path, *args: str) -> str:
    done = subprocess.run(['git', '-C', str(folder), '-c', 'user.name=parity', '-c', 'user.email=parity@example.invalid',
                           '-c', 'commit.gpgsign=false', '-c', 'core.autocrlf=false', *args],
                          capture_output=True, text=True, check=True)
    return done.stdout


def clone_of_the_plugins(craft: Path, folder: Path) -> Path:
    """A repository of its own holding the clone's two plugin folders, with Python's caches ignored, and one file
    already in an ignored cache folder before any run."""
    repo = folder / 'craft'
    for name in PLUGINS:
        shutil.copytree(craft / 'plugins' / name, repo / 'plugins' / name,
                        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    (repo / '.gitignore').write_text('__pycache__/\n*.pyc\n', encoding='utf-8')
    git(repo.parent, 'init', '-q', str(repo))
    git(repo, 'add', '-A')
    git(repo, 'commit', '-q', '-m', 'plugins')
    cache = repo / 'plugins' / 'engineering-discipline' / 'hooks' / '__pycache__'
    cache.mkdir()
    (cache / 'before.pyc').write_bytes(b'')
    return repo


# The corpus is not replayed: the replay of the session-workflow gates is replaced by one that only writes, or does
# not write, a file in the ignored cache folder that already holds a file before the run.
WRITES = '''
def replay_module(self, *args):
    if {write}:
        folder = {folder} / 'plugins' / 'engineering-discipline' / 'hooks' / '__pycache__'
        folder.mkdir(exist_ok=True)
        (folder / 'during.pyc').write_bytes(b'')
parity.Run.replay_module = replay_module
'''
CHANGED = 'changed during the run'


def test_a_file_written_under_an_ignored_path_of_a_plugin_folder_during_a_replay_fails_the_run(craft, tmp_path):
    repo = clone_of_the_plugins(craft, tmp_path)
    result = run_parity_patched(WRITES.format(write=True, folder='self.craft'), repo, BRIDGE, tmp_path / 'out',
                                '--entry', 'session-workflow/series_guard-pre')
    assert result['code'] != 0, (result['stdout'][-3000:], result['stderr'][-3000:])
    pre = result['records']['session-workflow--series_guard-pre.json']
    assert pre['verdict'] == 'fail'
    assert any(CHANGED in problem and 'during.pyc' in problem for problem in pre['problems']), pre['problems']


def test_a_file_already_under_an_ignored_path_before_the_replay_is_not_a_change(craft, tmp_path):
    repo = clone_of_the_plugins(craft, tmp_path)
    result = run_parity_patched(WRITES.format(write=False, folder='self.craft'), repo, BRIDGE, tmp_path / 'out',
                                '--entry', 'session-workflow/series_guard-pre')
    pre = result['records']['session-workflow--series_guard-pre.json']
    assert not any(CHANGED in problem for problem in pre['problems']), pre['problems']


def test_what_another_program_writes_in_the_clone_during_a_replay_is_not_a_change(craft, tmp_path):
    """Tests run beside a replay leave Python's caches in the clone they share with it: the replay reads a copy."""
    repo = clone_of_the_plugins(craft, tmp_path)
    folder = f'__import__("pathlib").Path({str(repo)!r})'
    result = run_parity_patched(WRITES.format(write=True, folder=folder), repo, BRIDGE, tmp_path / 'out',
                                '--entry', 'session-workflow/series_guard-pre')
    assert (repo / 'plugins/engineering-discipline/hooks/__pycache__/during.pyc').is_file(), result['stderr'][-3000:]
    pre = result['records']['session-workflow--series_guard-pre.json']
    assert not any(CHANGED in problem for problem in pre['problems']), pre['problems']


def test_a_clone_git_for_windows_wrote_with_crlf_has_no_changes_whatever_git_config_the_replay_gets(
        craft, tmp_path, monkeypatch):
    repo = clone_of_the_plugins(craft, tmp_path)
    script = repo / 'plugins' / 'engineering-discipline' / 'hooks' / 'line_ends.py'
    script.write_bytes(b'a = 1\nb = 2\n')
    git(repo, 'add', '-A')
    git(repo, 'commit', '-q', '-m', 'one more file')
    script.unlink()
    git(repo, '-c', 'core.autocrlf=true', 'checkout', '--', script.relative_to(repo).as_posix())
    assert b'\r\n' in script.read_bytes()
    os.utime(script, (1, 1))  # so git compares the content, not the recorded time
    empty = tmp_path / 'gitconfig'
    empty.write_text('', encoding='utf-8')
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', str(empty))
    monkeypatch.setenv('GIT_CONFIG_NOSYSTEM', '1')
    assert engine.craft_status(repo, list(PLUGINS)) == [
        '!! plugins/engineering-discipline/hooks/__pycache__/before.pyc']


# The stand-in context opencode hands the plugin gives a version other than the one the replay drives.
OTHER_VERSION = '''
real_request = parity.Node.request
def request(self, message, timeout):
    if message.get('op') == 'setup':
        message = {**message, 'version': '2.2.4'}
    return real_request(self, message, timeout)
parity.Node.request = request
'''


def test_a_stand_in_version_that_differs_from_the_one_the_plan_reports_fails(craft, tmp_path):
    result = run_parity_patched(OTHER_VERSION, craft, BRIDGE, tmp_path / 'out',
                                '--entry', 'engineering-discipline/uv_enforce-pre')
    assert result['code'] != 0, result['stdout'][-3000:]
    uv = result['records']['engineering-discipline--uv_enforce-pre.json']
    assert uv['verdict'] == 'fail'
    assert uv['opencode_version'] == '2.2.4'
    assert any('2.2.4' in problem and '2.2.5' in problem for problem in uv['problems']), uv['problems'][:5]
