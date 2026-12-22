import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.installer import service, subscription, vpn

from .fakes import made_paths


@pytest.fixture(autouse=True)
def _not_this_computer(tmp_path, monkeypatch):
    """No test here reaches the TeamAI that may run on this computer, its home folder or its /etc."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(service, "BASE", "http://127.0.0.1:1")  # nothing listens there
    monkeypatch.setattr(service, "POLL_S", 0.01)
    monkeypatch.setattr(service, "START_TIMEOUT_S", 5)
    monkeypatch.setattr(service, "SYSTEM_ROOT", tmp_path / "system")
    monkeypatch.setattr(subscription, "_open", _no_network)
    monkeypatch.setattr(vpn, "_fetch", _no_network)


def _no_network(address):
    raise AssertionError(f"a test tried to download {address}")


@pytest.fixture
def paths(tmp_path):
    """The program and its settings as the first stage leaves them."""
    made = made_paths(tmp_path)
    (made.app / "backend").mkdir(parents=True)
    (made.app / "backend/pyproject.toml").write_text('[project]\nname = "x"\nversion = "0.4.0"\n')
    (made.app / "workflows").mkdir(mode=0o755)
    (made.app / ".env.example").write_text("OPENAI_API_KEY=\n")
    return made


@pytest.fixture
def system_root(tmp_path):
    """An Ubuntu 24.04 whose passt brings its own profile for pasta, and bwrap none."""
    root = tmp_path / "system"
    (root / "etc/apparmor.d").mkdir(parents=True)
    (root / "etc/os-release").write_text('NAME="Ubuntu"\nID=ubuntu\nVERSION_ID="24.04"\n')
    (root / "etc/apparmor.d/usr.bin.pasta").write_text("profile pasta /usr/bin/pasta{,.avx2} {\n}\n")
    return root


class TeamAI:
    """A program that answers as TeamAI does. `requests` holds (method, path, token, body)."""

    def __init__(self):
        self.token = "owner-token-1"
        self.sandbox = {"available": True, "network": True, "reason": None, "network_reason": None}
        self.answers: dict[str, object] = {"/api/workflows": []}
        self.requests: list[tuple] = []


@pytest.fixture
def teamai(monkeypatch):
    state = TeamAI()

    class Handler(BaseHTTPRequestHandler):
        def answer(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            token = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
            state.requests.append((self.command, self.path, token, json.loads(body) if body else None))
            if self.path == "/healthz":
                code, reply = 200, {"ok": True}
            elif token != state.token:
                code, reply = 401, {"detail": f"not signed in: {token}"}
            else:
                reply = state.sandbox if self.path == "/api/sandbox" else state.answers.get(self.path)
                code = 404 if reply is None else 200
            data = b"" if reply is None else json.dumps(reply).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = answer

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    monkeypatch.setattr(service, "BASE", f"http://127.0.0.1:{server.server_port}")
    yield state
    server.shutdown()
    server.server_close()
