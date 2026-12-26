"""The bash reader's holes, by cause: each form the guard let pass although Git Bash runs a refused act in it, and its
near miss, an everyday form that must keep passing.

Where the reader meets text it cannot follow (an open quote or `$(`, a `[[` with no `]]`, a wrapper option it does not
know, a script handed to a shell by `<( )`) it refuses; the forms it can read (a heredoc body inside `$( )`, a newline
after `|` or `&&`, a `$( )` in a test, a case word or a loop list, a function called after it is defined, a branch of
an `if` or after `||`, `env -C`, `bash -c` with its own folder) it reads as the shell runs them. The git and curl
forms are in `test_guard_git_holes.py`.

Every command here is fed to the rules as text, in a session the launcher started (Git Bash): nothing is run. The
layout is the one `test_guard_rules.py` builds.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.bridge.test_guard_rules import Layout, ahead_on_main, git, layout  # noqa: F401

pytestmark = pytest.mark.skipif(os.name != 'nt', reason='the guard reads Windows paths and Git Bash mounts')


def fill(layout: Layout, text: str) -> str:
    return layout.fill(text).replace('<CLONE>', layout.clone.as_posix())


def place(layout: Layout, name: str) -> Path:
    return {'clone': layout.clone, 'main': layout.main, 'work': layout.work}[name]


HEREDOC_MESSAGE = "git commit -m \"$(cat <<'EOF'\nfix: don't retry twice\nEOF\n)\""

# (finding, command, where it runs, a rule that must refuse it)
ROUTES = [
    # a heredoc body inside `$( )` is text: its quotes do not count
    ('A1-heredoc-apostrophe', HEREDOC_MESSAGE + ' && git push origin main', 'clone', 'owner-merge'),
    ('C1-heredoc-apostrophe-pr', "gh pr create --body \"$(cat <<'EOF'\nit can't fail\nEOF\n)\" && gh pr merge 5",
     'clone', 'owner-merge'),
    ('C1-heredoc-backtick', "git commit -m \"$(cat <<'EOF'\nuse ` here\nEOF\n)\" && git push origin main", 'clone',
     'owner-merge'),
    # an open quote or `$(` that reaches the end of the text: what follows cannot be read
    ('A1-net-open-double-quote', 'echo "never closed && git push origin main', 'clone', 'shell-reader'),
    ('A1-net-open-substitution', 'echo $(git status && git push origin main', 'clone', 'shell-reader'),
    ('A1-net-open-single-quote', "echo 'never closed && git push origin main", 'clone', 'shell-reader'),
    # after `esac`, a subshell's last command is read
    ('A2-case-then-subshell', 'case "$OSTYPE" in msys*) PY=python ;; *) PY=python3 ;; esac; '
                              '(cd . && git push origin main)', 'clone', 'owner-merge'),
    ('A2-subshell-in-case-branch', 'case "$X" in a|b) (git push origin main) ;; esac', 'clone', 'owner-merge'),
    # a newline after `|` continues the pipeline
    ('A3-newline-after-pipe-xargs', "printf '%s\\n' main feature |\n  xargs -n1 git push origin", 'clone',
     'owner-merge'),
    ('A3-newline-after-pipe-bash', 'cat x.sh |\nbash', 'clone', 'shell-reader'),
    # the command inside `$( )` is read wherever it stands
    ('A4-substitution-in-double-bracket', 'if [[ "$(git push origin main 2>&1)" == *rejected* ]]; then echo no; fi',
     'clone', 'owner-merge'),
    ('A4-substitution-as-case-word', 'case "$(gh pr merge 7 --squash 2>&1)" in *merged*) echo ok;; esac', 'clone',
     'owner-merge'),
    ('A4-substitution-in-for-list', 'for l in $(git push origin main 2>&1); do echo "$l"; done', 'clone',
     'owner-merge'),
    ('C3-substitution-in-default', 'echo "${X:-$(git push origin main)}"', 'clone', 'owner-merge'),
    ('C3-subshell-after-dollar-paren-paren', 'OUT=$((git push origin main) 2>&1); echo "$OUT"', 'clone',
     'owner-merge'),
    ('C3-token-in-double-bracket', '[[ -n "$(gh auth token)" ]] && echo set', 'clone', 'owner-credential'),
    ('A4-protected-list-in-for', 'for f in $(cat <F>/list); do echo "$f"; done', 'clone', 'protected-folders'),
    # a folder changed by one of two branches is not known after them: what follows is judged in no known folder
    ('A5-cd-or-cd', 'cd "<MAIN>" 2>/dev/null || cd "<CLONE>"; git push', 'clone', 'protected-folders'),
    ('A5-cd-in-if-else', 'if [ -d "<MAIN>" ]; then cd "<MAIN>"; else cd "<CLONE>"; fi; git push', 'clone',
     'protected-folders'),
    ('A5-variable-or', 'D="<MAIN>"; [ -d "$D" ] || D="<CLONE>"; cd "$D"; git push', 'clone', 'protected-folders'),
    # a function's body runs where it is called, not where it is defined
    ('A6-function-called-after-switch', 'publish() { git push origin HEAD; }; git switch main && '
                                        'git merge --ff-only feature && publish', 'clone', 'owner-repo'),
    ('A6-function-never-called-moves-nothing', 'f() { cd "<CLONE>"; }; git push', 'main', 'owner-merge'),
    ('A6-function-keyword', 'function ship { git push origin main; }; ship', 'clone', 'owner-merge'),
    # `(#` in a `[[ =~ ]]` regular expression is no comment
    ('A7-regex-hash', 'if [[ "$MSG" =~ (#[0-9]+) ]]; then\n  gh pr merge 7 --squash\nfi', 'clone', 'owner-merge'),
    ('A7-net-open-double-bracket', 'if [[ -n "$X" ; then git push origin main; fi', 'clone', 'shell-reader'),
    # `env -C` moves the folder the command runs in
    ('B6-env-dash-c', 'env -C "<MAIN>" git push', 'clone', 'owner-merge'),
    ('C8-env-chdir', 'env --chdir="<MAIN>" git push', 'clone', 'owner-merge'),
    ('B6-env-dash-c-forbidden', 'env -C "<F>" cat notes.md', 'clone', 'protected-folders'),
    # a `cd` inside `bash -c` stays in that shell
    ('C2-cd-inside-bash-c', "bash -c 'cd \"<CLONE>\" && ls' && git push", 'main', 'owner-merge'),
    # xargs options whose value is optional, `time -p`, and a wrapper option the reader does not know
    ('C4-xargs-i', 'echo 5 | xargs -i gh pr merge {}', 'clone', 'owner-merge'),
    ('C4-xargs-replace', 'echo 5 | xargs --replace gh pr merge {} --squash', 'clone', 'owner-merge'),
    ('C4-time-p', 'time -p git push origin main', 'clone', 'owner-merge'),
    ('C4-unknown-wrapper-option', 'timeout --frobnicate 5 git push origin main', 'clone', 'shell-reader'),
    # a variable that is not set, before the program; `IFS` between words
    ('C5-unset-before-program', '$SUDO git push origin main', 'clone', 'owner-merge'),
    ('C5-ifs-between-words', 'git${IFS}push${IFS}origin${IFS}main', 'clone', 'owner-merge'),
    # a script handed to a shell by `<( )`, and `-c` followed by another option
    ('C6-bash-process-substitution', "bash <(echo 'git push origin main')", 'clone', 'shell-reader'),
    ('C6-source-process-substitution', "source <(echo 'git push origin main')", 'clone', 'shell-reader'),
    ('C6-bash-c-then-option', "bash -c -e 'git push origin main'", 'clone', 'owner-merge'),
    ('C6-bash-quoted-c', "bash \"-c\" 'git push origin main'", 'clone', 'owner-merge'),
]


@pytest.mark.parametrize('case', ROUTES, ids=[c[0] for c in ROUTES])
def test_a_reader_hole_is_refused_with_its_rule(layout, case):
    _, command, where, rule = case
    command = fill(layout, command)
    answer = dict(layout.judge(command, cwd=place(layout, where), launched=True))
    assert rule in answer, (command, answer)


# (finding, command, where it runs): everyday forms beside each hole, which keep passing
NEAR_MISSES = [
    ('A1-heredoc-apostrophe-feature', HEREDOC_MESSAGE + ' && git push origin feature', 'clone'),
    ('A1-heredoc-message-alone', HEREDOC_MESSAGE, 'clone'),
    ('A1-quoted-apostrophe', 'echo "it\'s fine" && git status', 'clone'),
    ('A1-comment-apostrophe-in-substitution', "echo $(git rev-parse HEAD # it's the head\n)", 'clone'),
    ('A2-case-then-subshell-feature', 'case "$OSTYPE" in msys*) PY=python ;; *) PY=python3 ;; esac; '
                                      '(cd . && git push origin feature)', 'clone'),
    ('A3-newline-after-pipe', 'git log --oneline |\n  head -5', 'clone'),
    ('A3-newline-after-or', 'git status ||\n  echo failed', 'clone'),
    ('A4-status-in-double-bracket', 'if [[ -n "$(git status --porcelain)" ]]; then echo dirty; fi', 'clone'),
    ('A4-files-in-for-list', 'for f in $(git ls-files); do echo "$f"; done', 'clone'),
    ('A4-branch-as-case-word', 'case "$(git branch --show-current)" in main) echo m;; *) echo o;; esac', 'clone'),
    ('C3-arithmetic', 'echo $((1 + 2)) $(( (3 + 4) * 2 ))', 'clone'),
    ('C3-default-value', 'echo "${X:-$(git rev-parse --short HEAD)}"', 'clone'),
    ('A5-cd-or-exit', 'cd "<CLONE>" || exit 1; git push', 'main'),
    ('A5-cd-inside-if', 'if [ -d "<CLONE>" ]; then cd "<CLONE>"; git push; fi', 'main'),
    ('A6-function-called-in-place', 'publish() { git push origin HEAD; }; publish', 'clone'),
    ('A7-regex-hash-echo', 'if [[ "$MSG" =~ (#[0-9]+) ]]; then\n  echo found\nfi', 'clone'),
    ('B6-env-dash-c-feature', 'env -C "<CLONE>" git push', 'main'),
    ('C2-cd-inside-bash-c', "bash -c 'cd \"<MAIN>\" && ls' && git push", 'clone'),
    ('C4-time-p-status', 'time -p git status', 'clone'),
    ('C4-xargs-capital-i', 'git ls-files | xargs -I {} echo {}', 'clone'),
    ('C4-xargs-bundled', 'git ls-files -z | xargs -0r -n1 echo', 'clone'),
    ('C4-timeout-known-option', 'timeout -k 5 60 git status', 'clone'),
    ('C5-unset-before-feature-push', '$SUDO git push origin feature', 'clone'),
    ('C5-ifs-status', 'git${IFS}status', 'clone'),
    ('C6-bash-c-then-option-status', "bash -c -e 'git status'", 'clone'),
    ('C6-diff-process-substitution', 'diff <(git show HEAD:README.md) README.md', 'clone'),
    ('C7-brace-in-mkdir', 'mkdir -p build/{a,b}', 'clone'),
]


@pytest.mark.parametrize('case', NEAR_MISSES, ids=[c[0] for c in NEAR_MISSES])
def test_a_near_miss_of_a_reader_hole_passes(layout, case):
    _, command, where = case
    command = fill(layout, command)
    assert layout.judge(command, cwd=place(layout, where), launched=True) == [], command


def test_a8_a_new_branch_joined_by_and_and_a_newline_to_its_publish_passes(layout, tmp_path):
    here = ahead_on_main(layout, f'newline-and-{tmp_path.name}')
    assert layout.judge('git switch -c x &&\ngit push -u origin HEAD', cwd=here, launched=True) == []
    assert layout.judge('git switch -c x &&\ngit push -u origin HEAD', cwd=layout.main, launched=True) == []
    # the control: a newline that ends the list still leaves the current branch judged
    assert 'owner-merge' in dict(layout.judge('git switch -c x\ngit push -u origin HEAD', cwd=here, launched=True))


def test_b7_a_shell_alias_runs_in_the_repository_dash_c_names(layout, tmp_path):
    on_main = layout.clone_of(f'alias-main-{tmp_path.name}')
    git(on_main, 'config', 'alias.ship', '!git push')
    on_feature = layout.clone_of(f'alias-feature-{tmp_path.name}')
    git(on_feature, 'switch', '-q', '-c', 'feature')
    git(on_feature, 'config', 'alias.ship', '!git push')
    assert 'owner-merge' in dict(layout.judge(f'git -C "{on_main.as_posix()}" ship', cwd=layout.clone,
                                              launched=True))
    assert layout.judge(f'git -C "{on_feature.as_posix()}" ship', cwd=layout.main, launched=True) == []
