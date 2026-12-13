"""Per-user Windows state validation and same-volume write-through moves.

This is not a sandbox. Refuse an insecure state directory rather than falling
back to POSIX mode bits (which cannot validate Windows access control).
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from functools import lru_cache
import os
from pathlib import Path
import stat
import sys
import time
import uuid


class PrivateStateError(PermissionError):
    """Private state could not be established; do not read or replace it."""


def _win() -> None:
    if os.name != "nt":
        raise RuntimeError("The Windows state adapter requires Windows.")
    if sys.version_info < (3, 13):
        raise PrivateStateError("Private Windows state requires Python 3.13 or newer.")


def _function(dll, name, result, *args):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = args
    return function


_P = ctypes.c_void_p
_D = wintypes.DWORD
_H = wintypes.HANDLE
_U = wintypes.UINT
_B = wintypes.BOOL
_WR = wintypes.LPCWSTR
_PP = ctypes.POINTER(_P)
_PD = ctypes.POINTER(_D)
_INVALID_HANDLE = ctypes.c_void_p(-1).value


class _AclSize(ctypes.Structure):
    _fields_ = [("aces", _D), ("used", _D), ("free", _D)]


class _AceHeader(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ubyte), ("flags", ctypes.c_ubyte), ("size", ctypes.c_ushort)]


class _OpenedFileInfo(ctypes.Structure):
    # BY_HANDLE_FILE_INFORMATION consists of 13 DWORDs (including the three FILETIMEs).
    _fields_ = [(name, ctypes.c_uint32) for name in (
        "attributes", "created_low", "created_high", "access_low", "access_high",
        "write_low", "write_high", "volume_serial", "size_high", "size_low",
        "links", "index_high", "index_low",
    )]


class _Api:
    def __init__(self):
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        shell = ctypes.WinDLL("shell32", use_last_error=True)
        ole = ctypes.WinDLL("ole32", use_last_error=True)
        self.folder = _function(shell, "SHGetKnownFolderPath", ctypes.c_long, _P, _D, _H, _PP)
        self.free_com = _function(ole, "CoTaskMemFree", None, _P)
        self.process = _function(kernel, "GetCurrentProcess", _H)
        self.close = _function(kernel, "CloseHandle", _B, _H)
        self.free = _function(kernel, "LocalFree", _P, _P)
        self.token = _function(advapi, "OpenProcessToken", _B, _H, _D, ctypes.POINTER(_H))
        self.token_info = _function(advapi, "GetTokenInformation", _B, _H, ctypes.c_int, _P, _D, _PD)
        self.valid_sid = _function(advapi, "IsValidSid", _B, _P)
        self.sid_size = _function(advapi, "GetLengthSid", _D, _P)
        self.open = _function(kernel, "CreateFileW", _H, _WR, _D, _D, _P, _D, _D, _H)
        self.file_type = _function(kernel, "GetFileType", _D, _H)
        self.file_info = _function(kernel, "GetFileInformationByHandle", _B, _H,
                                   ctypes.POINTER(_OpenedFileInfo))
        self.security = _function(advapi, "GetSecurityInfo", _D, _H, ctypes.c_int, _D, _PP, _PP, _PP, _PP, _PP)
        self.acl = _function(advapi, "GetAclInformation", _B, _P, _P, _D, ctypes.c_int)
        self.ace = _function(advapi, "GetAce", _B, _P, _D, _PP)
        self.drive_type = _function(kernel, "GetDriveTypeW", _U, _WR)
        self.volume = _function(kernel, "GetVolumeInformationW", _B, _WR, wintypes.LPWSTR, _D, _PD, _PD, _PD,
                                wintypes.LPWSTR, _D)
        self.move = _function(kernel, "MoveFileExW", _B, _WR, _WR, _D)


@lru_cache(maxsize=1)
def _api() -> _Api:
    _win()
    return _Api()


def _sid(pointer: int | None) -> bytes:
    api = _api()
    if not pointer or not api.valid_sid(pointer):
        raise PrivateStateError("Could not verify a Windows security identifier.")
    return ctypes.string_at(pointer, api.sid_size(pointer))


def _known_sid(authority: int, *subauthorities: int) -> bytes:
    # SID authority is big-endian, its subauthorities little-endian.
    return bytes((1, len(subauthorities))) + authority.to_bytes(6, "big") + b"".join(
        value.to_bytes(4, "little") for value in subauthorities
    )


_SYSTEM_SID = _known_sid(5, 18)
_ADMINISTRATORS_SID = _known_sid(5, 32, 544)
_OWNER_RIGHTS_SID = _known_sid(3, 4)


def _allowed_owner(owner: bytes, user: bytes, *, anchor: bool) -> bool:
    # Only the OS-resolved Known Folder is shared infrastructure. Every app
    # directory and state file, even one in a private tree, still needs the
    # actual user's SID, not an elevated token's default owner group.
    return owner == user or (anchor and owner in {_SYSTEM_SID, _ADMINISTRATORS_SID})


@lru_cache(maxsize=1)
def _user_sid() -> bytes:
    api = _api()
    token = _H()
    if not api.token(api.process(), 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = _D()
        succeeded = api.token_info(token, 1, None, 0, ctypes.byref(size))  # TokenUser
        if succeeded or ctypes.get_last_error() != 122 or not 1 <= size.value <= 4096:
            raise PrivateStateError("Could not determine the current Windows user.")
        storage = ctypes.create_string_buffer(size.value)
        if not api.token_info(token, 1, storage, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        # TOKEN_USER starts with SID_AND_ATTRIBUTES, which starts with PSID.
        return _sid(ctypes.cast(storage, _PP).contents.value)
    finally:
        api.close(token)


def _check_handle(handle: int, *, anchor: bool = False) -> None:
    api = _api()
    owner, dacl, descriptor = _P(), _P(), _P()
    result = api.security(handle, 1, 0x5, ctypes.byref(owner), None, ctypes.byref(dacl), None,
                          ctypes.byref(descriptor))  # SE_FILE_OBJECT; owner + DACL
    if result:
        raise ctypes.WinError(result)
    try:
        user = _user_sid()
        if not dacl:
            raise PrivateStateError("The Windows state path has no verifiable access rules.")
        if not _allowed_owner(_sid(owner.value), user, anchor=anchor):
            if anchor:
                raise PrivateStateError("Windows LocalAppData has an unexpected owner.")
            raise PrivateStateError("The Windows state path is not private to the current user.")
        trusted = {user, _SYSTEM_SID, _ADMINISTRATORS_SID, _OWNER_RIGHTS_SID}
        size = _AclSize()
        if not api.acl(dacl, ctypes.byref(size), ctypes.sizeof(size), 2) or not 1 <= size.aces <= 1024:
            raise PrivateStateError("Could not verify Windows state access rules.")
        for index in range(size.aces):
            entry = _P()
            if not api.ace(dacl, index, ctypes.byref(entry)) or not entry.value:
                raise PrivateStateError("Could not read Windows state access rules.")
            header = _AceHeader.from_address(entry.value)
            if header.type == 1:             # deny ACE never grants access
                continue
            if header.type != 0 or header.size < 16:  # no unreviewed conditional/object/opaque grants
                raise PrivateStateError("Unsupported Windows state access rule.")
            mask = _D.from_address(entry.value + 4).value
            sid = _sid(entry.value + 8)
            # Known Folder may allow traverse/read; never allow others to
            # replace the app's private directory, add entries, or edit ACLs.
            if sid not in trusted and (not anchor or mask & ~0x001200A9):
                raise PrivateStateError("Windows state would be accessible to another account. No files were written.")
    finally:
        if descriptor:
            api.free(descriptor)


def _kind(path: Path, *, directory: bool) -> None:
    info = path.lstat()
    right_kind = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if (not right_kind or info.st_file_attributes & 0x400 or (not directory and info.st_nlink != 1)):
        raise PrivateStateError("Windows state must be on ordinary local files, not links or junctions.")


def _check_opened_kind(handle: int, *, directory: bool) -> None:
    api = _api()
    info = _OpenedFileInfo()
    if api.file_type(handle) != 1:  # FILE_TYPE_DISK; never a pipe or device
        raise PrivateStateError("Windows state must be on ordinary local files, not links or junctions.")
    if not api.file_info(handle, ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    if (info.attributes & 0x400 or bool(info.attributes & 0x10) != directory
            or (not directory and info.links != 1)):
        raise PrivateStateError("Windows state must be on ordinary local files, not links or junctions.")


def _check_path(path: Path, *, directory: bool, anchor: bool = False) -> None:
    api = _api()
    _kind(path, directory=directory)
    # READ_CONTROL | FILE_READ_ATTRIBUTES, share R/W/delete, OPEN_EXISTING,
    # open reparse points themselves and allow opening directory handles.
    handle = api.open(str(path), 0x00020080, 7, None, 3, 0x02200000, None)
    if handle == _INVALID_HANDLE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        _check_opened_kind(handle, directory=directory)
        _check_handle(handle, anchor=anchor)
    finally:
        api.close(handle)


@lru_cache(maxsize=1)
def windows_local_app_data() -> Path:
    """Get the system-resolved user's local application data, not an env alias."""
    api = _api()
    local_data = ctypes.create_string_buffer(uuid.UUID("f1b32785-6fba-4fcf-9d55-7b8e7f157091").bytes_le)
    name = _P()
    if api.folder(local_data, 0, None, ctypes.byref(name)) or not name:
        raise PrivateStateError("Could not locate the current user's Windows local application data.")
    try:
        path = Path(ctypes.wstring_at(name))
    finally:
        api.free_com(name)
    if not path.is_absolute() or path.drive.startswith("\\\\"):
        raise PrivateStateError("Windows state needs a local user data directory.")
    fs_name = ctypes.create_unicode_buffer(32)
    if api.drive_type(path.anchor) != 3 or not api.volume(path.anchor, None, 0, None, None, None, fs_name, len(fs_name)):
        raise PrivateStateError("Windows state requires a fixed local NTFS volume.")
    if fs_name.value.upper() != "NTFS":
        raise PrivateStateError("Windows state requires a fixed local NTFS volume.")
    for ancestor in reversed(path.parents):
        _kind(ancestor, directory=True)
    _check_path(path, directory=True, anchor=True)
    return path


