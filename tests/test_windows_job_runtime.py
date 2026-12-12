"""Real Windows process-tree tests are skipped on POSIX; layout checks do not emulate the kernel."""
from ctypes import sizeof
from pathlib import Path
import subprocess
import sys
import time

import pytest
from freehand.runtime import capture, win_job


def test_expected_win64_abi_layouts():
    if sizeof(win_job._HANDLE) != 8:
        pytest.skip("Windows x64 build uses 64-bit HANDLEs")
    assert [sizeof(t) for t in (win_job._STARTUPINFOEX, win_job._PROCESS_INFORMATION,
                               win_job._EXTENDED_LIMITS)] == [112, 24, 144]


def test_windows_native_tool_discovery_never_uses_workspace_or_path(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    root = tmp_path / "trusted" / "Git"
    (root / "bin").mkdir(parents=True)
    (root / "cmd").mkdir()
    for exe in (project / "bash.exe", project / "git.exe", root / "bin/bash.exe", root / "cmd/git.exe"):
        exe.write_text("never executed", encoding="utf-8")
    monkeypatch.chdir(project)
    monkeypatch.setenv("PATH", str(project))
    monkeypatch.delenv("FREEHAND_BASH", raising=False)
    monkeypatch.delenv("FREEHAND_GIT", raising=False)
    monkeypatch.setattr(win_job.shutil, "which", lambda candidate: pytest.fail("must not search PATH"))
    monkeypatch.setattr(win_job, "_windows_directory", lambda function: tmp_path / "Windows")
    monkeypatch.setattr(win_job, "_git_roots", lambda: [root])
    assert win_job._git_tool("bash.exe", "FREEHAND_BASH", "bin/bash.exe") == str((root / "bin/bash.exe").resolve())
    assert win_job._git_tool("git.exe", "FREEHAND_GIT", "cmd/git.exe") == str((root / "cmd/git.exe").resolve())
    monkeypatch.setattr(win_job, "_git_roots", lambda: [])
    with pytest.raises(OSError, match="FREEHAND_BASH"):
        win_job._git_tool("bash.exe", "FREEHAND_BASH", "bin/bash.exe")
    monkeypatch.setenv("FREEHAND_GIT", "git.exe")
    with pytest.raises(OSError, match="absolute native git.exe path"):
        win_job._git_tool("git.exe", "FREEHAND_GIT", "cmd/git.exe")


@pytest.mark.skipif(sys.platform != "win32", reason="requires real Win32 Job/Pipe APIs")
def test_windows_job_redirects_both_outputs_and_preserves_argv(tmp_path):
    shell = str(Path(sys.executable).absolute())
    script = "import sys; print(sys.argv[1]); print('synthetic stderr', file=sys.stderr)"
    proc = win_job.spawn([shell, "-I", "-X", "utf8", "-c", script, "fixture argument with spaces Ω"], cwd=tmp_path,
                         stderr=subprocess.PIPE)
    out, err = capture.Log(), capture.Log()
    assert capture.collect(proc, out, 8, lambda: None, err) == (0, False)
    assert "fixture argument with spaces Ω" in out.finish().decode("utf-8")
    assert b"synthetic stderr" in err.finish()


@pytest.mark.skipif(sys.platform != "win32", reason="requires real Win32 Job/Pipe APIs")
@pytest.mark.parametrize("stop", ["timeout", "cancel"])
def test_windows_job_stops_descendant_instead_of_only_parent(tmp_path, stop):
    executable = str(Path(sys.executable).absolute())
    marker = tmp_path / "must-not-be-written"
    child = "import pathlib,sys,time; time.sleep(2); pathlib.Path(sys.argv[1]).write_text('late')"
    parent = ("import subprocess,sys,time; subprocess.Popen([sys.executable,'-I','-c',sys.argv[1],sys.argv[2]]); "
              "print('child started',flush=True); time.sleep(5)")
    proc = win_job.spawn([executable, "-I", "-c", parent, child, str(marker)], cwd=tmp_path)
    out = capture.Log()

    class CancelledFixture(Exception):
        pass

    def cancel_after_spawn():
        if b"child started" in out.head:
            raise CancelledFixture()

    if stop == "timeout":
        _, timed_out = capture.collect(proc, out, 1, lambda: None)
        assert timed_out
    else:
        with pytest.raises(CancelledFixture):
            capture.collect(proc, out, 4, cancel_after_spawn)
    assert b"child started" in out.finish()
    time.sleep(2.2)
    assert not marker.exists()
