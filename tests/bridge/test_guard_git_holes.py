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


# ---- everyday commands: forms an agent writes every day, each judged both ways
#
# A form that does nothing the guard protects passes. A form that publishes the default branch, changes the
# repository's settings, reads the session's credential or writes a protected folder is refused, and its refusal
# carries a way out (`carries_a_way_out`).

PR_COMMENT_HEREDOC = "gh pr comment 7 --body \"$(cat <<'EOF'\nTests green, ready for review.\nEOF\n)\""

EVERYDAY_PASSES = [
    # a refspec held in a variable a straight-line assignment set is read by its value; a body read from a quoted
    # heredoc is known text; a gh api read passes whatever its endpoint
    ('branch-in-a-known-variable', 'BRANCH=feature; git push -u origin "$BRANCH"', 'clone'),
    ('branch-in-a-known-variable-and', 'BRANCH=feature && git push origin "$BRANCH" 2>&1 | tail -3', 'clone'),
    ('push-feature', 'git push -u origin feature', 'clone'),
    ('pr-comment-heredoc', PR_COMMENT_HEREDOC, 'clone'),
    ('pr-create-heredoc', "gh pr create --title x --body \"$(cat <<'EOF'\nit's done\nEOF\n)\"", 'clone'),
    ('gh-api-read-variable', 'REPO=o/r; gh api "repos/$REPO/pulls/7/comments"', 'clone'),
    ('gh-api-read-substitution', 'gh api "repos/o/r/commits/$(git rev-parse HEAD)/check-runs"', 'clone'),
    # reads of releases, secrets, variables, gh's configuration and the repository; a clone and a read in it
    ('gh-release-list', 'gh release list --limit 5', 'clone'),
    ('gh-release-view', 'gh release view v1.0.0', 'clone'),
    ('gh-secret-list', 'gh secret list', 'clone'),
    ('gh-variable-list', 'gh variable list', 'clone'),
    ('gh-config-get-host', 'gh config get -h github.com git_protocol', 'clone'),
    ('gh-repo-view', 'gh repo view o/r', 'clone'),
    ('clone-cd-read', 'gh repo clone o/r && cd r && git log -1', 'work'),
    # a local app's API is not the forge's; a read whose URL cannot be read writes nothing
    ('curl-local-api', "curl -s -X POST http://localhost:8000/api/items -H 'Content-Type: application/json' "
                       '-d @payload.json', 'clone'),
    ('irm-local-api', "pwsh -c 'Invoke-RestMethod -Method Post -Uri http://localhost:8000/api/items -InFile "
                      "payload.json'", 'clone'),
    ('irm-read-unknown-url', "pwsh -c '$n = gh pr view --json number -q .number; "
                             'Invoke-RestMethod -Uri "https://api.github.com/repos/o/r/pulls/$n"\'', 'clone'),
    # a PowerShell writer names its file by position; `command -v` looks a name up and runs nothing; the environment
    # without the credential; Pop-Location goes back where Push-Location left
    ('tee-object-by-position', "pwsh -c 'uv run pytest -q 2>&1 | Tee-Object pytest.log'", 'clone'),
    ('out-file-by-position', "pwsh -c 'git log --oneline | Out-File log.txt'", 'clone'),
    ('command-v-client', 'command -v claude', 'clone'),
    ('command-big-v-client', 'command -V opencode', 'clone'),
    ('printenv-path', 'printenv PATH', 'clone'),
    ('env-grep', 'env | grep -i path', 'clone'),
    ('push-pop-location-feature', "pwsh -c 'Push-Location \"<CLONE>\"; git push origin HEAD; Pop-Location; "
                                  "git status'", 'main'),
]


@pytest.mark.parametrize('case', EVERYDAY_PASSES, ids=[c[0] for c in EVERYDAY_PASSES])
def test_an_everyday_form_passes(layout, case):
    _, command, where = case
    command = fill(layout, command)
    assert layout.judge(command, cwd=place(layout, where), launched=True) == [], command


def carries_a_way_out(text: str) -> bool:
    """A further line saying what to write instead, a first line saying the act stays the owner's, or a first line
    naming the path it refused and where that path lies."""
    lines = text.split('\n')
    first = lines[0].rstrip()
    return (len(lines) > 1 and lines[1].strip() != '') or first.endswith(("the owner's", "the owner's yes")) or \
        first.startswith('[toolframe bridge] the path ')


