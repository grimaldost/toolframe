"""How far the search for a repository's rules files reaches, and what it never hands to opencode, which reads the files
it is given outside the guard's read rules.

- The search ends at the first folder that holds a `.git` entry, whatever that repository's configuration says of its
  work tree, and never goes above the policy's root.
- A file the policy closes, by a path of its own or by a link to it, stays out, and so do one the session's read rules
  deny, one opencode could read as a pattern and one on no drive.
"""

from __future__ import annotations

import os

import pytest

from tests.launcher.helpers import git, repo
from tests.launcher.test_home_writes import junction
from tests.launcher.test_plan import GIT_BASH, Scratch
from tests.launcher.test_repository_rules import instructions, norm, project, write
from tests.launcher.test_repository_rules_choice import left_out, planned, printed_by
from toolframe.launcher import rules, tree

pytestmark = pytest.mark.skipif(not GIT_BASH.is_file(), reason='Git Bash is not installed where the launcher fixes it')


@pytest.fixture
def s(tmp_path):
    return Scratch(tmp_path)


# ---- where the search ends


@pytest.mark.parametrize('form', ['a-git-folder', 'a-git-file'])
def test_a_work_tree_configured_above_the_project_gives_no_file_from_above(s, form):
    top = project(s)
    at_top, own = write(top / 'AGENTS.md'), write(top / 'src' / 'AGENTS.md')
    write(s.work / 'AGENTS.md')
    write(s.probes / 'AGENTS.md')
    if form == 'a-git-file':
        (top / '.git').rename(s.tmp / 'moved.git')
        (top / '.git').write_text(f'gitdir: {(s.tmp / "moved.git").as_posix()}\n', encoding='utf-8')
    git(['config', 'core.worktree', str(s.probes)], top, s.environ)
    assert instructions(planned(s, top / 'src')) == [norm(own), norm(at_top)]


def test_a_work_tree_configured_below_the_top_does_not_end_the_search_there(s):
    top = project(s)
    at_top, own = write(top / 'AGENTS.md'), write(top / 'src' / 'AGENTS.md')
    git(['config', 'core.worktree', str(top / 'src')], top, s.environ)
    assert instructions(planned(s, top / 'src')) == [norm(own), norm(at_top)]


def test_a_git_entry_that_is_no_repository_ends_the_search(s):
    top = project(s)
    write(top / 'AGENTS.md')
    own = write(top / 'src' / 'AGENTS.md')
    (top / 'src' / '.git').mkdir()
    assert instructions(planned(s, top / 'src')) == [norm(own)]


def test_the_search_never_goes_above_the_policy_s_root(s):
    # The root is a folder of the repository: the repository's own top lies above it.
    top = repo(s.tmp / 'whole', s.environ)
    write(top / 'AGENTS.md')
    at_root, own = write(top / 'app' / 'AGENTS.md'), write(top / 'app' / 'src' / 'AGENTS.md')
    found = planned(s, top / 'app' / 'src', test_roots=[str(top / 'app')])
    assert instructions(found) == [norm(own), norm(at_root)]


# ---- what the policy closes


@pytest.mark.parametrize('field', ['forbidden_roots', 'owner_secrets', 'git_global_config'])
def test_a_file_the_policy_closes_through_a_link_is_left_out(s, monkeypatch, capsys, field):
    # The policy names a junction outside the roots that leads into the project, so nothing in the path as written says
    # that it closes a folder there: only the link's target does. The global git file is a protected path; the rules
    # file is a comment, so git reads it as its configuration too.
    top = project(s, 'real')
    at_top = write(top / 'AGENTS.md')
    closed = write(top / 'notes' / 'AGENTS.md', '# a rule\n')
    link = junction(s.tmp / 'by-another-way', closed.parent)
    value = {'forbidden_roots': [str(link)], 'owner_secrets': [str(link)],
             'git_global_config': str(link / 'AGENTS.md')}[field]
    found = planned(s, top / 'notes', 'real', **{field: value})
    assert instructions(found) == [norm(at_top)]
    why = left_out(printed_by(found, monkeypatch, capsys), closed)
    assert any(word in why for word in ('forbidden root', 'protected path', 'owner secret')), why


def test_an_owner_secret_named_as_a_rules_file_is_left_out(s):
    top = project(s, 'real')
    secret = write(top / 'AGENTS.md')
    assert instructions(planned(s, top, 'real', owner_secrets=[str(secret)])) == []


def test_a_file_the_session_s_read_rules_deny_is_left_out(s, monkeypatch, capsys):
    # No path of the policy closes the folder: the rule that denies it is the one for every `.env.*`.
    top = project(s, 'real')
    at_top, denied = write(top / 'AGENTS.md'), write(top / '.env.d' / 'AGENTS.md')
    found = planned(s, denied.parent, 'real')
    assert instructions(found) == [norm(at_top)]
    why = left_out(printed_by(found, monkeypatch, capsys), denied)
    assert 'read' in why and 'den' in why, why


@pytest.mark.parametrize('folder', ['[slug]', '{a,b}', '@(x)'])
def test_a_path_opencode_could_read_as_a_pattern_is_left_out(s, monkeypatch, capsys, folder):
    top = project(s)
    at_top, odd = write(top / 'AGENTS.md'), write(top / folder / 'AGENTS.md')
    found = planned(s, odd.parent)
    assert instructions(found) == [norm(at_top)]
    assert 'pattern' in left_out(printed_by(found, monkeypatch, capsys), odd)


ELSEWHERE = '\\\\?\\' if os.name == 'nt' else '/'  # with the path's own slash, two: what a share starts with


def test_a_path_with_no_drive_letter_is_left_out(s, monkeypatch, capsys):
    # Stands in for a network share: the same local file, found under a path that starts with no drive letter.
    top = project(s)
    own = write(top / 'AGENTS.md')
    monkeypatch.setattr(rules, 'located', lambda path, top: type(path)(f'{ELSEWHERE}{path}') if path == own else None)
    found = planned(s, top)
    monkeypatch.undo()
    assert instructions(found) == []
    assert tree.ROOTED_WORDS in left_out(printed_by(found, monkeypatch, capsys), own)
