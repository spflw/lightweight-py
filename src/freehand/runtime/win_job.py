"""Windows subprocesses whose tree is contained before the first instruction runs."""
from __future__ import annotations

import contextlib
import ctypes
from functools import lru_cache
import math
import os
from pathlib import Path
import shutil
import subprocess
import threading
import uuid
from typing import Any

# Exact Win32 sizes even when these layouts are checked offline on another OS.
_HANDLE = ctypes.c_void_p
_DWORD = ctypes.c_uint32
_BOOL = ctypes.c_int32
_WORD = ctypes.c_uint16
_SIZE = ctypes.c_size_t
_POINTER = ctypes.c_void_p
_STRING = ctypes.c_wchar_p
_PIPE = subprocess.PIPE
_NULL = subprocess.DEVNULL
_MERGE = subprocess.STDOUT
_INFINITE = 0xFFFFFFFF
_WAIT_TIMEOUT = 258
_STARTF_USESTDHANDLES = 0x100
_HANDLE_LIST = 0x00020002
_FLAGS = 0x00080000 | 0x08000000 | 0x00000400 | 0x00000004  # extended, no window, Unicode env, suspended


class _STARTUPINFO(ctypes.Structure):
    _fields_ = ([("cb", _DWORD), ("reserved", _POINTER), ("desktop", _POINTER), ("title", _POINTER)]
                + [(name, _DWORD) for name in ("x", "y", "xsize", "ysize", "xcount", "ycount", "fill", "flags")]
                + [("show", _WORD), ("reserved_size", _WORD), ("reserved_bytes", _POINTER),
                   ("stdin", _HANDLE), ("stdout", _HANDLE), ("stderr", _HANDLE)])


class _STARTUPINFOEX(ctypes.Structure):
    _fields_ = [("start", _STARTUPINFO), ("attributes", _POINTER)]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("process", _HANDLE), ("thread", _HANDLE), ("pid", _DWORD), ("tid", _DWORD)]


class _LIMITS(ctypes.Structure):
    _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("limit_flags", _DWORD),
                ("min_working_set", _SIZE), ("max_working_set", _SIZE), ("active_processes", _DWORD),
                ("affinity", _SIZE), ("priority_class", _DWORD), ("scheduling_class", _DWORD)]


class _EXTENDED_LIMITS(ctypes.Structure):
    _fields_ = ([("basic", _LIMITS), ("io", ctypes.c_uint64 * 6)]
                + [(name, _SIZE) for name in ("process_memory", "job_memory", "peak_process", "peak_job")])


@lru_cache(maxsize=1)
def _kernel() -> Any:
    if os.name != "nt":
        raise OSError("Windows process containment is unavailable on this platform.")
    api = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    # A default ctypes c_int result would truncate x64 HANDLEs.
    types = {
        "CreateJobObjectW": ((_POINTER, _STRING), _HANDLE),
        "SetInformationJobObject": ((_HANDLE, _DWORD, _POINTER, _DWORD), _BOOL),
        "AssignProcessToJobObject": ((_HANDLE, _HANDLE), _BOOL),
        "TerminateJobObject": ((_HANDLE, _DWORD), _BOOL),
        "CloseHandle": ((_HANDLE,), _BOOL),
        "GetCurrentProcess": ((), _HANDLE),
        "GetWindowsDirectoryW": ((_POINTER, _DWORD), _DWORD),
        "GetSystemDirectoryW": ((_POINTER, _DWORD), _DWORD),
        "DuplicateHandle": ((_HANDLE, _HANDLE, _HANDLE, ctypes.POINTER(_HANDLE), _DWORD, _BOOL, _DWORD), _BOOL),
        "InitializeProcThreadAttributeList": ((_POINTER, _DWORD, _DWORD, ctypes.POINTER(_SIZE)), _BOOL),
        "UpdateProcThreadAttribute": ((_POINTER, _DWORD, _SIZE, _POINTER, _SIZE, _POINTER, _POINTER), _BOOL),
        "DeleteProcThreadAttributeList": ((_POINTER,), None),
        "CreateProcessW": ((_STRING, _POINTER, _POINTER, _POINTER, _BOOL, _DWORD, _POINTER, _STRING, _POINTER,
                            ctypes.POINTER(_PROCESS_INFORMATION)), _BOOL),
        "ResumeThread": ((_HANDLE,), _DWORD),
        "TerminateProcess": ((_HANDLE, _DWORD), _BOOL),
        "WaitForSingleObject": ((_HANDLE, _DWORD), _DWORD),
        "GetExitCodeProcess": ((_HANDLE, ctypes.POINTER(_DWORD)), _BOOL),
        "PeekNamedPipe": ((_HANDLE, _POINTER, _DWORD, _POINTER, ctypes.POINTER(_DWORD), _POINTER), _BOOL),
    }
    for name, (args, returns) in types.items():
        fn = getattr(api, name)
        fn.argtypes, fn.restype = args, returns
    return api


