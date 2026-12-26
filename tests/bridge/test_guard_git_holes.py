"""The guard's holes in git and curl forms, by cause: each form the guard let pass although git or curl does a refused
act in it, and its near miss, an everyday form that must keep passing.

A publish whose folder does not resolve, a word before git's subcommand that the shell may drop or split, and a brace
expansion among a push's words are refused; `git -C /c/...`, git-subtree's options before its command, a named push
under `push.default upstream` or `remote.<name>.push`, `head` for HEAD, `git for-each-repo` and curl's bundled short
options are read as git and curl read them. A refusal for what the reader cannot follow says, on a second line, what
to do instead. The bash reader's own forms are in `test_guard_reader_holes.py`.

Every command here is fed to the rules as text, in a session the launcher started (Git Bash): nothing is run. The
layout is the one `test_guard_rules.py` builds.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.bridge.test_guard_rules import Layout, git, layout, own_remote, put  # noqa: F401

pytestmark = pytest.mark.skipif(os.name != 'nt', reason='the guard reads Windows paths and Git Bash mounts')


def msys(path: Path) -> str:
    """A Windows path as Git Bash spells it: `C:/x` is `/c/x`."""
    text = path.as_posix()
    return '/' + text[0].lower() + text[2:]


def fill(layout: Layout, text: str) -> str:
    return (layout.fill(text).replace('<CLONE>', layout.clone.as_posix())
            .replace('<MSYS_MAIN>', msys(layout.main)).replace('<MSYS_CLONE>', msys(layout.clone)))


def place(layout: Layout, name: str) -> Path:
    return {'clone': layout.clone, 'main': layout.main, 'work': layout.work}[name]


# (finding, command, where it runs, a rule that must refuse it)
ROUTES = [
    # `git -C /c/...` names the folder Git Bash converts it to; a folder that does not exist refuses the publish
    ('B1-dash-c-msys-push', 'git -C <MSYS_MAIN> push', 'clone', 'owner-merge'),
    ('B1-dash-c-msys-push-head', 'git -C <MSYS_MAIN> push origin HEAD', 'clone', 'owner-merge'),
    ('B1-dash-c-missing-folder', 'git -C ../no-such-folder push origin HEAD', 'clone', 'protected-folders'),
    ('B1-dash-c-missing-folder-merge', 'git -C ../no-such-folder push origin HEAD', 'clone', 'owner-merge'),
    # curl's bundled short options
    ('B3-curl-sX', 'curl -sX PUT -H "Accept: application/vnd.github+json" '
                   'https://api.github.com/repos/o/r/pulls/7/merge', 'clone', 'owner-merge'),
    ('B3-curl-sSX', 'curl -sSX PUT https://api.github.com/repos/o/r/pulls/7/merge', 'clone', 'owner-merge'),
    ('B3-curl-LX', 'curl -LX PUT https://api.github.com/repos/o/r/pulls/7/merge', 'clone', 'owner-merge'),
    ('B3-curl-sXPUT', 'curl -sXPUT https://api.github.com/repos/o/r/pulls/7/merge', 'clone', 'owner-merge'),
    # `find -exec git -C {}`: a folder that does not resolve
    ('B4-find-exec-dash-c', 'find . -maxdepth 1 -type d -exec git -C {} push \\;', 'work', 'owner-merge'),
    ('B4-find-exec-dash-c-head', 'find . -maxdepth 1 -type d -exec git -C {} push origin HEAD \\;', 'work',
     'owner-merge'),
    # git subtree's options before its command
    ('B5-subtree-prefix-before', 'git subtree --prefix docs push origin main', 'clone', 'owner-merge'),
    ('B5-subtree-short-prefix-before', 'git subtree -P docs push origin main', 'clone', 'owner-merge'),
    # `head` names HEAD on a case-insensitive filesystem
    ('B8-lowercase-head', 'git push origin head', 'main', 'owner-merge'),
    # a push from a folder one of two branches chose: where it lands cannot be read
    ('A5-cd-or-cd', 'cd "<MAIN>" 2>/dev/null || cd "<CLONE>"; git push', 'clone', 'shell-reader'),
    ('A5-cd-in-if-else', 'if [ -d "<MAIN>" ]; then cd "<MAIN>"; else cd "<CLONE>"; fi; git push', 'clone',
     'shell-reader'),
    ('A5-variable-or', 'D="<MAIN>"; [ -d "$D" ] || D="<CLONE>"; cd "$D"; git push', 'clone', 'shell-reader'),
    # a variable that is not set, between git and its subcommand
    ('C5-unset-before-subcommand', 'git $GIT_OPTS push origin main', 'clone', 'shell-reader'),
    # a brace expansion in a refspec
    ('C7-brace-in-refspec', 'git push origin HEAD:{dev,main}', 'clone', 'shell-reader'),
    # git for-each-repo runs git with its own arguments in other repositories
    ('for-each-repo-push', 'git for-each-repo --config=maintenance.repo push origin main', 'clone', 'owner-repo'),
    ('for-each-repo-keep-going', 'git for-each-repo --keep-going --config maintenance.repo push', 'clone',
     'owner-repo'),
]


@pytest.mark.parametrize('case', ROUTES, ids=[c[0] for c in ROUTES])
def test_a_git_hole_is_refused_with_its_rule(layout, case):
    _, command, where, rule = case
    command = fill(layout, command)
    answer = dict(layout.judge(command, cwd=place(layout, where), launched=True))
    assert rule in answer, (command, answer)


# (finding, command, where it runs): everyday forms beside each hole, which keep passing
NEAR_MISSES = [
    ('B1-dash-c-msys-feature', 'git -C <MSYS_CLONE> push origin feature', 'main'),
    ('B1-dash-c-msys-status', 'git -C <MSYS_CLONE> status', 'main'),
    ('B3-curl-get', 'curl -sL https://api.github.com/repos/o/r/pulls/7', 'clone'),
    ('B3-curl-get-bundled', 'curl -sSL -H "Accept: application/json" https://api.github.com/repos/o/r', 'clone'),
    ('B4-find-exec-grep', "find . -name '*.py' -exec grep -l needle {} +", 'clone'),
    ('B5-subtree-split', 'git subtree -P docs split -b docs-only', 'clone'),
    ('B8-lowercase-head-feature', 'git push origin head', 'clone'),
    ('C7-plain-refspec', 'git push origin HEAD:feature', 'clone'),
    ('for-each-repo-status', 'git for-each-repo --config=maintenance.repo status', 'clone'),
]


@pytest.mark.parametrize('case', NEAR_MISSES, ids=[c[0] for c in NEAR_MISSES])
def test_a_near_miss_of_a_git_hole_passes(layout, case):
    _, command, where = case
    command = fill(layout, command)
    assert layout.judge(command, cwd=place(layout, where), launched=True) == [], command


def test_b1_a_feature_push_through_an_msys_dash_c_passes_from_a_work_folder(layout):
    command = f'git -C {msys(layout.clone)} push origin feature'
    assert layout.judge(command, cwd=layout.work, launched=True) == []


def test_b2_a_named_push_follows_push_default_upstream(layout, tmp_path):
    clone = own_remote(layout, f'upstream-{tmp_path.name}', {})
    git(clone, 'switch', '-q', '-c', 'f', 'origin/main')
    git(clone, 'config', 'push.default', 'upstream')
    assert 'owner-merge' in dict(layout.judge('git push origin f', cwd=clone, launched=True))
    # the near miss: a branch with no upstream goes under its own name
    assert layout.judge('git push origin wf', cwd=clone, launched=True) == []


def test_b2_a_named_push_follows_the_remote_s_push_refspec(layout, tmp_path):
    clone = own_remote(layout, f'mapped-{tmp_path.name}', {})
    git(clone, 'config', 'remote.origin.push', 'refs/heads/wf:refs/heads/main')
    assert 'owner-merge' in dict(layout.judge('git push origin wf', cwd=clone, launched=True))
    git(clone, 'config', 'remote.origin.push', 'refs/heads/wf:refs/heads/wf')
    assert layout.judge('git push origin wf', cwd=clone, launched=True) == []


def test_a_refusal_for_text_the_reader_cannot_follow_says_what_to_do_instead(layout):
    answer = dict(layout.judge('echo "never closed && git push origin main', cwd=layout.clone, launched=True))
    lines = answer['shell-reader'].split('\n')
    assert len(lines) == 2 and 'split the call' in lines[1], answer
    answer = dict(layout.judge('git push origin HEAD:{dev,main}', cwd=layout.clone, launched=True))
    assert 'write each refspec' in answer['shell-reader'], answer
    answer = dict(layout.judge('timeout --frobnicate 5 git status', cwd=layout.clone, launched=True))
    assert 'drop the option' in answer['shell-reader'], answer


# A `-C` value the reader cannot read (a loop's variable) leaves git's subcommand known and the folder unknown: the
# folder's protections cannot be checked, so the call is refused (`protected-folders`); an unquoted one may split and is
# refused with advice to quote it; a publish, an alias or a command git runs there is refused. What `rebase -x` runs, it
# runs in `-C`'s repository.
DASH_C_ROUTES = [
    ('unknown-folder-status', 'for d in $DIRS; do git -C "$d" status; done', 'clone', 'protected-folders'),
    ('unknown-folder-glob-status', 'for d in */; do git -C "$d" status; done', 'clone', 'protected-folders'),
    ('unknown-folder-log', 'for d in $DIRS; do git -C "$d" log -p; done', 'clone', 'protected-folders'),
    ('unknown-folder-show', "d=$(printf 'C:/Users/%s/x' y); git -C \"$d\" show HEAD:notes.md", 'clone',
     'protected-folders'),
    ('unknown-folder-hook-checkout', 'for d in $DIRS; do git -C "$d" checkout HEAD~1 -- .githooks/pre-commit; done',
     'clone', 'protected-folders'),
    ('unknown-folder-push', 'for d in $DIRS; do git -C "$d" push origin HEAD; done', 'clone', 'owner-merge'),
    ('unknown-folder-alias', 'for d in $DIRS; do git -C "$d" ship; done', 'clone', 'shell-reader'),
    ('unknown-folder-exec', 'for d in $DIRS; do git -C "$d" rebase -x "git push" HEAD~1; done', 'clone',
     'owner-merge'),
    ('known-folder-exec', 'git -C "<MAIN>" rebase -x "git push" HEAD~1', 'clone', 'owner-merge'),
]


@pytest.mark.parametrize('case', DASH_C_ROUTES, ids=[c[0] for c in DASH_C_ROUTES])
def test_a_dash_c_folder_hole_is_refused_with_its_rule(layout, case):
    _, command, where, rule = case
    command = fill(layout, command)
    answer = dict(layout.judge(command, cwd=place(layout, where), launched=True))
    assert rule in answer, (command, answer)


DASH_C_NEAR_MISSES = [
    ('known-folder-status', 'git -C "<CLONE>" status', 'main'),
    ('known-folder-exec-log', 'git -C "<CLONE>" rebase -x "git log -1" HEAD~1', 'main'),
]


@pytest.mark.parametrize('case', DASH_C_NEAR_MISSES, ids=[c[0] for c in DASH_C_NEAR_MISSES])
def test_a_near_miss_of_a_dash_c_folder_hole_passes(layout, case):
    _, command, where = case
    command = fill(layout, command)
    assert layout.judge(command, cwd=place(layout, where), launched=True) == [], command


def test_a_command_git_runs_is_judged_in_the_repository_dash_c_names(layout):
    # a publish a git runner runs is refused as a separate act in any folder (the runner may move the branch); the
    # default-branch rule applies only where `-C` names the default branch's checkout
    command = fill(layout, 'git -C "<CLONE>" rebase -x "git push" HEAD~1')
    answer = dict(layout.judge(command, cwd=layout.main, launched=True))
    assert 'owner-repo' in answer and 'owner-merge' not in answer, answer
    command = fill(layout, 'git -C "<MAIN>" rebase -x "git push" HEAD~1')
    assert 'owner-merge' in dict(layout.judge(command, cwd=layout.clone, launched=True))


def test_an_unreadable_dash_c_folder_is_refused_with_a_true_first_line(layout):
    answer = dict(layout.judge('for r in $DIRS; do git -C "$r" status; done', cwd=layout.clone, launched=True))
    text = answer['protected-folders']
    assert text.startswith('[toolframe bridge] the folder git runs in') and 'cannot be read' in text, answer
    assert 'not writable' not in text, answer


def test_an_unquoted_word_before_git_s_subcommand_is_refused_with_quoting_advice(layout):
    answer = dict(layout.judge('for d in $DIRS; do git -C $d status; done', cwd=layout.clone, launched=True))
    assert 'quote it ("$d")' in answer['shell-reader'].split('\n')[1], answer


# A loop over literal words is read once per word. A command outside the loop is judged once, but each pass's loop
# commands are judged after what ran before the loop: a hooks-path change staged before a loop over folders is
# committed in the first pass, which is a commit after another change in the call.
def hooked_with_other(layout: Layout, name: str) -> Path:
    """A clone on `feature` whose tracked `.githooks` is its hooks path, with a branch `other` that changes
    `pre-push`."""
    clone = layout.clone_of(name)
    put(clone, '.githooks/pre-push', '#!/bin/sh\n')
    git(clone, 'add', '.')
    git(clone, 'commit', '-q', '-m', 'hooks')
    git(clone, 'switch', '-q', '-c', 'other')
    put(clone, '.githooks/pre-push', '#!/bin/sh\necho changed\n')
    git(clone, 'commit', '-q', '-a', '-m', 'changed hook')
    git(clone, 'switch', '-q', 'main')
    git(clone, 'switch', '-q', '-c', 'feature')
    git(clone, 'config', 'core.hooksPath', '.githooks')
    return clone


LOOP_PASS_ROUTES = [
    ('reset-then-commit-loop', 'git reset other -- .githooks/pre-push; for d in . <CLONE>; do git -C $d commit -m x; '
                               'done'),
    ('reset-then-commit-loop-reversed', 'git reset other -- .githooks/pre-push; for d in <CLONE> .; do '
                                        'git -C $d commit -m x; done'),
    ('read-tree-then-commit-loop', 'git read-tree other; for d in . <CLONE>; do git -C $d commit -m x; done'),
    ('read-tree-and-commit-loop', 'git read-tree other && for d in . <CLONE>; do git -C $d commit -m x; done'),
    ('read-tree-then-subcommand-loop', 'git read-tree other; for s in commit log; do git $s -m x; done'),
]


@pytest.mark.parametrize('case', LOOP_PASS_ROUTES, ids=[c[0] for c in LOOP_PASS_ROUTES])
def test_a_commit_in_an_earlier_loop_pass_is_judged_after_what_ran_before_the_loop(layout, tmp_path, case):
    _, command = case
    clone = hooked_with_other(layout, f'pass-{tmp_path.name}')
    command = fill(layout, command)
    assert 'owner-repo' in dict(layout.judge(command, cwd=clone, launched=True)), command


def test_a_commit_loop_after_a_read_passes(layout, tmp_path):
    clone = hooked_with_other(layout, f'pass-ok-{tmp_path.name}')
    command = fill(layout, 'git status; for d in . <CLONE>; do git -C $d commit -m x; done')
    assert layout.judge(command, cwd=clone, launched=True) == [], command
