"""A policy whose hash differs from its record: the start shows what changed and records the new hash only after a
confirmation typed at a terminal; without a terminal it refuses, and no flag skips the confirmation."""

from __future__ import annotations

import hashlib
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
    # A call asks nobody: with its options a changed policy is refused, at a terminal too (`test_call_edges`).
    of_a_call = {'--task', '--model', '--effort', '--run-usd', '--workdir', '--result'}
    assert options == {'-h', '--help', '--policy', '--home'} | of_a_call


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


# ---- the diff trusts only the recorded hash


def shown_diff(s: Scratch, path: Path) -> str:
    shown = io.StringIO()
    s.plan(path, confirm=lambda diff: confirm.at_terminal(diff, stdin=Terminal('record\n'), stdout=shown))
    return shown.getvalue()


def test_a_recorded_copy_that_does_not_match_the_recorded_hash_is_not_used_for_the_diff(s):
    path = changed_policy(s)
    # Something wrote the new text to the policy and to the copy alike: the hash record still names the old text.
    policy_mod.recorded_copy(path).write_bytes(path.read_bytes())
    out = shown_diff(s, path)
    assert '+run_usd = 7.0' in out
    assert '+profile = "test"' in out
    assert 'does not match the recorded hash' in out


def test_a_record_stopped_between_the_copy_and_the_hash_shows_the_whole_file(s):
    path = s.test_policy()
    policy_mod.record(path)
    text = path.read_text(encoding='utf-8').replace('run_usd = 1.0', 'run_usd = 7.0')
    path.write_text(text, encoding='utf-8')
    policy_mod.recorded_copy(path).write_text(text, encoding='utf-8')
    assert '+run_usd = 7.0' in shown_diff(s, path)


def test_control_and_format_characters_are_escaped_in_the_diff(s):
    path = s.test_policy()
    original = path.read_text(encoding='utf-8')
    old = original + '# old \x1b[2K comment\n'
    path.write_text(old, encoding='utf-8')
    policy_mod.record(path)
    # TOML refuses C0 controls in the new file, and takes a C1 control (U+009B, a terminal's one-byte CSI) and a
    # format character (U+202E, right-to-left override); the recorded copy is shown raw from its bytes.
    path.write_text(original + '# new \u202e comment \x9b2K\n', encoding='utf-8')
    out = shown_diff(s, path)
    assert '\x1b' not in out and '\u202e' not in out and '\x9b' not in out
    assert '\\x1b[2K' in out and '\\u202e' in out and '\\x9b2K' in out


@pytest.mark.parametrize('separator', ['\u2028', '\u2029', '\x85'])
def test_a_line_separator_toml_reads_inside_a_comment_shows_in_the_diff(tmp_path, separator):
    # TOML breaks a line only at a newline: a separator put in place of the newline before a field makes that field
    # part of the comment, so the policy loads without it. The diff shows the change, and shows it escaped.
    path = tmp_path / 'policy.toml'
    path.write_bytes(b'profile = "real"\n# the folders no session reads\nforbidden_roots = ["C:/documents"]\n')
    policy_mod.record(path)
    data = path.read_bytes().replace(b'reads\n', f'reads{separator}'.encode('utf-8'))
    path.write_bytes(data)
    import tomllib

    assert 'forbidden_roots' not in tomllib.loads(data.decode('utf-8'))
    diff = policy_mod.change(path, data)
    assert '-forbidden_roots = ["C:/documents"]' in diff, diff
    escaped = f'\\u{ord(separator):04x}' if ord(separator) > 0xff else f'\\x{ord(separator):02x}'
    assert escaped in diff and separator not in diff, diff


def test_a_change_of_line_endings_alone_is_said_in_the_diff(tmp_path):
    path = tmp_path / 'policy.toml'
    path.write_bytes(b'profile = "real"\r\nhosts = ["a.invalid"]\r\n')
    policy_mod.record(path)
    path.write_bytes(b'profile = "real"\nhosts = ["a.invalid"]\n')
    diff = policy_mod.change(path, path.read_bytes())
    assert 'line endings' in diff, diff


