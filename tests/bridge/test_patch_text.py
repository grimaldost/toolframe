"""The patch-text reader: the files a `patch` call's `patchText` changes, as opencode 2.2.5's markers name them."""

from __future__ import annotations

import pytest

from toolframe.bridge import patch_text


def read(text: str):
    return patch_text.operations(text)


def test_an_added_file_is_a_write():
    assert read('*** Begin Patch\n*** Add File: new.txt\n+hello\n*** End Patch') == [
        {'kind': 'write', 'path': 'new.txt'}]


def test_an_updated_file_is_an_edit_and_a_deleted_one_a_delete():
    text = '*** Begin Patch\n*** Update File: a.txt\n@@\n-x\n+y\n*** Delete File: b.txt\n*** End Patch'
    assert read(text) == [{'kind': 'edit', 'path': 'a.txt'}, {'kind': 'delete', 'path': 'b.txt'}]


def test_add_update_move_and_delete_give_five_operations():
    text = ('*** Begin Patch\n*** Add File: add.txt\n+a\n*** Update File: upd.txt\n@@\n-a\n+b\n'
            '*** Update File: src.txt\n*** Move to: dst.txt\n@@\n-c\n+d\n*** Delete File: del.txt\n*** End Patch')
    assert read(text) == [
        {'kind': 'write', 'path': 'add.txt'},
        {'kind': 'edit', 'path': 'upd.txt'},
        {'kind': 'edit', 'path': 'src.txt'},
        {'kind': 'move', 'from': 'src.txt', 'to': 'dst.txt'},
        {'kind': 'delete', 'path': 'del.txt'},
    ]


def test_end_of_file_and_hunk_lines_name_no_file():
    text = ('*** Begin Patch\n*** Update File: a.txt\n@@ def f():\n context\n-old\n+new\n*** End of File\n'
            '*** End Patch')
    assert read(text) == [{'kind': 'edit', 'path': 'a.txt'}]


def test_an_indented_header_still_names_its_file():
    text = '*** Begin Patch\n   *** Update File: deep.txt\n@@\n-a\n+b\n\t*** Add File: tab.txt\n+x\n*** End Patch'
    assert read(text) == [{'kind': 'edit', 'path': 'deep.txt'}, {'kind': 'write', 'path': 'tab.txt'}]


@pytest.mark.parametrize('wrapper', ["cat <<'EOF'\n{}\nEOF", '<<EOF\n{}\nEOF', 'cat <<"PATCH"\n{}\nPATCH  '])
def test_a_heredoc_wrapper_is_stripped(wrapper):
    body = '*** Begin Patch\n*** Add File: x.txt\n+x\n*** End Patch'
    assert read(wrapper.format(body)) == [{'kind': 'write', 'path': 'x.txt'}]


def test_an_environment_id_line_names_no_file():
    text = '*** Begin Patch\n*** Environment ID: abc123\n*** Add File: x.txt\n+x\n*** End Patch'
    assert read(text) == [{'kind': 'write', 'path': 'x.txt'}]


def test_crlf_line_endings_and_surrounding_whitespace_are_read():
    text = '\n  *** Begin Patch\r\n*** Update File: a b.txt  \r\n@@\r\n-x\r\n+y\r\n*** End Patch\r\n  '
    assert read(text) == [{'kind': 'edit', 'path': 'a b.txt'}]


def test_ecmascript_whitespace_is_trimmed_as_opencode_trims_it():
    text = '\ufeff\u00a0*** Begin Patch\n\u3000*** Add File: x.txt\u2028\n+x\n*** End Patch\u2003'
    assert read(text) == [{'kind': 'write', 'path': 'x.txt'}]