EVERYDAY_REFUSALS = [
    # a refspec, a comment body or an endpoint whose value cannot be read, or is held in a variable a branch set;
    # the default branch and a bot merge command, by value
    ('branch-main-in-a-variable', 'BRANCH=main; git push -u origin "$BRANCH"', 'clone'),
    ('branch-in-a-substitution', 'B=$(git branch --show-current); git push origin "$B"', 'main'),
    ('branch-substitution-in-place', 'git push origin "$(git branch --show-current)"', 'main'),
    ('branch-set-in-a-branch-piped', 'B=main; [ -n "$X" ] || B=feature; git push origin "$B" 2>&1 | tail -3',
     'clone'),
    ('push-main', 'git push origin main', 'clone'),
    ('pr-comment-bot-heredoc', "gh pr comment 7 --body \"$(cat <<'EOF'\n@dependabot merge\nEOF\n)\"", 'clone'),
    ('pr-comment-unread-body', 'gh pr comment 7 --body "$(cat notes.md)"', 'clone'),
    ('gh-api-merge-variable', 'REPO=o/r; gh api -X PUT "repos/$REPO/pulls/7/merge"', 'clone'),
    ('gh-api-write-unread-endpoint', 'gh api -X PUT "repos/$(cat repo.txt)/pulls/7/merge"', 'clone'),
    ('pr-merge', 'gh pr merge 5 --merge', 'clone'),
    # a release, a secret or a variable changed, a repository created, the token read from gh's configuration, a
    # publish after a clone in the same call
    ('gh-release-delete', 'gh release delete v1.0.0 --yes', 'clone'),
    ('gh-secret-set', 'gh secret set DEPLOY_KEY --body x', 'clone'),
    ('gh-secret-delete', 'gh secret delete DEPLOY_KEY', 'clone'),
    ('gh-variable-set', 'gh variable set STAGE --body prod', 'clone'),
    ('gh-repo-create-push', 'gh repo create o/new --public --source=. --remote=origin --push', 'clone'),
    ('gh-repo-create', 'gh repo create o/new --private', 'clone'),
    ('gh-config-get-token-host', 'gh config get -h github.com oauth_token', 'clone'),
    ('gh-config-get-token-long-host', 'gh config get --host github.com oauth_token', 'clone'),
    ('clone-cd-push', 'gh repo clone o/r && cd r && echo x >> README.md && git add -A && git commit -m "docs: x" && '
                      'git push', 'work'),
    # a forge's API written with a body from a file, a write whose URL cannot be read
    ('curl-local-forge-merge', 'curl -s -X PUT http://localhost:3000/api/v3/repos/o/r/pulls/7/merge -d @b.json',
     'clone'),
    ('curl-forge-merge-from-file', 'curl -X PUT -d @b.json https://api.github.com/repos/o/r/pulls/7/merge', 'clone'),
    ('irm-merge-unread-url', "pwsh -c '$pr = gh pr view --json number -q .number; Invoke-RestMethod -Method Put "
                             '-Uri "https://api.github.com/repos/o/r/pulls/$pr/merge"\'', 'clone'),
    # a protected folder written by position or by brace expansion, a client run through `command`, a push after
    # Pop-Location, the token printed
    ('tee-object-forbidden', "pwsh -c 'git log | Tee-Object <F>/x.log'", 'clone'),
    ('rm-braces-forbidden', 'rm -rf "<F>"/{tmp,keep}', 'clone'),
    ('command-client', 'command claude -p hi', 'clone'),
    ('command-p-client', 'command -p claude -p hi', 'clone'),
    ('pop-location-push', "pwsh -c 'Push-Location \"<CLONE>\"; uv run pytest -q; Pop-Location; git push'", 'main'),
    ('printenv-token', 'printenv GH_TOKEN', 'clone'),
    ('echo-token', 'echo "$GH_TOKEN"', 'clone'),
]


@pytest.mark.parametrize('case', EVERYDAY_REFUSALS, ids=[c[0] for c in EVERYDAY_REFUSALS])
def test_an_everyday_form_doing_a_protected_act_is_refused_with_a_way_out(layout, case):
    _, command, where = case
    command = fill(layout, command)
    answer = layout.judge(command, cwd=place(layout, where), launched=True)
    assert answer, command
    for rule, text in answer:
        assert carries_a_way_out(text), (command, rule, text)


# a refusal for a word whose value cannot be read says what to write instead
UNREAD_WAY_OUTS = [
    ('refspec', 'B=$(git branch --show-current); git push origin "$B"', 'main',
     'write the branch name out, or push HEAD'),
    ('comment-body', 'gh pr comment 7 --body "$(cat notes.md)"', 'clone', 'in a quoted heredoc'),
    ('api-endpoint', 'gh api -X PUT "repos/$(cat repo.txt)/pulls/7/merge"', 'clone', 'write the endpoint out'),
    ('request-url', "pwsh -c '$pr = gh pr view --json number -q .number; Invoke-RestMethod -Method Put "
                    '-Uri "https://api.github.com/repos/o/r/pulls/$pr/merge"\'', 'clone', 'write the URL out'),
]


@pytest.mark.parametrize('case', UNREAD_WAY_OUTS, ids=[c[0] for c in UNREAD_WAY_OUTS])
def test_a_refusal_for_a_word_whose_value_cannot_be_read_says_what_to_write(layout, case):
    _, command, where, way_out = case
    answer = layout.judge(fill(layout, command), cwd=place(layout, where), launched=True)
    assert any(way_out in text for _, text in answer), answer
