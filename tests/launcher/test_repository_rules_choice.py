"""Which of a repository's rules files a start names, in the cases where the choice is not plain, and what it says.

- A folder with both names gives its `AGENTS.md` alone. When the `CLAUDE.md` beside it holds something else, the start
  says that file stays out; a refused `AGENTS.md` has no stand-in.
- Under `core.symlinks=false` git writes a symbolic link as a file whose whole text is the link's target, with no line
  end. Such a file (one relative path to a file of the project, and nothing after it) is a link, not rules, and is left
  out. An editor ends a line it writes, so the same path followed by a line end is a one-line rules file and goes in.
- A file that holds a null byte is not UTF-8 text (UTF-16, as Windows PowerShell 5.1 writes with `>`) and is left out.
  Any other bytes go in: cp1252 letters, none at all, a UTF-8 mark at the start.
- A file with more than one name goes in, and the start says it has more than one.

Every file left out is one `launcher: loss: the rules file <path> ...` line, kept in the start's `launch.json`.
"""

from __future__ import annotations

import codecs
import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.launcher.helpers import git, losses, start
from tests.launcher.test_home_writes import junction
from tests.launcher.test_plan import GIT_BASH, Scratch
from tests.launcher.test_repository_rules import CEILING, instructions, norm, project, said_left_out, write

pytestmark = pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it')

LEFT_OUT = 'launcher: loss: the rules file '


@pytest.fixture
def s(tmp_path):
    return Scratch(tmp_path)


def planned(s: Scratch, workdir: Path, profile: str = 'test', **fields):
    if profile == 'test':
        return s.plan(s.test_policy(**fields), workdir=workdir)
    return s.plan(s.real_policy(**fields), home=s.tmp / 'realhome', workdir=workdir)


def printed_by(found, monkeypatch, capsys) -> str:
    capsys.readouterr()
    assert start(found, monkeypatch) == 0
    printed = capsys.readouterr().err
    monkeypatch.undo()
    kept = json.loads((found.home.run / 'launch.json').read_text(encoding='utf-8'))['rules_left_out']
    assert kept == [line for line in losses(printed) if line.startswith(LEFT_OUT)], printed
    return printed


def left_out(printed: str, path: Path) -> str:
    """What the start's one line about the rules file `path`, left out, gives as the reason."""
    why = said_left_out(printed, path)
    assert why.startswith(LEFT_OUT), why
    return why[len(LEFT_OUT):]


def not_named(printed: str, path: Path) -> bool:
    return norm(path) not in printed.replace('\\', '/').casefold()


# ---- two names in one folder


def test_a_claude_md_that_differs_from_the_agents_md_beside_it_is_said_to_stay_out(s, monkeypatch, capsys):
    top = project(s)
    short, full = write(top / 'AGENTS.md', 'one rule\n'), write(top / 'CLAUDE.md', 'one rule\nand many more\n')
    found = planned(s, top)
    assert instructions(found) == [norm(short)]
    printed = printed_by(found, monkeypatch, capsys)
    assert 'agents.md' in left_out(printed, full), printed


def test_a_claude_md_with_the_same_text_is_not_mentioned(s, monkeypatch, capsys):
    top = project(s)
    own = write(top / 'AGENTS.md', 'the rules\n')
    beside = write(top / 'CLAUDE.md', 'the rules\n')
    found = planned(s, top)
    assert instructions(found) == [norm(own)]
    assert not_named(printed_by(found, monkeypatch, capsys), beside)


@pytest.mark.parametrize('beside', ['a-folder', 'a-junction'])
def test_a_claude_md_that_is_no_file_does_not_disturb_the_agents_md(s, monkeypatch, capsys, beside):
    top = project(s)
    own = write(top / 'AGENTS.md')
    if beside == 'a-folder':
        (top / 'CLAUDE.md').mkdir()
    else:
        junction(top / 'CLAUDE.md', s.profile)
    found = planned(s, top)
    assert instructions(found) == [norm(own)]
    printed_by(found, monkeypatch, capsys)


@pytest.mark.parametrize('refused', ['over-the-ceiling', 'a-junction', 'a-link-written-as-text'])
def test_a_refused_agents_md_has_no_stand_in(s, refused):
    top = project(s)
    write(top / 'CLAUDE.md', 'the rules\n')
    if refused == 'a-junction':
        junction(top / 'AGENTS.md', write(s.tmp / 'elsewhere' / 'x').parent)
    else:
        write(top / 'AGENTS.md', 'CLAUDE.md' if refused == 'a-link-written-as-text' else 'x' * (CEILING + 1))
    assert instructions(planned(s, top)) == []


# ---- a link git wrote as text


def test_a_link_git_checked_out_as_text_is_left_out(s, monkeypatch, capsys):
    # The file is git's own work, not a guess at it: a link in the index, checked out with links turned off.
    top = project(s)
    write(top / 'CLAUDE.md', 'the rules\n')
    done = subprocess.run(['git', 'hash-object', '-w', '--stdin'], input=b'CLAUDE.md', cwd=str(top), env=s.environ,
                          capture_output=True, timeout=60, check=True)
    git(['update-index', '--add', '--cacheinfo', f'120000,{done.stdout.decode().strip()},AGENTS.md'], top, s.environ)
    git(['-c', 'core.symlinks=false', 'checkout', '--', 'AGENTS.md'], top, s.environ)
    link = top / 'AGENTS.md'
    assert link.read_bytes() == b'CLAUDE.md'
    found = planned(s, top)
    assert instructions(found) == []
    why = left_out(printed_by(found, monkeypatch, capsys), link)
    assert 'link' in why and 'text' in why, why


