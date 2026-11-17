#!/usr/bin/env python3
"""Stands in for `opencode` in tests: the HTTP server (`serve`) and the terminal pane (`--server`).

No third-party imports. Environment knobs: OPENCODE_PASSWORD, FAKE_OPENCODE_LOG,
FAKE_OPENCODE_TURN_S (default 0.3), FAKE_OPENCODE_DOWN_FOR_S, FAKE_OPENCODE_STUBBORN=1.
Each request is logged with its answer's status. `POST /test/permission {"session": sid}` (test
only) raises a permission request in that session and returns its id.
Like the real server, it keeps the sessions it creates under XDG_DATA_HOME (ids and titles
only), so a later server on the same data dir knows them.
"""

import base64
import json
import os
import re
import signal
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOCK = threading.RLock()  # re-entrant: _send logs while a handler may hold it
SESSIONS: dict[str, dict] = {}  # sid -> {"title", "directory", "messages": [], "permissions": []}
ACTIVE: dict[str, int] = {}  # sid -> turns still running (a steered turn overlaps the first)
STARTED = time.monotonic()


def _sessions_file() -> str | None:
    data = os.environ.get("XDG_DATA_HOME")
    return os.path.join(data, "fake-opencode-sessions.json") if data else None


def load_sessions() -> None:
    path = _sessions_file()
    try:
        with open(path) as f:  # type: ignore[arg-type]
            saved = json.load(f)
    except (OSError, TypeError, ValueError):
        return
    for sid, title in saved.items():
        SESSIONS[sid] = {"title": title, "directory": None, "messages": [], "permissions": []}


def save_sessions() -> None:
    path = _sessions_file()
    if path is None:
        return
    try:
        with open(path, "w") as f:
            json.dump({s: v["title"] for s, v in SESSIONS.items()}, f)
    except OSError:
        pass


def log(entry: dict) -> None:
    path = os.environ.get("FAKE_OPENCODE_LOG")
    if path:
        with LOCK, open(path, "a") as f:
            f.write(json.dumps(entry) + "\n")


def record_env() -> None:
    env = {k: v for k, v in os.environ.items()
           if k == "OPENCODE_CONFIG_CONTENT" or k.startswith("XDG_")}
    env["API_KEY_NAMES"] = sorted(k for k in os.environ if k.endswith("_API_KEY"))
    log({"env": env})


def finish_turn(sid: str, text: str) -> None:
    with LOCK:
        SESSIONS[sid]["messages"].append({
            "id": "msg_" + uuid.uuid4().hex[:24], "type": "assistant",
            "content": [{"type": "text", "text": f"reply to: {text}"}],
        })
        ACTIVE[sid] = ACTIVE.get(sid, 1) - 1
        if ACTIVE[sid] <= 0:
            del ACTIVE[sid]


