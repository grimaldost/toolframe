"""Waiting on a process the test did not start (an entry, a runner, a descendant) until it has ended.

The tests prove a kill by state: the process has ended, and the work it would have done after its sleep never
happened. The wait here has a hang guard only: no verdict depends on how long it took, and a caller fails when the
guard expires.
"""

from __future__ import annotations

import os
import time

HANG_GUARD_S = 60.0
_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0
_ERROR_INVALID_PARAMETER = 87  # what OpenProcess answers for an id no process holds


def process_gone(pid: int, guard_s: float = HANG_GUARD_S) -> bool:
    """Wait until process `pid` has ended: True once it has, False when it still runs as the hang guard expires."""
    if os.name == 'nt':
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(_SYNCHRONIZE, False, pid)
        if not handle:
            error = ctypes.get_last_error()
            if error == _ERROR_INVALID_PARAMETER:
                return True
            raise OSError(error, f'cannot open process {pid} to wait on it')
        try:
            return kernel32.WaitForSingleObject(handle, int(guard_s * 1000)) == _WAIT_OBJECT_0
        finally:
            kernel32.CloseHandle(handle)
    deadline = time.monotonic() + guard_s
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