@pytest.mark.parametrize('name, text', [('AGENTS.md', 'docs/rules.md'), ('CLAUDE.md', 'docs/rules.md'),
                                        ('AGENTS.md', '../AGENTS.md'), ('AGENTS.md', './docs/../docs/rules.md')])
def test_a_path_to_a_file_of_the_project_and_nothing_else_is_a_link_written_as_text(s, monkeypatch, capsys, name, text):
    # The path is read from the file's own folder, as a link's is.
    top = project(s)
    at_top = write(top / 'AGENTS.md')
    write(top / 'src' / 'docs' / 'rules.md')
    link = top / 'src' / name
    link.write_bytes(text.encode('utf-8'))
    found = planned(s, top / 'src')
    assert instructions(found) == [norm(at_top)]
    why = left_out(printed_by(found, monkeypatch, capsys), link)
    assert 'link' in why and 'text' in why, why


@pytest.mark.parametrize('text', ['docs/rules.md\n', 'docs/rules.md\r\n', 'docs/absent.md', 'Read docs/rules.md',
                                  'docs/rules.md\ndocs/rules.md', 'Use tabs', ''],
                         ids=['a-line-end', 'a-windows-line-end', 'no-such-file', 'a-sentence-with-a-path', 'two-lines',
                              'a-sentence', 'empty'])
def test_a_one_line_rules_file_goes_in(s, text):
    top = project(s)
    write(top / 'docs' / 'rules.md')
    own = top / 'AGENTS.md'
    own.write_bytes(text.encode('utf-8'))
    assert instructions(planned(s, top)) == [norm(own)]


def test_a_path_through_a_junction_of_the_project_is_never_followed(s, monkeypatch):
    # Asking whether the file is there would reach wherever the junction leads, another machine included. The text is
    # taken as what it says: a rules file of one line.
    top = project(s)
    behind = write(s.tmp / 'elsewhere' / 'behind.md')
    junction(top / 'way', behind.parent)
    own = top / 'AGENTS.md'
    own.write_bytes(b'way/behind.md')
    asked = []

    def recorded(ask):
        def answer(path, *args, **kwargs):
            asked.append(str(path))
            return ask(path, *args, **kwargs)
        return answer

    with monkeypatch.context() as patched:
        for module, name in ((os, 'stat'), (os, 'lstat'), (os.path, 'isfile'), (os.path, 'exists'),
                             (os.path, 'realpath')):
            patched.setattr(module, name, recorded(getattr(module, name)))
        found = planned(s, top)
    assert instructions(found) == [norm(own)]
    assert any(norm(path) == norm(own) for path in asked), 'nothing was recorded'
    assert [path for path in asked if 'behind.md' in path] == []


# ---- a file with more than one name


MORE_NAMES = 'more than one name'


def test_a_file_with_more_than_one_name_goes_in_and_the_start_says_it_has(s, monkeypatch, capsys):
    top = project(s)
    linked, single = top / 'src' / 'AGENTS.md', write(top / 'AGENTS.md')
    other = write(s.tmp / 'elsewhere' / 'rules.md')
    linked.parent.mkdir()
    linked.hardlink_to(other)
    found = planned(s, top / 'src')
    assert instructions(found) == [norm(linked), norm(single)]
    lines = [line for line in printed_by(found, monkeypatch, capsys).splitlines() if MORE_NAMES in line]
    assert len(lines) == 1, lines
    assert lines[0].startswith('launcher: ') and norm(linked) in lines[0].replace('\\', '/').casefold(), lines
    # It went in: the line is neither a loss nor one of those that name what went in.
    assert not lines[0].startswith(('launcher: loss:', 'launcher: repository rules:')), lines


def test_a_file_with_one_name_is_not_said_to_have_more(s, monkeypatch, capsys):
    top = project(s)
    write(top / 'AGENTS.md')
    assert MORE_NAMES not in printed_by(planned(s, top), monkeypatch, capsys)


# ---- a file that is not UTF-8 text


RULES = 'Use tabs.\r\nRun the tests.\r\n'


@pytest.mark.parametrize('data', [
    codecs.BOM_UTF16_LE + RULES.encode('utf-16-le'),
    codecs.BOM_UTF16_BE + RULES.encode('utf-16-be'),
    RULES.encode('utf-16-le'),
    b'Use tabs.\n' * 200 + b'\x00' + b'Run the tests.\n',
], ids=['utf-16-le-with-a-mark', 'utf-16-be-with-a-mark', 'utf-16-le-without-a-mark',
        'a-null-after-the-first-kilobyte'])
def test_a_file_with_a_null_byte_is_left_out_and_has_no_stand_in(s, monkeypatch, capsys, data):
    top = project(s)
    own = top / 'AGENTS.md'
    own.write_bytes(data)
    write(top / 'CLAUDE.md', 'the rules\n')
    found = planned(s, top)
    assert instructions(found) == []
    printed = printed_by(found, monkeypatch, capsys)
    assert left_out(printed, own).startswith(' is left out: '), printed
    assert 'it is not UTF-8 text' in printed, printed


@pytest.mark.parametrize('data', ['Responda em português.\n'.encode('cp1252'), b'',
                                  codecs.BOM_UTF8 + 'Responda em português.\n'.encode()],
                         ids=['cp1252', 'empty', 'utf-8-with-a-mark'])
def test_a_file_without_a_null_byte_goes_in_whatever_its_encoding(s, monkeypatch, capsys, data):
    top = project(s)
    own = top / 'AGENTS.md'
    own.write_bytes(data)
    found = planned(s, top)
    assert instructions(found) == [norm(own)]
    assert LEFT_OUT not in printed_by(found, monkeypatch, capsys)