def _beneath(path: Path) -> tuple[Path, tuple[str, ...]]:
    base = windows_local_app_data()
    _check_path(base, directory=True, anchor=True)
    try:
        parts = path.relative_to(base).parts
    except ValueError:
        raise PrivateStateError("Choose a private state directory inside this user's Windows LocalAppData.") from None
    if not parts or any(part in (".", "..") or os.path.isreserved(part) for part in parts):
        raise PrivateStateError("Invalid Windows state directory.")
    return base, parts


def _directory(path: Path, *, create: bool) -> Path:
    base, parts = _beneath(path)
    for part in parts:
        base /= part
        if create:
            base.mkdir(mode=0o700, exist_ok=True)
        _check_path(base, directory=True)
    return base


def create_private_directory(path: Path) -> Path:
    return _directory(path, create=True)


def windows_home(edition: str, override: str | None = None) -> Path:
    """Return one edition's private home; never fall back to a public folder."""
    if edition not in ("freehand", "darkmode", "lightweight"):
        raise ValueError("Invalid FreeHand edition.")
    path = (Path(override).expanduser() if override else windows_local_app_data() / "FreeHand" / edition)
    return _directory(path, create=True)


def windows_lock_root() -> Path:
    """Provide one per-user workspace lock location, shared by both editions."""
    return _directory(windows_local_app_data() / "FreeHand" / "workspace-locks", create=True)


