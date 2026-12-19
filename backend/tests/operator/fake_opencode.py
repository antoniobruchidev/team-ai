#!/usr/bin/env python3
"""Stands in for `opencode` in tests: the HTTP server (`serve`) and the terminal pane (`--server`).

No third-party imports. Environment knobs: OPENCODE_PASSWORD, FAKE_OPENCODE_LOG,
FAKE_OPENCODE_TURN_S (default 0.3), FAKE_OPENCODE_DOWN_FOR_S, FAKE_OPENCODE_STUBBORN=1.
Each request is logged with its answer's status. `POST /test/permission {"session": sid}` (test
only) raises a permission request in that session and returns its id. `POST /test/messages
{"session": sid, "messages": [...]}` (test only) replaces that session's messages; with
`"fail": true` the conversation's requests answer 500, with `"delay": s` they answer that late
(`last_assistant_text`'s, which filter by type, never do).
Like the real server, it keeps the sessions it creates under XDG_DATA_HOME, so a later server on
the same data dir knows them, and pages messages by an opaque cursor that names the last id.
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
from urllib.parse import parse_qsl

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
    for sid, v in saved.items():
        SESSIONS[sid] = {"title": v["title"], "directory": None, "messages": v["messages"], "permissions": []}


def save_sessions() -> None:
    path = _sessions_file()
    if path is None:
        return
    try:
        with open(path, "w") as f:
            json.dump({s: {"title": v["title"], "messages": v["messages"]} for s, v in SESSIONS.items()}, f)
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


def add_message(sid: str, type_: str, **fields) -> None:
    SESSIONS[sid]["messages"].append({"id": "msg_" + uuid.uuid4().hex[:24], "type": type_,
                                      "time": {"created": int(time.time() * 1000)}, **fields})


def finish_turn(sid: str, text: str) -> None:
    with LOCK:
        add_message(sid, "assistant", content=[{"type": "text", "text": f"reply to: {text}"}])
        ACTIVE[sid] = ACTIVE.get(sid, 1) - 1
        if ACTIVE[sid] <= 0:
            del ACTIVE[sid]
            add_message(sid, "idle", outcome="succeeded")
        save_sessions()


def start_turn(sid: str, kind: str, body: dict) -> None:
    text = body.get("text", "")
    add_message(sid, "user" if kind == "prompt" else "synthetic", text=text,
                **{k: body[k] for k in ("metadata", "description") if k in body})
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
        params = dict(parse_qsl(query))
        self._entry = {"method": method, "path": path, "body": body, "query": params}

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

        if path == "/test/messages" and method == "POST":
            with LOCK:
                session = SESSIONS[body["session"]]
                session["messages"] = body.get("messages", session["messages"])
                session["fail"], session["delay"] = body.get("fail"), body.get("delay", 0)
                save_sessions()
            return self._send(200, {"data": {}})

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
                start_turn(sid, rest, body or {})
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
            return self._messages(session, params)
        if rest == "permission" and method == "GET":
            with LOCK:
                return self._send(200, {"data": list(session["permissions"])})
        if rest and rest.startswith("permission/") and rest.endswith("/reply") and method == "POST":
            rid = rest.split("/")[1]
            with LOCK:
                session["permissions"] = [p for p in session["permissions"] if p["id"] != rid]
            return self._send(200, {"data": {}})
        return self._send(404)

    def _messages(self, session: dict, params: dict) -> None:
        if not params.get("type"):
            time.sleep(session.get("delay") or 0)
            if session.get("fail"):
                return self._send(500, {"error": "made up failure"})
        limit, order, after = int(params.get("limit", 50)), params.get("order", "desc"), None
        if not 1 <= limit <= 200:
            return self._send(400, {"_tag": "InvalidRequestError"})
        if params.get("cursor"):
            if "order" in params:
                return self._send(400, {"_tag": "InvalidCursorError"})
            at = json.loads(base64.b64decode(params["cursor"]))
            order, after = at["order"], at["id"]
        with LOCK:
            msgs = [x for x in session["messages"] if params.get("type") in (None, x["type"])]
        if order == "desc":
            msgs.reverse()
        if after is not None:  # a message that is gone has nothing after it
            ids = [x["id"] for x in msgs]
            msgs = msgs[ids.index(after) + 1:] if after in ids else []
        msgs = msgs[:limit]
        # As 2.3.0: a page with messages always names a next one, which may be empty.
        cursor = base64.b64encode(json.dumps({"id": msgs[-1]["id"], "order": order}).encode()).decode() \
            if msgs else None
        self._send(200, {"data": msgs, "cursor": {"previous": None, "next": cursor}})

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
