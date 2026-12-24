"""A policy whose hash differs from its record: the start shows what changed and records the new hash only after a
confirmation typed at a terminal; without a terminal it refuses, and no flag skips the confirmation."""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.launcher.test_plan import GIT_BASH, Scratch
from toolframe.launcher import confirm
from toolframe.launcher import policy as policy_mod
from toolframe.launcher.__main__ import parser
from toolframe.launcher.policy import Refused

pytestmark = pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it')
INSTALLATION = Path(__file__).resolve().parents[2]


class Terminal(io.StringIO):
    """A stand-in for the console: it says it is a terminal and holds the line the person types."""

    def isatty(self) -> bool:
        return True


@pytest.fixture
def s(tmp_path):
    return Scratch(tmp_path)


def changed_policy(s: Scratch) -> Path:
    path = s.test_policy()
    policy_mod.record(path)
    text = path.read_text(encoding='utf-8').replace('run_usd = 1.0', 'run_usd = 7.0')
    path.write_text(text, encoding='utf-8')
    return path


def test_a_changed_policy_is_shown_as_a_diff_and_recorded_after_the_typed_confirmation(s):
    path = changed_policy(s)
    shown = io.StringIO()
    found = s.plan(path, confirm=lambda diff: confirm.at_terminal(diff, stdin=Terminal('record\n'), stdout=shown))
    out = shown.getvalue()
    assert '-run_usd = 1.0' in out and '+run_usd = 7.0' in out
    assert policy_mod.hash_record(path).read_text(encoding='ascii').strip() == found.policy.sha256


def test_a_changed_policy_with_another_answer_is_refused_and_not_recorded(s):
    path = changed_policy(s)
    before = policy_mod.hash_record(path).read_text(encoding='ascii')
    with pytest.raises(Refused, match='not confirmed'):
        s.plan(path, confirm=lambda diff: confirm.at_terminal(diff, stdin=Terminal('yes\n'), stdout=io.StringIO()))
    assert policy_mod.hash_record(path).read_text(encoding='ascii') == before


def test_a_changed_policy_without_a_terminal_is_refused_and_not_recorded(s):
    path = changed_policy(s)
    before = policy_mod.hash_record(path).read_text(encoding='ascii')
    with pytest.raises(Refused, match='differs from its recorded hash.*no terminal'):
        s.plan(path, confirm=lambda diff: confirm.at_terminal(diff, stdin=io.StringIO('record\n'),
                                                              stdout=io.StringIO()))
    assert policy_mod.hash_record(path).read_text(encoding='ascii') == before


def test_the_plan_s_default_confirmation_refuses_without_a_terminal(s, monkeypatch):
    path = changed_policy(s)
    monkeypatch.setattr(sys, 'stdin', io.StringIO('record\n'))
    with pytest.raises(Refused, match='no terminal'):
        s.plan(path)


def test_the_diff_is_taken_against_the_copy_record_policy_keeps(tmp_path):
    path = tmp_path / 'policy.toml'
    path.write_text('profile = "real"\nhosts = ["a.invalid"]\n', encoding='utf-8')
    policy_mod.record(path)
    path.write_text('profile = "real"\nhosts = ["b.invalid"]\n', encoding='utf-8')
    diff = policy_mod.change(path, path.read_bytes())
    assert '-hosts = ["a.invalid"]' in diff and '+hosts = ["b.invalid"]' in diff
    assert 'profile' not in [line[1:].split(' ')[0] for line in diff.splitlines() if line[:1] in '+-'
                             and not line.startswith(('+++', '---'))]


def test_no_option_of_run_skips_the_confirmation():
    run = parser()._subparsers._group_actions[0].choices['run']
    options = {opt for action in run._actions for opt in action.option_strings}
    assert options == {'-h', '--help', '--policy', '--home'}


def test_a_launcher_run_with_a_changed_policy_and_stdin_from_nul_refuses(s):
    """Started as a person would, with standard input not a console (NUL): exit 3, the refusal line, no record."""
    path = changed_policy(s)
    before = policy_mod.hash_record(path).read_text(encoding='ascii')
    env = {**s.environ, 'PYTHONPATH': str(INSTALLATION), 'PYTHONDONTWRITEBYTECODE': '1'}
    done = subprocess.run([sys.executable, '-B', '-m', 'toolframe.launcher', 'run', '--policy', str(path), '--home',
                           str(s.home)], cwd=str(s.work), env=env, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=120)
    assert done.returncode == 3, done.stderr
    assert done.stderr.startswith('launcher: refused: the policy file differs from its recorded hash')
    assert 'no terminal' in done.stderr
    assert policy_mod.hash_record(path).read_text(encoding='ascii') == before


def test_a_nul_device_is_not_a_terminal():
    with open(os.devnull, encoding='utf-8') as nul:
        assert not confirm.is_terminal(nul)
