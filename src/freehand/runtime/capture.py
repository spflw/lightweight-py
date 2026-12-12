"""Bounded subprocess output for the standalone runtime (stdlib only)."""
from __future__ import annotations

import collections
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
