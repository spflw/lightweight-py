"""Drive the built CLI through a real native Windows pseudoconsole (no browser or live credentials)."""
from __future__ import annotations

import contextlib
import ctypes
import os
import re
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Callable

from windows_smoke import SmokeStage

from freehand.runtime import win_job


# Allow styling and one-cell horizontal spacing without joining lines or
# concatenating unrelated screen positions.
_SGR = re.compile(rb"\x1b\[[0-?]*[ -/]*m")
_CURSOR_SPACE = re.compile(rb"\x1b\[(?:1)?C")
_CONTROL = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_HANDSHAKE = b"freehand-conpty-native-stdio"
_NATIVE_READY = "freehand-conpty-native-probe-ready"
_NATIVE_REOPENED = 144  # a real attached console round trip passed via CONIN$/CONOUT$
_NATIVE_FAILURES = {code: SmokeStage(code) for code in (*range(120, 136), 146)}
_SOURCE_FAILURES = {
    113: SmokeStage.CONPTY_STDIO,
    114: SmokeStage.CONPTY_ATTACH,
    115: SmokeStage.CONPTY_WIN32_STDIN,
    116: SmokeStage.CONPTY_WIN32_STDOUT,
    117: SmokeStage.CONPTY_CRT_STDIN,
    118: SmokeStage.CONPTY_CRT_STDOUT,
    119: SmokeStage.CONPTY_BASE_RUNTIME,
    140: SmokeStage.CONPTY_PYTHON_STDIN_NULL,
    141: SmokeStage.CONPTY_PYTHON_STDIN_INVALID,
    142: SmokeStage.CONPTY_PYTHON_STDIN_PIPE,
    143: SmokeStage.CONPTY_PYTHON_STDIN_DENIED,
    **{code: SmokeStage(code) for code in (*range(120, 136), *range(145, 156))},
}
_SOURCE_CONSOLE_PROBE = r"""
import ctypes, msvcrt, os, runpy, sys
from ctypes import wintypes
from pathlib import Path

# The process must have been attached by CreateProcessW. Do not repair or
# replace its standard handles: Win32 and the CRT both must already work.
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
codepage = kernel.GetConsoleCP
codepage.argtypes, codepage.restype = (), wintypes.UINT
std = kernel.GetStdHandle
std.argtypes, std.restype = (wintypes.DWORD,), wintypes.HANDLE
mode = kernel.GetConsoleMode
mode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
mode.restype = wintypes.BOOL
filetype = kernel.GetFileType
filetype.argtypes, filetype.restype = (wintypes.HANDLE,), wintypes.DWORD
invalid_handle = ctypes.c_void_p(-1).value
if not codepage():
    raise SystemExit(114)
for descriptor, which, stream in ((0, -10, sys.stdin), (1, -11, sys.stdout), (2, -12, sys.stderr)):
    handle = std(which & 0xFFFFFFFF)
    if not handle or not mode(handle, ctypes.byref(wintypes.DWORD())):
        why = ctypes.get_last_error()
        if descriptor == 0:
            if not handle:
                raise SystemExit(140)
            if handle == invalid_handle:
                raise SystemExit(141)
            if filetype(handle) == 3:  # FILE_TYPE_PIPE
                raise SystemExit(142)
            if why == 5:  # ERROR_ACCESS_DENIED
                raise SystemExit(143)
        raise SystemExit(155 if descriptor == 2 else 115 + descriptor)
    try:
        if not os.isatty(descriptor) or not mode(msvcrt.get_osfhandle(descriptor), ctypes.byref(wintypes.DWORD())):
            raise SystemExit(155 if descriptor == 2 else 117 + descriptor)
        if stream is None or stream.fileno() != descriptor or not stream.isatty():
            raise SystemExit(154)
    except (OSError, ValueError):
        raise SystemExit(155 if descriptor == 2 else 117 + descriptor) from None
class ScreenInfo(ctypes.Structure):
    _fields_ = [("buffer_size", ctypes.c_int16 * 2), ("cursor", ctypes.c_int16 * 2),
                ("attributes", wintypes.WORD), ("window", ctypes.c_int16 * 4),
                ("maximum", ctypes.c_int16 * 2)]
screen = kernel.GetConsoleScreenBufferInfo
screen.argtypes, screen.restype = (wintypes.HANDLE, ctypes.POINTER(ScreenInfo)), wintypes.BOOL
info = ScreenInfo()
if not screen(std(0xFFFFFFF5), ctypes.byref(info)):
    raise SystemExit(153)
left, top, right, bottom = info.window
if (right - left + 1, bottom - top + 1) != (105, 30):
    raise SystemExit(153)
packages = Path(sys.argv.pop(1))
if not packages.is_absolute() or not (packages / "freehand" / "__main__.py").is_file():
    raise SystemExit(119)
sys.path.insert(0, str(packages))
print("freehand-conpty-native-stdio", flush=True)
# This is the exact normal entry module. No simulated input or renderer.
runpy.run_module("freehand", run_name="__main__", alter_sys=True)
"""


