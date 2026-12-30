"""What a `real` start says of a `.env` file inside a root: the start is not refused, and one line names the files, what
the session is refused of them and what can still read them."""

from __future__ import annotations

import pytest

from tests.launcher.test_plan import Scratch
from toolframe.launcher import run, tree


@pytest.fixture
def s(tmp_path):
    return Scratch(tmp_path)


def said(s, policy=None) -> list[str]:
    found = s.plan(policy or s.real_policy(), home=s.tmp / 'realhome', workdir=None if policy else s.tmp / 'daily')
    return [line for line in run.notices(found) if '.env' in line]


def write(path, text='KEY=1\n'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


def test_a_start_names_the_env_files_of_a_root_and_what_still_reads_them(s):
    root = s.tmp / 'daily'
    first, second = write(root / '.env'), write(root / 'service' / '.env.production')
    [line] = said(s)
    assert line == (f'launcher: loss: the root {root} holds 2 .env files ({first}, {second}): the read tool and a '
                    'shell command the guard sees naming one to read it are refused, but opencode\'s grep and glob, '
                    'and a program that goes through a folder or finds the name by itself, can still read them (not '
                    'looked at: the folders .git, .venv, __pycache__, node_modules)')


def test_one_file_reads_in_the_singular_and_many_are_counted(s):
    root = s.tmp / 'daily'
    write(root / '.env')
    [line] = said(s)
    assert f'holds a .env file ({root / ".env"})' in line
    for k in range(6):
        write(root / f'p{k}' / '.env')
    [line] = said(s)
    assert 'holds 7 .env files' in line and line.count(str(root)) == 4 and 'and 4 more' in line


@pytest.mark.parametrize('name', ['.env.example', '.env.sample', '.env.template', '.envrc', 'env', 'x.env',
                                  'node_modules/dotenv/.env', '.venv/.env'])
def test_a_template_another_name_and_a_dependency_s_folder_are_not_named(s, name):
    write(s.tmp / 'daily' / 'app' / name)
    assert said(s) == []


def test_a_folder_named_env_is_no_env_file(s):
    write(s.tmp / 'daily' / 'app' / '.env' / 'pyvenv.cfg')
    assert said(s) == []


def test_a_search_that_runs_out_of_time_says_so_and_reads_the_nearest_folders_first(s, monkeypatch):
    root = s.tmp / 'daily'
    near = write(root / 'z' / '.env')
    write(root / 'a' / 'b' / 'c' / '.env')
    clock = iter(range(100))
    monkeypatch.setattr(tree.time, 'monotonic', lambda: next(clock))
    files, unopened, whole = tree.env_files(root, seconds=5)
    assert (files, unopened, whole) == ([near], 0, False)
    monkeypatch.setattr(tree, 'env_files', lambda root: ([], 0, False))
    assert said(s) == [f'launcher: loss: the root {root} was not searched whole for .env files: the search stopped '
                       'after a few seconds']


def test_a_folder_that_cannot_be_opened_is_counted(s, monkeypatch):
    root = s.tmp / 'daily'
    (root / 'shut').mkdir(parents=True, exist_ok=True)
    real = tree.os.scandir

    def scandir(folder):
        if str(folder).endswith('shut'):
            raise PermissionError(5, 'denied')
        return real(folder)
    monkeypatch.setattr(tree.os, 'scandir', scandir)
    assert said(s) == [f'launcher: loss: the root {root} was not searched whole for .env files: 1 folder could not be '
                       'opened']


def test_a_test_start_says_nothing_since_it_closes_nothing(s):
    write(s.probes / '.env')
    assert said(s, s.test_policy()) == []
