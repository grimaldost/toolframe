"""The copied shell rule: a program only for a measured configuration, `unknown` for anything else."""

from __future__ import annotations

import pytest

from toolframe.bridge import shell_rule

PWSH = r'C:\Program Files\PowerShell\7\pwsh.exe'
GIT_BASH = r'C:\Program Files\Git\bin\bash.exe'


@pytest.mark.parametrize('config, env, expected', [
    (PWSH, '', PWSH),
    (GIT_BASH, '', GIT_BASH),
    ('', GIT_BASH, GIT_BASH),
    ('c:/program files/git/bin/BASH.EXE', '', 'c:/program files/git/bin/BASH.EXE'),
])
def test_a_measured_configuration_names_the_program_both_calls_ran(config, env, expected):
    assert shell_rule.program('2.2.5', config, env) == expected


@pytest.mark.parametrize('config, env', [
    ('', ''),                      # measured: a `shell` call ran pwsh and a `bash` call ran Git Bash
    (PWSH, GIT_BASH),              # key and SHELL together: precedence not measured
    (GIT_BASH, GIT_BASH),
    ('', PWSH),                    # SHELL set to pwsh: not measured
    (r'C:\Windows\System32\bash.exe', ''),
    (r'C:\Program Files\PowerShell\7\pwsh.exe.bak', ''),
])
def test_an_unmeasured_configuration_is_unknown(config, env):
    assert shell_rule.program('2.2.5', config, env) == 'unknown'


@pytest.mark.parametrize('config, env', [(None, ''), (PWSH, None), (None, None), ('', None), (3, '')])
def test_an_input_that_could_not_be_read_makes_the_answer_unknown(config, env):
    assert shell_rule.program('2.2.5', config, env) == 'unknown'


@pytest.mark.parametrize('version', ['2.2.4', '2.3.0', None, ''])
def test_a_version_without_a_measured_row_is_unknown(version):
    assert shell_rule.program(version, PWSH, '') == 'unknown'
