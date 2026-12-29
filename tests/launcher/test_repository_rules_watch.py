"""The repository's rules files while a session runs. opencode follows the files its `instructions` name and reads one
again when it changes, by its real path (read in opencode 2.2.5's binary), outside the guard's read rules. So the
session's watch stops the session when a rules file the start named, or a folder on the way to it from the project's
top, becomes a link, a junction or any other reparse point, or when the file's real path leaves the project: exit 4 and
a `launcher: stopped:` line naming the path. The rules are the project's own files, so editing one, or deleting it and
writing it again, stops nothing, and neither does a change to a file the start did not name.

The session's opencode is a stand-in that makes each change, lets the watch take a whole look after it, and then ends.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.launcher.helpers import repo
from tests.launcher.test_home_writes import junction
from tests.launcher.test_plan import GIT_BASH, Scratch
from tests.launcher.test_repository_rules import file_link, instructions, norm, planned, write
from tests.processes import HANG_GUARD_S
from toolframe.launcher import run

pytestmark = pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it')

STOPPED = 'launcher: stopped: '
HUNG = 99


class Project:
    """A repository with a rules file at its top, one in `src` and one in the session's folder `src/deep/here`;
    `src/deep` has none. Beside them, files no start from that folder names."""

    def __init__(self, tmp_path: Path) -> None:
        self.s = Scratch(tmp_path)
        self.outside = tmp_path / 'elsewhere'
        self.outside.mkdir()
        self.top = repo(self.s.work / 'project', self.s.environ)
        self.src = self.top / 'src'
        self.workdir = self.src / 'deep' / 'here'
        self.named = [write(self.workdir / 'AGENTS.md'), write(self.src / 'CLAUDE.md'), write(self.top / 'AGENTS.md')]
        self.beside = write(self.top / 'CLAUDE.md')
        self.other = write(self.top / 'other' / 'AGENTS.md').parent


@pytest.fixture
def p(tmp_path):
    return Project(tmp_path)


def replace(folder: Path, target: Path) -> None:
    """Move `folder` to `target` and leave a junction to it in its place: every file reads as it did, by another way."""
    folder.rename(target)
    junction(folder, target)


def session(p: Project, monkeypatch, *changes: Callable[[], object]) -> int:
    """The exit code of a start in the project's session folder whose session makes `changes`, each followed by a whole
    look of the watch, then ends with exit code 0. A watch that takes no look makes it end with `HUNG`."""
    found = planned(p.s, p.workdir)
    looks = [0]
    killed = []

    class Opencode:
        pid = 0

        def __init__(self) -> None:
            self.left = list(changes)
            self.due = 0
            self.ends = time.monotonic() + HANG_GUARD_S

        def wait(self, timeout=None) -> int:
            if killed:
                return 1
            if time.monotonic() > self.ends:
                return HUNG
            if looks[0] >= self.due:
                if not self.left:
                    return 0
                self.left.pop(0)()
                # The look under way may have begun before the change, so the one after it is waited for.
                self.due = looks[0] + 2
            time.sleep(min(timeout or 0.0, 0.05))
            raise subprocess.TimeoutExpired('opencode', timeout)

    real_watched = run.watched

    def watched(plan):
        watch = real_watched(plan)
        watch.poll_s = 0.2
        look = watch.check

        def counted():
            try:
                return look()
            finally:
                looks[0] += 1

        watch.check = counted
        return watch

    monkeypatch.setattr(run, 'watched', watched)
    monkeypatch.setattr(run.canary, 'run', lambda **kw: {'ok': True})
    monkeypatch.setattr(run.canary, 'kill_tree', killed.append)
    monkeypatch.setattr(run.subprocess, 'Popen', lambda *a, **kw: Opencode())
    return run.start(found)


def stops(p: Project, monkeypatch, capsys, change: Callable[[], object], path: Path) -> None:
    """The session that makes `change` is stopped with the one line that names `path`, or a rules file under it."""
    code = session(p, monkeypatch, change)
    printed = capsys.readouterr().err
    assert code == run.EXIT_STOPPED, f'the session ended with {code}: {printed}'
    lines = [line for line in printed.splitlines() if line.startswith(STOPPED)]
    assert len(lines) == 1, printed
    assert norm(path) in lines[0].replace('\\', '/').casefold(), lines[0]


def goes_on(p: Project, monkeypatch, capsys, *changes: Callable[[], object]) -> None:
    code = session(p, monkeypatch, *changes)
    printed = capsys.readouterr().err
    assert code == 0 and STOPPED not in printed, f'the session ended with {code}: {printed}'


def test_the_start_names_the_three_files_these_sessions_change(p):
    # Without this, the sessions that go on would prove nothing: no file they change would be a named one.
    assert instructions(planned(p.s, p.workdir)) == [norm(path) for path in p.named]


# ---- the session stops


@pytest.mark.parametrize('where', ['inside', 'outside'])
@pytest.mark.parametrize('folder', ['of-the-file', 'above-it'])
def test_a_folder_on_the_way_to_a_named_file_replaced_by_a_junction_stops_the_session(p, monkeypatch, capsys, folder,
                                                                                     where):
    # `src` holds a rules file itself; `src/deep` holds none and is only on the way to one. The junction's target is
    # the same folder moved, so no file's text changes. Inside the project the real paths stay in it all the same.
    replaced = p.src if folder == 'of-the-file' else p.workdir.parent
    target = (p.top if where == 'inside' else p.outside) / 'moved'
    stops(p, monkeypatch, capsys, lambda: replace(replaced, target), replaced)


def test_a_project_moved_away_and_joined_back_stops_the_session(p, monkeypatch, capsys):
    # No folder below the top is a link, but every named file's real path has left the project.
    stops(p, monkeypatch, capsys, lambda: replace(p.top, p.outside / 'project'), p.top)


def test_a_named_file_replaced_by_a_junction_stops_the_session(p, monkeypatch, capsys):
    def change() -> None:
        p.named[0].unlink()
        junction(p.named[0], p.outside)

    stops(p, monkeypatch, capsys, change, p.named[0])


@pytest.mark.parametrize('where', ['inside', 'outside'])
def test_a_named_file_replaced_by_a_symbolic_link_stops_the_session(p, monkeypatch, capsys, where):
    # The link's target holds the file's own text.
    target = write((p.top if where == 'inside' else p.outside) / 'rules.md')
    file_link(p.outside / 'probe.md', target)

    def change() -> None:
        p.named[0].unlink()
        file_link(p.named[0], target)

    stops(p, monkeypatch, capsys, change, p.named[0])


# ---- the session goes on


def test_editing_the_named_files_does_not_stop_the_session(p, monkeypatch, capsys):
    goes_on(p, monkeypatch, capsys, *(lambda path=path: write(path, 'another rule\n') for path in p.named))


def test_a_named_file_deleted_and_written_again_does_not_stop_the_session(p, monkeypatch, capsys):
    # The watch looks between the two, as it may when a tool saves a file this way.
    goes_on(p, monkeypatch, capsys, p.named[0].unlink, lambda: write(p.named[0], 'another rule\n'))


def test_a_named_file_s_folder_removed_and_made_again_does_not_stop_the_session(p, monkeypatch, capsys):
    # As a checkout of a branch without that folder, and back, does.
    goes_on(p, monkeypatch, capsys, lambda: shutil.rmtree(p.src), lambda: write(p.named[1], 'another rule\n'))


@pytest.mark.parametrize('where', ['inside', 'outside'])
@pytest.mark.parametrize('what', ['a-folder-off-the-way', 'the-claude-md-beside'])
def test_a_file_the_start_did_not_name_replaced_the_same_way_does_not_stop_the_session(p, monkeypatch, capsys, what,
                                                                                      where):
    target = (p.top if where == 'inside' else p.outside) / 'moved'

    def change() -> None:
        if what == 'a-folder-off-the-way':
            replace(p.other, target)
        else:
            p.beside.unlink()
            target.mkdir()
            junction(p.beside, target)

    goes_on(p, monkeypatch, capsys, change)