def test_the_console_s_pending_input_is_flushed_before_the_question(monkeypatch):
    events = []

    class Typed(Terminal):
        def readline(self, *args):
            events.append('read')
            return super().readline(*args)

    monkeypatch.setattr(confirm, 'flush_pending', lambda stream: events.append('flush'), raising=False)
    confirm.at_terminal('a diff\n', stdin=Typed('record\n'), stdout=io.StringIO())
    assert events == ['flush', 'read']


def test_flushing_a_stream_that_is_no_console_does_nothing():
    with open(os.devnull, encoding='utf-8') as nul:
        confirm.flush_pending(nul)
    confirm.flush_pending(Terminal('typed ahead\n'))


# ---- record-policy goes through the same confirmation


def record_policy(path: Path, stdin, monkeypatch, capsys) -> tuple[int, str]:
    from toolframe.launcher.__main__ import main

    monkeypatch.setattr(sys, 'stdin', stdin)
    # `main` sets this variable in os.environ; set here first, so it is undone after the test.
    monkeypatch.setenv('NoDefaultCurrentDirectoryInExePath', '1')
    code = main(['record-policy', '--policy', str(path)])
    return code, capsys.readouterr().err


def test_a_record_policy_run_in_the_test_process_leaves_the_environment_as_it_was(s, monkeypatch, capsys):
    # The command line sets this variable in its own environment; run inside the test process, it must not stay set
    # for the tests that run after this one.
    name = 'NoDefaultCurrentDirectoryInExePath'
    monkeypatch.delenv(name, raising=False)
    with monkeypatch.context() as inner:
        record_policy(s.test_policy(), io.StringIO(''), inner, capsys)
    assert name not in os.environ


def test_record_policy_of_a_real_policy_without_a_terminal_refuses_and_records_nothing(s, monkeypatch, capsys):
    path = s.real_policy(record=False)
    code, err = record_policy(path, io.StringIO('record\n'), monkeypatch, capsys)
    assert code == 3
    assert err.startswith('launcher: refused:') and 'no terminal' in err
    assert not policy_mod.hash_record(path).exists()
    assert not policy_mod.recorded_copy(path).exists()


def test_record_policy_of_a_changed_real_policy_without_a_terminal_keeps_the_old_record(s, monkeypatch, capsys):
    path = s.real_policy()
    before = policy_mod.hash_record(path).read_bytes()
    path.write_text(path.read_text(encoding='utf-8').replace('run_usd = 1.0', 'run_usd = 9.0'), encoding='utf-8')
    code, err = record_policy(path, io.StringIO('record\n'), monkeypatch, capsys)
    assert code == 3 and 'no terminal' in err
    assert policy_mod.hash_record(path).read_bytes() == before


def test_record_policy_shows_the_change_and_records_after_the_typed_word(s, monkeypatch, capsys):
    path = s.real_policy()
    path.write_text(path.read_text(encoding='utf-8').replace('run_usd = 1.0', 'run_usd = 9.0'), encoding='utf-8')
    code, err = record_policy(path, Terminal('record\n'), monkeypatch, capsys)
    assert code == 0, err
    assert '-run_usd = 1.0' in err and '+run_usd = 9.0' in err
    assert policy_mod.hash_record(path).read_text(encoding='ascii').strip() == policy_mod.load(path, s.environ).sha256


def test_record_policy_with_no_earlier_record_shows_the_whole_file(s, monkeypatch, capsys):
    path = s.real_policy(record=False)
    code, err = record_policy(path, Terminal('record\n'), monkeypatch, capsys)
    assert code == 0, err
    assert '+profile = "real"' in err and '+credential = "none"' in err
    assert policy_mod.hash_record(path).is_file()


def test_record_policy_with_another_answer_records_nothing(s, monkeypatch, capsys):
    path = s.real_policy(record=False)
    code, err = record_policy(path, Terminal('yes\n'), monkeypatch, capsys)
    assert code == 3 and 'not confirmed' in err
    assert not policy_mod.hash_record(path).exists()


