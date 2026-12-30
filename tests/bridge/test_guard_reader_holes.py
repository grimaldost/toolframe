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

from tests.bridge.test_guard_git_holes import carries_a_way_out, hooked_with_other
from tests.bridge.test_guard_rules import Layout, ahead_on_main, git, layout  # noqa: F401

pytestmark = pytest.mark.skipif(os.name != 'nt', reason='the guard reads Windows paths and Git Bash mounts')


def fill(layout: Layout, text: str) -> str:
    return layout.fill(text).replace('<CLONE>', layout.clone.as_posix())


def place(layout: Layout, name: str) -> Path:
    return {'clone': layout.clone, 'main': layout.main, 'work': layout.work}[name]


def refused_with_a_way_out(answer: list) -> bool:
    """The call is refused, and each refusal says what to do instead: a further line, the act left to the owner, or a
    first line that names the call of its own to run."""
    return bool(answer) and all(carries_a_way_out(text) or 'call of its own' in text for _, text in answer)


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
    # a folder changed by one of two branches is not known after them: what follows is refused, saying why
    ('A5-cd-or-cd', 'cd "<MAIN>" 2>/dev/null || cd "<CLONE>"; git push', 'clone', 'shell-reader'),
    ('A5-cd-in-if-else', 'if [ -d "<MAIN>" ]; then cd "<MAIN>"; else cd "<CLONE>"; fi; git push', 'clone',
     'shell-reader'),
    ('A5-variable-or', 'D="<MAIN>"; [ -d "$D" ] || D="<CLONE>"; cd "$D"; git push', 'clone', 'shell-reader'),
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


# A function definition is followed only when it runs plainly in the caller's shell, once, under a name the reader
# does not read itself; any other is refused. A body that is not `{ }` or `( )` is refused. What the right side of
# `&&` changes, once its list ends, and what a loop's body changes, once the loop ends, may not have happened: what
# follows is refused, saying so. Calls that multiply past a bound are refused.
SCOPE_ROUTES = [
    ('call-before-a-later-definition', 'f() { git push origin main; }; f; f() { :; }', 'clone', 'owner-merge'),
    ('definition-inside-substitution', 'f() { git push origin main; }; x=$(f() { :; }); f', 'clone', 'owner-merge'),
    ('definition-inside-subshell', 'f() { git push origin main; }; (f() { :; }); f', 'clone', 'shell-reader'),
    ('definition-then-another', 'f() { :; }; f() { git push origin feature; }; f', 'clone', 'shell-reader'),
    ('definition-inside-substitution-not-called', 'f() { git push origin feature; }; '
                                                  'x=$(f() { git push origin main; }; echo); f', 'clone',
     'shell-reader'),
    ('definition-again-in-a-branch', 'f() { git push origin main; }; if [ -n "$X" ]; then f() { :; }; fi; f',
     'clone', 'shell-reader'),
    ('for-loop-body', 'f() for x in a; do cd "<CLONE>"; done; git push', 'main', 'shell-reader'),
    ('function-keyword-for-loop-body', 'function f for x in a; do cd "<CLONE>"; done; git push', 'main',
     'shell-reader'),
    ('while-loop-body', 'f() while false; do cd "<CLONE>"; done; git push', 'main', 'shell-reader'),
    ('until-loop-body', 'f() until true; do cd "<CLONE>"; done; git push', 'main', 'shell-reader'),
    ('if-body', 'f() if true; then git push origin main; fi; f', 'clone', 'shell-reader'),
    ('cd-after-and-then-semicolon', 'false && cd "<CLONE>"; git push', 'main', 'shell-reader'),
    ('cd-after-test-and', '[ -n "$DIR" ] && cd "<CLONE>"; git push', 'main', 'shell-reader'),
    ('cd-after-test-and-unset-variable', '[ -n "$DIR" ] && cd "$DIR"; git push', 'main', 'owner-merge'),
    ('cd-after-and-then-newline', 'git fetch && cd "<CLONE>"\ngit push', 'main', 'shell-reader'),
    ('cd-in-while-body', 'while false; do cd "<CLONE>"; done; git push', 'main', 'shell-reader'),
    ('cd-in-until-body', 'until true; do cd "<CLONE>"; done; git push', 'main', 'shell-reader'),
    ('calls-that-multiply', 'f() { f; f; f; f; f; f; f; f; f; f; }; f', 'clone', 'shell-reader'),
]


@pytest.mark.parametrize('case', SCOPE_ROUTES, ids=[c[0] for c in SCOPE_ROUTES])
def test_a_function_or_branch_scope_hole_is_refused_with_its_rule(layout, case):
    _, command, where, rule = case
    command = fill(layout, command)
    answer = dict(layout.judge(command, cwd=place(layout, where), launched=True))
    assert rule in answer, (command, answer)


