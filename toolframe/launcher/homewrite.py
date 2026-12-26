"""Writes and removals the launcher makes inside a rendered home, which a session can change.

Every one goes through `check`: each part of the path from the home to the file, the home itself included, is tested
by its Windows file attributes (`FILE_ATTRIBUTE_REPARSE_POINT`, read without following it), and a junction, a symbolic
link or any other reparse point on the way refuses the start, so nothing is written or removed in the folder a link
names. A file is written new: whatever is at its name is removed first and the file is created exclusively, so a hard
link left there is replaced, never written through. A folder is removed only when nothing under it is a reparse point.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from toolframe.launcher import tree
from toolframe.launcher.policy import Refused


def check(home: Path | str, path: Path | str) -> Path:
    """`path`, after checking every part of it from `home` (included) for a reparse point; refused on one, and when
    `path` does not lie under `home`."""
    home = Path(os.path.abspath(home))
    path = Path(os.path.abspath(path))
    if not tree.within(path, home):
        raise Refused(f'{path} lies outside the home {home}, so the launcher does not write it')
    current = home
    for part in ['', *Path(os.path.relpath(path, home)).parts]:
        if part and part != '.':
            current = current / part
        if tree.is_reparse(current):
            raise Refused(f'{current} in the home is a link or a junction (a reparse point); the launcher writes '
                          'nothing through it (remove it to start)')
    return path


def check_tree(home: Path | str, folder: Path | str) -> Path:
    """`folder`, after `check` and a walk under it that finds no reparse point."""
    folder = check(home, folder)
    found = tree.reparse_points(folder)
    if found:
        raise Refused(f'{found[0]} in the home is a link or a junction (a reparse point); the launcher writes '
                      'nothing through it (remove it to start)')
    return folder


def mkdir(home: Path | str, folder: Path | str, *, exist_ok: bool = True) -> Path:
    """Make `folder` and the folders on the way to it, checked before and after."""
    folder = check(home, folder)
    folder.mkdir(parents=True, exist_ok=exist_ok)
    return check(home, folder)


def write(home: Path | str, path: Path | str, data: str | bytes, *, newline: str | None = None) -> Path:
    """Write `data` to a new file at `path` (text in UTF-8, `newline` as `open` reads it). Refused when a file appears
    between the removal and the write."""
    path = Path(path)
    mkdir(home, path.parent)
    check(home, path)
    path.unlink(missing_ok=True)
    text = {} if isinstance(data, bytes) else {'encoding': 'utf-8', 'newline': newline}
    try:
        with open(path, 'xb' if isinstance(data, bytes) else 'x', **text) as handle:
            handle.write(data)
    except FileExistsError as exc:
        raise Refused(f'{path} appeared between its removal and its write') from exc
    return path


def unlink(home: Path | str, path: Path | str) -> bool:
    """Remove the file at `path`; whether there was one."""
    path = check(home, path)
    if not os.path.lexists(path):
        return False
    path.unlink()
    return True


def rmtree(home: Path | str, folder: Path | str) -> None:
    """Remove `folder` and everything under it, refused when anything there is a reparse point."""
    folder = check_tree(home, folder)
    if os.path.lexists(folder):
        shutil.rmtree(folder)
