"""System chooser and browser fallback, without opening a real desktop dialog."""
from __future__ import annotations

import json
import os
import subprocess
import threading

import pytest

from browser_ui import key
import test_web_e2e as e2e
from freehand import server

chrome_page = e2e.chrome_page


def test_folder_uses_literal_names_first(tmp_path):
    hub = server.Hub(tmp_path)
    for name in ('"quoted"', ' leading ', 'folder\n', r'escaped\ name'):
        directory = tmp_path / name
        directory.mkdir()
        assert hub.folder(name) == directory.resolve()
        assert hub.folder(str(directory)) == directory.resolve()


@pytest.mark.parametrize("result", ["success", "cancel", "failure"])
def test_system_dialog_distinguishes_selection_cancellation_and_failure(tmp_path, monkeypatch, result):
    folder = tmp_path / ' leading "quote" and newline\n'
    folder.mkdir()
    hub = server.Hub(tmp_path)
    monkeypatch.setattr(server.sys, "platform", "darwin")
    monkeypatch.setattr(server.shutil, "which", lambda name: f"/usr/bin/{name}")

    def run(command, **kwargs):
        assert command[:2] == ["/usr/bin/osascript", "-e"]
        assert str(folder) not in command[2]
        assert command[3:] == [str(folder)]
        assert kwargs == {"capture_output": True, "timeout": 180}
        if result == "success":
            return subprocess.CompletedProcess(command, 0, os.fsencode(folder) + b"\n", b"")
        if result == "cancel":
            return subprocess.CompletedProcess(command, 0, b"\n", b"")
        return subprocess.CompletedProcess(command, 1, b"", b"picker failed")

    monkeypatch.setattr(server.subprocess, "run", run)
    if result == "failure":
        with pytest.raises(server.ApiError, match="Could not open") as exc:
            hub.pick_folder_native(folder)
        assert exc.value.status == 500
    else:
        assert hub.pick_folder_native(folder) == ({"path": str(folder.resolve())} if result == "success"
                                                  else {"cancelled": True})


@pytest.fixture
def web(tmp_path, chrome_page):
    httpd, hub = server.make_server(tmp_path, 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        chrome_page.navigate(server.address(httpd, hub))
        chrome_page.wait_for("Boolean(view.overview)")
        yield chrome_page, hub
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_add_project_uses_system_chooser_first_and_cancels_cleanly(web, tmp_path, monkeypatch):
    page, hub = web
    chosen = (tmp_path / "folder ")
    chosen.mkdir()
    monkeypatch.setattr(hub, "pick_folder_native", lambda start: {"cancelled": True})
    page.eval("addProject()")
    assert page.eval("!dialog.open && !pickingProject && view.cwd") == str(tmp_path.resolve())
    monkeypatch.setattr(hub, "pick_folder_native", lambda start: {"path": str(chosen)})
    page.eval("addProject()")
    assert page.eval("!dialog.open && !pickingProject && view.cwd") == str(chosen.resolve())
    assert not page.exceptions


def test_fallback_can_be_used_by_keyboard_and_ignores_late_navigation(web, tmp_path, monkeypatch):
    page, hub = web
    late, chosen = tmp_path / "late", tmp_path / "next folder "
    late.mkdir()
    chosen.mkdir()
    monkeypatch.setattr(hub, "pick_folder_native", lambda start: {"supported": False})
    page.set_viewport(360, 640)
    page.eval("window.realApi = api; window.releaseLate = null; api = (path, body) => "
              "path.startsWith('/api/browse-folders?') && path.includes('%2Flate') "
              "? new Promise(resolve => { releaseLate = () => resolve(realApi(path, body)); }) : realApi(path, body)")
    page.eval("void addProject()")
    page.wait_for("dialog.open && !dialog.querySelector('.ink').disabled")
    assert page.eval("dialog.getAttribute('aria-labelledby')") == "folder-picker-title"
    assert page.eval("dialog.getBoundingClientRect().width <= innerWidth - 32")
    path = "dialog.querySelector('.fp-address input')"
    page.eval(f"{path}.focus(); {path}.value = {json.dumps(str(late))}")
    key(page, "Enter")
    page.wait_for("Boolean(releaseLate) && dialog.querySelector('.ink').disabled")
    page.eval(f"{path}.value = {json.dumps(str(chosen))}")
    key(page, "Enter")
    page.wait_for("!dialog.querySelector('.ink').disabled")
    page.eval("releaseLate()")
    assert page.eval(f"{path}.value") == str(chosen.resolve())
    page.eval("dialog.querySelector('.ink').focus()")
    key(page, "Enter")
    page.wait_for(f"view.cwd === {json.dumps(str(chosen.resolve()))} && !dialog.open")
    assert not page.exceptions


def test_failed_folder_open_keeps_session_and_background_refresh_cannot_win(web, tmp_path):
    page, hub = web
    ctl = hub.create(None)
    chosen = tmp_path / "next"
    chosen.mkdir()
    page.eval(f"openSession({json.dumps(ctl.dir.name)})")
    page.eval("setInput('draft in this session')")
    page.eval(f"openFolder({json.dumps(str(tmp_path / 'gone'))})")
    assert page.eval("view.session") == ctl.dir.name
    assert page.eval("input.value") == "draft in this session"
    page.eval("window.realApi = api; api = (path, body) => path.startsWith('/api/state?') && path.includes('%2Fnext') "
              "? new Promise(resolve => setTimeout(() => resolve(realApi(path, body)), 400)) : realApi(path, body)")
    page.eval(f"void openFolder({json.dumps(str(chosen))}); void loadOverview()")
    page.wait_for(f"view.cwd === {json.dumps(str(chosen.resolve()))} && !view.session && !view.opening")
    assert not page.exceptions


def test_browser_folder_drop_offers_the_chooser_instead_of_attaching(web, monkeypatch):
    page, hub = web
    monkeypatch.setattr(hub, "pick_folder_native", lambda start: {"supported": False})
    page.eval("""(() => {
      const folder = new File([], 'Presets');
      const transfer = new DataTransfer();
      transfer.items.add(folder);
      DataTransferItem.prototype.webkitGetAsEntry = () => ({isDirectory: true});
      input.dispatchEvent(new DragEvent('drop', {dataTransfer: transfer, bubbles: true, cancelable: true}));
    })()""")
    page.wait_for("dialog.open && dialog.classList.contains('folder-picker')")
    assert page.eval("view.files.length + attachmentReads.length") == 0
    assert not page.exceptions