def require_private(path: Path, *, directory: bool) -> None:
    """Verify every component below the trusted Windows per-user Known Folder."""
    _win()
    if directory:
        _directory(path, create=False)
    else:
        _directory(path.parent, create=False)
        _check_path(path, directory=False)


def require_private_open(path: Path, descriptor: int) -> None:
    """Also check the already-open handle, not merely a filename reopened later."""
    import msvcrt
    require_private(path, directory=False)
    handle = msvcrt.get_osfhandle(descriptor)
    _check_opened_kind(handle, directory=False)
    _check_handle(handle)


def open_state_fd(path: Path, purpose: str) -> int:
    """Open and verify a local state file before returning a descriptor to read or write.

    Never truncates or follows a final reparse point. The caller owns the returned descriptor.
    """
    import msvcrt

    require_private(path.parent, directory=True)
    if os.path.isreserved(path.name):
        raise PrivateStateError("Invalid Windows state filename.")
    # access, creation disposition, CRT flags. Append uses FILE_APPEND_DATA
    # without FILE_WRITE_DATA, so the kernel appends even with other writers.
    access, creation, flags = {
        "read": (0x80000000, 3, os.O_RDONLY),          # OPEN_EXISTING
        "append": (0x00000004 | 0x00100000, 4, os.O_WRONLY),  # OPEN_ALWAYS
        "lock": (0xC0000000, 4, os.O_RDWR),           # OPEN_ALWAYS
        "create": (0x40000000, 1, os.O_WRONLY),        # CREATE_NEW
    }[purpose]
    api = _api()
    # READ_CONTROL | FILE_READ_ATTRIBUTES, normal local file, open reparse point itself.
    handle = api.open(str(path), access | 0x00020080, 7, None, creation, 0x00200080, None)
    if handle in (None, _INVALID_HANDLE):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        _check_opened_kind(handle, directory=False)
        _check_handle(handle)
        return msvcrt.open_osfhandle(handle, flags | os.O_BINARY)
    except BaseException:
        api.close(handle)
        raise