SCOPE_NEAR_MISSES = [
    ('function-status', 'f() { git status; }; f', 'clone'),
    ('function-called-three-times', 'f() { git status; }; f; f; f', 'clone'),
    ('function-on-its-own-lines', 'f()\n{\n  git status\n}\nf', 'clone'),
    ('function-keyword-then-newline', 'function f\n{\n  git status\n}\nf', 'clone'),
    ('function-subshell-body', 'f() ( cd "<CLONE>" && git push ); f', 'main'),
    ('cd-then-and-push', 'DIR="<CLONE>"; cd "$DIR" && git push origin feature', 'clone'),
    ('cd-and-push-from-main', 'cd "<CLONE>" && git push', 'main'),
    ('cd-inside-an-and-chain', 'git fetch && cd "<CLONE>" && git push', 'main'),
    ('while-read-loop', 'git branch --format="%(refname:short)" | while read b; do echo "$b"; done; git status',
     'clone'),
]


@pytest.mark.parametrize('case', SCOPE_NEAR_MISSES, ids=[c[0] for c in SCOPE_NEAR_MISSES])
def test_a_near_miss_of_a_function_or_branch_scope_hole_passes(layout, case):
    _, command, where = case
    command = fill(layout, command)
    assert layout.judge(command, cwd=place(layout, where), launched=True) == [], command


# The definitions the reader does not follow: one run apart from the caller's shell (a pipe stage, `&`, a group feeding
# a pipe, `coproc`, a subshell, another function's body), one that may not have run (after `&&` or `||`, in a branch or
# a loop), a second definition of a name, and one named like a program or wrapper the reader reads itself.
PLAIN_ROUTES = [
    ('definition-in-a-pipe-stage', 'f() { git push origin main; }; f() { :; } | true; f'),
    ('definition-in-the-background', 'f() { git push origin main; }; f() { :; } & f'),
    ('definition-in-a-group-feeding-a-pipe', 'f() { git push origin main; }; { f() { :; }; } | cat; f'),
    ('definition-in-a-coproc', 'f() { git push origin main; }; coproc { f() { :; }; }; f'),
    ('definition-in-a-later-pipe-stage', 'f() { git push origin main; }; true | f() { :; }; f'),
    ('definition-in-another-function', 'f() { git push origin main; }; g() { f() { :; }; }; g | cat; f'),
    ('wrapper-defined-after-and', "false && bash() { :; }; bash -c 'git push origin main'"),
    ('wrapper-defined-in-a-branch', 'if [ -n "$X" ]; then env() { :; }; fi; env git push origin main'),
    ('definition-in-a-loop', 'for x in a; do f() { git status; }; done; f'),
    ('wrapper-defined-plainly', 'env() { :; }; env git push origin main'),
    ('shell-defined-plainly', "sh() { :; }; sh -c 'git push origin main'"),
    ('git-defined-plainly', 'git() { command git "$@"; }; git status'),
    ('timeout-defined-plainly', 'timeout() { :; }; timeout 5 git push origin main'),
    # a function named like a program whose output the reader reads as a script piped to a shell
    ('echo-defined-plainly', "echo() { printf 'git push origin main\\n'; }; echo hi | bash"),
    ('printf-defined-plainly', "printf() { echo 'git push origin main'; }; printf hi | bash"),
    ('cat-defined-plainly', "cat() { echo 'git push origin main'; }; cat <<'EOF' | bash\nhi\nEOF"),
    ('tee-defined-plainly', "tee() { echo 'git push origin main'; }; echo hi | tee | bash"),
    ('deno-defined-plainly', 'deno() { :; }; deno run x.ts'),
]


@pytest.mark.parametrize('case', PLAIN_ROUTES, ids=[c[0] for c in PLAIN_ROUTES])
def test_a_definition_the_reader_does_not_follow_is_refused_with_advice(layout, case):
    _, command = case
    answer = dict(layout.judge(command, cwd=layout.clone, launched=True))
    assert 'define the function plainly' in answer.get('shell-reader', ''), (command, answer)


# a `for` or `select` loop whose list may hold no word may run no times: what its body changes is not known after it
LOOP_ROUTES = [
    ('for-over-no-words', 'for x in; do cd "<CLONE>"; done; git push'),
    ('for-over-a-substitution', 'for x in $(false); do cd "<CLONE>"; done; git push'),
    ('for-over-a-variable', 'for x in $EMPTY; do cd "<CLONE>"; done; git push'),
    ('for-over-the-parameters', 'for x; do cd "<CLONE>"; done; git push'),
    ('select-over-a-variable', 'select x in $EMPTY; do cd "<CLONE>"; break; done; git push'),
    # bash expands `{,}` to no word
    ('for-over-an-empty-brace', 'for x in {,}; do cd "<CLONE>"; done; git push'),
    # what follows a `break`, a `continue` or a `return` in its loop or body may not run
    ('cd-after-break', 'for x in a; do break; cd "<CLONE>"; done; git push'),
    ('cd-after-continue', 'for x in a; do continue; cd "<CLONE>"; done; git push'),
    ('cd-after-a-conditional-break', 'for x in a; do if [ -n "$X" ]; then break; fi; cd "<CLONE>"; done; git push'),
    ('cd-after-return', 'f() { return; cd "<CLONE>"; }; f; git push'),
]


