"""Exercise the staged native-Windows guard, not Windows runtime or console emulation."""
from io import BytesIO, TextIOWrapper
import os
from pathlib import Path
import subprocess
import sys

import pytest
from freehand import cli


@pytest.mark.parametrize("wrapper", [cli.main_darkmode, cli.main_lightweight])
def test_windows_info_and_blocked_model_never_open_the_edition_home(monkeypatch, capsys, wrapper):
    monkeypatch.setattr(cli.sys, "platform", "win32")
    monkeypatch.setattr(cli, "_windows_supported_host", lambda: False)
    monkeypatch.setattr(cli.auth, "home", lambda: pytest.fail("must not access settings or credentials"))
    monkeypatch.setattr(cli.shutil, "which", lambda candidate: None)
    name = wrapper.__name__.removeprefix("main_")
    for flag in ("--help", "--version"):
        with pytest.raises(SystemExit) as exc:
            wrapper([flag])
        assert exc.value.code == 0
        assert name in capsys.readouterr().out
    assert wrapper(["doctor"]) == 0
    report = capsys.readouterr().out
    assert f"{name} " in report and "offline diagnostic only" in report and "WSL2" in report
    assert "No settings, credentials, or providers were accessed" in report
    for argv in ([], ["--connection", "fixture", "-p", "inert fixture", "--json"]):
        assert wrapper(argv) == 2
        captured = capsys.readouterr()
        assert not captured.out and "not enabled in this build" in captured.err and "WSL2" in captured.err


def test_windows_tool_preflight_refuses_missing_containment_before_state(monkeypatch):
    from argparse import Namespace
    from freehand.runtime import win_job

    monkeypatch.setattr(cli, "_windows_supported_host", lambda: True)
    monkeypatch.setattr(win_job, "bash_executable", lambda: "a validated fixture path")
    monkeypatch.setattr(win_job, "git_executable", lambda: "a validated fixture path")
    monkeypatch.setattr(cli.auth, "home", lambda: pytest.fail("must not access state if containment failed"))

    def no_job():
        raise OSError("Could not bind a Windows Job.")

    monkeypatch.setattr(win_job, "check_job", no_job)
    assert cli.windows_preflight(Namespace(task="fixture", command=None)) == "Could not bind a Windows Job."
    assert "not enabled" in cli.windows_preflight(Namespace(task=None, command="acp"))


def test_windows_redirected_diagnostic_output_is_utf8(monkeypatch):
    raw = BytesIO()
    stream = TextIOWrapper(raw, encoding="cp1252")
    monkeypatch.setattr(cli.sys, "stdout", stream)
    cli.windows_stdio()
    stream.write("Проверка · 模型")
    stream.flush()
    assert raw.getvalue().decode("utf-8") == "Проверка · 模型"


def test_module_entry_uses_only_the_staged_edition_without_creating_a_home(tmp_path):
    root = Path(__file__).resolve().parents[1]
    edition = root.name.removeprefix("python-")
    if edition not in ("darkmode", "lightweight"):
        source = (root / "src/freehand/__main__.py").read_text(encoding="utf-8")
        edition = next(mode for mode in ("darkmode", "lightweight") if f"from freehand.cli import main_{mode}" in source)
    other = "lightweight" if edition == "darkmode" else "darkmode"
    home = tmp_path / "must-not-be-created"
    env = {**os.environ, "FREEHAND_EDITION": other, "DARKMODE_HOME": str(home), "LIGHTWEIGHT_HOME": str(home),
           "FREEHAND_HOME": str(home), "PYTHONPATH": str(root / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run([sys.executable, "-m", "freehand", "--version"], env=env, cwd=tmp_path,
                            capture_output=True, text=True, timeout=8, check=True)
    assert result.stdout.split()[0] == edition
    assert not home.exists()