def append_state_text(path: Path, text: str) -> None:
    """Append one complete UTF-8 record to an already verified local file handle."""
    raw = text.encode("utf-8")
    fd = open_state_fd(path, "append")
    try:
        # FILE_APPEND_DATA appends at the kernel; never seek or truncate.
        if os.write(fd, raw) != len(raw):
            raise OSError("Could not append a complete Windows state record.")
    finally:
        os.close(fd)


def durable_replace(source: Path, target: Path, *, replace: bool = True) -> None:
    """Same-folder write-through rename. Does not copy or fall back across volumes."""
    _win()
    if source.parent != target.parent:
        raise PrivateStateError("Windows state moves must stay in the same private directory.")
    require_private(source, directory=False)
    try:
        require_private(target, directory=False)
    except FileNotFoundError:
        pass
    flags = 0x8 | (0x1 if replace else 0)    # MOVEFILE_WRITE_THROUGH | MOVEFILE_REPLACE_EXISTING
    deadline = time.monotonic() + 0.3
    while not _api().move(str(source), str(target), flags):
        error = ctypes.get_last_error()
        if error not in (32, 33) or time.monotonic() >= deadline:
            raise ctypes.WinError(error)
        time.sleep(0.03)


def durable_unlink(path: Path, *, missing_ok: bool = False) -> None:
    """Remove a transaction name by writing through a move to an inert tombstone."""
    tomb = path.with_name(f".state-removed-{uuid.uuid4().hex}")
    try:
        durable_replace(path, tomb, replace=False)
    except FileNotFoundError:
        if missing_ok:
            return
        raise
    # The committed name is already removed. Delayed cleanup is not a
    # rollback, and a tombstone contains only bytes from the same private tree.
    try:
        tomb.unlink()
    except OSError:
        pass