@pytest.mark.parametrize('case', LOOP_ROUTES, ids=[c[0] for c in LOOP_ROUTES])
def test_a_cd_in_a_loop_that_may_run_no_times_is_not_kept(layout, case):
    _, command = case
    command = fill(layout, command)
    answer = layout.judge(command, cwd=layout.main, launched=True)
    assert refused_with_a_way_out(answer), (command, answer)


# a folder lost by leaving a branch: the refusal says that, and what to do, and does not name the folder rules
LOST_FOLDER = [
    ('test-and-cd-then-feature-push', '[ -d "<CLONE>" ] && cd "<CLONE>"; git push origin feature'),
    ('loop-cd-then-feature-push', 'while false; do cd "<CLONE>"; done; git push origin feature'),
    ('or-cd-then-feature-push', 'cd "<CLONE>" || cd "<CLONE>/.."; git push origin feature'),
    # a variable lost the same way: a folder or a path built from it
    ('variable-after-and-then-cd', 'true && D="<CLONE>"; cd "$D"; git push origin feature'),
]


@pytest.mark.parametrize('case', LOST_FOLDER, ids=[c[0] for c in LOST_FOLDER])
def test_a_command_after_a_branch_s_cd_is_refused_with_a_true_text(layout, case):
    _, command = case
    command = fill(layout, command)
    answer = dict(layout.judge(command, cwd=layout.main, launched=True))
    assert 'shell-reader' in answer, (command, answer)  # beside it, the rules of a folder the call may be in
    advice = answer['shell-reader'].split('\n')[1]
    assert 'may not have run' in advice and '&&' in advice and 'call of its own' in advice, advice


PLAIN_NEAR_MISSES = [
    ('plain-status-function', 'f() { git status; }; f', 'clone'),
    ('plain-feature-push-function', 'f() { git push origin feature; }; f', 'clone'),
    ('plain-function-on-its-own-lines', 'f()\n{\n  git push origin feature\n}\nf', 'clone'),
    ('plain-function-after-a-command', 'git fetch; f() { git push origin feature; }; f', 'clone'),
    ('for-over-a-literal-word', 'for x in a; do cd "<CLONE>"; done; git push origin feature', 'main'),
    ('cd-before-return', 'f() { cd "<CLONE>"; return; }; f; git push origin feature', 'main'),
    ('function-feeding-a-reader', 'f() { git log --oneline -3; }; f | head -1', 'clone'),
]


@pytest.mark.parametrize('case', PLAIN_NEAR_MISSES, ids=[c[0] for c in PLAIN_NEAR_MISSES])
def test_a_near_miss_of_a_definition_or_loop_hole_passes(layout, case):
    _, command, where = case
    command = fill(layout, command)
    assert layout.judge(command, cwd=place(layout, where), launched=True) == [], command


def test_a_push_after_a_loop_over_literal_words_is_read_once(layout):
    # a loop over literal words is read once per word; the commands outside it are judged once, after the loop
    command = 'for x in a b; do echo "$x"; done; git push origin feature'
    assert layout.judge(command, cwd=layout.clone, launched=True) == []
    # the control: a push inside the loop still counts each pass, and one to main is refused
    assert 'owner-merge' in dict(layout.judge('for x in a b; do echo "$x"; done; git push origin main',
                                              cwd=layout.clone, launched=True))


def test_a_function_that_feeds_a_shell_is_not_read_as_its_name(layout):
    answer = dict(layout.judge("g() { echo 'git push origin main'; }; g | bash", cwd=layout.clone, launched=True))
    assert 'shell-reader' in answer or 'owner-merge' in answer, answer


# bash looks a function up after quote removal: a quoted or escaped name, or one held in a variable, calls it. Only
# `command`, `builtin` and `exec` skip the functions
QUOTED_CALL_ROUTES = [
    ('single-quoted-name', "g() { git push origin main; }; 'g'"),
    ('escaped-name', 'g() { git push origin main; }; \\g'),
    ('double-quoted-name', 'g() { git push origin main; }; "g"'),
    ('empty-quotes-after-name', "g() { git push origin main; }; g''"),
    ('ansi-c-quoted-name', "g() { git push origin main; }; $'g'"),
    ('name-in-a-variable', 'g() { git push origin main; }; n=g; "$n"'),
    ('quoted-name-in-eval', "g() { git push origin main; }; eval \"'g'\""),
]