def _visible(raw: bytes) -> bytes:
    return _CURSOR_SPACE.sub(b" ", _SGR.sub(b"", raw))


def _source_arguments(args: list[str]) -> tuple[list[str], bool]:
    if args[1:5] != ["-I", "-B", "-m", "freehand"]:
        return args, False
    # The Windows venv launcher spawns a second process with
    # STARTF_USESTDHANDLES. That can preserve redirected handles rather than
    # exercise CreateProcessW's actual ConPTY stdio for the Python client.
    # Bypass only the source test's launcher, not the installed entry module.
    venv = Path(sys.prefix).resolve(strict=True)
    base = Path(sys.base_prefix).resolve(strict=True)
    runtime = (base / "python.exe").resolve(strict=True)
    locked = (venv / "Lib" / "site-packages").resolve(strict=True)
    if (venv == base or runtime.parent != base or Path(sys._base_executable).resolve(strict=True) != runtime
            or Path(args[0]).resolve(strict=True) != Path(sys.executable).resolve(strict=True)
            or not locked.is_relative_to(venv) or not (locked / "freehand" / "__main__.py").is_file()):
        raise RuntimeError("The fixed Windows build interpreter and its locked package are required.")
    # -I retains no cwd or user environment imports; -S excludes base site
    # packages. Only the same read-only installed venv distribution is added.
    return [str(runtime), "-I", "-S", "-B", "-c", _SOURCE_CONSOLE_PROBE, str(locked), *args[5:]], True


def _prompt_failure(output: bytes, code: int | None, source_probe: bool) -> SmokeStage:
    data = _CONTROL.sub(b"", output).lower()
    if source_probe and code in _SOURCE_FAILURES:
        return _SOURCE_FAILURES[code]
    if (b"the interactive session needs a windows console" in data
            or b"the interactive session needs a terminal" in data
            or b"input is not a terminal" in data):
        return SmokeStage.CONPTY_STDIO
    if b"do you trust the files in this folder?" in data:
        return SmokeStage.CONPTY_TRUST
    if (source_probe and code in (100, 101, 103, 104, 106, 107, 108, 109)
            and _HANDSHAKE not in data):
        return SmokeStage.CONPTY_VENV_LAUNCHER
    if b"traceback (most recent call last):" in data:
        return (SmokeStage.CONPTY_TOOLKIT if b"prompt_toolkit" in data
                else SmokeStage.CONPTY_UNCAUGHT)
    if code is not None:
        return SmokeStage.CONPTY_EARLY_EXIT
    if source_probe and _HANDSHAKE not in data:
        return SmokeStage.CONPTY_NO_HANDSHAKE
    if not data.replace(_HANDSHAKE, b"", 1).strip():
        return SmokeStage.CONPTY_NO_FRAME
    return SmokeStage.CONPTY_OTHER_FRAME


class _COORD(ctypes.Structure):
    _fields_ = [("columns", ctypes.c_int16), ("rows", ctypes.c_int16)]