def start_turn(sid: str, text: str) -> None:
    ACTIVE[sid] = ACTIVE.get(sid, 0) + 1
    timer = threading.Timer(float(os.environ.get("FAKE_OPENCODE_TURN_S", "0.3")),
                            finish_turn, (sid, text))
    timer.daemon = True
    timer.start()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # silence stderr access log
        pass

    _entry: dict | None = None  # this request, logged with the status it is answered with

    def _send(self, status: int, body: dict | None = None) -> None:
        if self._entry is not None:
            log({**self._entry, "status": status})
            self._entry = None
        raw = b"" if status == 204 else json.dumps(body if body is not None else {}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _authed(self) -> bool:
        want = "Basic " + base64.b64encode(
            f"opencode:{os.environ.get('OPENCODE_PASSWORD', '')}".encode()).decode()
        return self.headers.get("Authorization") == want

    def _handle(self, method: str) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw) if raw else None
        except ValueError:
            body = None
        if not self._authed():
            return self._send(401, {"error": "unauthorized"})
        path, _, query = self.path.partition("?")
        self._entry = {"method": method, "path": path, "body": body}
        params = dict(p.split("=", 1) for p in query.split("&") if "=" in p)

        if path == "/api/session" and method == "GET":
            with LOCK:
                return self._send(200, {"data": [{"id": s, "title": v["title"]}
                                                 for s, v in SESSIONS.items()]})
        if path == "/api/session" and method == "POST":
            sid = "ses_" + uuid.uuid4().hex[:26]
            loc = (body or {}).get("location") or {}
            with LOCK:
                SESSIONS[sid] = {"title": (body or {}).get("title", ""),
                                 "directory": loc.get("directory"),
                                 "messages": [], "permissions": []}
                save_sessions()
            return self._send(200, {"data": {"id": sid, "title": SESSIONS[sid]["title"]}})
        if path == "/api/session/active" and method == "GET":
            with LOCK:
                return self._send(200, {"data": {s: {"active": True} for s in ACTIVE}})

        if path == "/test/permission" and method == "POST":
            rid = "per_" + uuid.uuid4().hex[:24]
            with LOCK:
                session = SESSIONS.get((body or {}).get("session"))
                if session is None:
                    return self._send(404, {"error": "session not found"})
                session["permissions"].append({"id": rid, "permission": "bash", "patterns": ["*"]})
            return self._send(200, {"data": {"id": rid}})

        m = re.fullmatch(r"/api/session/([^/]+)(?:/(.+))?", path)
        if not m:
            return self._send(404)
        sid, rest = m.group(1), m.group(2)
        with LOCK:
            session = SESSIONS.get(sid)
        if session is None:
            return self._send(404, {"error": "session not found"})
        if rest is None and method == "GET":
            return self._send(200, {"data": {"id": sid, "title": session["title"]}})
        if rest is None and method == "DELETE":
            with LOCK:
                SESSIONS.pop(sid, None)
                ACTIVE.pop(sid, None)
                save_sessions()
            return self._send(204)
        if rest in ("synthetic", "prompt") and method == "POST":
            down = os.environ.get("FAKE_OPENCODE_DOWN_FOR_S")
            if rest == "synthetic" and down and time.monotonic() - STARTED < float(down):
                return self._send(503, {"error": "unavailable"})
            with LOCK:
                start_turn(sid, (body or {}).get("text", ""))
            return self._send(200, {"data": {}})
        if rest == "model" and method == "POST":  # as 2.3.0: {"model": {"providerID", "id"}}, 204
            ref = (body or {}).get("model")
            if not (isinstance(ref, dict) and ref.get("providerID") and ref.get("id")):
                return self._send(400, {"_tag": "InvalidRequestError", "message": "Expected Model.Ref"})
            with LOCK:
                session["model"] = ref
                save_sessions()
            return self._send(204)
        if rest == "message" and method == "GET":
            with LOCK:
                msgs = list(session["messages"])
            if params.get("type"):
                msgs = [x for x in msgs if x["type"] == params["type"]]
            if params.get("order") == "desc":
                msgs.reverse()
            if params.get("limit", "").isdigit():
                msgs = msgs[: int(params["limit"])]
            return self._send(200, {"data": msgs, "cursor": {"previous": None, "next": None}})
        if rest == "permission" and method == "GET":
            with LOCK:
                return self._send(200, {"data": list(session["permissions"])})
        if rest and rest.startswith("permission/") and rest.endswith("/reply") and method == "POST":
            rid = rest.split("/")[1]
            with LOCK:
                session["permissions"] = [p for p in session["permissions"] if p["id"] != rid]
            return self._send(200, {"data": {}})
        return self._send(404)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_DELETE(self):
        self._handle("DELETE")


def serve(host: str, port: int) -> None:
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    load_sessions()
    record_env()  # after the bind, so the log line also means "listening"
    print(f"fake-opencode listening on {host}:{port}", flush=True)
    server.serve_forever()


def pane(sid: str) -> None:
    print(f"fake-opencode tui {sid}", flush=True)
    for line in sys.stdin:
        sys.stdout.write("echo:" + line)
        sys.stdout.flush()


def main(argv: list[str]) -> None:
    if os.environ.get("FAKE_OPENCODE_STUBBORN") == "1":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    else:
        signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
    if argv and argv[0] == "serve":
        host, port = "127.0.0.1", 0
        for i, a in enumerate(argv):
            if a == "--hostname":
                host = argv[i + 1]
            elif a == "--port":
                port = int(argv[i + 1])
        serve(host, port)
    else:
        sid = argv[argv.index("--session") + 1] if "--session" in argv else ""
        pane(sid)


if __name__ == "__main__":
    main(sys.argv[1:])
