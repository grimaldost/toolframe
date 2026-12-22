"""Path canonicalisation for the protected folders: one canonical form for every spelling of a local path, and a
name for each form that cannot be judged locally.

`canonical(path, *, cwd, drives=None, allowed_roots=(), provider_resolved=False)` answers
`{"path": <canonical path or None>, "refused": <reason or None>}`:

- the forms judged from the text alone, before any filesystem call, so that no host is looked up on the network:
  a UNC path (`\\\\server\\share`, `//server/share`, `\\\\?\\UNC\\`), a volume or object path (`\\\\?\\Volume{`,
  `\\\\?\\GLOBALROOT`, any other `\\\\?\\` form that does not name a drive), a device path (`\\\\.\\`) and an NT
  object path (`\\??\\`), with either slash, are refused; `\\\\?\\X:\\` is stripped to its drive path;
- a `file:` URL is read as the path it names (a host other than `localhost` makes it a UNC path); any other
  `scheme://` URL is no path: `{"path": None, "refused": None}`;
- where PowerShell resolves the token through its providers (`provider_resolved`, which the caller sets for a
  cmdlet's path argument, a redirection target, a `cd`, `Set-Location` or `pushd` operand, the operand of `&` or `.`
  and program position): a provider prefix (`FileSystem::`) is refused, and a drive name of two or more characters
  followed by `:` (and not `//`) is resolved through `drives` (the drives a `New-PSDrive` in the same call creates,
  by name without the colon, with their roots; `Temp` resolves through the `TEMP` this process inherited when
  `drives` does not name it) and passes only when the resolved path lies inside one of `allowed_roots`; a drive
  that resolves nowhere is refused. A one-letter drive named in `drives` is resolved through its root. Elsewhere such
  a token is an ordinary relative name;
- an MSYS path (`/c/...`) reads as its drive path (`C:/...`);
- the local path is then made absolute against `cwd` by Windows rules, `..` normalised, the deepest existing
  ancestor resolved by `os.path.realpath` (which follows junctions and links and expands 8.3 names), the rest
  appended, and case folded with backslashes (`os.path.normcase`).

`file_tool_readings(text)` gives the readings a file tool's path is judged in. `inside(path, folder)` says whether
a canonical path is the canonical folder or lies under it: `data-other` is not inside `data`.

Standard library only; imported by the runner's modules as a sibling module.
"""

from __future__ import annotations

import ntpath
import os
import re
from urllib.parse import unquote, urlsplit

URL = re.compile(r'^[A-Za-z][A-Za-z0-9+.-]+://')
FILE_URL = re.compile(r'^file:', re.IGNORECASE)
MSYS = re.compile(r'^/([A-Za-z])(?=/|$)')
DRIVE_LETTER = re.compile(r'^[A-Za-z]:')
# A PowerShell drive: a name of two or more characters, then `:`, not followed by `//`.
PS_DRIVE = re.compile(r'^([^:\\/]{2,}):(?!//)(.*)$', re.DOTALL)
ONE_LETTER_DRIVE = re.compile(r'^([A-Za-z]):(.*)$', re.DOTALL)
UNREADABLE = 'a value that is no readable path'


def _answer(path: str | None = None, refused: str | None = None) -> dict:
    return {'path': path, 'refused': refused}


def text_form(text: str) -> tuple[str | None, str | None]:
    """The UNC and device forms, from the text alone: (the text to go on with, or None; the refusal, or None)."""
    slashed = text.replace('/', '\\')
    if slashed.startswith('\\\\?\\'):
        rest = slashed[4:]
        if re.match(r'^[A-Za-z]:(\\|$)', rest):
            return rest if len(rest) > 2 else rest + '\\', None
        upper = rest.upper()
        if upper.startswith('UNC\\'):
            return None, 'a UNC path (\\\\?\\UNC\\)'
        if upper.startswith('VOLUME{'):
            return None, 'a Volume path (\\\\?\\Volume{)'
        if upper.startswith('GLOBALROOT'):
            return None, 'a GLOBALROOT path (\\\\?\\GLOBALROOT)'
        return None, 'a \\\\?\\ path that names no drive'
    if slashed.startswith('\\\\.\\'):
        rest = slashed[4:]
        if re.match(r'^[A-Za-z]:(\\|$)', rest):
            return rest if len(rest) > 2 else rest + '\\', None
        return None, 'a device path (\\\\.\\)'
    if slashed.startswith('\\??\\'):
        return None, 'an NT object path (\\??\\)'
    if slashed.startswith('\\\\'):
        return None, 'a UNC path (\\\\server\\share)'
    return text, None