@pytest.mark.parametrize('case', QUOTED_CALL_ROUTES, ids=[c[0] for c in QUOTED_CALL_ROUTES])
def test_a_function_called_by_a_quoted_name_is_read(layout, case):
    _, command = case
    answer = dict(layout.judge(command, cwd=layout.clone, launched=True))
    assert 'owner-merge' in answer, (command, answer)


def test_a_program_word_that_may_name_a_function_and_cannot_be_read_is_refused(layout):
    command = 'g() { git push origin main; }; n=$(cat name.txt); "$n"'
    assert 'shell-reader' in dict(layout.judge(command, cwd=layout.clone, launched=True))


QUOTED_CALL_NEAR_MISSES = [
    ('single-quoted-status', "g() { git status; }; 'g'"),
    ('status-name-in-a-variable', 'g() { git status; }; n=g; "$n"'),
    # `command`, `builtin` and `exec` run the program `g` (or the builtin), not the function
    ('command-skips-the-function', 'g() { git push origin main; }; command g'),
    ('exec-skips-the-function', 'g() { git push origin main; }; exec g'),
]


@pytest.mark.parametrize('case', QUOTED_CALL_NEAR_MISSES, ids=[c[0] for c in QUOTED_CALL_NEAR_MISSES])
def test_a_near_miss_of_a_quoted_function_call_passes(layout, case):
    _, command = case
    assert layout.judge(command, cwd=layout.clone, launched=True) == [], command


# an early exit in any form bash runs leaves its loop or body: what follows it there may not run. `break N` and
# `continue N` reach N loops, the outermost when N cannot be read; a word that may be an exit and cannot be told leaves
# the loop or the body it may leave not known, and a program word that cannot be read at all is refused as such
EXIT_ROUTES = [
    ('break-two', 'for x in a; do for y in b; do break 2; done; cd "<CLONE>"; done; git push'),
    ('break-two-push-head', 'for x in a; do for y in b; do break 2; done; cd "<CLONE>"; done; git push origin HEAD'),
    ('continue-two', 'for x in a; do for y in b; do continue 2; done; cd "<CLONE>"; done; git push'),
    ('break-past-the-loops', 'for x in a; do for y in b; do break 9; done; cd "<CLONE>"; done; git push'),
    ('break-unread-count', 'for x in a; do for y in b; do break $N; done; cd "<CLONE>"; done; git push'),
    ('command-break', 'for x in a; do command break; cd "<CLONE>"; done; git push'),
    ('builtin-break', 'for x in a; do builtin break; cd "<CLONE>"; done; git push'),
    ('eval-break', 'for x in a; do eval break; cd "<CLONE>"; done; git push'),
    ('quoted-break', "for x in a; do 'break'; cd \"<CLONE>\"; done; git push"),
    ('escaped-break', 'for x in a; do \\break; cd "<CLONE>"; done; git push'),
    ('break-in-a-variable', 'b=break; for x in a; do $b; cd "<CLONE>"; done; git push'),
    ('eval-break-in-a-variable', 'b=break; for x in a; do eval $b; cd "<CLONE>"; done; git push'),
    ('quoted-return', "f() { 'return'; cd \"<CLONE>\"; }; f; git push"),
    ('command-return', 'f() { command return; cd "<CLONE>"; }; f; git push'),
    ('eval-return', 'f() { eval return; cd "<CLONE>"; }; f; git push'),
]


@pytest.mark.parametrize('case', EXIT_ROUTES, ids=[c[0] for c in EXIT_ROUTES])
def test_a_cd_after_an_early_exit_in_any_form_is_not_kept(layout, case):
    _, command = case
    command = fill(layout, command)
    answer = layout.judge(command, cwd=layout.main, launched=True)
    assert refused_with_a_way_out(answer), (command, answer)


def test_a_program_word_that_cannot_be_read_refuses_the_call(layout):
    command = fill(layout, 'b=$(cat word.txt); for x in a; do $b; cd "<CLONE>"; done; git push')
    assert layout.judge(command, cwd=layout.main, launched=True) != [], command


EXIT_NEAR_MISSES = [
    ('break-one', 'for x in a; do for y in b; do break 1; done; cd "<CLONE>"; done; git push origin feature'),
    ('inner-break', 'for x in a; do for y in b; do break; done; cd "<CLONE>"; done; git push origin feature'),
    ('program-in-a-variable', 'p=git; for x in a; do cd "<CLONE>"; $p status; done; git push origin feature'),
    # a `break` in a subshell, a pipe or the background leaves no loop of the caller's shell
    ('break-in-a-subshell', 'for x in a; do ( break ); cd "<CLONE>"; done; git push origin feature'),
    ('break-in-a-pipe', 'for x in a; do echo | break; cd "<CLONE>"; done; git push origin feature'),
    ('break-in-the-background', 'for x in a; do break & cd "<CLONE>"; done; git push origin feature'),
]


