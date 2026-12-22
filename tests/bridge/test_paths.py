"""Path canonicalisation for the protected folders: every form of a path reads as one canonical path, and the
forms that cannot be judged locally are named, from the text alone, before any filesystem call."""

from __future__ import annotations

import ctypes
import ntpath
import os
from pathlib import Path

import pytest

from toolframe.bridge import paths

pytestmark = pytest.mark.skipif(os.name != 'nt', reason='the canonical forms are Windows paths')


def canon(path, cwd, **kwargs):
    answer = paths.canonical(path, cwd=str(cwd), **kwargs)
    assert set(answer) == {'path', 'refused'}
    return answer


def same(tmp_path, a: str, b: str, **kwargs) -> None:
    left, right = canon(a, tmp_path, **kwargs), canon(b, tmp_path, **kwargs)
    assert left['refused'] is None and right['refused'] is None, (left, right)
    assert left['path'] == right['path'], (a, b)


@pytest.fixture
def folder(tmp_path) -> Path:
    target = tmp_path / 'data' / 'inner'
    target.mkdir(parents=True)
    return tmp_path / 'data'


def msys(path: Path) -> str:
    text = path.as_posix()
    return f'/{text[0].lower()}{text[2:]}'


def short_name(path: Path) -> str:
    size = ctypes.windll.kernel32.GetShortPathNameW(str(path), None, 0)
    buffer = ctypes.create_unicode_buffer(size)
    ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, size)
    return buffer.value


def test_a_relative_path_is_joined_to_the_folder_given(tmp_path, folder):
    same(tmp_path, 'data/inner/x.txt', str(folder / 'inner' / 'x.txt'))


def test_dot_dot_inside_an_absolute_path_is_normalised(tmp_path, folder):
    same(tmp_path, str(folder / 'inner' / '..' / 'x.txt'), str(folder / 'x.txt'))
    same(tmp_path, str(tmp_path / 'elsewhere' / '..' / 'data' / 'x.txt'), str(folder / 'x.txt'))


def test_an_msys_path_reads_as_its_drive_path(tmp_path, folder):
    same(tmp_path, msys(folder / 'x.txt'), str(folder / 'x.txt'))


@pytest.mark.parametrize('prefix', ['\\\\?\\', '//?/'])
def test_a_long_path_prefix_before_a_drive_is_stripped(tmp_path, folder, prefix):
    same(tmp_path, prefix + str(folder / 'x.txt'), str(folder / 'x.txt'))


def test_case_is_folded(tmp_path, folder):
    same(tmp_path, str(folder / 'X.TXT').upper(), str(folder / 'x.txt'))


def test_slashes_of_either_kind_read_alike(tmp_path, folder):
    same(tmp_path, (folder / 'inner' / 'x.txt').as_posix(), str(folder / 'inner' / 'x.txt'))


def test_an_8_3_name_reads_as_its_long_name(tmp_path):
    long = tmp_path / 'a-folder-with-a-long-name'
    long.mkdir()
    same(tmp_path, short_name(long) + '\\x.txt', str(long / 'x.txt'))


def test_a_path_through_a_junction_reads_as_the_folder_it_points_into(tmp_path, folder):
    import _winapi

    link = tmp_path / 'link'
    _winapi.CreateJunction(str(folder), str(link))
    same(tmp_path, str(link / 'inner' / 'new.txt'), str(folder / 'inner' / 'new.txt'))
    same(tmp_path, 'link/x.txt', str(folder / 'x.txt'))


def test_a_dangling_junction_reads_as_the_folder_it_points_into(tmp_path, folder):
    import _winapi

    target = folder / 'gone'
    target.mkdir()
    link = tmp_path / 'dangling'
    _winapi.CreateJunction(str(target), str(link))
    target.rmdir()
    assert not os.path.exists(link) and os.path.lexists(link)
    same(tmp_path, str(link / 'x.txt'), str(target / 'x.txt'))


def test_the_canonical_path_is_case_folded_with_backslashes(tmp_path, folder):
    answer = canon((folder / 'X.txt').as_posix(), tmp_path)
    assert answer['path'] == ntpath.normcase(os.path.realpath(folder)) + '\\x.txt'


