"""The programs the launcher runs (git, uv), found by absolute path, never in the current folder.

Windows looks for a program in the current folder before PATH unless the process carries
`NoDefaultCurrentDirectoryInExePath`, which Windows does not set by default. The launcher starts in the working
folder, which lies under a root the session writes, so a `git.exe` or `uv.cmd` left there would run as the owner
before any protection. So the command line sets the variable in the launcher's own environment before it starts any
process (`no_current_folder`), the session's environment carries it fixed at 1, and every program is resolved here
from the absolute entries of PATH only (a relative entry such as `.` is skipped), refusing a result inside a root.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

from toolframe.launcher import tree
from toolframe.launcher.policy import Refused

VARIABLE = 'NoDefaultCurrentDirectoryInExePath'
DEFAULT_PATHEXT = '.COM;.EXE;.BAT;.CMD'


class NotOnPath(Refused):
    """No absolute PATH entry holds the program."""


class InsideRoot(Refused):
    """The program found lies inside a root."""


def no_current_folder(environ=None) -> None:
    """Set the variable that keeps Windows from looking for a program in the current folder, in `environ` (by
    default this process's environment, so every process it starts inherits it)."""
    environ = os.environ if environ is None else environ
    for name in [n for n in environ if n.upper() == VARIABLE.upper() and n != VARIABLE]:
        del environ[name]
    environ[VARIABLE] = '1'


def _value(environ: dict, wanted: str) -> str:
    return next((value for name, value in environ.items() if name.upper() == wanted), '') or ''


def _candidates(name: str, environ: dict) -> list[str]:
    if os.name != 'nt':
        return [name]
    extensions = [e for e in (_value(environ, 'PATHEXT') or DEFAULT_PATHEXT).split(os.pathsep) if e]
    if Path(name).suffix and Path(name).suffix.upper() in (e.upper() for e in extensions):
        return [name]
    return [name + ext.lower() for ext in extensions]


def _runnable(path: Path) -> bool:
    if not path.is_file():
        return False
    return os.name == 'nt' or os.access(path, os.X_OK)


def resolve(name: str, environ: dict, roots: Iterable[Path] = ()) -> Path:
    """The absolute path of the program `name`, from the absolute entries of `environ`'s PATH, in order. Refused when
    no entry holds it, and when the one found lies inside one of `roots`."""
    for entry in _value(environ, 'PATH').split(os.pathsep):
        entry = entry.strip().strip('"')
        if not entry or not os.path.isabs(entry) or (os.name == 'nt' and not Path(entry).drive):
            continue
        for candidate in _candidates(name, environ):
            path = Path(entry) / candidate
            if _runnable(path):
                found = Path(os.path.abspath(path))
                for root in roots:
                    if tree.within(found, Path(root)):
                        raise InsideRoot(f'the program {name} found on PATH ({found}) lies inside the root {root}, '
                                      'where a session can write it')
                return found
    raise NotOnPath(f'the program {name} is not on PATH (only absolute PATH entries are searched)')


# Programs opencode, the adapter and the plugins start by bare name. opencode's own runtime looks for such a program in
# the folder it starts it in before PATH, whatever NoDefaultCurrentDirectoryInExePath says (measured with opencode
# 2.2.5: at start its repository discovery ran `git rev-parse` from a planted `git.exe` at the work tree's top, and its
# glob tool ran a planted `rg.exe` from the working folder). So a start refuses a file named like one of them in the
# folders opencode starts programs in, and the watch stops a session in which one appears there.
BARE_NAMES = ('git', 'rg', 'uv', 'uvx', 'bash', 'sh', 'node', 'npm', 'npx', 'bun', 'python', 'python3', 'py', 'cmd',
              'powershell', 'pwsh', 'code')
RUNNABLE = ('.exe', '.com', '.bat', '.cmd')


def session_folders(workdir: Path, top: Path | None) -> list[Path]:
    """The working folder and every folder above it up to its work tree's top: where opencode starts programs."""
    found = [Path(workdir)]
    if top is not None and tree.within(Path(workdir), Path(top)):
        for parent in Path(workdir).parents:
            if not tree.within(parent, Path(top)):
                break
            found.append(parent)
    return found


def planted_candidates(folders: Iterable[Path]) -> list[Path]:
    """Every path in `folders` a program started by bare name would be found at."""
    return [Path(folder) / f'{name}{ext}' for folder in folders for name in BARE_NAMES for ext in RUNNABLE]


def check_planted(folders: Iterable[Path]) -> None:
    """Refuse the start when a file named like a program the session starts by name lies in `folders`."""
    for path in planted_candidates(folders):
        if os.path.lexists(path):
            raise Refused(f'{path} is named like {path.stem}, a program the session starts by name; opencode would run '
                          'it from this folder instead of the one on PATH (remove or rename it)')


# opencode's grep and glob run ripgrep: `rg` on PATH, else `<cache>/opencode/bin/rg.exe`, else a download the session
# cannot make (read in opencode 2.2.5's binary, not run). The policy names the copy a session runs.
NO_RIPGREP = ("launcher: loss: opencode's grep and glob will not work: the policy names no ripgrep (toolframe setup "
              'copies rg.exe and names it)')


def formatter_notice(plugin_roots: Iterable[Path], environ: dict) -> str | None:
    """The one line a start prints when a plugin carries the `ruff_format` hook and the session's PATH holds no `uvx`,
    which the hook runs and whose absence it keeps to itself; else None."""
    if not any((Path(root) / 'hooks' / 'ruff_format.py').is_file() for root in plugin_roots):
        return None
    try:
        resolve('uvx', environ)
    except Refused:
        return ("launcher: loss: no uvx on the session's PATH, so no Python file a session writes is formatted: the hook "
                "ruff_format runs `uvx ruff` and says nothing when it is absent (uv's installer puts uvx beside uv)")
    return None


def ripgrep_notice(ripgrep: Path | None, environ: dict) -> str | None:
    """The one line a start (and `status`) prints when the policy names no ripgrep, given the session's environment:
    search will not work, or it runs an `rg` found on that PATH that no hash checks. None when the policy names one."""
    if ripgrep is not None:
        return None
    try:
        found = resolve('rg', environ)
    except Refused:
        return NO_RIPGREP
    return (f"launcher: loss: the policy names no ripgrep, so opencode's grep and glob run {found}, found on the "
            "session's PATH, which no recorded hash checks")