@pytest.mark.parametrize('case', EXIT_NEAR_MISSES, ids=[c[0] for c in EXIT_NEAR_MISSES])
def test_a_near_miss_of_an_early_exit_passes(layout, case):
    _, command = case
    command = fill(layout, command)
    assert layout.judge(command, cwd=layout.main, launched=True) == [], command


# ---- the loop and branch rule (width ii)
#
# A publish or commit is judged only where the folder, the branch and the values it reads are known. The state holds a
# known value or "not known". On entry to a loop's body, what the body may change is not known; a `for` over literal
# words is read once per word, each from that same entry state. Where paths meet (the end of an `if`, a `case`, a loop,
# an `&&`/`||` list), a value stays known only when every path that goes on leaves it the same; a path ended by `exit`
# or `return` does not count. A body left early by `break` or `continue` leaves what it changes not known.

READING_ROUTES = [
    # a value or a folder from one branch of two, then read in a pipe, a subshell or the background
    ('variable-or-dash-c-pipe', 'D="<MAIN>"; [ -d "$D" ] || D="<CLONE>"; git -C "$D" push 2>&1 | tail -3', 'clone'),
    ('cd-or-cd-subshell', 'cd "<MAIN>" 2>/dev/null || cd "<CLONE>"; (git push)', 'clone'),
    ('test-and-cd-background', '[ -n "$DIR" ] && cd "<CLONE>"; git push &', 'main'),
    ('branch-in-a-branch-piped', 'B=main; [ -n "$X" ] || B=feature; git push origin "$B" 2>&1 | tail -3', 'clone'),
    # a loop left early, a value built across passes, the loop's variable after it
    ('for-cd-and-break', 'for d in "<MAIN>" "<CLONE>"; do cd "$d" && break; done; git push', 'clone'),
    ('for-break-then-rm', 'for d in "<F>" build; do [ -d "$d" ] && break; done; rm -rf "$d"', 'clone'),
    ('list-built-in-a-loop', 'L=""; for p in "<F>" build; do L="$L $p"; done; rm -rf $L', 'clone'),
    # a move in an earlier pass reaches what follows the loop
    ('loop-over-subcommands', 'for s in "checkout main" "merge --ff-only feature" "log -1"; do git $s; done; git push',
     'clone'),
    ('checkout-main-in-a-loop', "for c in 'checkout main' status; do git $c; done; git push origin HEAD", 'clone'),
    ('checkout-main-in-a-loop-and', "for c in 'checkout main' status; do git $c; done && git push origin HEAD",
     'clone'),
    ('reset-hard-in-a-loop', "for c in 'reset --hard origin/main' status; do git $c; done; git push origin HEAD",
     'clone'),
    # a `cd` or an assignment in an earlier pass reaches what follows the loop
    ('cd-in-a-loop', 'for d in "<MAIN>" .; do cd "$d"; done; git push origin HEAD', 'clone'),
    ('pushd-in-a-loop', 'for d in "<MAIN>" .; do pushd "$d"; done; git push origin HEAD', 'clone'),
    ('cd-up-twice-in-a-loop', 'for d in .. ..; do cd $d; done; git push origin HEAD', 'clone'),
    ('variable-kept-across-passes', "for v in main ''; do B=${v:-$B}; done; git push origin $B", 'clone'),
    # a command name built by brace or glob expansion
    ('function-called-by-braces', 'g() { git push origin main; }; {g,}', 'clone'),
    ('function-called-by-braces-with-an-argument', 'g() { git push origin main; }; {g,x}', 'clone'),
    ('function-called-by-a-glob', 'README.md() { git push origin main; }; R*', 'clone'),
    ('program-by-braces', '{git,} push origin main', 'clone'),
    ('program-by-a-glob', '/mingw64/bin/gi?.exe push origin main', 'clone'),
    # under `lastpipe` a pipe's last stage runs in the caller's shell, and its `break` leaves the loop
    ('lastpipe-break', 'shopt -s lastpipe; for x in a; do echo | break; cd "<CLONE>"; done; git push origin HEAD',
     'main'),
    ('lastpipe-group-break', 'shopt -s lastpipe; for x in a; do echo | { break; }; cd "<CLONE>"; done; '
                             'git push origin HEAD', 'main'),
    ('bash-dash-o-lastpipe', "bash -O lastpipe -c 'for x in a; do echo | break; cd \"<CLONE>\"; done; "
                             "git push origin HEAD'", 'main'),
    ('bashopts-lastpipe', "env BASHOPTS=lastpipe bash -c 'for x in a; do echo | break; cd \"<CLONE>\"; done; "
                          "git push origin HEAD'", 'main'),
    # a script sourced from stdin
    ('source-here-string', "for x in a; do . /dev/stdin <<< 'break'; cd \"<CLONE>\"; done; git push origin HEAD",
     'main'),
    ('source-here-doc', "source /dev/stdin <<'EOF'\ngit push origin main\nEOF", 'clone'),
    # a wrapper that runs a program runs no function: the body's `cd` does not happen
    ('nohup-function', 'g() { cd "<CLONE>"; }; nohup g; git push origin HEAD', 'main'),
    ('timeout-function', 'g() { cd "<CLONE>"; }; timeout 5 g; git push origin HEAD', 'main'),
    ('nice-function', 'g() { cd "<CLONE>"; }; nice g && git push origin HEAD', 'main'),
    ('stdbuf-function', 'g() { cd "<CLONE>"; }; stdbuf -o0 g; git push origin HEAD', 'main'),
    ('setsid-function', 'g() { cd "<CLONE>"; }; setsid g; git push origin HEAD', 'main'),
    ('sudo-function', 'g() { cd "<CLONE>"; }; sudo g; git push origin HEAD', 'main'),
    # an exit the parser cannot see leaves the loop or the function it may leave in a state not known
    ('return-in-a-variable', 'r=return; f() { $r; cd "<CLONE>"; }; f; git push origin HEAD', 'main'),
    ('while-cd', 'while read d; do cd "$d"; done < dirs.txt; git push origin HEAD', 'clone'),
]


