"""The forms bash has to put a folder in a list such as `PATH`, beyond a plain `export PATH="$PATH:<folder>"`: an
append, a tilde, braces, an array, a value set earlier in the same command, in a branch or by an expansion. Each form
is judged with a protected folder in it, which is refused, and with an ordinary one, which passes."""

from __future__ import annotations

import pytest

from tests.bridge.test_guard_rules import (
    INHERITED, layout, names_written, pytestmark, refusals_beside, windows_path,  # noqa: F401
)

SESSIONS = pytest.mark.parametrize('launched', [False, True], ids=['unknown', 'launched'])

APPENDS = ['PATH+=":<D>"', 'PATH+=:<D>', 'PATH+=":<D>" git status', 'PATH+=";<D>"', 'export PATH+=":<D>"',
           'declare -x PATH+=":<D>"', 'PATH+=":<D>"; export PATH', 'X=a; X+=":<D>"; export PATH="$X:$PATH"',
           'PATH=$PATH; PATH+=":<D>"']
FORMS = [
    *APPENDS,
    'B=<D> A=$B; export PATH="$A:$PATH"',
    'if ls; then X=<D>; else X=/usr/bin; fi; export PATH="$X:$PATH"',
    'if ls; then X=/usr/bin; else X=<D>; fi; export PATH="$X:$PATH"',
    'for X in ${NOPE:=<D>} /q; do :; done; export PATH="$NOPE:$PATH"',
    'X=; export PATH="${X+<D>}:$PATH"',
    'export PATH="$PATH:"{/x,<D>}',
    'A=(<D>); export PATH="$A:$PATH"',
    'A=(/x <D>); export PATH="${A[1]}:$PATH"',
    'declare PATH[0]=<D>',
    'PATH[0]=<D>',
    'time -p export PATH="$PATH:<D>"',
    'X=<D>; Z="b PATH=$X"; \\export A=$NOPE$Z',
    'X=<D>; Z="b PATH=$X"; builtin export A=$NOPE$Z',
    'X=<D>; Z="b PATH=$X"; "export" A=$NOPE$Z',
    'PYTHONPATH=<D>; export PYTHONPATH',
    'PYTHONPATH=<D>; declare -x PYTHONPATH',
    'export PATH="$(foo):<D>:$PATH"',
    'PATH="$(foo):<D>:$PATH"',
    'export PATH+="$(foo):<D>"',
]


def refused(answer) -> bool:
    return any(rule == 'protected-folders' for rule, _ in answer)


@SESSIONS
@pytest.mark.parametrize('inherited', ['win3', 'posix3'])
@pytest.mark.parametrize('form', FORMS)
def test_a_protected_folder_put_in_a_list_is_refused(layout, form, inherited, launched):
    answer = refusals_beside(layout, form.replace('<D>', '<P>'), INHERITED[inherited], launched=launched)
    assert refused(answer), answer


@SESSIONS
# `\\export` in a session of an unknown shell is also read as PowerShell, where it is a path
@pytest.mark.parametrize('form', [form for form in FORMS if '\\export' not in form])
def test_an_ordinary_folder_put_in_a_list_passes_beside_an_inherited_protected_one(layout, form, launched):
    answer = refusals_beside(layout, form.replace('<D>', '<SIDE>/bin'), windows_path(layout), launched=launched)
    assert answer == []


@SESSIONS
def test_a_protected_folder_under_the_home_written_with_a_tilde_is_refused(layout, launched):
    answer = refusals_beside(layout, 'export PATH=~/../plugins/sw/bin:$PATH', INHERITED['win3'], launched=launched)
    assert refused(answer), answer
    answer = refusals_beside(layout, 'export PATH=$PATH:~/../plugins/sw/bin', INHERITED['win3'], launched=launched)
    assert refused(answer), answer


@SESSIONS
@pytest.mark.parametrize('command', ['export PATH=~/bin:$PATH', 'export PATH=$PATH:~/.local/bin', 'PATH=~/bin:$PATH'])
def test_a_folder_of_the_home_written_with_a_tilde_passes(layout, command, launched):
    assert refusals_beside(layout, command, windows_path(layout), launched=launched) == []


@SESSIONS
@pytest.mark.parametrize('command', [
    'bash -c "export PATH=\\"$PATH:/x\\""', 'export PSModulePath="$PSModulePath"',
    'export PATH="$PATH:$(npm prefix)/bin"', 'export PATH="$(npm bin):$PATH"', 'export PATH="${PATH%%:*}:/usr/bin"',
])
def test_an_everyday_list_passes_beside_an_inherited_protected_folder(layout, command, launched):
    assert refusals_beside(layout, command, windows_path(layout), launched=launched) == []


@pytest.mark.parametrize('shell, command', [
    ('pwsh', '$env:PATH = "$env:PATH;C:\\x"'), ('pwsh', '$env:PATH += ";C:\\x"'),
    ('cmd', 'set PATH=%PATH%;C:\\x'), ('cmd', 'set "PATH=C:\\x;%PATH%"'),
])
def test_an_ordinary_folder_added_from_another_shell_passes_beside_a_protected_one(layout, shell, command):
    import guard
    environ = dict(layout.environ, PATH=windows_path(layout))
    assert guard.shell_refusals(layout.options(), command, str(layout.clone), shell, environ=environ) == []


@pytest.mark.parametrize('shell, command', [
    ('pwsh', '$env:PATH = "$env:PATH;<P>"'), ('pwsh', '$env:PATH += ";<P>"'),
    ('pwsh', '$env:PATH = $env:PATH + ";<P>"'), ('cmd', 'set PATH=%PATH%;<P>'), ('cmd', 'set "PATH=<P>;%PATH%"'),
])
def test_a_protected_folder_added_from_another_shell_is_refused(layout, shell, command):
    import guard
    environ = dict(layout.environ, PATH=INHERITED['win3'])
    answer = guard.shell_refusals(layout.options(), layout.fill(command), str(layout.clone), shell, environ=environ)
    assert refused(answer), answer


@SESSIONS
@pytest.mark.parametrize('command', ['shopt -s expand_aliases\nalias e=export\ne PATH=$PATH:<P>',
                                     "bash -O expand_aliases -c 'git status'"])
def test_a_call_whose_words_an_alias_may_change_is_refused(layout, command, launched):
    answer = refusals_beside(layout, command, INHERITED['win3'], launched=launched)
    assert any('expand_aliases' in text for _, text in answer), answer


@SESSIONS
def test_a_network_folder_of_a_session_list_is_named_in_the_refusal(layout, launched):
    answer = refusals_beside(layout, 'export PATH="$PATH:$LIST"', INHERITED['win3'], launched=launched,
                             LIST='\\\\srv\\tools;C:/x')
    assert any('srv' in text for _, text in answer), answer
