"""The typed confirmation of a changed policy: the change is shown, and the person types a word at the terminal.

There is no flag or variable that skips it. A start whose standard input is not a terminal (a pipe, a file, the NUL
device, a session with no console) is refused, since no person can confirm there. On Windows a stream is a terminal
only when the console answers for it (`GetConsoleMode`); a character device such as NUL is not. In mintty, whose
streams are pipes, start the command under `winpty` or from PowerShell or Windows Terminal.
"""

from __future__ import annotations

import os
import sys

from toolframe.launcher.policy import Refused

WORD = 'record'


def _console(fd: int) -> bool:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    try:
        handle = msvcrt.get_osfhandle(fd)
    except OSError:
        return False
    mode = wintypes.DWORD()
    return bool(ctypes.windll.kernel32.GetConsoleMode(wintypes.HANDLE(handle), ctypes.byref(mode)))


def is_terminal(stream) -> bool:
    """Whether `stream` is a terminal a person types at. A stream without a file descriptor answers by `isatty`."""
    try:
        fd = stream.fileno()
    except (AttributeError, OSError, ValueError):
        isatty = getattr(stream, 'isatty', None)
        return bool(isatty and isatty())
    if os.name == 'nt':
        return _console(fd)
    return os.isatty(fd)


def at_terminal(diff: str, *, record: str = '', stdin=None, stdout=None) -> None:
    """Show `diff` and return once the person types the word; refuse otherwise, and without a terminal."""
    stdin = sys.stdin if stdin is None else stdin
    stdout = sys.stderr if stdout is None else stdout
    where = f' ({record})' if record else ''
    if stdin is None or not is_terminal(stdin):
        raise Refused(f'the policy file differs from its recorded hash{where}; a change is recorded only after a '
                      'confirmation typed at a terminal, and this start has no terminal (start it from PowerShell, '
                      'Windows Terminal or winpty)')
    stdout.write('launcher: the policy changed since it was recorded:\n')
    stdout.write(diff if diff.endswith('\n') else diff + '\n')
    stdout.write(f'launcher: type {WORD} to record this policy and start, anything else refuses: ')
    stdout.flush()
    answer = stdin.readline()
    if answer.strip() != WORD:
        raise Refused(f'the policy change was not confirmed{where}; nothing was recorded')
