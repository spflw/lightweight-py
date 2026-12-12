"""Exercise the actual Python edition entry points with local providers and disposable homes."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from fake_providers import FakeChat
from freehand import brand
from pty_driver import Pty
from terminal_parity_helpers import catalogs, row_pattern, step, terminal_fixture, wait_after


ROOT = Path(__file__).resolve().parents[1]
PLANET = ROOT / "tests/ringed-planet.txt"
PLANET_SHA = "056b5fd160d80770443355bc0ebb8afd6b12f60e27d2cd49c7cff580d1d165a8"


def executable(edition):
    path = Path(sys.executable).parent / edition
    return path if path.is_file() else None


def test_python_banner_literal_matches_exact_shared_art():
    art = PLANET.read_bytes()
    assert sha256(art).hexdigest() == PLANET_SHA
    assert (("\n".join(brand.PLANET) + "\n").encode()) == art


@pytest.mark.parametrize("edition", ["lightweight", "darkmode"])
@pytest.mark.parametrize(("cols", "rows", "art"), [(100, 30, True), (45, 28, False), (100, 18, False)])
def test_python_edition_banner_fits_whole_or_uses_text(tmp_path, edition, cols, rows, art):
    fake = FakeChat([])
    project = tmp_path / "narrow"
    ui = Pty([], project, terminal_fixture(project, edition, fake), cols=cols, rows=rows,
             executable=executable(edition))
    try:
        # The banner keeps all 12 rows, not just the changed upper-right corner.
        if art:
            for row in brand.PLANET:
                ui.wait_for(row, 6)
        for text in ("Freehand  v", "Give the model a freehand!", "Ask anything", "demo-model (Fixture)"):
            ui.wait_for(text, 6)
        if not art:
            assert not any("\u2801" <= ch <= "\u28ff" for ch in ui.text)
        assert not fake.requests
        ui.send("\x04")
        assert ui.wait_exit(8) == 0
    finally:
        ui.close()
        fake.close()


@pytest.mark.parametrize("edition", ["lightweight", "darkmode"])
def test_python_models_alt_d_selects_exact_provider_for_next_launch_without_sending_chat(tmp_path, edition):
    target = FakeChat([{"content": "default provider used the deliberate fixture prompt"}])
    try:
        with catalogs() as (older, old_calls, _, _):
            app_home = tmp_path / "edition"
            app_home.mkdir(mode=0o700)
            cwd = (tmp_path / "tree").resolve()
            cwd.mkdir()
            (app_home / "config.json").write_text(json.dumps({
                "projects": {str(cwd): "untrusted"}, "theme": "dark", "mouse": False, "session_titles": "off",
            }))
            types = """
default = "primary"
[[provider]]
id = "primary"
name = "Primary fixture"
base_url = "{primary}/old/v1"
auth = "none"
model = "same-model"
models = ["same-model"]

[[provider]]
id = "destination"
name = "Destination fixture"
base_url = "{destination}/new/v1"
auth = "none"
model = "same-model"
models = ["same-model"]
""".format(primary=older, destination=target.url)
            providers = app_home / "providers.toml"
            providers.write_text(types)
            env = {"HOME": str(tmp_path), f"{edition.upper()}_HOME": str(app_home),
                   "FREEHAND_EDITION": edition, "TERM": "xterm-256color", "LANG": "en_US.UTF-8",
                   "NO_PROXY": "127.0.0.1", "PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT / "src")}
            binary = executable(edition)
            ui = Pty([], cwd, env, cols=110, executable=binary)
            try:
                ui.wait_for("Ask anything", 8)
                ui.wait_for("same-model (Primary fixture)", 8)
                frame = len(ui.text)
                ui.send("/models\r")
                wait_after(ui, frame, "Alt+D set default for new chats")
                for provider in ("Primary fixture", "Destination fixture"):
                    # prompt_toolkit and the PTY can each add a carriage return to a rendered row.
                    pattern = row_pattern("same-model", provider).replace(r"\r?$", r"\r*$")
                    wait_after(ui, frame, pattern, rows=True)
                step(ui, "Destination\x1bd",
                     "Default for new chats: same-model (Destination fixture). Current chat unchanged.")
                assert not old_calls and not target.requests
                ui.send("\x04")
                assert ui.wait_exit(8) == 0
            finally:
                ui.close()

            # An installed entry point (or the equivalent package entry point in a source run) observes saved defaults
            # in a fresh process. Only this explicitly provided, synthetic prompt can create a model request.
            argv = [binary] if binary else [sys.executable, "-m", "freehand"]
            result = subprocess.run([*argv, "-p", "confirm the new default fixture route"], cwd=cwd, env=env,
                                    capture_output=True, text=True, timeout=12, check=True)
            assert "default provider used the deliberate fixture prompt" in result.stdout
            assert not old_calls and len(target.requests) == 1
            assert target.requests[0]["model"] == "same-model"
            assert providers.read_text() == types
    finally:
        target.close()
