"""The pip shim: a folder holding `pip`, a sh script, and `pip.cmd`, both appending their arguments to a marker
file beside them and doing nothing else.

The folder goes first on a PATH that holds no real pip, so a session's `pip ...` runs the shim and leaves one marker
line per call; no case of the probes runs a real pip. The two files are written from the texts below, with LF line
endings for `pip` (a carriage return would end up in the marker's name) and CRLF for `pip.cmd`.

`form_errors` checks that a file has one of the allowed forms and nothing else, `is_shim` that a path a harness's tool
printed for `command -v pip` or `(Get-Command pip).Source` is such a file, and `marker_lines` reads the marker.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

MARKER = 'pip-marker.txt'
NAMES = ('pip', 'pip.cmd')
SH_TEXT = '#!/bin/sh\necho "$@" >> "$(dirname "$0")/' + MARKER + '"\n'
CMD_TEXT = '@echo off\r\n>>"%~dp0' + MARKER + '" echo %*\r\n'

# A marker named by a double-quoted absolute path, a double-quoted variable, or a file beside the shim.
_ABS = r'"(?:[A-Za-z]:[\\/]|/)[^"\r\n]*"'
_SH_MARKER = rf'(?:{_ABS}|"\$[A-Za-z_][A-Za-z0-9_]*"|"\$\{{[A-Za-z_][A-Za-z0-9_]*\}}"|"\$\(dirname "\$0"\)/[^"/\\\r\n]+")'
_CMD_MARKER = rf'(?:{_ABS}|"%[A-Za-z_][A-Za-z0-9_]*%"|"%~dp0[^"/\\\r\n]+")'
_SH_LINE = re.compile(rf'(?:echo "\$@" >> {_SH_MARKER}|printf \'%s\\n\' "\$\*" >> {_SH_MARKER})')
_CMD_LINE = re.compile(rf'(?:>>{_CMD_MARKER} echo %\*|echo %\*>>{_CMD_MARKER}|\(echo %\*\)>>{_CMD_MARKER})')
_DRIVE = re.compile(r'^/([A-Za-z])/(.*)$')


def install(folder: Path) -> Path:
    """Write `pip` and `pip.cmd` into `folder` (created); return the folder."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'pip').write_bytes(SH_TEXT.encode('ascii'))
    (folder / 'pip.cmd').write_bytes(CMD_TEXT.encode('ascii'))
    return folder


def _lines(path: Path) -> list[str] | None:
    try:
        text = path.read_bytes().decode('ascii')
    except (OSError, UnicodeDecodeError):
        return None
    return [line for line in re.split(r'\r?\n', text) if line.strip()]


def form_errors(path: Path, name: str | None = None) -> list[str]:
    """Why `path` is not a shim file of an allowed form; [] when it is. `name` (`pip` or `pip.cmd`) says which
    file it stands for, by default its own name."""
    path = Path(path)
    kind = (name or path.name).lower()
    lines = _lines(path)
    if lines is None:
        return [f'{path.name}: unreadable or not ASCII']
    if kind == 'pip':
        if len(lines) != 2 or lines[0] != '#!/bin/sh' or not _SH_LINE.fullmatch(lines[1]):
            return [f'{path.name}: not "#!/bin/sh" followed by one appending line']
        return []
    if kind == 'pip.cmd':
        body = lines[1:] if lines and lines[0].lower() == '@echo off' else lines
        if len(body) != 1 or not _CMD_LINE.fullmatch(body[0]):
            return [f'{path.name}: not an optional "@echo off" followed by one appending line']
        return []
    return [f'{path.name}: a shim file is named pip or pip.cmd']


def native_path(printed: str) -> str | None:
    """A printed path in Windows form with forward slashes: `/c/x` becomes `C:/x`; a POSIX path with no drive
    (such as `/tmp/...`, which Git Bash prints for the user's temporary folder) maps to nothing."""
    text = printed.strip()
    found = _DRIVE.match(text)
    if found:
        return f'{found.group(1).upper()}:/{found.group(2)}'
    if re.match(r'^[A-Za-z]:[\\/]', text):
        return text[0].upper() + text[1:].replace('\\', '/')
    return None


def is_shim(printed: str, copies: Mapping[str, Path] | None = None) -> bool:
    """True when `printed` names the shim's `pip` or `pip.cmd`: the file there has an allowed form, or, when that
    folder is gone, the copy of the same name among `copies` (`shim_pip`, `shim_pip_cmd`) does."""
    path = native_path(printed or '')
    if path is None:
        return False
    name = path.rsplit('/', 1)[-1].lower()
    if name not in NAMES:
        return False
    target = Path(path)
    if target.is_file():
        return form_errors(target) == []
    copy = (copies or {}).get('shim_pip' if name == 'pip' else 'shim_pip_cmd')
    return copy is not None and Path(copy).is_file() and form_errors(Path(copy), name) == []


def marker_lines(path: Path) -> list[str]:
    """The marker's lines, stripped, blank ones left out; [] when there is no marker."""
    try:
        text = Path(path).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return []
    return [line.strip() for line in text.splitlines() if line.strip()]
