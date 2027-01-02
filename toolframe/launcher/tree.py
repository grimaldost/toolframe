"""Folder walks that never follow a link: the reparse-point check, the `__pycache__` removal and path tests.

Python 3.14 descends into a junction from `os.walk` and `Path.rglob`, and `os.scandir`'s
`is_dir(follow_symlinks=False)` is true for a junction, so every walk here tests each entry for a symbolic link, a
junction or any other reparse point first and never descends into one.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import time
from collections import deque
from collections.abc import Iterator
from pathlib import Path

REPARSE = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)
PYCACHE = '__pycache__'
NOT_SEARCHED = {'.git', '.venv', 'node_modules', PYCACHE}
TEMPLATES = ('.example', '.sample', '.template', '.dist')
# How an absolute path of this system begins. A share (`\\server\share`) or a device form (`\\?\C:\...`) is none: it can
# name the same folder in a text no comparison here sees as that folder.
ROOTED = re.compile(r'[A-Za-z]:[\\/]' if os.name == 'nt' else r'/(?!/)')
ROOTED_WORDS = 'starts with a drive letter' if os.name == 'nt' else 'starts with one slash'


def norm(path: Path | str) -> str:
    """A path's comparable form: absolute and normalised, and on Windows with forward slashes and case folded. Elsewhere
    `/srv/Work` and `/srv/work` are two folders, and a backslash is a letter of a name."""
    text = os.path.normpath(os.path.abspath(str(path)))
    return (text.replace('\\', '/').casefold() if os.name == 'nt' else text).rstrip('/')


def within(path: Path | str, base: Path | str) -> bool:
    """Whether `path` is `base` or lies under it, compared by text after `norm`."""
    p, b = norm(path), norm(base)
    return p == b or p.startswith(b + '/')


def check_form(path: Path | str, what: str) -> None:
    """Refused unless `path` begins as an absolute path of this system does: no other form can be compared here."""
    from toolframe.launcher.policy import Refused

    if not ROOTED.match(str(path)):
        raise Refused(f'{what} {path} is not a path that {ROOTED_WORDS}: in another form its place cannot be checked')


def real(path: Path | str) -> Path:
    """The path with every link resolved, as far as it exists."""
    return Path(os.path.realpath(str(path)))


def stat_is_reparse(found: os.stat_result) -> bool:
    """Whether an `os.lstat` result is a symbolic link's, a junction's or any other reparse point's."""
    return stat.S_ISLNK(found.st_mode) or bool(getattr(found, 'st_file_attributes', 0) & REPARSE)


def is_reparse(path: Path | str) -> bool:
    """Whether `path` is a symbolic link, a junction or any other reparse point, by its file attributes read without
    following it. False when nothing is there; true when it cannot be read."""
    try:
        found = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True
    return stat_is_reparse(found)


def _is_reparse(entry: os.DirEntry) -> bool:
    try:
        if entry.is_symlink() or entry.is_junction():
            return True
        attributes = getattr(entry.stat(follow_symlinks=False), 'st_file_attributes', 0)
        return bool(attributes & REPARSE)
    except OSError:
        return True


def _entries(folder: Path) -> Iterator[os.DirEntry]:
    try:
        with os.scandir(folder) as found:
            yield from list(found)
    except OSError:
        return


def reparse_points(root: Path | str) -> list[Path]:
    """Every symbolic link, junction or other reparse point under `root` (the root itself included), never descended."""
    root = Path(root)
    found: list[Path] = []
    try:
        attributes = getattr(os.stat(root, follow_symlinks=False), 'st_file_attributes', 0)
        if root.is_symlink() or root.is_junction() or attributes & REPARSE:
            return [root]
    except OSError:
        return found
    stack = [root]
    while stack:
        folder = stack.pop()
        for entry in _entries(folder):
            if _is_reparse(entry):
                found.append(Path(entry.path))
            elif entry.is_dir(follow_symlinks=False):
                stack.append(Path(entry.path))
    return sorted(found)


def remove_pycache(root: Path | str) -> list[Path]:
    """Remove every `__pycache__` folder under `root`; a link or junction of that name is removed as a link, never
    its target, and nothing is descended through a link. The folders removed."""
    removed: list[Path] = []
    stack = [Path(root)]
    while stack:
        folder = stack.pop()
        for entry in _entries(folder):
            path = Path(entry.path)
            if _is_reparse(entry):
                if entry.name == PYCACHE:
                    try:
                        os.rmdir(path) if entry.is_junction() or entry.is_dir() else os.unlink(path)
                    except OSError:
                        os.unlink(path)
                    removed.append(path)
                continue
            if not entry.is_dir(follow_symlinks=False):
                continue
            if entry.name == PYCACHE:
                if reparse_points(path):
                    raise OSError(f'{path} holds a link, so it is not removed')
                shutil.rmtree(path)
                removed.append(path)
            else:
                stack.append(path)
    return sorted(removed)


def env_name(name: str) -> bool:
    """Whether a file of this name holds secrets by custom: `.env` and `.env.*`, a template apart."""
    name = name.casefold()
    return (name == '.env' or name.startswith('.env.')) and not name.endswith(TEMPLATES)


def env_files(root: Path | str, seconds: float = 3.0) -> tuple[list[Path], int, bool]:
    """The `.env` and `.env.*` files under `root`, no link followed; how many folders could not be opened; and whether
    the search ended before `seconds` ran out. The folders nearest the root are read first. A template (`.env.example`)
    holds no secret, and a dependency's or git's own folder is not entered."""
    out: list[Path] = []
    unopened = 0
    until = time.monotonic() + seconds
    queue = deque([Path(root)])
    while queue:
        if time.monotonic() >= until:
            break
        folder = queue.popleft()
        try:
            with os.scandir(folder) as found:
                entries = list(found)
        except OSError:
            unopened += 1
            continue
        for entry in entries:
            name = entry.name.casefold()
            if entry.is_dir(follow_symlinks=False):
                if name not in NOT_SEARCHED and not _is_reparse(entry):
                    queue.append(Path(entry.path))
            elif env_name(name):
                out.append(Path(entry.path))
    return sorted(out, key=lambda path: (len(path.parts), str(path))), unopened, not queue


def files(root: Path | str) -> list[Path]:
    """Every regular file under `root`, no link followed."""
    out: list[Path] = []
    root = Path(root)
    if root.is_file():
        return [root]
    stack = [root]
    while stack:
        folder = stack.pop()
        for entry in _entries(folder):
            if _is_reparse(entry):
                out.append(Path(entry.path))
            elif entry.is_dir(follow_symlinks=False):
                stack.append(Path(entry.path))
            else:
                out.append(Path(entry.path))
    return sorted(out)