@pytest.mark.parametrize('case', READING_ROUTES, ids=[c[0] for c in READING_ROUTES])
def test_a_value_a_branch_or_a_loop_leaves_not_known_is_refused_with_a_way_out(layout, case):
    _, command, where = case
    command = fill(layout, command)
    answer = layout.judge(command, cwd=place(layout, where), launched=True)
    assert refused_with_a_way_out(answer), (command, answer)


def test_a_forbidden_folder_an_earlier_pass_left_in_a_variable_is_refused(layout):
    command = fill(layout, 'for p in "<F>" x; do rm -rf "$L"; L=$p; done')
    assert 'protected-folders' in dict(layout.judge(command, cwd=layout.clone, launched=True))


READING_PASSES = [
    # a `for` over literal words is read pass by pass, so where it ends is known, a `break` included
    ('cd-before-break', 'for x in a; do cd "<CLONE>"; break; done; git push origin feature', 'main'),
    ('cd-before-command-break', 'for x in a; do cd "<CLONE>"; command break; done; git push origin feature', 'main'),
    ('program-in-a-variable-before-the-cd',
     'p=git; for x in a; do $p status; cd "<CLONE>"; done; git push origin feature', 'main'),
    ('inner-loop-changes-the-folder', 'for x in a; do for d in "<MAIN>" "<CLONE>"; do cd "$d"; done; done; '
                                      'git push origin feature', 'clone'),
    ('inner-loop-switches-then-push', 'for x in a; do for b in n1 n2; do git switch -c "$b"; done; done; '
                                      'git push origin HEAD', 'clone'),
    ('variable-after-and-then-read', 'true && S="<CLONE>"; cat "$S/README.md"', 'main'),
    # a function holding a loop, two loops of nine words
    ('function-with-a-for', "fix() { for f in a.py b.py; do sed -i 's/x/y/' \"$f\"; done; }; fix", 'clone'),
    ('two-loops-of-nine', "for f in a b c d e f g h i; do sed -i 's/x/y/' $f.py; done; "
                          'for f in a b c d e f g h i; do git add $f.py; done', 'clone'),
    # back into the work clone in a loop or a function, then a feature branch pushed
    ('cd-in-a-loop-over-one-word', 'for x in a; do cd "<CLONE>"; done; git push origin feature', 'main'),
    ('cd-to-the-loop-word', 'for d in "<CLONE>"; do cd "$d"; done; git push origin feature', 'main'),
    ('cd-in-a-function', 'f() { cd "<CLONE>"; }; f; git push origin feature', 'main'),
    ('loop-in-a-function', 'f() { for x in a; do cd "<CLONE>"; done; }; f && git push origin feature', 'main'),
    ('cd-or-exit', 'cd "<CLONE>" || exit 1; git push origin feature', 'main'),
    ('same-folder-in-both-branches', 'if [ -n "$X" ]; then cd "<CLONE>"; else cd "<CLONE>"; fi; '
                                     'git push origin feature', 'main'),
    # loops that change nothing the publish reads
    ('read-loop-then-push', 'for f in a.txt b.txt; do cat "$f"; done; git push origin feature', 'clone'),
    ('echo-loop-then-push', 'for i in 1 2 3; do echo "$i"; done && git push origin feature', 'clone'),
    ('while-read-then-status', 'git branch | while read b; do echo "$b"; done; git push origin feature', 'clone'),
    # a path a loop's body sets to a literal value, judged for each value it may hold
    ('rm-a-literal-from-an-earlier-pass', 'out=; for f in a b; do rm -f "$out"; out=x.log; done', 'clone'),
    # a wrapper that runs a program runs no function of the call
    ('nohup-skips-the-function', 'g() { git push origin main; }; nohup g', 'clone'),
    ('timeout-skips-the-function', 'g() { git push origin main; }; timeout 5 g', 'clone'),
    ('xargs-skips-the-function', 'g() { git push origin main; }; echo x | xargs g', 'clone'),
    # a sourced file, a test word holding a bracket
    ('source-a-file', 'source .venv/Scripts/activate && git status', 'clone'),
    ('test-bracket', '[ -d build ] && echo yes', 'clone'),
]