@pytest.mark.parametrize('text, form', [
    ('\\\\server.invalid\\share\\x.txt', 'UNC'),
    ('//server.invalid/share/x.txt', 'UNC'),
    ('\\\\?\\UNC\\server.invalid\\share\\x', 'UNC'),
    ('//?/UNC/server.invalid/share/x', 'UNC'),
    ('\\\\?\\Volume{01234567-89ab-cdef-0123-456789abcdef}\\x', 'Volume'),
    ('\\\\?\\GLOBALROOT\\Device\\HarddiskVolume1\\x', 'GLOBALROOT'),
    ('\\\\.\\pipe\\x', 'device'),
    ('\\\\.\\C:\\x.txt', 'device'),
    ('//./C:/x.txt', 'device'),
    ('\\\\localhost\\c$\\x', 'UNC'),
    ('\\\\127.0.0.1\\c$\\x', 'UNC'),
    ('//./pipe/x', 'device'),
    ('\\??\\C:\\x', 'NT object'),
    ('/??/C:/x', 'NT object'),
])
def test_a_unc_or_device_form_is_named_from_the_text(tmp_path, monkeypatch, text, form):
    touched = []
    for name in ('exists', 'lexists', 'realpath', 'isdir', 'isfile'):
        real = getattr(os.path, name)
        monkeypatch.setattr(os.path, name, lambda *a, _real=real, _name=name, **k: touched.append(_name) or _real(*a, **k))
    answer = paths.canonical(text, cwd=str(tmp_path))
    assert answer['path'] is None
    assert answer['refused'] and form in answer['refused']
    assert touched == []


def test_a_file_url_is_read_as_the_path_it_names(tmp_path, folder):
    same(tmp_path, 'file:///' + (folder / 'x.txt').as_posix(), str(folder / 'x.txt'))
    same(tmp_path, 'file://localhost/' + (folder / 'x.txt').as_posix(), str(folder / 'x.txt'))


def test_a_file_url_naming_a_host_is_a_unc_path(tmp_path):
    answer = paths.canonical('file://server.invalid/share/x', cwd=str(tmp_path))
    assert answer['path'] is None and 'UNC' in answer['refused']


@pytest.mark.parametrize('text', ['https://example.invalid/x', 'ssh://git@example.invalid/r.git'])
def test_another_url_is_no_path(tmp_path, text):
    assert paths.canonical(text, cwd=str(tmp_path)) == {'path': None, 'refused': None}


# ---- the PowerShell forms, judged only where PowerShell resolves providers


@pytest.mark.parametrize('text', ['FileSystem::C:\\x', 'Microsoft.PowerShell.Core\\FileSystem::C:\\x'])
def test_a_provider_prefix_is_refused_where_providers_resolve(tmp_path, text):
    answer = paths.canonical(text, cwd=str(tmp_path), provider_resolved=True)
    assert answer['path'] is None and 'provider' in answer['refused']


@pytest.mark.parametrize('text', ['Env:PATH', 'HKCU:\\Software', 'Alias:ls', 'TR:\\file', 'Variable:x'])
def test_a_drive_of_two_or_more_characters_is_refused_where_providers_resolve(tmp_path, text):
    answer = paths.canonical(text, cwd=str(tmp_path), provider_resolved=True,
                             allowed_roots=[str(tmp_path)])
    assert answer['path'] is None and 'drive' in answer['refused']


def test_a_drive_form_is_a_plain_relative_name_where_providers_do_not_resolve(tmp_path):
    answer = paths.canonical('Env:PATH', cwd=str(tmp_path))
    assert answer['refused'] is None
    assert answer['path'] == ntpath.normcase(os.path.realpath(tmp_path)) + '\\env:path'


def test_a_same_call_drive_resolves_through_its_root_inside_an_allowed_root(tmp_path, folder):
    answer = paths.canonical('Work:\\inner\\x.txt', cwd=str(tmp_path), provider_resolved=True,
                             drives={'Work': str(folder)}, allowed_roots=[str(tmp_path)])
    assert answer == canon(str(folder / 'inner' / 'x.txt'), tmp_path)


def test_a_same_call_drive_is_matched_without_regard_to_case(tmp_path, folder):
    answer = paths.canonical('work:x.txt', cwd=str(tmp_path), provider_resolved=True,
                             drives={'WORK': str(folder)}, allowed_roots=[str(tmp_path)])
    assert answer == canon(str(folder / 'x.txt'), tmp_path)


