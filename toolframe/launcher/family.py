"""A child process that ends with everything it started: what a call runs, with no person in front to close what is
left.

On Windows the child is put in a job whose processes end when its last handle closes, which also happens when the
launcher itself is killed; it starts suspended, so nothing it starts is outside the job. Elsewhere it leads a group of its own,
ended by `end`, and what is left behind when the launcher is killed is not ended.
"""

from __future__ import annotations

import os
import signal
import subprocess

if os.name == 'nt':
    import ctypes
    from ctypes import wintypes

    _SUSPENDED, _KILL_ON_CLOSE, _EXTENDED = 0x4, 0x2000, 9

    class _Basic(ctypes.Structure):
        _fields_ = [('process_time', ctypes.c_int64), ('job_time', ctypes.c_int64), ('flags', wintypes.DWORD),
                    ('least_set', ctypes.c_size_t), ('most_set', ctypes.c_size_t), ('processes', wintypes.DWORD),
                    ('affinity', ctypes.c_size_t), ('priority', wintypes.DWORD), ('scheduling', wintypes.DWORD)]

    class _Limits(ctypes.Structure):
        _fields_ = [('basic', _Basic), ('io', ctypes.c_uint64 * 6), ('process_memory', ctypes.c_size_t),
                    ('job_memory', ctypes.c_size_t), ('peak_process', ctypes.c_size_t), ('peak_job', ctypes.c_size_t)]

    _kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    _kernel.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    _kernel.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    _kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    _kernel.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    _resume = ctypes.WinDLL('ntdll').NtResumeProcess
    _resume.argtypes = (wintypes.HANDLE,)


class Family:
    """`subprocess.Popen(argv, **more)` and all it starts; the process is `child`."""

    def __init__(self, argv: list[str], **more) -> None:
        self.job = None
        if os.name != 'nt':
            self.child = subprocess.Popen(argv, start_new_session=True, **more)
            return
        self.job = _kernel.CreateJobObjectW(None, None)
        limits = _Limits()
        limits.basic.flags = _KILL_ON_CLOSE
        if not self.job or not _kernel.SetInformationJobObject(self.job, _EXTENDED, ctypes.byref(limits),
                                                               ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        self.child = subprocess.Popen(argv, creationflags=_SUSPENDED, **more)
        handle = int(self.child._handle)
        if not _kernel.AssignProcessToJobObject(self.job, handle):
            error = ctypes.WinError(ctypes.get_last_error())
            self.child.kill()
            raise error
        _resume(handle)

    def end(self) -> None:
        """End whatever still runs of it; a second call does nothing."""
        if os.name != 'nt':
            try:
                os.killpg(self.child.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        elif self.job:
            _kernel.TerminateJobObject(self.job, 1)
            _kernel.CloseHandle(self.job)
            self.job = None
