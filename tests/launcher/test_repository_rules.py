"""The repository's rules files in a launched session. `OPENCODE_DISABLE_PROJECT_CONFIG` keeps a repository from
changing the configuration and also keeps opencode from finding the repository's rules, so the launcher finds them and
names them, by absolute path, in the `instructions` of the `opencode.json` it renders.

One file per folder, from the session's folder up to the top of its work tree, in that order (the order opencode's own
search gives): `AGENTS.md`, or `CLAUDE.md` in a folder that has no `AGENTS.md`. Nothing above the top goes in, and
outside a work tree only the session's folder is looked at. opencode reads these files outside the guard's read rules,
so a link, a junction and a file over the ceiling are left out, and the start says which file and why.

The start and `toolframe status` print one `launcher: repository rules: <path>` line for each file that went in, or
`launcher: repository rules: none`; a file left out is a `launcher: loss:` line of the start.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests.launcher.helpers import losses, repo, start
from tests.launcher.test_command import INSTALLATION, status_env
from tests.launcher.test_home_writes import junction
from tests.launcher.test_plan import GIT_BASH, Scratch
from toolframe.launcher.policy import Refused

pytestmark = pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it')

PROFILES = ('test', 'real')
SAID = 'launcher: repository rules: '
# The largest rules file that goes in, in bytes, for each file on its own.
CEILING = 64 * 1024
CEILING_TEXT = r'65[,._]?536|64 kib'


@pytest.fixture
def s(tmp_path):
    return Scratch(tmp_path)


def norm(path: Path | str) -> str:
    return os.path.abspath(str(path)).replace('\\', '/').casefold()


def write(path: Path, text: str = 'a rule\n') -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


def project(s: Scratch, profile: str = 'test') -> Path:
    """A repository a session of `profile` may start in."""
    return repo((s.work if profile == 'test' else s.tmp / 'daily') / 'project', s.environ)


def planned(s: Scratch, workdir: Path, profile: str = 'test'):
    if profile == 'test':
        return s.plan(s.test_policy(), workdir=workdir)
    return s.plan(s.real_policy(), home=s.tmp / 'realhome', workdir=workdir)


def instructions(found) -> list[str]:
    """The `instructions` of the configuration opencode will read, as absolute paths in one form."""
    named = json.loads(found.home.config.read_text(encoding='utf-8')).get('instructions', [])
    for path in named:
        assert os.path.isabs(path), f'{path} is not an absolute path'
    return [norm(path) for path in named]


def said(printed: str) -> list[str]:
    """What the `launcher: repository rules:` lines of `printed` say, paths in one form."""
    return [line[len(SAID):].strip().replace('\\', '/').casefold() for line in printed.splitlines()
            if line.startswith(SAID)]


def said_left_out(printed: str, path: Path) -> str:
    """What the one loss line of `printed` that names the file `path` says besides that path, whose folders carry the
    test's own name."""
    lines = [line.replace('\\', '/').casefold() for line in losses(printed)]
    lines = [line for line in lines if norm(path) in line]
    assert len(lines) == 1, printed
    return lines[0].replace(norm(path), '')


# ---- which files go in


@pytest.mark.parametrize('profile', PROFILES)
def test_each_folder_from_the_session_s_up_to_the_project_s_top_gives_its_rules_file(s, profile):
    top = project(s, profile)
    at_top = write(top / 'AGENTS.md')
    middle = write(top / 'src' / 'AGENTS.md')
    workdir = top / 'src' / 'empty' / 'deep'
    deepest = write(workdir / 'AGENTS.md')
    # Folders that are not on the way up from the session's give nothing.
    write(top / 'other' / 'AGENTS.md')
    write(workdir / 'below' / 'AGENTS.md')
    assert instructions(planned(s, workdir, profile)) == [norm(deepest), norm(middle), norm(at_top)]


def test_claude_md_goes_in_only_for_a_folder_without_an_agents_md(s):
    top = project(s)
    both = write(top / 'AGENTS.md')
    write(top / 'CLAUDE.md')
    alone = write(top / 'src' / 'CLAUDE.md')
    assert instructions(planned(s, top / 'src')) == [norm(alone), norm(both)]