def _error(operation: str) -> OSError:
    return OSError(f"{operation} failed (Windows error {ctypes.get_last_error()}).")  # type: ignore[attr-defined]


def _job() -> int:
    k = _kernel()
    handle = k.CreateJobObjectW(None, None)
    if not handle:
        raise _error("CreateJobObject")
    limits = _EXTENDED_LIMITS()
    limits.basic.limit_flags = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE; no breakaway
    if not k.SetInformationJobObject(handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        error = _error("SetInformationJobObject")
        k.CloseHandle(handle)
        raise error
    return handle


def check_job() -> None:
    """Check that the job API can allocate/configure a local object (no child or credentials)."""
    handle = _job()
    _kernel().CloseHandle(handle)


def _windows_directory(function: str) -> Path:
    buffer = ctypes.create_unicode_buffer(32768)
    length = getattr(_kernel(), function)(buffer, len(buffer))
    if not 0 < length < len(buffer):
        raise _error("Locate Windows system directory")
    return Path(buffer.value)


def system_directory() -> Path:
    return _windows_directory("GetSystemDirectoryW")


def _git_roots() -> list[Path]:
    # Windows resolves these installation roots, not the current workspace,
    # command search order, or inherited ProgramFiles/LOCALAPPDATA variables.
    try:
        from . import private_state
    except ImportError:
        import private_state
    api = private_state._api()
    roots = []
    for id in ("905e63b6-c1bf-494e-b29c-65b732d3d21a", "7c5a40ef-a0fb-4bfc-874a-c0f2e0b9fa8e"):
        guid = ctypes.create_string_buffer(uuid.UUID(id).bytes_le)
        ptr = ctypes.c_void_p()
        if api.folder(guid, 0, None, ctypes.byref(ptr)) == 0 and ptr:
            try:
                root = Path(ctypes.wstring_at(ptr))
                if root.is_absolute():
                    roots.append(root / "Git")
            finally:
                api.free_com(ptr)
    with contextlib.suppress(OSError):
        roots.append(private_state.windows_local_app_data() / "Programs/Git")
    return roots


def _git_tool(name: str, explicit: str, relative: str) -> str:
    supplied = os.environ.get(explicit)
    windows = _windows_directory("GetWindowsDirectoryW").resolve()
    candidates = [(Path(supplied), None)] if supplied else [(root / relative, root.parent) for root in _git_roots()]
    for candidate, anchor in candidates:
        try:
            if not candidate.is_absolute() or candidate.name.casefold() != name:
                continue
            path = candidate.resolve(strict=True)
            if (path.name.casefold() == name and not path.is_relative_to(windows) and path.is_file()
                    and (anchor is None or path.is_relative_to(anchor.resolve(strict=True)))):
                return str(path)
        except (OSError, ValueError):
            continue
    raise OSError(f"Git for Windows is required. Install it in a standard application folder or set {explicit} "
                  f"to an absolute native {name} path (not a Windows system or WSL launcher).")


def bash_executable() -> str:
    """Select native Bash outside the workspace; custom installs require explicit user paths."""
    if os.name != "nt":
        return shutil.which("bash") or shutil.which("sh") or "bash"
    return _git_tool("bash.exe", "FREEHAND_BASH", "bin/bash.exe")


def git_executable() -> str:
    if os.name != "nt":
        return shutil.which("git") or "git"
    return _git_tool("git.exe", "FREEHAND_GIT", "cmd/git.exe")


class Process:
    def __init__(self, process: int, job: int, pid: int, stdout: Any, stderr: Any, argv: list[str]):
        self.handle, self.job, self.pid = process, job, pid
        self.stdout, self.stderr, self.args = stdout, stderr, argv
        self.returncode: int | None = None
        self._lock = threading.Lock()

    def poll(self) -> int | None:
        if self.returncode is not None:
            return self.returncode
        k = _kernel()
        with self._lock:
            if not self.handle:
                return self.returncode
            status = k.WaitForSingleObject(self.handle, 0)
            if status == _WAIT_TIMEOUT:
                return None
            if status != 0:
                raise _error("Check child process")
            rc = _DWORD()
            if not k.GetExitCodeProcess(self.handle, ctypes.byref(rc)):
                raise _error("Read child exit status")
            self.returncode = int(rc.value)
            return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        # Leave the Job available to a cancelling thread while we wait.
        code = self.poll()
        if code is not None:
            return code
        ms = _INFINITE if timeout is None else min(_INFINITE - 1, max(0, math.ceil(timeout * 1000)))
        outcome = _kernel().WaitForSingleObject(self.handle, ms)
        if outcome == _WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired(self.args, timeout)
        if outcome != 0:
            raise _error("Wait for child process")
        code = self.poll()
        if code is None:
            raise OSError("A Windows child stopped without an exit code.")
        return code

    def kill(self) -> None:
        """Terminate the Job, including any shell descendants; no PID-based fallback."""
        k = _kernel()
        with self._lock:
            if self.job and not k.TerminateJobObject(self.job, 1):
                raise _error("Terminate child process tree")

    def close_job(self) -> None:
        k = _kernel()
        with self._lock:
            if self.job:
                k.CloseHandle(self.job)
                self.job = 0

    def close(self) -> None:
        try:
            self.close_job()
        finally:
            k = _kernel()
            with self._lock:
                if self.handle:
                    k.CloseHandle(self.handle)
                    self.handle = 0

    def __del__(self) -> None:
        # All normal paths close deterministically; last-resort job closure is
        # important if an unexpected exception drops the process object.
        with contextlib.suppress(Exception):
            self.close()


def _env_block(env: dict[str, str] | None) -> Any:
    if env is None:
        return None
    parts = []
    for key in sorted(env, key=str.casefold):
        value = env[key]
        if not key or "=" in key or "\0" in key or "\0" in value:
            raise ValueError("Invalid subprocess environment entry.")
        parts.append(f"{key}={value}")
    return ctypes.create_unicode_buffer("\0".join(parts) + "\0")  # an additional trailing NUL from ctypes


def spawn(argv: list[str], *, cwd: os.PathLike | str | None = None, stdin: Any = _NULL, stdout: Any = _PIPE,
          stderr: Any = _MERGE, env: dict[str, str] | None = None) -> Process:
    """Launch a Windows executable suspended; fail closed if its Job cannot be assigned."""
    import msvcrt

    k = _kernel()
    if not argv or not Path(argv[0]).is_absolute() or "\0" in "".join(argv):
        raise ValueError("A Windows child requires an absolute executable and valid arguments.")
    pi = _PROCESS_INFORMATION()
    inherited: list[int] = []
    pipes: list[Any] = []
    attributes = None
    attribute_list_initialized = False
    assigned = False
    committed = False
    job = 0

    def dup(fd: int) -> int:
        dest = _HANDLE()
        proc_handle = k.GetCurrentProcess()
        if not k.DuplicateHandle(proc_handle, msvcrt.get_osfhandle(fd), proc_handle,
                                 ctypes.byref(dest), 0, True, 2):  # DUPLICATE_SAME_ACCESS
            raise _error("Prepare child standard stream")
        if not dest.value:
            raise OSError("Missing child standard stream.")
        inherited.append(dest.value)
        return dest.value

    def output(spec: Any) -> tuple[int, Any]:
        if spec == _PIPE:
            read_fd, write_fd = os.pipe()
            try:
                # The read end is never inherited and is read as raw bytes.
                reader = os.fdopen(read_fd, "rb")
                pipes.append(reader)
            except BaseException:
                os.close(read_fd)
                os.close(write_fd)
                raise
            try:
                return dup(write_fd), reader
            finally:
                os.close(write_fd)
        if spec == _NULL:
            with open(os.devnull, "wb") as file:
                return dup(file.fileno()), None
        return dup(spec.fileno()), None

    try:
        job = _job()
        if stdin == _NULL:
            with open(os.devnull, "rb") as file:
                child_stdin = dup(file.fileno())
        else:
            child_stdin = dup(stdin.fileno())
        child_stdout, stdout_pipe = output(stdout)
        child_stderr, stderr_pipe = (child_stdout, None) if stderr == _MERGE else output(stderr)
        size = _SIZE()
        k.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        if not size.value:
            raise _error("Size child handle list")
        attributes = ctypes.create_string_buffer(size.value)
        if not k.InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size)):
            raise _error("Initialize child handle list")
        attribute_list_initialized = True
        handles = (_HANDLE * len(inherited))(*inherited)
        if not k.UpdateProcThreadAttribute(attributes, 0, _HANDLE_LIST, ctypes.byref(handles),
                                           ctypes.sizeof(handles), None, None):
            raise _error("Set child handle list")
        config = _STARTUPINFOEX()
        config.start.cb = ctypes.sizeof(config)
        config.start.flags = _STARTF_USESTDHANDLES
        config.start.stdin, config.start.stdout, config.start.stderr = child_stdin, child_stdout, child_stderr
        command = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
        block = _env_block(env)
        config.attributes = ctypes.addressof(attributes)
        if not k.CreateProcessW(argv[0], command, None, None, True, _FLAGS, block,
                                os.fsdecode(cwd) if cwd is not None else None, ctypes.byref(config), ctypes.byref(pi)):
            raise _error("Create suspended child")
        if not k.AssignProcessToJobObject(job, pi.process):
            raise _error("Contain suspended child; command was not run")
        assigned = True
        if k.ResumeThread(pi.thread) != 1:
            raise _error("Start contained child")
        child = Process(pi.process, job, pi.pid, stdout_pipe, stderr_pipe, list(argv))
        committed = True
        return child
    finally:
        if pi.thread:
            k.CloseHandle(pi.thread)
        if attribute_list_initialized:
            k.DeleteProcThreadAttributeList(attributes)
        for fd in inherited:
            k.CloseHandle(fd)
        if not committed:
            if pi.process:
                if assigned:
                    k.TerminateJobObject(job, 1)
                else:
                    k.TerminateProcess(pi.process, 1)
                k.WaitForSingleObject(pi.process, 5000)
                k.CloseHandle(pi.process)
            if job:
                k.CloseHandle(job)
            for pipe in pipes:
                pipe.close()


def pending_bytes(pipe: Any) -> int | None:
    """Bytes ready on an anonymous Windows pipe; None means no live writer."""
    import msvcrt

    got = _DWORD()
    ok = _kernel().PeekNamedPipe(msvcrt.get_osfhandle(pipe.fileno()), None, 0, None, ctypes.byref(got), None)
    if ok:
        return int(got.value)
    if ctypes.get_last_error() in (109, 232, 233):  # type: ignore[attr-defined]
        return None
    raise _error("Read child output status")