def test_record_policy_of_a_test_policy_records_without_a_terminal(s, monkeypatch, capsys):
    path = s.test_policy()
    code, err = record_policy(path, io.StringIO(''), monkeypatch, capsys)
    assert code == 0, err
    assert policy_mod.hash_record(path).is_file()


def test_record_policy_decides_the_profile_from_the_bytes_it_records(s, monkeypatch, capsys):
    # A writer flips the file to the test profile right after record-policy has read it: the profile that decides
    # whether a terminal is needed must come from the same read as the text recorded, so a real policy is still
    # refused without a terminal and nothing is recorded.
    path = s.real_policy(record=False)
    real_bytes = path.read_bytes()
    read = policy_mod.read_bytes
    calls = []

    def flip_after_first_read(target):
        data = read(target)
        if not calls:
            Path(target).write_text('profile = "test"\n', encoding='utf-8')
        calls.append(target)
        return data

    monkeypatch.setattr(policy_mod, 'read_bytes', flip_after_first_read)
    code, err = record_policy(path, io.StringIO('record\n'), monkeypatch, capsys)
    assert code == 3 and 'no terminal' in err, err
    assert not policy_mod.hash_record(path).exists()
    assert not policy_mod.recorded_copy(path).exists()
    assert real_bytes != path.read_bytes()


def test_the_start_records_the_bytes_it_showed_not_a_text_written_while_the_person_types(s):
    path = changed_policy(s)
    shown_bytes = path.read_bytes()

    def confirm_while_rewritten(diff):
        assert '+run_usd = 7.0' in diff
        path.write_text(path.read_text(encoding='utf-8').replace('run_usd = 7.0', 'run_usd = 9.0'), encoding='utf-8')

    s.plan(path, confirm=confirm_while_rewritten)
    assert policy_mod.hash_record(path).read_text(encoding='ascii').strip() == hashlib.sha256(shown_bytes).hexdigest()
    assert policy_mod.recorded_copy(path).read_bytes() == shown_bytes


def test_record_policy_records_the_bytes_it_showed_not_a_text_written_while_the_person_types(s, monkeypatch,
                                                                                            capsys):
    path = s.real_policy()
    path.write_text(path.read_text(encoding='utf-8').replace('run_usd = 1.0', 'run_usd = 9.0'), encoding='utf-8')
    shown_bytes = path.read_bytes()

    class Rewritten(Terminal):
        def readline(self, *args):
            path.write_text(path.read_text(encoding='utf-8').replace('run_usd = 9.0', 'run_usd = 5.0'),
                            encoding='utf-8')
            return super().readline(*args)

    code, err = record_policy(path, Rewritten('record\n'), monkeypatch, capsys)
    assert code == 0, err
    assert '+run_usd = 9.0' in err
    assert policy_mod.hash_record(path).read_text(encoding='ascii').strip() == hashlib.sha256(shown_bytes).hexdigest()
    assert policy_mod.recorded_copy(path).read_bytes() == shown_bytes


def test_record_policy_has_no_option_that_skips_the_confirmation():
    record = parser()._subparsers._group_actions[0].choices['record-policy']
    options = {opt for action in record._actions for opt in action.option_strings}
    assert options == {'-h', '--help', '--policy'}


# ---- the record files


def test_a_hash_record_that_is_not_ascii_is_refused_with_the_refusal_line(s):
    path = s.test_policy()
    policy_mod.hash_record(path).write_bytes('é'.encode() * 32 + b'\n')
    with pytest.raises(Refused, match='hash record'):
        s.plan(path, confirm=lambda diff: None)


def test_recording_never_writes_through_a_link_left_at_a_record_file(s):
    path = s.test_policy()
    for record in (policy_mod.hash_record(path), policy_mod.recorded_copy(path)):
        target = s.tmp / f'elsewhere-{record.name}'
        target.write_text('untouched\n', encoding='utf-8')
        os.link(target, record)
    policy_mod.record(path)
    for record in (policy_mod.hash_record(path), policy_mod.recorded_copy(path)):
        assert (s.tmp / f'elsewhere-{record.name}').read_text(encoding='utf-8') == 'untouched\n'
