"""The adapter's data folder: its log, the sessions' prompt marks, the adapter commit and the last plan.

- Every command appends one JSON line to `<data_folder>/bridge-log.jsonl`, under the log's lock.
- A root session's prompt mark is `<data_folder>/prompt-marks/<id>`, the id with every character outside
  `A-Za-z0-9_.-` read as `_`; an id that is not a string, or that would name only dots, names no mark.
- The adapter commit is toolframe's commit, read from the git files of the repository holding the bridge folder when
  that folder is the repository's `toolframe/bridge`, kept in `adapter.json`.

Standard library only; imported by the runner's modules as a sibling module.
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

if os.name == 'nt':
    import msvcrt
else:
    import fcntl

HERE = Path(__file__).resolve().parent
TAG = '[toolframe bridge]'
LOG = 'bridge-log.jsonl'
LOG_LOCK = 'bridge-log.lock'
LOG_LOCK_WAIT_S = 10.0
MARKS = 'prompt-marks'
ADAPTER = 'adapter.json'
LAST_PLAN = 'last-plan.json'
UNSAFE = re.compile(r'[^A-Za-z0-9_.-]')


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _lock(handle: int) -> bool:
    try:
        if os.name == 'nt':
            os.lseek(handle, 0, os.SEEK_SET)
            msvcrt.locking(handle, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(handle: int) -> None:
    try:
        if os.name == 'nt':
            os.lseek(handle, 0, os.SEEK_SET)
            msvcrt.locking(handle, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(handle, fcntl.LOCK_UN)
    except OSError:
        pass


def append_log(data: Path, line: dict) -> None:
    """Append one line under the log's lock (byte 0 of `bridge-log.lock`, exclusive), since an append is not atomic
    across processes on Windows; after LOG_LOCK_WAIT_S without the lock, the line is written anyway."""
    try:
        data.mkdir(parents=True, exist_ok=True)
        encoded = (json.dumps(line) + '\n').encode('utf-8')
        lock = os.open(data / LOG_LOCK, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            deadline = time.monotonic() + LOG_LOCK_WAIT_S
            locked = _lock(lock)
            while not locked and time.monotonic() < deadline:
                time.sleep(0.01)
                locked = _lock(lock)
            try:
                handle = os.open(data / LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
                try:
                    os.write(handle, encoded)
                finally:
                    os.close(handle)
            finally:
                if locked:
                    _unlock(lock)
        finally:
            os.close(lock)
    except OSError:
        pass  # The log is evidence beside the decision; losing a line changes no decision.


def read_log(data: Path) -> list[dict]:
    """The log's lines that hold a JSON object; a session can write the file, so any other line is passed over."""
    try:
        lines = (data / LOG).read_text(encoding='utf-8', errors='replace').splitlines()
    except (OSError, ValueError):
        return []
    found = []
    for line in lines:
        try:
            value = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict):
            found.append(value)
    return found


def write_last_plan(data: Path, answer: dict) -> None:
    try:
        (data / LAST_PLAN).write_text(json.dumps(answer), encoding='utf-8')
    except OSError:
        pass


def read_last_plan(data: Path) -> dict:
    try:
        value = json.loads((data / LAST_PLAN).read_text(encoding='utf-8'))
    except (OSError, ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def mark_path(data: Path, root_id: object) -> Path | None:
    """The mark's path for a root session, or None when the id names no mark: not a string, or a name that would be
    empty or only dots, which would name the marks folder or one above it."""
    if not isinstance(root_id, str):
        return None
    name = UNSAFE.sub('_', root_id)
    if not name.strip('.'):
        return None
    return data / MARKS / name


NO_MARK = (f'{TAG} the root session id names no prompt mark (it is empty, only dots, or not a string), so the '
           'session\'s prompt record cannot be kept and the call is refused')


def write_mark(data: Path, root_id: object, cause: str) -> None:
    path = mark_path(data, root_id)
    if path is None:
        raise ValueError(NO_MARK)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'time': now(), 'cause': cause}), encoding='utf-8')


def git_commit(folder: Path) -> tuple[str | None, str]:
    """toolframe's commit, read from the git files of the repository holding `folder`, or (None, 'unreadable').

    The commit is read only when `folder` is that repository's `toolframe/bridge`; a bridge folder anywhere else
    records none."""
    for parent in [folder, *folder.parents]:
        dotgit = parent / '.git'
        if dotgit.exists():
            break
    else:
        return None, 'unreadable'
    if os.path.normcase(str(folder)) != os.path.normcase(str(parent / 'toolframe' / 'bridge')):
        # A bridge folder anywhere but toolframe/bridge sits in some other repository, whose commit is not toolframe's.
        return None, 'unreadable'
    try:
        if dotgit.is_file():
            found = re.match(r'gitdir:\s*(.+)', dotgit.read_text(encoding='utf-8').strip())
            gitdir = Path(found.group(1).strip())
            gitdir = gitdir if gitdir.is_absolute() else parent / gitdir
        else:
            gitdir = dotgit
        common = gitdir
        if (gitdir / 'commondir').is_file():
            named = Path((gitdir / 'commondir').read_text(encoding='utf-8').strip())
            common = named if named.is_absolute() else gitdir / named
        head = (gitdir / 'HEAD').read_text(encoding='utf-8').strip()
        sha = head
        if head.startswith('ref:'):
            ref = head[4:].strip()
            sha = None
            for base in (gitdir, common):
                if (base / ref).is_file():
                    sha = (base / ref).read_text(encoding='utf-8').strip()
                    break
            if sha is None and (common / 'packed-refs').is_file():
                for line in (common / 'packed-refs').read_text(encoding='utf-8').splitlines():
                    parts = line.split()
                    if len(parts) == 2 and parts[1] == ref:
                        sha = parts[0]
        if sha and re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', sha):
            return sha, f'the git files of {parent}'
    except (OSError, AttributeError, ValueError):
        pass
    return None, 'unreadable'


def keep_adapter(data: Path) -> dict:
    sha, source = git_commit(HERE)
    kept = {'adapter': sha, 'source': source, 'bridge': str(HERE)}
    try:
        data.mkdir(parents=True, exist_ok=True)
        (data / ADAPTER).write_text(json.dumps(kept), encoding='utf-8')
    except OSError:
        pass
    return kept


def read_adapter(data: Path) -> str | None:
    """The kept commit, read again when it was kept for another bridge folder or cannot be read."""
    try:
        kept = json.loads((data / ADAPTER).read_text(encoding='utf-8'))
        if isinstance(kept, dict) and kept.get('bridge') == str(HERE):
            return kept.get('adapter')
    except (OSError, ValueError):
        pass
    return keep_adapter(data)['adapter']
