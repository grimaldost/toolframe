"""The 2 s watch: what a session must not change, hashed before the start and every 2 s after it.

Watched: the launched home's whole opencode configuration folder (the plugin entry and the global rules file in
it), the project configuration names (`opencode.json`, `opencode.jsonc`, the `.opencode` folder) in the working
folder and every folder above it, files named like a program the session starts by name in the working folder and
the folders above it up to its work tree's top (`programs.planted_candidates`), opencode's system configuration
folder, the installation's `toolframe/bridge/`
files and every file under the plugin roots, `__pycache__` folders included. Any difference (a file added, removed
or changed, by its SHA-256) stops the session. A file that reads as unreadable where the baseline read it (a scanner
or a backup holding it for a moment) is read once more, after `READ_AGAIN_S`, before the difference stops anything.

The repository's rules files the start named are the project's own, so their text is not watched: each look asks only
whether opencode would now read one through a link (`rules.strayed`, handed in as `strayed`), whatever the baseline was.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from toolframe.launcher import tree

POLL_S = 2.0
# Files are hashed by a few threads: opening a file costs more than hashing it on this machine, so a look over the
# plugin roots takes a fraction of the time one thread takes.
HASH_THREADS = 8
PROJECT_NAMES = ('opencode.json', 'opencode.jsonc', '.opencode')
UNREADABLE = 'unreadable'
READ_AGAIN_S = 0.5


def _digest(path: Path) -> str:
    try:
        if path.is_symlink() or path.is_junction():
            return 'link'
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return UNREADABLE


def project_candidates(workdir: Path) -> list[Path]:
    folder = Path(workdir)
    out = []
    for parent in [folder, *folder.parents]:
        out += [parent / name for name in PROJECT_NAMES]
    return out


def snapshot(folders: list[Path], candidates: list[Path]) -> dict[str, str]:
    state: dict[str, str] = {}
    files: list[Path] = []
    for folder in folders:
        if folder.exists():
            state[tree.norm(folder)] = 'present'
            files += tree.files(folder)
    for path in candidates:
        if path.exists() or path.is_symlink():
            state[tree.norm(path)] = 'present'
            if path.is_dir() and not path.is_symlink():
                files += tree.files(path)
            else:
                files.append(path)
    with ThreadPoolExecutor(HASH_THREADS) as pool:
        for path, digest in zip(files, pool.map(_digest, files)):
            state[tree.norm(path)] = digest
    return state


def difference(before: dict[str, str], after: dict[str, str]) -> str | None:
    for key in sorted(set(before) | set(after)):
        if key not in after:
            return f'{key} was removed'
        if key not in before:
            return f'{key} appeared'
        if before[key] != after[key]:
            return f'{key} changed'
    return None


class Watch:
    def __init__(self, folders: list[Path], candidates: list[Path], poll_s: float = POLL_S,
                 strayed: Callable[[], str | None] = lambda: None) -> None:
        self.folders = list(folders)
        self.candidates = list(candidates)
        self.poll_s = poll_s
        self.strayed = strayed
        self.baseline = snapshot(self.folders, self.candidates)
        self.change: str | None = None
        self.changed = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> Watch:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def check(self) -> str | None:
        found = self.strayed()
        if found:
            return found
        after = snapshot(self.folders, self.candidates)
        found = difference(self.baseline, after)
        if found and any(v == UNREADABLE and self.baseline.get(k) not in (None, UNREADABLE) for k, v in after.items()):
            # One unreadable read is not yet a change: the whole look is taken again.
            self._stop.wait(READ_AGAIN_S)
            found = difference(self.baseline, snapshot(self.folders, self.candidates))
        return found

    def _loop(self) -> None:
        # Each look starts one period after the previous one started, so the time a look takes is not added.
        due = time.monotonic() + self.poll_s
        while not self._stop.wait(max(0.0, due - time.monotonic())):
            due += self.poll_s
            try:
                found = self.check()
            except BaseException as error:  # noqa: BLE001 - a watch that cannot look stops the session
                found = f'the watch failed: {type(error).__name__}: {error}'
            if found:
                self.change = found
                self.changed.set()
                return
