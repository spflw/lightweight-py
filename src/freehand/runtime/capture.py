"""Bounded subprocess output for the standalone runtime (stdlib only)."""
from __future__ import annotations

import collections
import contextlib
import os
import selectors
import signal
import time
from typing import BinaryIO, Callable

KEEP = 2_000_000


def kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def win_backend():
    """Keep the POSIX/standalone harness free of Win32 dependencies."""
    try:
        from . import win_job
    except ImportError:
        import win_job
    return win_job


def stop_tree(process) -> None:
    if os.name == "nt":
        process.kill()  # A Windows command is always a pre-assigned Win32 Job.
    else:
        kill_group(process.pid)


class Log:
    """Write the head live, then retain only a bounded suffix in memory."""

    def __init__(self, stream: BinaryIO | None = None, keep: int = KEEP) -> None:
        self.stream = stream
        self.keep = keep
        self.head = bytearray()
        self.tail: collections.deque[bytes] = collections.deque()
        self.tail_size = 0
        self.omitted = 0

    def append(self, chunk: bytes) -> None:
        keep = min(self.keep - len(self.head), len(chunk))
        if keep:
            self.head.extend(chunk[:keep])
            if self.stream is not None:
                self.stream.write(chunk[:keep])
                self.stream.flush()
        rest = chunk[keep:]
        if not rest:
            return
        self.tail.append(rest)
        self.tail_size += len(rest)
        drop = max(self.tail_size - self.keep, 0)
        self.omitted += drop
        self.tail_size -= drop
        while drop:
            first = self.tail.popleft()
            if len(first) > drop:
                self.tail.appendleft(first[drop:])
                break
            drop -= len(first)

    def finish(self) -> bytes:
        suffix = b"".join(self.tail)
        if self.omitted:
            suffix = f"\n…[{self.omitted} bytes omitted]…\n".encode() + suffix
        if self.stream is not None:
            self.stream.write(suffix)
        return bytes(self.head) + suffix


def collect(process, log: Log, timeout: float, check_cancel: Callable[[], None],
            stderr: Log | None = None) -> tuple[int, bool]:
    """Read continuously, then allow a brief drain even if descendants keep output open."""
    if os.name == "nt":
        return _collect_windows(process, log, timeout, check_cancel, stderr)
    streams = [(process.stdout, log)]
    if stderr is not None:
        streams.append((process.stderr, stderr))
    deadline = time.monotonic() + timeout
    drain_deadline = None
    timed_out = False
    try:
        with selectors.DefaultSelector() as selector:
            for pipe, sink in streams:
                assert pipe is not None
                os.set_blocking(pipe.fileno(), False)
                selector.register(pipe, selectors.EVENT_READ, sink)
            while True:
                check_cancel()
                elapsed = time.monotonic()
                rc = process.poll()
                if rc is None and elapsed >= deadline:
                    timed_out = True
                    kill_group(process.pid)
                    rc = process.wait()
                if rc is not None:
                    if not selector.get_map():
                        return rc, timed_out
                    if drain_deadline is None:
                        drain_deadline = elapsed + 0.1
                    if elapsed >= drain_deadline:
                        return rc, timed_out
                if selector.get_map():
                    for key, _ in selector.select(0.04):
                        try:
                            chunk = os.read(key.fd, 32 * 1024)
                        except BlockingIOError:
                            continue
                        if chunk:
                            key.data.append(chunk)
                        else:
                            selector.unregister(key.fileobj)
                else:
                    time.sleep(0.04)
    except BaseException:
        if process.poll() is None:
            kill_group(process.pid)
            process.wait()
        raise
    finally:
        for pipe, _ in streams:
            if pipe is not None:
                pipe.close()


def _collect_windows(process, log: Log, timeout: float, check_cancel: Callable[[], None],
                     stderr: Log | None) -> tuple[int, bool]:
    # Windows selectors cannot wait on anonymous pipes. Peek before reading;
    # the parent is the only reader, so os.read of available bytes won't block.
    peek = win_backend().pending_bytes
    streams = [(process.stdout, log)]
    if stderr is not None:
        streams.append((process.stderr, stderr))
    live = {pipe: sink for pipe, sink in streams if pipe is not None}
    deadline = time.monotonic() + timeout
    stopped = None
    expired = False
    try:
        while True:
            check_cancel()
            now = time.monotonic()
            code = process.poll()
            if code is None and now >= deadline:
                expired = True
                stop_tree(process)
                code = process.wait(5)
            if code is not None and stopped is None:
                stopped = now
            moved = False
            for pipe, sink in list(live.items()):
                available = peek(pipe)
                if available is None:
                    del live[pipe]
                elif available:
                    chunk = os.read(pipe.fileno(), min(available, 32 * 1024))
                    if chunk:
                        sink.append(chunk)
                        moved = True
                    else:
                        del live[pipe]
            if code is not None and (not live or now - stopped >= 0.1):
                return code, expired
            if not moved:
                time.sleep(0.02)
    except BaseException:
        with contextlib.suppress(OSError):
            stop_tree(process)
        raise
    finally:
        # Kill-on-close applies even if the primary shell exited with live
        # detached children, or if an exception interrupted output collection.
        process.close_job()
        for pipe, _ in streams:
            if pipe is not None:
                pipe.close()
        process.close()
