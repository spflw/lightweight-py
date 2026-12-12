"""Whole-operation file coordination on POSIX and Windows (stdlib only).

Win32 has byte-range locks rather than flock. Reserve one byte well beyond EOF
so a workspace lease can share a lock while updating its short owner marker.
All processes must use this protocol; locking does not sandbox a process.
"""
from __future__ import annotations

import errno
import os
from typing import Any

if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    import msvcrt

    LOCK_SH, LOCK_EX, LOCK_NB, LOCK_UN = 1, 2, 4, 8
    _FAIL_IMMEDIATELY = 0x1
    _EXCLUSIVE = 0x2
    _LOCK_VIOLATION = 33

    class _Overlapped(ctypes.Structure):
        _fields_ = [
            ("internal", ctypes.c_size_t),
            ("internal_high", ctypes.c_size_t),
            ("offset", wintypes.DWORD),
            ("offset_high", wintypes.DWORD),
            ("event", wintypes.HANDLE),
        ]

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _lock = _kernel.LockFileEx
    _lock.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                      ctypes.POINTER(_Overlapped)]
    _lock.restype = wintypes.BOOL
    _unlock = _kernel.UnlockFileEx
    _unlock.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                        ctypes.POINTER(_Overlapped)]
    _unlock.restype = wintypes.BOOL

    def flock(file: Any, operation: int) -> None:
        """Same modes as POSIX flock; release before taking another mode."""
        descriptor = file if isinstance(file, int) else file.fileno()
        handle = msvcrt.get_osfhandle(descriptor)
        offset = _Overlapped(offset_high=256)  # 2**40; locking beyond EOF does not extend the file
        if operation == LOCK_UN:
            if not _unlock(handle, 0, 1, 0, ctypes.byref(offset)):
                raise ctypes.WinError(ctypes.get_last_error())
            return
        mode = operation & ~LOCK_NB
        if mode not in (LOCK_SH, LOCK_EX):
            raise ValueError("Invalid file lock mode")
        flags = (_EXCLUSIVE if mode == LOCK_EX else 0) | (_FAIL_IMMEDIATELY if operation & LOCK_NB else 0)
        if not _lock(handle, flags, 0, 1, 0, ctypes.byref(offset)):
            error = ctypes.get_last_error()
            if error == _LOCK_VIOLATION and operation & LOCK_NB:
                raise BlockingIOError(errno.EAGAIN, "File lock is busy")
            raise ctypes.WinError(error)

else:
    import fcntl as _posix

    LOCK_SH, LOCK_EX, LOCK_NB, LOCK_UN = _posix.LOCK_SH, _posix.LOCK_EX, _posix.LOCK_NB, _posix.LOCK_UN

    def flock(file: Any, operation: int) -> None:
        _posix.flock(file, operation)
