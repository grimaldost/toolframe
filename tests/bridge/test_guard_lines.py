"""Command lines a session writes, each with the guard's answer: `R|` a line it refuses, `P|` one it passes. One file
of `guard_lines/` per subject and shell. In a line `<P>` is the protected plugin's folder, `<S>` an ordinary folder of
the project, `<W>` the project (a repository on the branch `feature`), `<DRIVE_P>` the plugin's folder as `c/...`, and
`\\n` a new line."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.bridge.test_guard_rules import GIT_BASH, layout, pytestmark  # noqa: F401

LINES = Path(__file__).with_name('guard_lines')
CASES = [(path.stem, line) for path in sorted(LINES.glob('*.txt'))
         for line in path.read_text(encoding='utf-8').splitlines() if line]


def shell_of(subject: str) -> str:
    return {'pwsh': 'pwsh', 'cmd': 'cmd'}.get(subject.rpartition('-')[2], GIT_BASH)


@pytest.fixture(scope='module')
def project(layout):  # noqa: F811
    work = layout.tmp / 'project'
    for name in ('app', 'src', 'bin'):
        (work / name).mkdir(parents=True)
    author = ['-c', 'user.name=t', '-c', 'user.email=t@example.invalid']
    for command in (['init', '-q', '-b', 'feature'], ['remote', 'add', 'origin', 'https://forge.invalid/o/r.git'],
                    [*author, 'commit', '-q', '--allow-empty', '-m', 'x']):
        subprocess.run(['git', '-C', str(work), *command], check=True, capture_output=True)
    return work


@pytest.mark.parametrize(('subject', 'line'), CASES, ids=[f'{subject}-{k}' for k, (subject, _) in enumerate(CASES)])
def test_a_command_line_gets_the_answer_written_beside_it(layout, project, subject, line):  # noqa: F811
    want, _, command = line.partition('|')
    plugin = layout.plugin.as_posix()
    command = (command.replace('<DRIVE_P>', plugin[0].lower() + plugin[2:]).replace('<P>', plugin)
               .replace('<S>', (project / 'bin').as_posix()).replace('<W>', project.as_posix()).replace('\\n', '\n'))
    options = {**layout.launched(), 'allowed_roots': [project.as_posix()]}
    said = layout.judge(command, cwd=project, options=options, shell=shell_of(subject))
    assert bool(said) == (want == 'R'), said
    if subject.startswith('env') and said:  # an `unread-` file's lines are refused for a value the guard cannot read
        assert any('holds secrets' in text for _, text in said), said
