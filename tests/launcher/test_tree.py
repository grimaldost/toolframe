"""Walks that never follow a link: the reparse-point check and the `__pycache__` removal, with junctions to scratch
folders holding sentinels that must stay intact."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from toolframe.launcher import tree

pytestmark = pytest.mark.skipif(os.name != 'nt', reason='junctions are a Windows form')


def junction(link: Path, target: Path) -> Path:
    import _winapi

    link.parent.mkdir(parents=True, exist_ok=True)
    _winapi.CreateJunction(str(target), str(link))
    return link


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


@pytest.mark.parametrize('path, base, inside', [('C:/a/b', 'C:/a', True), ('C:/A/B', 'c:/a', True),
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


def test_a_reparse_point_that_is_neither_a_link_nor_a_junction_is_found():
    assert tree._is_reparse(FakeEntry(tree.REPARSE | 0x10)) is True
    assert tree._is_reparse(FakeEntry(0x10)) is False
