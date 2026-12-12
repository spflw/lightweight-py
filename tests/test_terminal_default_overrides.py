"""An explicit later Alt+D overrides launch options for new sessions, never the active chat."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from pty_driver import Pty
from test_python_terminal_parity import executable
from terminal_parity_helpers import catalogs, step, wait_after

_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("edition", ["darkmode", "lightweight"])
def test_python_new_keeps_explicit_launch_binding_until_alt_d(tmp_path, edition):
    with catalogs() as (launch, launch_calls, _, _), catalogs() as (default, default_calls, _, _):
        home = tmp_path / "edition"
        home.mkdir(mode=0o700)
        project = (tmp_path / "project").resolve()
        project.mkdir()
        (home / "config.json").write_text(json.dumps({
            "projects": {str(project): "untrusted"}, "theme": "dark", "mouse": False, "session_titles": "off",
        }))
        (home / "providers.toml").write_text(f'''
            default = "baseline"
            [[provider]]
            id = "launch"
            name = "Launch fixture"
            base_url = "{launch}/launch/v1"
            auth = "none"
            model = "launch-original"
            models = ["launch-original"]

            [[provider]]
            id = "baseline"
            name = "Saved fixture"
            base_url = "{default}/new/v1"
            auth = "none"
            model = "saved-original"
            models = ["saved-original", "the-picked-default"]
        ''')
        env = {"HOME": str(tmp_path), f"{edition.upper()}_HOME": str(home), "FREEHAND_EDITION": edition,
               "PATH": os.environ["PATH"], "TERM": "xterm-256color", "LANG": "en_US.UTF-8", "NO_PROXY": "127.0.0.1",
               "PYTHONPATH": str(_ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
        ui = Pty(["--connection", "toml-launch", "--model", "launch-override"], project, env, cols=110,
                 executable=executable(edition))
        try:
            ui.wait_for("Ask anything", 8)
            ui.wait_for("launch-override (Launch fixture)", 8)
            step(ui, "/new\r", "New session")
            old = {cfg: cfg.read_bytes() for cfg in (home / "sessions").glob("*/config.json")}
            assert len(old) == 2
            for raw in old.values():
                cfg = json.loads(raw)
                assert (cfg["connection_id"], cfg["model"], cfg["api_base"]) == (
                    "toml-launch", "launch-override", f"{launch}/launch/v1")
            step(ui, "/models\r", "Alt+D set default for new chats")
            step(ui, "the-picked-default\x1bd",
                 "Default for new chats: the-picked-default (Saved fixture). Current chat unchanged.")
            assert all(cfg.read_bytes() == raw for cfg, raw in old.items())

            begin = len(ui.text)
            ui.send("/new\r")
            wait_after(ui, begin, "New session")
            created, = set((home / "sessions").glob("*/config.json")) - old.keys()
            cfg = json.loads(created.read_bytes())
            assert (cfg["connection_id"], cfg["model"], cfg["api_base"]) == (
                "toml-baseline", "the-picked-default", f"{default}/new/v1")
            assert all(cfg.read_bytes() == raw for cfg, raw in old.items())
            assert not launch_calls and not default_calls
            ui.send("\x04")
            assert ui.wait_exit(8) == 0
        finally:
            ui.close()