def from_file_url(text: str) -> str:
    """The path a `file:` URL names: a local path, or a UNC path for a host other than `localhost`."""
    parts = urlsplit(text)
    path = unquote(parts.path)
    host = parts.netloc
    if host and host.lower() != 'localhost':
        return '\\\\' + host + path.replace('/', '\\')
    if re.match(r'^/[A-Za-z]:', path):
        path = path[1:]
    return path


def _join(cwd: str, text: str) -> str:
    """`text` made absolute against `cwd` by Windows rules, `..` normalised."""
    if DRIVE_LETTER.match(text):
        drive, rest = text[:2], text[2:]
        if not rest.startswith(('\\', '/')):
            # A drive-relative path: against `cwd` on the same drive, else from that drive's root.
            same = ntpath.splitdrive(cwd)[0].lower() == drive.lower()
            text = ntpath.join(cwd, rest) if same else drive + '\\' + rest
        return ntpath.normpath(text)
    if text.startswith(('\\', '/')):
        return ntpath.normpath(ntpath.splitdrive(cwd)[0] + text)
    return ntpath.normpath(ntpath.join(cwd, text))


def _local(text: str, cwd: str) -> str:
    """The canonical form of a local path: absolute, normalised, the deepest existing ancestor resolved, case
    folded."""
    full = _join(cwd, text)
    head, tail = full, []
    # `lexists`, not `exists`: a dangling link is the deepest existing ancestor, and `realpath` follows it.
    while not os.path.lexists(head):
        parent, name = ntpath.split(head)
        if parent == head or not name:
            break
        tail.append(name)
        head = parent
    real = os.path.realpath(head)
    if real.startswith('\\\\?\\') and re.match(r'^[A-Za-z]:', real[4:]):
        real = real[4:]
    return os.path.normcase(ntpath.join(real, *reversed(tail)) if tail else real)


def _lookup(drives: dict | None, name: str) -> str | None:
    for key, root in (drives or {}).items():
        if isinstance(key, str) and key.lower() == name.lower() and isinstance(root, str) and root:
            return root
    if name.lower() == 'temp':
        value = os.environ.get('TEMP')
        return value if value else None
    return None


def file_tool_readings(text: str) -> list[str]:
    """The readings of a file tool's path: the path itself and, for the MSYS form (`/c/x`), the folder opencode's
    file tools write, `\\c\\x` at the root of the agent folder's drive, since Node does not read the MSYS form."""
    if MSYS.match(text):
        return [text, text.replace('/', '\\')]
    return [text]


def inside(path: str, folder: str) -> bool:
    """Whether the canonical `path` is the canonical `folder` or lies under it."""
    if path == folder:
        return True
    base = folder if folder.endswith('\\') else folder + '\\'
    return path.startswith(base)


def canonical(path: object, *, cwd: str, drives: dict | None = None, allowed_roots=(),
              provider_resolved: bool = False) -> dict:
    """`{"path": <canonical path or None>, "refused": <reason or None>}` for one path argument."""
    if not isinstance(path, str) or not path or '\0' in path:
        return _answer(refused=UNREADABLE)
    try:
        text = path
        if FILE_URL.match(text):
            text = from_file_url(text)
        elif URL.match(text):
            return _answer()
        text, refused = text_form(text)
        if refused:
            return _answer(refused=refused)
        if provider_resolved:
            if '::' in text:
                return _answer(refused=f'a provider-qualified path ({text.split("::", 1)[0]}::)')
            drive = PS_DRIVE.match(text)
            if drive:
                name, rest = drive.group(1), drive.group(2)
                root = _lookup(drives, name)
                if root is None:
                    return _answer(refused=f'a PowerShell drive ({name}:) that resolves to no folder')
                resolved = _local(ntpath.join(root, rest.lstrip('\\/')), cwd)
                roots = [_local(r, cwd) for r in allowed_roots or () if isinstance(r, str) and r]
                if not any(inside(resolved, r) for r in roots):
                    return _answer(refused=f'a PowerShell drive ({name}:) outside every allowed root')
                return _answer(resolved)
            letter = ONE_LETTER_DRIVE.match(text)
            if letter and _lookup(drives, letter.group(1)) and not text.startswith(('\\', '/')):
                text = ntpath.join(_lookup(drives, letter.group(1)), letter.group(2).lstrip('\\/'))
        msys = MSYS.match(text)
        if msys:
            text = msys.group(1).upper() + ':/' + text[msys.end():].lstrip('/')
        return _answer(_local(text, cwd))
    except (OSError, ValueError):
        return _answer(refused=UNREADABLE)
