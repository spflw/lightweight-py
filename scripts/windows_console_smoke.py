"""Drive the built CLI through a real native Windows pseudoconsole (no browser or live credentials)."""
from __future__ import annotations

import contextlib
import ctypes
import os
from pathlib import Path
import subprocess
import threading
import time
from typing import Callable

from windows_smoke import SmokeStage

from freehand.runtime import win_job


class _COORD(ctypes.Structure):
    _fields_ = [("columns", ctypes.c_int16), ("rows", ctypes.c_int16)]


def exercise(command: list[str], env: dict[str, str], cwd: Path, *,
             diagnostic: Callable[[SmokeStage], None] | None = None) -> None:
    def phase(stage: SmokeStage) -> None:
        if diagnostic is not None:
            diagnostic(stage)

    phase(SmokeStage.CONPTY_LAUNCH)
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
    args = [str(Path(command[0]).resolve(strict=True)), *command[1:]]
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

    def wait_text(pipe, phrase: str, offset: int) -> None:
        marker = phrase.encode("utf-8")
        deadline = time.monotonic() + 16
        while time.monotonic() < deadline:
            moved = pump(pipe)
            if marker in output[offset:]:
                return
            if child.poll() is not None:
                break
            if not moved:
                time.sleep(0.02)
        tail = bytes(output[-2000:]).decode("utf-8", "replace")
        raise RuntimeError(f"Windows terminal did not show {phrase!r}: {tail!r}")

    with os.fdopen(read_out, "rb", buffering=0) as receive:
        try:
            result = create(_COORD(105, 30), msvcrt.get_osfhandle(read_in), msvcrt.get_osfhandle(write_out),
                            0, ctypes.byref(console))
            if result < 0:
                raise OSError(f"CreatePseudoConsole failed (HRESULT {result & 0xFFFFFFFF:#010x}).")
            os.close(read_in)
            read_in = -1
            os.close(write_out)
            write_out = -1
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
            start.attributes = ctypes.addressof(attributes)
            raw = ctypes.create_unicode_buffer(subprocess.list2cmdline(args))
            block = win_job._env_block(env)
            job = win_job._job()
            flags = 0x00080000 | 0x00000400 | 4  # extended, unicode environment, suspended
            if not k.CreateProcessW(args[0], raw, None, None, False, flags, block, str(cwd),
                                    ctypes.byref(start), ctypes.byref(pi)):
                raise win_job._error("Create suspended ConPTY child")
            if not k.AssignProcessToJobObject(job, pi.process):
                raise win_job._error("Contain ConPTY child before it runs")
            if k.ResumeThread(pi.thread) != 1:
                raise win_job._error("Start ConPTY child")
            child = win_job.Process(pi.process, job, pi.pid, None, None, args)
            pi.process, job = None, 0  # Ownership passes to the process object.
            k.CloseHandle(pi.thread)
            pi.thread = None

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