@pytest.mark.parametrize('case', READING_PASSES, ids=[c[0] for c in READING_PASSES])
def test_a_loop_branch_or_function_that_leaves_the_publish_known_passes(layout, case):
    _, command, where = case
    command = fill(layout, command)
    assert layout.judge(command, cwd=place(layout, where), launched=True) == [], command


def test_a_hooks_change_staged_in_an_earlier_pass_is_not_committed_unseen(layout, tmp_path):
    clone = hooked_with_other(layout, f'width-{tmp_path.name}')
    for command in ("for c in 'reset other -- .githooks/pre-push' status; do git $c; done; git commit -m x",
                    "for c in 'read-tree other' status; do git $c; done; git commit -m x"):
        assert refused_with_a_way_out(layout.judge(command, cwd=clone, launched=True)), command


def test_a_branch_created_in_an_earlier_pass_is_not_pushed_unseen(layout, tmp_path):
    clone = layout.clone_of(f'nomain-{tmp_path.name}')
    git(clone, 'switch', '-q', '-c', 'feature')
    git(clone, 'branch', '-q', '-D', 'main')
    command = "for c in 'switch -c main' status; do git $c; done; git push origin HEAD"
    assert refused_with_a_way_out(layout.judge(command, cwd=clone, launched=True)), command


# A read before a loop body's `cd` is refused by design: on entry to the body the folder is not known, since the body
# changes it. The same body with the `cd` first passes (`program-in-a-variable` in EXIT_NEAR_MISSES).
def test_the_refusal_of_a_folder_not_known_says_to_put_the_cd_first_or_use_git_dash_c(layout):
    for command in 'while x; do cd "<CLONE>"; done; git push origin feature', '[ -d "<CLONE>" ] && cd "<CLONE>"; git push origin feature':
        command = fill(layout, command)
        answer = dict(layout.judge(command, cwd=layout.main, launched=True))
        advice = answer['shell-reader'].split('\n')[1]
        assert 'the `cd` first' in advice and 'git -C' in advice, advice


# ---- nested loops
#
# An inner loop that changes nothing makes nothing unknown, and a `for` over literal words at every level always runs
# its body: a `cd` on the outer body's only path that goes on holds after the loops. An inner loop that may leave
# another folder or branch leaves it unknown after the loops.

NESTED_PASSES = [
    ('two-levels', 'for x in a; do for y in b; do :; done; cd "<CLONE>"; done; git push origin feature', 'main'),
    ('two-levels-from-the-clone', 'for x in a; do for y in b; do :; done; cd "<CLONE>"; done; git push origin feature',
     'clone'),
    ('three-levels', 'for x in a; do for y in b; do for z in c; do :; done; done; cd "<CLONE>"; done; '
                     'git push origin feature', 'main'),
    ('three-levels-cd-innermost', 'for x in a; do for y in b; do for z in c; do cd "<CLONE>"; done; done; done; '
                                  'git push origin feature', 'main'),
    ('two-levels-same-cd-each-pass', 'for x in a; do for y in b c; do cd "<CLONE>"; done; done; '
                                     'git push origin feature', 'main'),
    ('no-op-before-the-cd', 'for x in a; do :; cd "<CLONE>"; done; git push origin feature', 'main'),
    ('two-levels-then-commit', 'for x in a; do for y in b; do :; done; cd "<CLONE>"; done; git commit -m x', 'main'),
    ('two-levels-one-switch', 'for x in a; do for y in b; do :; done; git switch -c n1; done; git commit -m x',
     'clone'),
]


@pytest.mark.parametrize('case', NESTED_PASSES, ids=[c[0] for c in NESTED_PASSES])
def test_nested_loops_that_leave_the_folder_and_branch_known_pass(layout, case):
    _, command, where = case
    command = fill(layout, command)
    assert layout.judge(command, cwd=place(layout, where), launched=True) == [], command