def exercise(command: list[str], env: dict[str, str], cwd: Path, *,
             diagnostic: Callable[[SmokeStage], None] | None = None,
             native_diagnostics: bool = False, _native_only: bool = False) -> bool | None:
    def phase(stage: SmokeStage) -> None:
        if diagnostic is not None:
            diagnostic(stage)

    phase(SmokeStage.CONPTY_NATIVE_LAUNCH if _native_only else SmokeStage.CONPTY_LAUNCH)
    if os.name != "nt":
        raise OSError("ConPTY acceptance requires native Windows; it is not simulated.")
    import msvcrt

    k = win_job._kernel()
    handle, dword = ctypes.c_void_p, ctypes.c_uint32
    create = k.CreatePseudoConsole
    create.argtypes = [_COORD, handle, handle, dword, ctypes.POINTER(handle)]
    create.restype = ctypes.c_int32
    close = k.ClosePseudoConsole
    close.argtypes, close.restype = [handle], None
    try:
        args, source_probe = _source_arguments([str(Path(command[0]).resolve(strict=True)), *command[1:]])
    except (OSError, RuntimeError, ValueError):
        phase(SmokeStage.CONPTY_NATIVE_MISSING if _native_only else SmokeStage.CONPTY_BASE_RUNTIME)
        raise
    bridge = False
    if source_probe and native_diagnostics and not _native_only:
        # The privileged fixture stages this compiled PE beside the read-only script.
        native = Path(__file__).with_name("windows_conpty_native_probe.exe")
        if not native.is_file():
            phase(SmokeStage.CONPTY_NATIVE_MISSING)
            raise RuntimeError("The fixed native console probe is missing.")
        bridge = bool(exercise([str(native)], env, cwd, diagnostic=diagnostic, _native_only=True))
        if bridge:
            # The native child already proved this is the hosted PIPE inheritance case.
            # Give the pinned runtime real same-console handles at process startup.
            args = [str(native.resolve(strict=True)), "--bridge-stdio", *args]
        phase(SmokeStage.CONPTY_LAUNCH)
    console = handle()
    read_in, write_in = os.pipe()
    read_out, write_out = os.pipe()
    job = 0
    pi = win_job._PROCESS_INFORMATION()
    attributes = None
    attribute_list_initialized = False
    child = None
    output = bytearray()

    def pump(pipe) -> bool:
        count = win_job.pending_bytes(pipe)
        if count:
            output.extend(os.read(pipe.fileno(), min(count, 65536)))
            if len(output) > 2_000_000:
                raise RuntimeError("The Windows terminal smoke emitted too much output.")
            return True
        return False

    def wait_text(pipe, phrase: str, offset: int, *, native_marker: bool = False) -> None:
        marker = phrase.encode("utf-8")
        deadline = time.monotonic() + 16
        code = None
        first_prompt = offset == 0
        while time.monotonic() < deadline:
            try:
                moved = pump(pipe)
            except OSError:
                phase(SmokeStage.CONPTY_READ)
                raise
            code = child.poll()
            visible = _visible(bytes(output[offset:]))
            if (code is None and marker in visible
                    and (native_marker or not (first_prompt and source_probe) or _HANDSHAKE in visible)):
                return
            if code is not None:
                # The last VT writes may be pending even after process exit.
                drain_until = min(deadline, time.monotonic() + 0.2)
                while time.monotonic() < drain_until:
                    try:
                        moved = pump(pipe)
                    except OSError:
                        phase(SmokeStage.CONPTY_READ)
                        raise
                    if not moved:
                        time.sleep(0.02)
                break
            if not moved:
                time.sleep(0.02)
        if first_prompt:
            if _native_only and code is not None:
                phase(_NATIVE_FAILURES.get(code, SmokeStage.CONPTY_NATIVE_OTHER))
            elif not _native_only:
                phase(_prompt_failure(_visible(bytes(output)), code, source_probe))
        raise RuntimeError(f"Windows terminal did not show {phrase!r}.")

    with os.fdopen(read_out, "rb", buffering=0) as receive:
        try:
            result = create(_COORD(105, 30), msvcrt.get_osfhandle(read_in), msvcrt.get_osfhandle(write_out),
                            0, ctypes.byref(console))
            if result < 0:
                raise OSError(f"CreatePseudoConsole failed (HRESULT {result & 0xFFFFFFFF:#010x}).")
            needed = ctypes.c_size_t()
            k.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(needed))
            if not needed.value:
                raise win_job._error("Size ConPTY process attributes")
            attributes = ctypes.create_string_buffer(needed.value)
            if not k.InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(needed)):
                raise win_job._error("Initialize ConPTY process attributes")
            attribute_list_initialized = True
            # The pseudo-console handle is the attribute's value, not an inheritable pipe handle.
            if not k.UpdateProcThreadAttribute(attributes, 0, 0x00020016, console,
                                               ctypes.sizeof(handle), None, None):
                raise win_job._error("Attach ConPTY to child")
            start = win_job._STARTUPINFOEX()
            start.start.cb = ctypes.sizeof(start)
            # Do not set STARTF_USESTDHANDLES or pass a handle allowlist: the
            # pseudoconsole start attribute supplies its own standard handles.
            start.attributes = ctypes.addressof(attributes)
            raw = ctypes.create_unicode_buffer(subprocess.list2cmdline(args))
            block = win_job._env_block(env)
            job = win_job._job()
            flags = 0x00080000 | 0x00000400 | 4  # extended, unicode environment, suspended
            if not k.CreateProcessW(args[0], raw, None, None, False, flags, block, str(cwd),
                                    ctypes.byref(start), ctypes.byref(pi)):
                raise win_job._error("Create suspended ConPTY child")
            # Keep the host copies until the child has attached to ConPTY.
            os.close(read_in)
            read_in = -1
            os.close(write_out)
            write_out = -1
            if not k.AssignProcessToJobObject(job, pi.process):
                raise win_job._error("Contain ConPTY child before it runs")
            if k.ResumeThread(pi.thread) != 1:
                raise win_job._error("Start ConPTY child")
            child = win_job.Process(pi.process, job, pi.pid, None, None, args)
            pi.process, job = None, 0  # Ownership passes to the process object.
            k.CloseHandle(pi.thread)
            pi.thread = None

            if _native_only or bridge:
                phase(SmokeStage.CONPTY_NATIVE_READY)
                wait_text(receive, _NATIVE_READY, 0, native_marker=True)
                phase(SmokeStage.CONPTY_NATIVE_IO)
                os.write(write_in, b"FHCONPTY42\r")

            if _native_only:
                limit = time.monotonic() + 8
                code = child.poll()
                while code is None and time.monotonic() < limit:
                    pump(receive)
                    time.sleep(0.02)
                    code = child.poll()
                if code not in (0, _NATIVE_REOPENED):
                    if code is not None:
                        phase(_NATIVE_FAILURES.get(code, SmokeStage.CONPTY_NATIVE_OTHER))
                    raise RuntimeError("The native console did not complete bidirectional I/O.")
                return code == _NATIVE_REOPENED
            phase(SmokeStage.CONPTY_PROMPT)
            wait_text(receive, "Ask anything", 0)
            phase(SmokeStage.CONPTY_MODELS)
            before = len(output)
            os.write(write_in, b"/models\r")
            wait_text(receive, "Alt+D set default for new chats", before)
            before = len(output)
            phase(SmokeStage.CONPTY_DISMISS)
            os.write(write_in, b"\x1b")
            wait_text(receive, "Ask anything", before)
            phase(SmokeStage.CONPTY_EXIT)
            os.write(write_in, b"\x04")
            limit = time.monotonic() + 10
            while child.poll() is None and time.monotonic() < limit:
                pump(receive)
                time.sleep(0.02)
            if child.poll() != 0:
                raise RuntimeError("The native CLI did not leave its Windows console cleanly.")
        finally:
            if child is not None:
                child.close_job()
                with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                    child.wait(3)
                child.close()
            if pi.thread:
                k.CloseHandle(pi.thread)
            if pi.process:
                k.TerminateProcess(pi.process, 1)
                k.WaitForSingleObject(pi.process, 3000)
                k.CloseHandle(pi.process)
            if job:
                k.CloseHandle(job)
            if attribute_list_initialized:
                k.DeleteProcThreadAttributeList(attributes)
            for fd in (read_in, write_in, write_out):
                if fd >= 0:
                    os.close(fd)
            if console:
                # Older Windows can block ClosePseudoConsole while flushing the
                # final screen. Keep reading the output until it returns.
                done = threading.Event()

                def close_console():
                    try:
                        close(console)
                    finally:
                        done.set()

                threading.Thread(target=close_console, daemon=True).start()
                limit = time.monotonic() + 5
                while not done.is_set() and time.monotonic() < limit:
                    with contextlib.suppress(OSError, RuntimeError):
                        pump(receive)
                    done.wait(.01)
                if not done.is_set():
                    phase(SmokeStage.CONPTY_CLOSE)
                    raise RuntimeError("Could not finish draining and closing the Windows pseudoconsole.")
