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


class _Proc:
    returncode, stdout, stderr = 0, b'', b''


class _Recorder:
    def __init__(self) -> None:
        self.keys: list[tuple] = []

    def starting(self, env: dict) -> None:
        return None

    def replay_call(self, corpus, key, data, env, code, stdout, stderr, cwd=None, left=None) -> None:
        self.keys.append(key)


def test_each_fixture_instance_keeps_its_own_plugin_instance_after_an_earlier_one_is_freed():
    """A fixture freed by its test must not hand its key, and so its plugin instance and state, to a later fixture
    that happens to reuse its memory."""
    import gc
    import types

    class Box:
        def env(self, mode=None):
            return {}

        def run(self, flag, payload, mode=None, raw=None):
            return _Proc()

    def test_many():
        for _ in range(20):
            Box().run('--pre', {'hook_event_name': 'PreToolUse'})
            gc.collect()

    module = types.SimpleNamespace(Box=Box, test_many=test_many)
    corpus = next(c for c in drivers.CORPORA if c.seam == 'Box.run')
    recorder = _Recorder()
    assert drivers.drive_method(recorder, corpus, module) == []
    assert len(recorder.keys) == 20
    assert len(set(recorder.keys)) == 20


# ---- the agreement with craft-collection's own table


ROW = ('plugins/p/hooks/test_x.py', 'Box.run', '(self, flag, payload)', 'call')


def test_rows_craft_lists_with_the_same_signature_and_kind_agree():
    assert drivers.seam_problems([ROW], [ROW, ('plugins/p/hooks/test_y.py', 'Rig', '(self, root)', 'new')]) == []


@pytest.mark.parametrize(('craft', 'word'), [
    ([], 'absent'),
    ([(ROW[0], ROW[1], '(self, flag)', 'call')], 'signature'),
    ([(ROW[0], ROW[1], ROW[2], 'value')], 'kind'),
])
def test_a_row_craft_does_not_list_alike_is_a_problem(craft, word):
    problems = drivers.seam_problems([ROW], craft)
    assert len(problems) == 1 and word in problems[0] and ROW[1] in problems[0], problems


def craft_script(root: Path) -> Path:
    return Path(root) / 'scripts' / 'test_parity_seams.py'


def test_the_drivers_rows_are_a_subset_of_craft_s_table_and_craft_s_check_passes():
    root = os.environ.get('TOOLFRAME_CRAFT_COLLECTION')
    if not root:
        pytest.skip('TOOLFRAME_CRAFT_COLLECTION is not set: craft-collection\'s table is read from that tree')
    script = craft_script(root)
    spec = importlib.util.spec_from_file_location('_craft_parity_seams', script)
    module = importlib.util.module_from_spec(spec)
    with importing(script.parent):
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    assert drivers.seam_problems(drivers.SEAMS, module.SEAMS) == []
    import subprocess

    done = subprocess.run([sys.executable, '-B', str(script)], capture_output=True, text=True, encoding='utf-8',
                          errors='replace', cwd=root, timeout=600)
    assert done.returncode == 0 and done.stdout.startswith('ok:'), (done.returncode, done.stdout, done.stderr)
