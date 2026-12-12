"""Windows structured file-tool operations; preserve reparse boundaries and existing ACLs."""
from __future__ import annotations

import ctypes
from functools import lru_cache
import os
from pathlib import Path
import stat
from typing import Any


@lru_cache(maxsize=1)
def _native() -> Any:
    if os.name != "nt":
        raise OSError("Native Windows file primitives are unavailable.")
    api = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    h, d, b, p, s = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int32, ctypes.c_void_p, ctypes.c_wchar_p
    api.CreateFileW.argtypes = [s, d, d, p, d, d, h]
    api.CreateFileW.restype = h
    api.CloseHandle.argtypes, api.CloseHandle.restype = [h], b
    api.ReplaceFileW.argtypes = [s, s, s, d, p, p]
    api.ReplaceFileW.restype = b
    return api


def regular(info: os.stat_result) -> bool:
    return stat.S_ISREG(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400)


def open_existing(path: Path) -> int:
    """Allow deleting this pathname while locked, but do not follow a final reparse point."""
    import msvcrt

    api = _native()
    handle = api.CreateFileW(str(path.absolute()), 0xC0000000, 7, None, 3, 0x00200000, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
    except BaseException:
        api.CloseHandle(handle)
        raise


def replace_existing(staged: Path, path: Path) -> None:
    """Preserve the replaced file's ACL and metadata; do not ignore ACL merge errors."""
    if not _native().ReplaceFileW(str(path.absolute()), str(staged.absolute()), None, 0, None, None):
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
