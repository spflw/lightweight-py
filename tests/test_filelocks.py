"""Cross-process lock contract. Run under the actual OS; no simulated win32."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from freehand.runtime import filelocks


_CHILD = """\
from pathlib import Path
import sys, time
from freehand.runtime import filelocks as lock
path, mode, action = sys.argv[1:]
with Path(path).open("r+b", buffering=0) as stream:
    try:
        lock.flock(stream, getattr(lock, mode) | lock.LOCK_NB)
    except BlockingIOError:
        sys.exit(9)
    try:
        if action == "write":
            stream.truncate(0)
            stream.write(b"new")
        elif action == "hold":
            Path(path + ".ready").write_bytes(b"ready")
            time.sleep(20)
    finally:
        lock.flock(stream, lock.LOCK_UN)
"""


def child(path: Path, mode: str, action: str = "probe", *, background: bool = False):
    package_root = Path(__file__).resolve().parents[1] / "src"
    env = {**os.environ, "PYTHONPATH": str(package_root), "PYTHONDONTWRITEBYTECODE": "1"}
    argv = [sys.executable, "-B", "-c", _CHILD, str(path), mode, action]
    if background:
        return subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL)
    return subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=8)


@pytest.mark.parametrize(("holder", "probe", "want"), [
    ("LOCK_EX", "LOCK_EX", 9),
    ("LOCK_EX", "LOCK_SH", 9),
    ("LOCK_SH", "LOCK_EX", 9),
    ("LOCK_SH", "LOCK_SH", 0),
])
def test_cross_process_lock_conflicts_and_release(tmp_path, holder, probe, want):
    path = tmp_path / "lock with spaces"
    path.touch()
    with path.open("r+b") as owner:
        filelocks.flock(owner, getattr(filelocks, holder))
        blocked = child(path, probe)
        assert blocked.returncode == want, blocked.stderr.decode(errors="replace")
        filelocks.flock(owner, filelocks.LOCK_UN)
    assert child(path, probe).returncode == 0
    assert path.stat().st_size == 0


def test_shared_workspace_lease_does_not_block_updating_short_owner_marker(tmp_path):
    path = tmp_path / "workspace"
    path.write_bytes(b"old")
    with path.open("r+b") as owner:
        filelocks.flock(owner, filelocks.LOCK_SH)
        try:
            completed = child(path, "LOCK_SH", "write")
            assert completed.returncode == 0, completed.stderr.decode(errors="replace")
            assert path.read_bytes() == b"new"
        finally:
            filelocks.flock(owner, filelocks.LOCK_UN)


def test_locks_are_released_when_a_process_is_terminated(tmp_path):
    path = tmp_path / "lease"
    path.touch()
    ready = tmp_path / "lease.ready"
    process = child(path, "LOCK_EX", "hold", background=True)
    try:
        deadline = time.monotonic() + 6
        while not ready.is_file() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert ready.is_file(), "fixture process never announced its lock"
        assert child(path, "LOCK_EX").returncode == 9
    finally:
        if process.poll() is None:
            process.kill()      # Only the disposable fixture process; it never creates subprocesses.
        process.wait(timeout=8)
    deadline = time.monotonic() + 4
    while True:
        acquired = child(path, "LOCK_EX")
        if acquired.returncode != 9 or time.monotonic() >= deadline:
            break
        time.sleep(0.02)
    assert acquired.returncode == 0, acquired.stderr.decode(errors="replace")