NESTED_ROUTES = [
    ('inner-loop-changes-the-folder', 'while x; do for d in "<MAIN>" "<CLONE>"; do cd "$d"; done; done; '
                                      'git push origin feature', 'main'),
    ('innermost-of-three-changes-the-folder', 'for x in a; do while y; do for d in "<MAIN>" "<CLONE>"; do '
                                              'cd "$d"; done; done; done; git push origin feature', 'main'),
    ('inner-loop-left-early', 'for x in a; do for y in b; do cd "<MAIN>" && break; done; done; '
                              'git push origin feature', 'clone'),
    ('inner-while-changes-the-folder', 'for x in a; do for y in b; do while read d; do cd "$d"; done; done; done; '
                                       'git push origin feature', 'clone'),
    ('inner-loop-switches-then-push', 'while x; do for b in n1 n2; do git switch -c "$b"; done; done; '
                                      'git push origin HEAD', 'clone'),
    ('inner-loop-switches-then-commit', 'while x; do for b in n1 n2; do git switch -c "$b"; done; done; '
                                        'git commit -m x', 'clone'),
    ('innermost-of-three-switches', 'for x in a; do while y; do for b in n1 n2; do git switch -c "$b"; done; '
                                    'done; done; git commit -m x', 'clone'),
]


@pytest.mark.parametrize('case', NESTED_ROUTES, ids=[c[0] for c in NESTED_ROUTES])
def test_nested_loops_that_may_change_the_folder_or_branch_are_refused_with_a_way_out(layout, case):
    _, command, where = case
    command = fill(layout, command)
    answer = layout.judge(command, cwd=place(layout, where), launched=True)
    assert refused_with_a_way_out(answer), (command, answer)


# ---- a branch moved on the right of `&&` or `||`
#
# Only the leftmost command of a list surely runs: a `checkout`, `switch`, `reset` or other branch move on its right
# leaves the branch unknown after the list, unless every path that goes on ends on the same branch.

BRANCH_AFTER_A_LIST_ROUTES = [
    ('checkout-new-branch-after-and', 'cd "<CLONE>" && git checkout -q -b red-base HEAD && echo ok\n'
                                      'git commit -qam x', 'main'),
    ('switch-after-and', 'echo go && git switch -c n1; git commit -m x', 'clone'),
    ('switch-after-and-then-push', 'echo go && git switch -c n1; git push origin HEAD', 'clone'),
    ('checkout-after-or', 'git diff --quiet || git checkout main-fix; git commit -m x', 'clone'),
    ('reset-after-and', 'git status && git reset -q --soft HEAD~1; git commit -m x', 'clone'),
    ('switch-or-another-switch', 'git switch main-fix || git switch -c n1; git commit -m x', 'clone'),
    ('switch-after-and-in-a-subshell', '(echo go && git switch -c n1); git commit -m x', 'clone'),
    ('checkout-of-a-value-not-read', 'git checkout "$(cat b.txt)"; git commit -m x', 'clone'),
]


@pytest.mark.parametrize('case', BRANCH_AFTER_A_LIST_ROUTES, ids=[c[0] for c in BRANCH_AFTER_A_LIST_ROUTES])
def test_a_commit_or_push_after_a_branch_moved_on_the_right_of_a_list_is_refused_with_a_way_out(layout, case):
    _, command, where = case
    command = fill(layout, command)
    answer = layout.judge(command, cwd=place(layout, where), launched=True)
    assert refused_with_a_way_out(answer), (command, answer)


BRANCH_AFTER_A_LIST_PASSES = [
    ('checkout-new-branch-leftmost', 'git checkout -q -b red-base HEAD && echo ok\ngit commit -qam x', 'clone'),
    ('cd-or-exit-then-checkout-leftmost', 'cd "<CLONE>" || exit 1\ngit checkout -q -b red-base HEAD && echo ok\n'
                                          'git commit -qam x', 'main'),
    ('switch-or-exit', 'git switch -c n1 || exit 1; git commit -m x', 'clone'),
    ('switch-and-commit-in-one-chain', 'cd "<CLONE>" && git switch -c n1 && git commit -m x', 'main'),
    ('same-branch-on-every-path', 'if [ -n "$X" ]; then git switch -c n1; else git switch -c n1; fi; git commit -m x',
     'clone'),
    ('switch-in-a-subshell-leftmost', '(git switch -c n1 && echo ok); git commit -m x', 'clone'),
    # adding, committing and restoring files move no branch
    ('add-and-commit-then-push', 'git add -A && git commit -m x; git push origin feature', 'clone'),
    ('restore-a-file-after-or', 'git diff --quiet || git checkout -- README.md; git commit -m x', 'clone'),
    ('unstage-after-and', 'git status && git reset -q; git commit -m x', 'clone'),
]


@pytest.mark.parametrize('case', BRANCH_AFTER_A_LIST_PASSES, ids=[c[0] for c in BRANCH_AFTER_A_LIST_PASSES])
def test_a_commit_after_a_branch_moved_leftmost_is_judged_on_that_branch(layout, case):
    _, command, where = case
    command = fill(layout, command)
    assert layout.judge(command, cwd=place(layout, where), launched=True) == [], command
