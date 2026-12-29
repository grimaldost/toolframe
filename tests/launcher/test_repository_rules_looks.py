"""The looks at the repository's named rules files, taken one by one, and the canary, which gets none of them.

A look asks what is at each named path and then for its real path. A tool that saves the file between the two makes the
second answer name another path though no link was ever there: measured, `\\\\?\\` before the path, the name of the
backup the save made, or a path under `$Extend\\$Deleted`. So one such answer is asked again, and only a file still
found elsewhere stops the session. Each answer is put in the place of the real one here, never raced for.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.launcher.test_home_writes import junction
from tests.launcher.test_plan import GIT_BASH
from tests.launcher.test_repository_rules import instructions, norm, planned
from tests.launcher.test_repository_rules_watch import STOPPED, Project, replace
from toolframe.launcher import rules, run

pytestmark = pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it')


@pytest.fixture
def p(tmp_path):
    return Project(tmp_path)


def answers(monkeypatch, path: Path, given: list) -> list:
    """Make `os.path.realpath` answer for the file `path` what `given` holds, in turn (an exception is raised), and
    truly once `given` is used up; the answers given so far."""
    truly, used = os.path.realpath, []

    def realpath(asked, **kwargs):
        if norm(asked) != norm(path):
            return truly(asked, **kwargs)
        answer = given[len(used)] if len(used) < len(given) else truly(asked, **kwargs)
        used.append(answer)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(os.path, 'realpath', realpath)
    return used


@pytest.mark.parametrize('saved, which', [('replaced', 0), ('replaced', 2), ('replaced-with-a-backup', 0),
                                          ('deleted', 0), ('closed-for-a-moment', 0)])
def test_a_file_saved_between_the_two_questions_of_a_look_does_not_stop_the_session(p, monkeypatch, saved, which):
    path = p.named[which]
    watch = run.watched(planned(p.s, p.workdir))
    used = answers(monkeypatch, path, [{
        'replaced': f'\\\\?\\{path}', 'replaced-with-a-backup': str(path.with_suffix('.bak')),
        'deleted': '\\\\?\\C:\\$Extend\\$Deleted\\00060000009685F756A9CB7C',
        'closed-for-a-moment': PermissionError(13, 'Access is denied')}[saved]])
    assert watch.check() is None
    assert len(used) >= 2, 'the look did not ask for the real path again'


@pytest.mark.parametrize('answer', ['another-file', 'cannot-be-looked-at'])
def test_a_file_still_elsewhere_at_the_second_look_stops_the_session(p, monkeypatch, answer):
    path = p.named[0]
    watch = run.watched(planned(p.s, p.workdir))
    given = str(p.outside / 'AGENTS.md') if answer == 'another-file' else PermissionError(13, 'Access is denied')
    answers(monkeypatch, path, [given] * 50)
    found = watch.check()
    assert found is not None, 'the look passed a file that is reached elsewhere'
    if answer == 'another-file':
        assert norm(path) in found.replace('\\', '/').casefold(), found


def test_a_link_seen_there_is_not_asked_about_again(p, monkeypatch):
    # No save makes a link, so one that is seen is certain. Asked again, it could be gone by then, and opencode may have
    # read through it meanwhile.
    path = p.named[0]
    watch = run.watched(planned(p.s, p.workdir))
    path.unlink()
    junction(path, p.outside)
    waits = []

    def pause(seconds: float) -> None:
        waits.append(seconds)
        path.unlink(missing_ok=True)
        path.write_text('a rule\n', encoding='utf-8')

    monkeypatch.setattr(rules.time, 'sleep', pause)
    found = watch.check()
    assert found is not None and norm(path) in found.replace('\\', '/').casefold(), found
    assert waits == []


@pytest.mark.parametrize('which', [0, 1, 2])
def test_each_named_file_is_looked_at(p, which):
    # Only this one file is replaced: the way to the others has no link.
    path = p.named[which]
    watch = run.watched(planned(p.s, p.workdir))
    path.unlink()
    junction(path, p.outside)
    found = watch.check()
    assert found is not None and norm(path) in found.replace('\\', '/').casefold(), found


def test_the_files_are_looked_at_once_more_right_before_opencode_starts(p, monkeypatch, capsys):
    # The link is made while the canary runs, and the watch's own looks come too late to see it.
    found = planned(p.s, p.workdir)
    watched = run.watched

    def seldom(plan):
        watch = watched(plan)
        watch.poll_s = 3600
        return watch

    def canary(**kwargs) -> dict:
        replace(p.src, p.outside / 'moved')
        return {'ok': True}

    def opencode(*args, **kwargs):
        raise AssertionError('opencode started and would have read the files through the link')

    monkeypatch.setattr(run, 'watched', seldom)
    monkeypatch.setattr(run.canary, 'run', canary)
    monkeypatch.setattr(run.subprocess, 'Popen', opencode)
    assert run.start(found) == run.EXIT_STOPPED
    lines = [line for line in capsys.readouterr().err.splitlines() if line.startswith(STOPPED)]
    assert len(lines) == 1 and norm(p.src) in lines[0].replace('\\', '/').casefold(), lines


def test_the_canary_s_configuration_carries_no_rules_file(p):
    # The canary proves that the adapter loads and denies. opencode would keep the text it reads in the canary's
    # database, one more copy at every start.
    found = planned(p.s, p.workdir)
    assert instructions(found) == [norm(path) for path in p.named]
    assert 'instructions' not in run.canary_config(found)
    assert len(found.config['instructions']) == len(p.named), "the session's own configuration lost them"
