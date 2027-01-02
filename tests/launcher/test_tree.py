"""Walks that never follow a link: the reparse-point check and the `__pycache__` removal, with junctions to scratch
folders holding sentinels that must stay intact."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.launcher.helpers import link_folder
from toolframe.launcher import render, tree
from toolframe.launcher.policy import Refused


def junction(link: Path, target: Path) -> Path:
    return link_folder(link, target)


def sentinel_folder(tmp_path: Path, name: str, inner: str = '__pycache__') -> Path:
    target = tmp_path / name
    (target / inner).mkdir(parents=True)
    (target / inner / 'sentinel.txt').write_text('keep', encoding='utf-8')
    (target / 'sentinel.txt').write_text('keep', encoding='utf-8')
    return target


def test_a_junction_under_a_root_is_found_and_not_descended(tmp_path):
    root = tmp_path / 'root'
    (root / 'hooks').mkdir(parents=True)
    target = sentinel_folder(tmp_path, 'outside')
    junction(root / 'hooks' / 'linked', target)
    found = tree.reparse_points(root)
    assert found == [root / 'hooks' / 'linked']


def test_a_junction_named_pycache_is_found(tmp_path):
    root = tmp_path / 'root'
    (root / 'hooks').mkdir(parents=True)
    junction(root / 'hooks' / '__pycache__', sentinel_folder(tmp_path, 'outside2', 'x'))
    assert tree.reparse_points(root) == [root / 'hooks' / '__pycache__']


def test_no_reparse_point_in_a_plain_tree(tmp_path):
    (tmp_path / 'a' / 'b').mkdir(parents=True)
    (tmp_path / 'a' / 'b' / 'f.py').write_text('x', encoding='utf-8')
    assert tree.reparse_points(tmp_path) == []


def test_pycache_folders_are_removed_and_nothing_else(tmp_path):
    for folder in ('hooks/__pycache__', 'skills/s/scripts/__pycache__'):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / 'x.cpython-314.pyc').write_bytes(b'planted')
    (tmp_path / 'hooks' / 'keep.py').write_text('x', encoding='utf-8')
    removed = tree.remove_pycache(tmp_path)
    assert sorted(p.relative_to(tmp_path).as_posix() for p in removed) == ['hooks/__pycache__',
                                                                         'skills/s/scripts/__pycache__']
    assert not list(tmp_path.rglob('__pycache__'))
    assert (tmp_path / 'hooks' / 'keep.py').is_file()


def test_the_removal_never_descends_a_junction_and_removes_a_linked_pycache_as_a_link(tmp_path):
    root = tmp_path / 'root'
    (root / 'hooks').mkdir(parents=True)
    first = sentinel_folder(tmp_path, 'first')
    second = sentinel_folder(tmp_path, 'second', 'x')
    junction(root / 'linked', first)
    junction(root / 'hooks' / '__pycache__', second)
    tree.remove_pycache(root)
    for target, inner in ((first, '__pycache__'), (second, 'x')):
        assert (target / 'sentinel.txt').read_text(encoding='utf-8') == 'keep'
        assert (target / inner / 'sentinel.txt').read_text(encoding='utf-8') == 'keep'
    assert not (root / 'hooks' / '__pycache__').exists()


@pytest.mark.parametrize('path, base, inside', [('C:/a/b', 'C:/a', True), ('C:/A/B', 'c:/a', os.name == 'nt'),
                                                ('C:/a-other', 'C:/a', False), ('C:/a', 'C:/a', True),
                                                ('C:/a/../b', 'C:/a', False)])
def test_within_compares_normalised_text(path, base, inside):
    assert tree.within(path, base) is inside


class FakeEntry:
    """A directory entry whose attributes say reparse point while it is neither a link nor a junction."""

    def __init__(self, attributes: int) -> None:
        self.attributes = attributes

    def is_symlink(self) -> bool:
        return False

    def is_junction(self) -> bool:
        return False

    def stat(self, follow_symlinks=True):
        class Stat:
            st_file_attributes = self.attributes

        return Stat()


@pytest.mark.skipif(os.name == 'nt', reason='on Windows each pair names one folder')
@pytest.mark.parametrize('other', ['/srv/Work', '/srv/work\\..', '/srv/work\\inside', '/SRV/work/inside'])
def test_a_folder_of_another_name_is_another_folder(other):
    assert not tree.within(other, '/srv/work')
    assert render.relative_forms(other, [Path('/srv/work')]) == []


@pytest.mark.skipif(os.name != 'nt', reason='elsewhere each pair names two folders')
def test_on_windows_case_and_slashes_make_no_other_folder():
    assert tree.within('C:/Srv/WORK/x', 'c:\\srv\\work')
    assert render.relative_forms('C:/Srv/WORK/x', [Path('c:\\srv\\work')]) == ['x', 'x/*']


FORMS = ['C:x', '\\\\?\\C:\\x', '/x'] if os.name == 'nt' else ['C:/x']


@pytest.mark.parametrize('path', ['//server/share/x', 'x', '', *FORMS])
def test_a_path_in_another_form_is_refused(path):
    with pytest.raises(Refused, match=tree.ROOTED_WORDS):
        tree.check_form(path, 'the home')


def test_a_reparse_point_that_is_neither_a_link_nor_a_junction_is_found():
    assert tree._is_reparse(FakeEntry(tree.REPARSE | 0x10)) is True
    assert tree._is_reparse(FakeEntry(0x10)) is False