def test_nothing_above_the_project_s_top_goes_in(s):
    # The project lies in a folder of another repository, inside the roots, whose rules are not this project's.
    outer = project(s)
    write(outer / 'AGENTS.md')
    write(outer / 'vendor' / 'CLAUDE.md')
    inner = repo(outer / 'vendor' / 'inner', s.environ)
    own = write(inner / 'AGENTS.md')
    assert instructions(planned(s, inner)) == [norm(own)]


def test_outside_a_work_tree_only_the_session_s_folder_gives_a_file(s):
    write(s.work / 'AGENTS.md')
    workdir = s.work / 'plain'
    own = write(workdir / 'AGENTS.md')
    assert instructions(planned(s, workdir)) == [norm(own)]


def test_the_owner_s_global_rules_do_not_go_in(s):
    write(s.profile / '.claude' / 'CLAUDE.md')
    write(s.profile / '.claude' / 'AGENTS.md')
    write(s.profile / '.config' / 'opencode' / 'AGENTS.md')
    top = project(s, 'real')
    own = write(top / 'AGENTS.md')
    found = planned(s, top, 'real')
    assert instructions(found) == [norm(own)]
    assert found.home.rules.read_text(encoding='utf-8') == ''


# ---- which files are left out


def file_link(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link)
    except OSError as error:
        pytest.skip(f'this account cannot make a symbolic link to a file: {error}')


@pytest.mark.parametrize('where', ['inside', 'outside'])
@pytest.mark.parametrize('kind', ['symbolic-link', 'junction'])
def test_a_link_or_a_junction_is_left_out_and_the_start_says_so(s, monkeypatch, capsys, kind, where):
    # The link at the top points at a file (a junction, at a folder) of the project or outside it: both are left out,
    # and the session's own rules file still goes in.
    top = project(s)
    target = write((top if where == 'inside' else s.tmp / 'elsewhere') / 'notes' / 'rules.md', 'a rule elsewhere\n')
    link = top / 'AGENTS.md'
    if kind == 'junction':
        junction(link, target.parent)
    else:
        file_link(link, target)
    own = write(top / 'src' / 'AGENTS.md')
    found = planned(s, top / 'src')
    assert instructions(found) == [norm(own)]
    assert start(found, monkeypatch) == 0
    line = said_left_out(capsys.readouterr().err, link)
    assert 'link' in line or 'junction' in line, line


def test_a_file_at_the_ceiling_goes_in(s):
    top = project(s)
    own = write(top / 'AGENTS.md', 'x' * CEILING)
    assert instructions(planned(s, top)) == [norm(own)]


