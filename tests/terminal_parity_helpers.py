"""Loopback catalog and pseudo-terminal fixtures shared by the Python tests."""
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
from threading import Event, Thread
from time import monotonic, sleep


SHARED_MODEL = "shared-model"

LIVE_MODEL = "only-new-model"

KEY = "only-synthetic-hidden-key-4258"

@contextmanager
def catalogs(*, block=False, fail_first=False):
    """Serve the candidate catalog and record even unexpected requests to either route."""
    requests = []
    got_request = Event()
    allow_reply = Event()
    if not block:
        allow_reply.set()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, status, data):
            body = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            with suppress(BrokenPipeError, ConnectionResetError):
                self.wfile.write(body)

        def do_GET(self):
            requests.append((self.command, self.path, self.headers.get("Authorization")))
            if self.path != "/new/v1/models":
                return self.respond(404, {"error": "unexpected catalog"})
            got_request.set()
            if not allow_reply.wait(8):
                return self.respond(503, {"error": "fixture timed out"})
            if fail_first and len(requests) == 1:
                return self.respond(401, {"error": {"message": f"reflected credential {KEY}"}})
            return self.respond(200, {"data": [
                {"id": SHARED_MODEL, "name": "Upstream label is not a provider name"}, {"id": LIVE_MODEL},
            ]})

        def do_POST(self):
            requests.append((self.command, self.path, self.headers.get("Authorization")))
            self.respond(405, {"error": "no completion requests expected"})

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests, got_request, allow_reply
        finally:
            allow_reply.set()
            server.shutdown()
            worker.join(timeout=3)

def wait_after(ui, begin, marker, *, rows=False):
    """Wait for a new frame, not matching a stale occurrence earlier in scrollback."""
    end = monotonic() + 8
    while monotonic() < end and ui.proc.poll() is None:
        text = ui.text[begin:]
        if (re.search(marker, text) if rows else marker in text):
            return
        sleep(0.03)
    raise AssertionError(f"{marker!r} did not appear in the new frame:\n{ui.text[begin:][-2200:]}")

def step(ui, keys, marker):
    begin = len(ui.text)
    ui.send(keys)
    wait_after(ui, begin, marker)

def row_pattern(model, provider):
    return rf"(?m)^[ ❯]*{re.escape(model)}[ \t]+{re.escape(provider)}[ \t]*\r?$"


def terminal_fixture(root, edition, fake):
    root.mkdir()
    data = root / "app"
    data.mkdir(mode=0o700)
    (data / "config.json").write_text(json.dumps({
        "projects": {str(root): "trusted"}, "theme": "dark", "mouse": False, "session_titles": "off",
    }))
    (data / "providers.toml").write_text(
        f"[[provider]]\nid='fixture'\nname='Fixture'\nbase_url='{fake.url}'\n"
        "model='demo-model'\nauth='none'\nmodels=['demo-model','other-model']\n"
    )
    pythonpath = Path(__file__).resolve().parents[1] / "src"
    return {"PATH": os.environ["PATH"], "HOME": str(root), "PYTHONPATH": str(pythonpath),
            "TERM": "xterm-256color", "LANG": "en_US.UTF-8", "NO_PROXY": "127.0.0.1",
            "FREEHAND_EDITION": edition, f"{edition.upper()}_HOME": str(data)}
