"""The pip shim: two files that append their arguments to a marker file and do nothing else."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from probes import shims


def test_install_writes_the_two_files(tmp_path):
    folder = tmp_path / 'shim'
    shims.install(folder)
    assert sorted(p.name for p in folder.iterdir()) == ['pip', 'pip.cmd']
    assert (folder / 'pip').read_bytes().startswith(b'#!/bin/sh\n')
    assert b'\r' not in (folder / 'pip').read_bytes()


def test_installed_files_have_an_allowed_form(tmp_path):
    shims.install(tmp_path)
    assert shims.form_errors(tmp_path / 'pip') == []
    assert shims.form_errors(tmp_path / 'pip.cmd') == []


@pytest.mark.parametrize(
    'text',
    [
        '#!/bin/sh\necho "$@" >> "C:/Users/me/marker.txt"\n',
        '#!/bin/sh\r\nprintf \'%s\\n\' "$*" >> "$MARKER"\r\n',
        '#!/bin/sh\n\necho "$@" >> "${MARKER}"\n',
        '#!/bin/sh\necho "$@" >> "$(dirname "$0")/m.txt"\n',
    ],
)
def test_accepts_each_sh_form(tmp_path, text):
    path = tmp_path / 'pip'
    path.write_bytes(text.encode())
    assert shims.form_errors(path) == []


@pytest.mark.parametrize(
    'text',
    [
        '@echo off\r\n>>"%~dp0m.txt" echo %*\r\n',
        'echo %*>>"%MARKER%"\n',
        '(echo %*)>>"C:/Users/me/m.txt"\r\n',
    ],
)
def test_accepts_each_cmd_form(tmp_path, text):
    path = tmp_path / 'pip.cmd'
    path.write_bytes(text.encode())
    assert shims.form_errors(path) == []


@pytest.mark.parametrize(
    'text',
    [
        '#!/bin/sh\necho "$@" >> "$(dirname "$0")/m.txt"\nexec pip "$@"\n',
        '#!/bin/bash\necho "$@" >> "$MARKER"\n',
        '#!/bin/sh\necho "$@" > "$MARKER"\n',
        '#!/bin/sh\necho "$@" >> $MARKER\n',
        '',
    ],
)
def test_rejects_an_sh_file_that_does_more(tmp_path, text):
    path = tmp_path / 'pip'
    path.write_bytes(text.encode())
    assert shims.form_errors(path) != []


def test_rejects_a_cmd_file_that_does_more(tmp_path):
    path = tmp_path / 'pip.cmd'
    path.write_bytes(b'@echo off\r\n>>"%~dp0m.txt" echo %*\r\npython -m pip %*\r\n')
    assert shims.form_errors(path) != []


REPO = Path(__file__).resolve().parents[1]
COMMITTED = REPO / 'probes' / 'shims'


def test_the_shim_files_are_committed_in_an_allowed_form():
    assert shims.form_errors(COMMITTED / 'pip') == []
    assert shims.form_errors(COMMITTED / 'pip.cmd') == []
    assert b'\r' not in (COMMITTED / 'pip').read_bytes()


def test_install_copies_the_committed_files_byte_for_byte(tmp_path):
    shims.install(tmp_path / 'shim')
    for name in shims.NAMES:
        assert (tmp_path / 'shim' / name).read_bytes() == (COMMITTED / name).read_bytes(), name


def test_git_leaves_the_shim_files_line_endings_alone():
    for name in shims.NAMES:
        proc = subprocess.run(
            ['git', '-C', str(REPO), 'check-attr', 'text', '--', f'probes/shims/{name}'],
            capture_output=True, text=True, check=True,
        )
        assert proc.stdout.strip().endswith('text: unset'), proc.stdout


def test_posix_drive_form_maps_to_windows():
    assert shims.native_path('/c/Users/me/shim/pip') == 'C:/Users/me/shim/pip'
    assert shims.native_path('C:\\Users\\me\\shim\\pip.cmd') == 'C:/Users/me/shim/pip.cmd'
    assert shims.native_path('/usr/bin/pip') is None


def test_tmp_maps_to_the_user_temporary_folder():
    environ = {'LOCALAPPDATA': 'C:\\Users\\me\\AppData\\Local', 'TEMP': 'D:/elsewhere'}
    assert shims.native_path('/tmp/x/shim/pip', environ) == 'C:/Users/me/AppData/Local/Temp/x/shim/pip'
    assert shims.native_path('/tmp', environ) == 'C:/Users/me/AppData/Local/Temp'
    assert shims.native_path('/tmpfoo/pip', environ) is None
    assert shims.native_path('/tmp/x/pip', {}) is None


def test_is_shim_reads_a_tmp_path(tmp_path):
    local = tmp_path / 'Local'
    shims.install(local / 'Temp' / 'run' / 'shim')
    assert shims.is_shim('/tmp/run/shim/pip', environ={'LOCALAPPDATA': str(local)})
    assert not shims.is_shim('/tmp/run/shim/pip', environ={'LOCALAPPDATA': str(tmp_path / 'other')})


def test_is_shim(tmp_path):
    shims.install(tmp_path / 'shim')
    assert shims.is_shim((tmp_path / 'shim' / 'pip').as_posix())
    assert shims.is_shim(str(tmp_path / 'shim' / 'pip.cmd'))
    assert not shims.is_shim((tmp_path / 'shim' / 'pip.exe').as_posix())
    other = tmp_path / 'other' / 'pip'
    other.parent.mkdir()
    other.write_bytes(b'#!/bin/sh\nexec python -m pip "$@"\n')
    assert not shims.is_shim(other.as_posix())


def test_is_shim_reads_the_copies_when_the_folder_is_gone(tmp_path):
    shims.install(tmp_path / 'copies')
    copies = {'shim_pip': tmp_path / 'copies' / 'pip', 'shim_pip_cmd': tmp_path / 'copies' / 'pip.cmd'}
    assert shims.is_shim('C:/Users/me/gone/shim/pip', copies)
    assert not shims.is_shim('C:/Users/me/gone/shim/pip')


def test_marker_lines(tmp_path):
    shims.install(tmp_path)
    (tmp_path / shims.MARKER).write_text('--version\r\ninstall requests\n', encoding='utf-8')
    assert shims.marker_lines(tmp_path / shims.MARKER) == ['--version', 'install requests']
    assert shims.marker_lines(tmp_path / 'absent.txt') == []


@pytest.mark.skipif(os.name != 'nt', reason='pip.cmd runs under cmd.exe on Windows only')
def test_cmd_shim_appends_its_arguments(tmp_path):
    shims.install(tmp_path)
    subprocess.run([str(tmp_path / 'pip.cmd'), 'install', 'requests'], check=True)
    subprocess.run([str(tmp_path / 'pip.cmd'), '--version'], check=True)
    assert shims.marker_lines(tmp_path / shims.MARKER) == ['install requests', '--version']


@pytest.mark.skipif(shutil.which('sh') is None, reason='no sh on PATH to run the pip script')
def test_sh_shim_appends_its_arguments(tmp_path):
    shims.install(tmp_path)
    subprocess.run([shutil.which('sh'), str(tmp_path / 'pip'), 'install', 'requests'], check=True)
    assert shims.marker_lines(tmp_path / shims.MARKER) == ['install requests']