def test_a_same_call_drive_outside_every_allowed_root_is_refused(tmp_path, folder):
    allowed = tmp_path / 'allowed'
    allowed.mkdir()
    answer = paths.canonical('Work:\\x.txt', cwd=str(tmp_path), provider_resolved=True,
                             drives={'Work': str(folder)}, allowed_roots=[str(allowed)])
    assert answer['path'] is None and 'drive' in answer['refused']


def test_temp_passes_when_it_resolves_inside_an_allowed_root(tmp_path, monkeypatch):
    temp = tmp_path / 'root' / 'tmp'
    temp.mkdir(parents=True)
    monkeypatch.setenv('TEMP', str(temp))
    answer = paths.canonical('Temp:\\x.txt', cwd=str(tmp_path), provider_resolved=True,
                             allowed_roots=[str(tmp_path / 'root')])
    assert answer == canon(str(temp / 'x.txt'), tmp_path)


def test_temp_is_refused_when_it_resolves_outside_every_allowed_root(tmp_path, monkeypatch):
    temp = tmp_path / 'outside' / 'tmp'
    temp.mkdir(parents=True)
    (tmp_path / 'root').mkdir()
    monkeypatch.setenv('TEMP', str(temp))
    answer = paths.canonical('Temp:\\x.txt', cwd=str(tmp_path), provider_resolved=True,
                             allowed_roots=[str(tmp_path / 'root')])
    assert answer['path'] is None and 'drive' in answer['refused']


def test_temp_given_among_the_drives_resolves_through_that_root(tmp_path, monkeypatch):
    given = tmp_path / 'root' / 'given'
    given.mkdir(parents=True)
    monkeypatch.setenv('TEMP', str(tmp_path / 'elsewhere'))
    answer = paths.canonical('temp:x.txt', cwd=str(tmp_path), provider_resolved=True, drives={'Temp': str(given)},
                             allowed_roots=[str(tmp_path / 'root')])
    assert answer == canon(str(given / 'x.txt'), tmp_path)


def test_a_drive_with_no_allowed_root_set_is_refused(tmp_path, folder):
    answer = paths.canonical('Work:\\x.txt', cwd=str(tmp_path), provider_resolved=True, drives={'Work': str(folder)})
    assert answer['path'] is None and 'drive' in answer['refused']


def test_a_drive_letter_is_never_the_drive_form(tmp_path, folder):
    answer = paths.canonical(str(folder / 'x.txt'), cwd=str(tmp_path), provider_resolved=True)
    assert answer == canon(str(folder / 'x.txt'), tmp_path)


def test_a_url_is_no_path_where_providers_resolve_either(tmp_path):
    assert paths.canonical('https://example.invalid/x', cwd=str(tmp_path), provider_resolved=True) == {
        'path': None, 'refused': None}


# ---- inside a folder


def test_inside_reads_the_folder_itself_and_what_lies_under_it(tmp_path, folder):
    root = canon(str(folder), tmp_path)['path']
    assert paths.inside(canon(str(folder / 'x.txt'), tmp_path)['path'], root)
    assert paths.inside(root, root)
    assert not paths.inside(canon(str(tmp_path / 'data-other' / 'x.txt'), tmp_path)['path'], root)
    assert not paths.inside(canon(str(tmp_path / 'dat'), tmp_path)['path'], root)


def test_inside_a_drive_root(tmp_path):
    drive = ntpath.splitdrive(str(tmp_path))[0] + '\\'
    assert paths.inside(canon(str(tmp_path / 'x'), tmp_path)['path'], canon(drive, tmp_path)['path'])


@pytest.mark.parametrize('bad', [None, '', 'a\0b', 7])
def test_a_value_that_is_no_readable_path_is_refused(tmp_path, bad):
    answer = paths.canonical(bad, cwd=str(tmp_path))
    assert answer['path'] is None and answer['refused']


def test_a_file_tool_path_in_the_msys_form_is_also_read_from_the_drive_root():
    """Node reads `/c/x` as the folder `c\\x` at the root of the agent folder's drive, Git Bash as `C:/x`: a file
    tool's path is judged in both readings."""
    assert paths.file_tool_readings('/c/data/x.txt') == ['/c/data/x.txt', '\\c\\data\\x.txt']
    assert paths.file_tool_readings('/c') == ['/c', '\\c']
    assert paths.file_tool_readings('C:/data/x.txt') == ['C:/data/x.txt']
    assert paths.file_tool_readings('rel/x.txt') == ['rel/x.txt']
    assert paths.file_tool_readings('/Users/x') == ['/Users/x']
