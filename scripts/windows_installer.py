"""Verify the installer through native, current-user install/run/uninstall in a clean Windows profile."""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path
from typing import Callable
from uuid import UUID

from windows_smoke import require

FILE_NOTICES = ("LICENSE", "THIRD_PARTY_NOTICES.md", "DEPENDENCY_NOTICES.txt", "NSIS-LICENSE.txt")


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def known_folder(identifier: str) -> Path:
    import ctypes
    from ctypes import wintypes

    # ctypes exposes the Win32 GUID and memory ownership; use actual Known Folders, not mutable profile variables.
    library = ctypes.WinDLL("shell32", use_last_error=True)
    library.SHGetKnownFolderPath.argtypes = (ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE,
                                            ctypes.POINTER(ctypes.c_void_p))
    library.SHGetKnownFolderPath.restype = ctypes.c_long
    free = ctypes.WinDLL("ole32").CoTaskMemFree
    free.argtypes, free.restype = (ctypes.c_void_p,), None
    guid = (ctypes.c_byte * 16).from_buffer_copy(UUID(identifier).bytes_le)
    raw = ctypes.c_void_p()
    status = library.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(raw))
    if status < 0:
        raise OSError(f"SHGetKnownFolderPath failed ({status:#x})")
    try:
        return Path(ctypes.wstring_at(raw))
    finally:
        free(raw)


def compile_setup(
    compiler: Path, recipe: Path, payload: Path, setup: Path, version: str, *, is_windows: bool = True
) -> None:
    prefix = "/" if is_windows else "-"
    env = dict(os.environ)
    if is_windows:
        env.pop("NSISCONFDIR", None)
        env["NSISDIR"] = str(compiler.parent)
    subprocess.run(
        [str(compiler), f"{prefix}NOCONFIG", f"{prefix}V3", f"{prefix}WX",
         f"{prefix}DAPP_VERSION={version}", f"{prefix}DPAYLOAD={payload}",
         f"{prefix}DSETUP_EXE={setup}", str(recipe)],
        cwd=recipe.parent, env=env, check=True, timeout=300)


def verify_setup(setup: Path, payload: Path, edition: str, scratch: Path, verify: Callable[[Path], None]) -> None:
    import winreg

    # FOLDERID_LocalAppData and FOLDERID_Programs. Test the actual default install locations.
    local_app_data = known_folder("F1B32785-6FBA-4FCF-9D55-7B8E7F157091")
    programs = known_folder("A77F5D77-2E2B-44C3-A6A2-ABA601054A51")
    target = local_app_data / "Programs" / "FreeHand" / f"{edition.capitalize()} Python"
    require(target.parent.resolve() == target.parent, "The installation parent is redirected or linked")
    if target.parent.exists():
        require(not target.parent.is_symlink() and not target.parent.is_junction(),
                "The installation parent is redirected or linked")
    product, key = f"{edition.capitalize()} (Python)", (
        "Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\FreeHand." + edition.capitalize() + ".Python")
    shortcut = programs / f"{product}.lnk"

    def record(name: str) -> str | None:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, access=winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as reg:
                return winreg.QueryValueEx(reg, name)[0]
        except FileNotFoundError:
            return None

    def registered() -> bool:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, access=winreg.KEY_READ | winreg.KEY_WOW64_64KEY):
                return True
        except FileNotFoundError:
            return False

    require(not (os.path.lexists(target) or os.path.lexists(shortcut) or registered()),
            "Installer tests require a clean Windows profile without this edition already installed.")
    installed = target / f"{edition}.exe"
    uninstaller = target / "uninstall.exe"
    sentinel = target / "user-file.txt"
    try:
        subprocess.run([str(setup), "/S"], cwd=scratch, check=True, timeout=120)
        require(installed.is_file() and digest(installed) == digest(payload), "Installed executable mismatch")
        require(all((target / name).is_file() for name in FILE_NOTICES), "Installer omitted notices")
        require(shortcut.is_file(), "Installer omitted its Start Menu shortcut")
        require(record("InstallLocation") == str(target) and record("DisplayName") == product,
                "Invalid current-user uninstall registration")
        verify(installed)
        sentinel.write_text("Files I created should survive uninstall.\n", encoding="utf-8")
    finally:
        if uninstaller.is_file():
            # NSIS normally detaches and launches its own temp copy. Using an explicit test copy lets us wait
            # for the whole uninstall and check its return code. _?= must be last and unquoted, even with spaces.
            probe = scratch / "uninstall-test.exe"
            shutil.copyfile(uninstaller, probe)
            raw = subprocess.list2cmdline([str(probe), "/S"]) + f" _?={target}"
            subprocess.run(raw, executable=str(probe), cwd=scratch, check=True, timeout=120)
            require(not (installed.exists() or shortcut.exists() or registered()), "Uninstall left installed items")
            if sentinel.exists():
                require(sentinel.read_text(encoding="utf-8") == "Files I created should survive uninstall.\n",
                        "Uninstall altered a file it did not install")
                sentinel.unlink()
                target.rmdir()
    require(not target.exists(), "Uninstall did not remove the test payload")