def test_a_file_over_the_ceiling_is_left_out_and_the_start_says_so(s, monkeypatch, capsys):
    # The ceiling counts bytes: the file holds fewer characters than the ceiling.
    top = project(s)
    large = write(top / 'AGENTS.md', '\u00e9' * (CEILING // 2) + 'x')
    own = write(top / 'src' / 'AGENTS.md')
    found = planned(s, top / 'src')
    assert instructions(found) == [norm(own)]
    assert start(found, monkeypatch) == 0
    line = said_left_out(capsys.readouterr().err, large)
    assert re.search(CEILING_TEXT, line), line


def test_a_folder_named_like_a_rules_file_is_never_named(s):
    top = project(s)
    (top / 'AGENTS.md').mkdir()
    own = write(top / 'src' / 'AGENTS.md')
    assert instructions(planned(s, top / 'src')) == [norm(own)]


def readable(path: Path, yes: bool) -> None:
    if os.name != 'nt':
        return path.chmod(0o644 if yes else 0)
    icacls = Path(os.environ.get('SYSTEMROOT', r'C:\Windows')) / 'System32' / 'icacls.exe'
    change = ['/remove:d', '*S-1-1-0'] if yes else ['/deny', '*S-1-1-0:(RD)']
    subprocess.run([str(icacls), str(path), *change], capture_output=True, check=True, timeout=60)


def test_a_file_that_cannot_be_read_is_left_out_and_the_start_says_so(s, monkeypatch, capsys):
    # Its size and attributes can still be read; its text cannot, by a deny entry in its access list for everyone.
    top = project(s)
    closed = write(top / 'AGENTS.md')
    own = write(top / 'src' / 'AGENTS.md')
    readable(closed, False)
    try:
        with pytest.raises(PermissionError):
            closed.read_bytes()
        found = planned(s, top / 'src')
        assert instructions(found) == [norm(own)]
        assert start(found, monkeypatch) == 0
        line = said_left_out(capsys.readouterr().err, closed)
        assert 'read' in line, line
    finally:
        # The start replaced this module's `Popen` with its stand-in, which `subprocess.run` would use.
        monkeypatch.undo()
        readable(closed, True)


def test_a_hard_link_goes_in_as_the_regular_file_it_is(s):
    # A hard link is a second name of a file, with no target to resolve: this name is a regular file of the project.
    # The guard judges the command that makes such a link by both names; after that the session's file tools read this
    # name as any other file of the project, so naming it as a rules file opens nothing they do not. No clone brings
    # one, and a project whose AGENTS.md and CLAUDE.md are one file under two names keeps its rules.
    top = project(s)
    elsewhere = write(s.tmp / 'elsewhere' / 'rules.md')
    os.link(elsewhere, top / 'AGENTS.md')
    write(top / 'src' / 'AGENTS.md')
    os.link(top / 'src' / 'AGENTS.md', top / 'src' / 'CLAUDE.md')
    assert instructions(planned(s, top / 'src')) == [norm(top / 'src' / 'AGENTS.md'), norm(top / 'AGENTS.md')]


# ---- the start and status say which files went in


def status(s: Scratch, found) -> str:
    """What `toolframe status` prints for the home a start rendered; the adapter writes the options file in a session."""
    found.home.options.write_text(json.dumps(found.config['plugins'][0]['options']), encoding='utf-8')
    done = subprocess.run([sys.executable, '-B', '-m', 'toolframe.launcher', 'status', '--home', str(found.home.dir),
                           '--policy', str(found.policy.path)], cwd=str(s.tmp),
                          env=status_env(s.tmp, PYTHONPATH=str(INSTALLATION)), capture_output=True, text=True,
                          encoding='utf-8', timeout=120, stdin=subprocess.DEVNULL, check=False)
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_the_start_and_status_name_each_file_that_went_in(s, monkeypatch, capsys):
    top = project(s)
    files = [write(top / 'src' / 'CLAUDE.md'), write(top / 'AGENTS.md')]
    found = planned(s, top / 'src')
    assert start(found, monkeypatch) == 0
    printed = capsys.readouterr().err
    monkeypatch.undo()
    for text in (printed, status(s, found)):
        lines = said(text)
        assert len(lines) == len(files), text
        for path, line in zip(files, lines):
            assert norm(path) in line, text


@pytest.mark.parametrize('left_out', [False, True])
def test_the_start_and_status_say_when_no_file_went_in(s, monkeypatch, capsys, left_out):
    # With no rules file at all, and with one that was left out.
    top = project(s)
    if left_out:
        write(top / 'AGENTS.md', 'x' * (CEILING + 1))
    found = planned(s, top)
    assert instructions(found) == []
    assert start(found, monkeypatch) == 0
    printed = capsys.readouterr().err
    monkeypatch.undo()
    for text in (printed, status(s, found)):
        lines = said(text)
        assert len(lines) == 1 and lines[0].startswith('none'), text


# ---- the repository's configuration stays off


@pytest.mark.parametrize('profile', PROFILES)
def test_the_project_configuration_stays_off_in_a_repository_with_rules(s, profile):
    top = project(s, profile)
    write(top / 'AGENTS.md')
    env = planned(s, top, profile).env
    assert env['OPENCODE_DISABLE_PROJECT_CONFIG'] == '1'
    assert env['OPENCODE_CONFIG_PROJECT_DISABLE'] == '1'


@pytest.mark.parametrize('name', ['opencode.json', 'opencode.jsonc', '.opencode/opencode.json'])
@pytest.mark.parametrize('where', ['top', 'below'])
def test_a_repository_s_own_configuration_beside_its_rules_still_refuses_the_start(s, name, where):
    top = project(s)
    write(top / 'AGENTS.md')
    write(top / name, '{"instructions": ["AGENTS.md"]}')
    workdir = top if where == 'top' else top / 'src'
    workdir.mkdir(exist_ok=True)
    with pytest.raises(Refused, match='a project configuration is present'):
        planned(s, workdir)
