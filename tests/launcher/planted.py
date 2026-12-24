"""Planted programs: stand-ins for git, uv, rg, bash and opencode that only write a marker beside themselves when run
(`<file>.ran`, holding the arguments), never anything else.

Each name is planted as a command file (`.cmd` and `.bat`) and, when the .NET Framework's C# compiler that Windows
ships is present, as an executable (`.exe`) compiled from the few lines below: Windows' own program search appends
`.exe` only, while a PATHEXT search finds the command files. Without the compiler the executables are left out and
the tests that need them skip.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

CSC = Path(os.environ.get('SYSTEMROOT', r'C:\Windows')) / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' / 'csc.exe'
NAMES = ('git', 'uv', 'rg', 'bash')
SOURCE = """using System.IO;
using System.Reflection;
class Marker {
    static int Main(string[] args) {
        File.WriteAllText(Assembly.GetEntryAssembly().Location + ".ran", string.Join(" ", args));
        return 0;
    }
}
"""
COMMAND = '@echo off\r\necho %* > "%~f0.ran"\r\nexit /b 0\r\n'


def compile_marker(folder: Path) -> Path | None:
    """The marker executable compiled into `folder`, or None when the compiler is absent or fails."""
    if not CSC.is_file():
        return None
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / 'marker.cs'
    source.write_text(SOURCE, encoding='utf-8')
    out = folder / 'marker.exe'
    done = subprocess.run([str(CSC), '/nologo', f'/out:{out}', str(source)], capture_output=True, text=True,
                          timeout=120, stdin=subprocess.DEVNULL, check=False)
    return out if done.returncode == 0 and out.is_file() else None


@pytest.fixture(scope='session')
def marker_exe(tmp_path_factory) -> Path:
    found = compile_marker(tmp_path_factory.mktemp('marker'))
    if found is None:
        pytest.skip('the .NET Framework C# compiler is absent, so no planted executable can be built')
    return found


def plant(folder: Path, exe: Path | None, names=NAMES) -> list[Path]:
    """Plant each of `names` in `folder` as `.cmd`, `.bat` and, with `exe`, `.exe`; the files planted."""
    folder.mkdir(parents=True, exist_ok=True)
    planted = []
    for name in names:
        for ext in ('.cmd', '.bat'):
            path = folder / f'{name}{ext}'
            path.write_text(COMMAND, encoding='ascii', newline='')
            planted.append(path)
        if exe is not None:
            path = folder / f'{name}.exe'
            shutil.copyfile(exe, path)
            planted.append(path)
    return planted


def ran(*folders: Path) -> list[str]:
    """The planted programs that ran: the file names of every marker under `folders`, sorted."""
    return sorted(p.name[:-len('.ran')] for folder in folders for p in Path(folder).rglob('*.ran'))