@pytest.mark.parametrize('text', [
    'not a patch at all',
    '*** Add File: x.txt\n+x\n*** End Patch',
    'garbage\n*** Begin Patch\n*** Add File: x.txt\n+x\n*** End Patch',
    '*** Begin Patch\n*** End Patch',
    '*** Begin Patch\n@@\n-x\n+y\n*** End Patch',
    '*** Begin Patch\n*** Add File: x.txt\n+x\n*** Rename File: y.txt\n*** End Patch',
    '*** Begin Patch\n*** Add File:\n+x\n*** End Patch',
    '*** Begin Patch\n  *** Copy File: y.txt\n*** Add File: x.txt\n*** End Patch',
    '',
], ids=['not-a-patch', 'no-begin', 'wrong-first-line', 'no-file', 'hunk-only', 'unknown-header',
        'header-without-path', 'indented-unknown-header', 'empty'])
def test_an_unreadable_patch_gives_none(text):
    assert read(text) is None


def test_a_move_without_an_update_before_it_is_a_write_of_its_target():
    text = '*** Begin Patch\n*** Add File: a.txt\n+a\n*** Move to: b.txt\n*** End Patch'
    assert read(text) == [{'kind': 'write', 'path': 'a.txt'}, {'kind': 'write', 'path': 'b.txt'}]


def test_a_text_that_is_not_a_string_gives_none():
    assert read(None) is None
    assert read(['*** Begin Patch']) is None


def test_the_refusal_text_is_the_contract_s():
    assert patch_text.UNREADABLE == ('[toolframe bridge] the patch text cannot be read, so the files it changes '
                                     'cannot be judged')


# ---- against the pinned reference reader


def reference_reader():
    """The pinned reference's reading of opencode's patch text (`TOOLFRAME_KIT_REFERENCE`), loaded writing no
    bytecode there."""
    import importlib
    import os
    import sys
    from pathlib import Path

    root = os.environ.get('TOOLFRAME_KIT_REFERENCE')
    if not root:
        pytest.skip('TOOLFRAME_KIT_REFERENCE is not set: the reference reader is read from that checkout')
    source = str(Path(root) / 'harness-kit' / 'src')
    before = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    sys.path.insert(0, source)
    try:
        return importlib.import_module('harness_kit.harnesses.opencode').patch_paths
    finally:
        sys.path.remove(source)
        sys.dont_write_bytecode = before


REFERENCE_TEXTS = [
    '*** Begin Patch\n*** Add File: new.txt\n+hello\n*** End Patch',
    '*** Begin Patch\n*** Update File: a.txt\n*** Move to: sub/b.txt\n@@\n-x\n+y\n*** Delete File: ../c.txt\n'
    '*** End Patch',
    '*** Begin Patch\n  *** Update File: deep.txt\n@@ x\n context\n-a\n+b\n*** End of File\n*** End Patch',
    "cat <<'EOF'\n*** Begin Patch\n*** Environment ID: 1\n*** Add File: h.txt\n+x\n*** End Patch\nEOF",
    '*** Begin Patch\r\n*** Update File: crlf.txt\r\n@@\r\n-a\r\n+b\r\n*** End Patch\r\n',
    '*** Begin Patch\n*** Add File: a.txt\n+x\n*** Unknown: b.txt\n*** End Patch',
    '*** Begin Patch\n@@\n-x\n*** End Patch',
]


@pytest.mark.parametrize('text', REFERENCE_TEXTS)
def test_the_files_named_are_the_reference_reader_s(tmp_path, text):
    import ntpath

    patch_paths = reference_reader()
    expected = patch_paths(text, str(tmp_path))
    found = patch_text.operations(text)
    if expected is None:
        assert found is None
        return
    named = {ntpath.normpath(ntpath.join(str(tmp_path), op[key])) for op in found
             for key in ('path', 'from', 'to') if key in op}
    assert named == set(expected)


def test_a_text_whose_first_line_is_not_begin_patch_is_unreadable_whatever_the_reference_reads(tmp_path):
    text = 'note\n*** Begin Patch\n*** Add File: a.txt\n+x\n*** End Patch'
    assert reference_reader()(text, str(tmp_path)) is not None
    assert patch_text.operations(text) is None
