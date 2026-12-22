"""The drivers' seam table: every corpus names a test module and seams the table lists, every entry that is not a
written loss is driven by a corpus, and, against the craft-collection tree under test, every listed seam exists with
the signature the table writes."""

from __future__ import annotations

import contextlib
import importlib.util
import inspect
import os
import sys
from pathlib import Path

import pytest

from toolframe.bridge.parity import classes, drivers


def test_every_entry_that_is_not_a_written_loss_is_driven_by_a_corpus():
    driven = {entry for corpus in drivers.CORPORA for entry in corpus.entries}
    assert driven == set(classes.ENTRIES)
    assert not driven & set(classes.LOSSES)


def test_each_corpus_s_patched_seams_are_rows_of_the_table():
    rows = {(module, seam) for module, seam, _, _ in drivers.SEAMS}
    for corpus in drivers.CORPORA:
        for seam in corpus.seam.split(','):
            assert (corpus.path, seam) in rows, (corpus.name, seam)
    assert {module for module, _, _, _ in drivers.SEAMS} == {corpus.path for corpus in drivers.CORPORA}


def test_the_table_s_rows_are_unique_and_of_a_known_kind():
    keys = [(module, seam) for module, seam, _, _ in drivers.SEAMS]
    assert len(keys) == len(set(keys))
    assert {kind for _, _, _, kind in drivers.SEAMS} <= {'call', 'value'}


@contextlib.contextmanager
def importing(folder: Path):
    path, modules = list(sys.path), set(sys.modules)
    sys.path.insert(0, str(folder))
    try:
        yield
    finally:
        sys.path[:] = path
        for name in set(sys.modules) - modules:
            module_file = getattr(sys.modules[name], '__file__', None) or ''
            if name.startswith('_seam_') or str(folder) in module_file:
                del sys.modules[name]


def resolve(module, dotted: str):
    """A seam as the test module's namespace resolves it; a first part the module does not bind is the sibling
    script of that name, which the driver imports itself."""
    head, *rest = dotted.split('.')
    if hasattr(module, head):
        value = getattr(module, head)
    else:
        sibling = Path(module.__file__).parent / f'{head}.py'
        if not (rest and sibling.is_file()):
            raise AttributeError(head)
        spec = importlib.util.spec_from_file_location(f'_seam_{head}', sibling)
        value = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = value
        spec.loader.exec_module(value)
    for part in rest:
        value = getattr(value, part)
    return value


def test_every_listed_seam_exists_in_the_tree_under_test_with_its_signature():
    root = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
    if not root:
        pytest.skip('TOOLFRAME_CRAFT_COLLECTION is not set: the seams are read from that tree')
    wrong = []
    for module_path, seam, signature, kind in drivers.SEAMS:
        path = Path(root) / module_path
        assert path.is_file(), module_path
        with importing(path.parent):
            spec = importlib.util.spec_from_file_location(f'_seam_{path.stem}', path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            sys.dont_write_bytecode = True
            spec.loader.exec_module(module)
            if kind == 'value':
                cls_name, attr = seam.split('.')
                cls = getattr(module, cls_name)
                source = inspect.getsource(cls.__init__)
                found = f'self.{attr}' in source and signature == 'dict'
                if not found:
                    wrong.append((module_path, seam, signature, 'not set in the constructor'))
                continue
            try:
                found = drivers.seam_form(inspect.signature(resolve(module, seam)))
            except AttributeError:
                wrong.append((module_path, seam, signature, 'absent'))
                continue
            if found != signature:
                wrong.append((module_path, seam, signature, found))
    assert not wrong, wrong
