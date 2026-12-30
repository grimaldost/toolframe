"""The shell arm and a variable that may hold one of a few values, or none: a command is judged with each value, so that
common lines (`mkdir -p a && PY=...; "$PY" x.py`, `source env.sh; git -C $W log`) pass and none of them hides a
publish, a client or a protected folder."""

from __future__ import annotations

import pytest

from tests.bridge.test_guard_rules import layout, pytestmark  # noqa: F401

MADE = 'mkdir -p a && '
PASSES = [
    # an assignment after `&&`: made, or not made when what comes before it failed
    MADE + 'K="uvx --from x keel"; $K spec-hash b', MADE + 'PY=python; "$PY" x.py', MADE + 'PY=python; $PY x.py',
    MADE + "PY=python; \"$PY\" - <<'E'\nprint(1)\nE", MADE + 'K="uvx x"; $K 2>&1 | tail -3',
    'if true; then K="git status"; else K=ls; fi; $K', MADE + 'W=.; git -C $W status', MADE + 'W=.; git -C "$W" status',
    # the call's first `cd`, into a folder that is there
    'cd <SIDE> && W=.; grep -rn x $W/skills/', 'cd <SIDE> && W=<SIDE>; git -C $W log --oneline -1',
    # a word before git's subcommand that nothing in the call sets
    'source env.sh; git -C $W log --oneline -1', 'source env.sh; git -C $S/work status -sb', 'git -C $W diff --stat',
    # a folder a variable names, and a file whose name is read
    'T=<SIDE>; ls | while read f; do wc -l < "$T/$f"; done', 'T=<SIDE>; read f; cat "$T/$f"',
]
PUBLISH = 'git push origin main'
REFUSED = [
    MADE + f'K="{PUBLISH}"; $K', MADE + f'K="{PUBLISH}"; $K 2>&1 | tail -3', MADE + 'K=git; $K push origin main',
    MADE + 'B=main; git push origin $B', MADE + 'K="push origin main"; git $K', MADE + f'K="{PUBLISH}"; bash -c "$K"',
    MADE + f'K="{PUBLISH}"; eval "$K"', MADE + f'K="{PUBLISH}"; f() {{ $K; }}; f', MADE + f'K="{PUBLISH}"; xargs $K < x',
    MADE + f'K="{PUBLISH}"; echo "$K" | bash', MADE + 'K=cat; $K x.sh | bash', MADE + 'K=main; echo "$(git push origin $K)"',
    MADE + 'K=main; for i in 1 2; do git push origin $K; done', MADE + 'K=claude; $K -p hi', MADE + 'K=$(cat x); $K b',
    f'if true; then K="{PUBLISH}"; else K=ls; fi; $K', f'for i in a b; do K="{PUBLISH}"; done; $K',
    f'K=ls; for i in 1 2; do $K; K="{PUBLISH}"; done',
    # the value is not known, so the path starts at the root
    MADE + 'W=.; cat $W/etc/passwd', 'cd <SIDE>/nope && W=.; cat $W/etc/passwd', 'cd -x <SIDE> && W=.; cat $W/etc/passwd',
    'cd <SIDE> && false && W=.; cat $W/etc/passwd', 'rm -rf <SIDE>; cd <SIDE> && W=.; cat $W/etc/passwd',
    'cd <SIDE> && git status && W=.; cat $W/etc/passwd', 'cd <SIDE> && W=. > x; cat $W/etc/passwd',
    'cd <SIDE> > x && W=.; cat $W/etc/passwd', 'cd - && W=.; cat $W/etc/passwd',
    # the word dropped, git runs the one after it
    'git -C $W <SIDE> push origin main', 'git $W push origin main', 'git -C $A -C $B . push origin main',
    'git -C $A -C $B -C $C -C $D -C $E status',
    MADE + f'K="{PUBLISH}"; $W $K', f'K="{PUBLISH}"; test -d x && K=ls; $W $K', '$W $(cat x)',
    # a value the reader cannot read, or that splits
    'W=$(cat f); git -C $W status', 'IFS=x; W="axpush"; git -C $W origin main', 'git $@ status', 'git -c $X status',
    # a known folder outside the roots, or one not known
    'T=C:/Windows; read f; cat < "$T/$f"', 'T=../../../../../../..; read f; cat < "$T/$f"', 'T=; read f; cat < "$T$f"',
    'T=<SIDE>; read f; echo x > "$T/$f"',
]


@pytest.mark.parametrize('command', PASSES)
def test_a_command_harmless_with_every_value_passes(layout, command):
    assert layout.judge(layout.fill(command), launched=True) == []


@pytest.mark.parametrize('command', REFUSED)
def test_a_command_refused_with_any_value_is_refused(layout, command):
    assert layout.judge(layout.fill(command), launched=True)


def test_the_readings_of_one_command_are_not_run_one_after_the_other(layout):
    # each is a commit; read as a sequence, the second would be a publish after a change
    said = layout.judge(layout.fill(MADE + 'M=one; git commit -m $M x'), launched=True)
    assert not any('separate call' in text for _, text in said), said
