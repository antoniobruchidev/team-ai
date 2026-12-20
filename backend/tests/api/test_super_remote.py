"""The super-operator from a paired device: behind the shell unlock, its terminal output-only, and
the text route. No real claude: the service's launcher is swapped for a fake one."""

import asyncio
import json
import queue
import threading
import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import shell as shell_api
from app.api.superop import DOGS_HERE, THIS_MACHINE
from app.api.voice import TEXT_MAX
from app.main import create_app
from app.operator.agents.claude_code import paste_bytes
from app.shell.lock import IDLE_S, ShellLock
from conftest import OperatorClient, RemoteClient

PW = "correct horse"
LOCKED = {"error": "shell_locked",
          "message": "Unlock the shell on this device first, with the shell password."}


class FakeProc:
    pid = 4242

    def __init__(self):
        self._alive = True
        self._chunks: asyncio.Queue = asyncio.Queue()
        self.writes: list[bytes] = []
        self.size: tuple[int, int] | None = (80, 24)

    def alive(self):
        return self._alive

    async def read(self):
        return await self._chunks.get()

    def write(self, data):
        self.writes.append(data)

    def resize(self, cols, rows):
        self.size = (cols, rows)

    def feed(self, data: bytes) -> None:  # on the app's loop, through the portal
        self._chunks.put_nowait(data)

    async def terminate(self, grace_s=5.0, kill=None):
        self._alive = False
        self._chunks.put_nowait(b"")


class FakeLauncher:
    def __init__(self):
        self.procs: list[FakeProc] = []

    def spawn(self, spec):
        p = FakeProc()
        self.procs.append(p)
        return p


class Clock:
    def __init__(self, t=100.0):
        self.t = t

    def __call__(self):
        return self.t


def _make(settings, tmp_path, **update):
    s = settings.model_copy(update={
        "shell_handoff": True, "claude_sessions_dir": tmp_path / "sessions",
        "super_claude": tmp_path / "ownbin" / "claude",  # never looked up on PATH, never run
        **update})
    return s


@pytest.fixture
def mono():
    return Clock()


def _app(settings, mono):
    c = TestClient(create_app(settings))
    c.__enter__()
    c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
    c.app.state.superop.launcher = FakeLauncher()
    lock = ShellLock(settings.tokens_dir, mono=mono)
    lock.set_password(PW)
    c.app.state.shell_lock = lock
    return c


@pytest.fixture
def app(settings, tmp_path, mono):
    c = _app(_make(settings, tmp_path), mono)
    try:
        yield c
    finally:
        c.__exit__(None, None, None)


def _phone(client):
    devices = client.app.state.devices
    device, _ = devices.seen(None, "PhoneBrowser/1.0", None, quiet=True)
    devices.allow(device, "Phone")
    return RemoteClient(client, device)


def _unlock(phone) -> str:
    r = phone.post("/api/shell/unlock", json={"password": PW})
    assert r.status_code == 200, r.text
    return r.json()["unlock"]


def _proc(client) -> FakeProc:
    return client.app.state.superop.launcher.procs[-1]


def _start_here(client) -> FakeProc:
    r = client.post("/api/super/start")
    assert r.status_code == 200, r.text
    return _proc(client)


def _recv(receive, timeout=10.0):
    box: queue.Queue = queue.Queue()

    def worker():
        try:
            box.put((True, receive()))
        except BaseException as exc:  # noqa: BLE001 - re-raised in the test thread
            box.put((False, exc))

    threading.Thread(target=worker, daemon=True).start()
    try:
        ok, value = box.get(timeout=timeout)
    except queue.Empty:
        raise AssertionError(f"no websocket frame within {timeout} s") from None
    if not ok:
        raise value
    return value


def _close_code(ws):
    for _ in range(100):
        try:
            _recv(ws.receive_bytes)
        except AssertionError:
            raise
        except Exception as exc:  # starlette WebSocketDisconnect
            return getattr(exc, "code", None)
    raise AssertionError("expected close")


def _until(ws, needle: bytes) -> bytes:
    seen = b""
    for _ in range(200):
        msg = _recv(ws.receive)
        seen += msg.get("bytes") or b""
        if needle in seen:
            return seen
    raise AssertionError(f"{needle!r} never arrived; got {seen!r}")


def _wait(pred, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(0.02)
    raise AssertionError("condition not met in time")


# -- start and dogs ------------------------------------------------------------

def test_remote_locked_cannot_start(app):
    r = _phone(app).post("/api/super/start")
    assert r.status_code == 403 and r.json()["detail"] == LOCKED
    assert not app.app.state.superop.is_running()


def test_the_locked_refusal_names_the_error_first_and_says_what_to_do(app):
    r = _phone(app).post("/api/super/start")
    assert r.status_code == 403
    detail = r.json()["detail"]
    assert list(detail) == ["error", "message"]  # the web's isShellLocked reads `error`, apiMessage `message`
    assert detail["error"] == "shell_locked"
    assert detail["message"] == "Unlock the shell on this device first, with the shell password."


def _pending(client):
    phone = RemoteClient(client)
    assert phone.get("/api/super").json()["detail"] == {"error": "device_pending"}  # now it has an id
    assert phone.device
    return phone


def _denied(client):
    phone = _phone(client)
    client.app.state.devices.deny(phone.device)
    return phone


@pytest.mark.parametrize("make, refusal", [(_pending, "device_pending"), (_denied, "device_denied")])
def test_a_pending_or_denied_device_is_refused_the_super_operator(app, make, refusal):
    phone = make(app)
    refused = {"error": refusal}
    r = phone.post("/api/super/start")
    assert r.status_code == 403 and r.json()["detail"] == refused
    assert not app.app.state.superop.is_running()
    proc = _start_here(app)
    r = phone.post("/api/super/dogs", json={"on": True})
    assert r.status_code == 403 and r.json()["detail"] == refused
    assert app.app.state.reviews.on is False
    r = phone.post("/api/super/text", json={"text": "hi"})
    assert r.status_code == 403 and r.json()["detail"] == refused
    assert proc.writes == []
    with phone.websocket_connect("/ws/super/terminal") as ws:
        assert _close_code(ws) == 4409


def test_remote_unlocked_starts(app):
    phone = _phone(app)
    r = phone.post("/api/super/start", headers={"X-Shell-Unlock": _unlock(phone)})
    assert r.status_code == 200, r.text
    assert r.json()["state"] in ("starting", "idle")
    assert app.app.state.superop.is_running()


def test_remote_locked_cannot_let_the_dogs_out(app):
    _start_here(app)
    r = _phone(app).post("/api/super/dogs", json={"on": True})
    assert r.status_code == 403 and r.json()["detail"] == LOCKED
    assert app.app.state.reviews.on is False


def test_remote_unlocked_lets_the_dogs_out(app):
    _start_here(app)
    phone = _phone(app)
    r = phone.post("/api/super/dogs", json={"on": True}, headers={"X-Shell-Unlock": _unlock(phone)})
    assert r.status_code == 200 and r.json()["dogs"] is True


def test_remote_locked_still_stops_and_brings_the_dogs_in(app):
    _start_here(app)
    assert app.post("/api/super/dogs", json={"on": True}).json()["dogs"] is True
    phone = _phone(app)
    assert phone.get("/api/super").status_code == 200
    r = phone.post("/api/super/dogs", json={"on": False})
    assert r.status_code == 200 and r.json()["dogs"] is False
    r = phone.post("/api/super/stop")
    assert r.status_code == 200 and r.json()["state"] == "stopped"


def test_remote_with_shell_handoff_off_is_refused_with_the_machine_message(settings, tmp_path, mono):
    c = _app(_make(settings, tmp_path, shell_handoff=False), mono)
    try:
        phone = _phone(c)
        assert phone.post("/api/shell/unlock", json={"password": PW}).status_code == 409  # no unlock to get
        r = phone.post("/api/super/start")
        assert r.status_code == 403 and r.json()["detail"] == THIS_MACHINE
        _start_here(c)
        r = phone.post("/api/super/dogs", json={"on": True})
        assert r.status_code == 403 and r.json()["detail"] == DOGS_HERE
        r = phone.post("/api/super/text", json={"text": "hi"})
        assert r.status_code == 403 and r.json()["detail"] == THIS_MACHINE
        with phone.websocket_connect("/ws/super/terminal") as ws:
            assert _close_code(ws) == 4403
    finally:
        c.__exit__(None, None, None)


def test_remote_with_device_approval_off_is_refused(settings, tmp_path, mono):
    c = _app(_make(settings, tmp_path, device_approval=False), mono)
    try:
        phone = RemoteClient(c)  # no device: nothing to unlock
        assert phone.get("/api/super").status_code == 200
        r = phone.post("/api/super/start")
        assert r.status_code == 403 and r.json()["detail"] == LOCKED
        _start_here(c)
        r = phone.post("/api/super/dogs", json={"on": True})
        assert r.status_code == 403 and r.json()["detail"] == LOCKED
        r = phone.post("/api/super/text", json={"text": "hi"})
        assert r.status_code == 403 and r.json()["detail"] == LOCKED
    finally:
        c.__exit__(None, None, None)


def test_local_start_and_dogs_work_as_before(app):
    _start_here(app)
    assert app.post("/api/super/dogs", json={"on": True}).json()["dogs"] is True
    assert app.post("/api/super/dogs", json={"on": False}).json()["dogs"] is False


# -- the terminal --------------------------------------------------------------

def test_remote_locked_terminal_closes_4423(app):
    _start_here(app)
    with _phone(app).websocket_connect("/ws/super/terminal") as ws:
        assert _close_code(ws) == shell_api.WS_LOCKED == 4423


def test_remote_unlocked_terminal_streams_output(app):
    proc = _start_here(app)
    app.portal.call(proc.feed, b"before ")
    _wait(lambda: b"before" in app.app.state.superop.scrollback())
    phone = _phone(app)
    with phone.websocket_connect(f"/ws/super/terminal?unlock={_unlock(phone)}") as ws:
        assert json.loads(_recv(ws.receive_text)) == {"size": [80, 24]}
        assert _recv(ws.receive_bytes) == b"before "
        app.portal.call(proc.feed, b"after")
        _until(ws, b"after")


def test_remote_viewer_terminal_drops_what_the_client_sends(app):
    proc = _start_here(app)
    phone = _phone(app)
    with phone.websocket_connect(f"/ws/super/terminal?unlock={_unlock(phone)}") as ws:
        _recv(ws.receive_text)  # the size
        _recv(ws.receive_bytes)  # the scrollback
        ws.send_bytes(b"rm -rf ~\r")
        ws.send_text(json.dumps({"resize": [10, 5]}))
        # Output still flows after both frames were sent: the socket is alive, the frames went nowhere.
        app.portal.call(proc.feed, b"still here")
        _until(ws, b"still here")
    time.sleep(0.2)
    assert proc.writes == [] and proc.size == (80, 24)


def test_remote_browser_that_asks_to_type_types(app):
    """The web page opens its terminal with `type=1`; the phone app does not, and stays a viewer."""
    proc = _start_here(app)
    phone = _phone(app)
    with phone.websocket_connect(f"/ws/super/terminal?type=1&unlock={_unlock(phone)}") as ws:
        _recv(ws.receive_text)
        _recv(ws.receive_bytes)
        ws.send_bytes(b"hello\r")
        ws.send_text(json.dumps({"resize": [100, 30]}))
        _wait(lambda: proc.writes == [b"hello\r"] and proc.size == (100, 30))


def test_a_viewer_is_told_when_another_window_resizes_the_terminal(app):
    """Output after a resize is drawn for the new size: the phone must draw it at that size too."""
    proc = _start_here(app)
    phone, laptop = _phone(app), _phone(app)
    with phone.websocket_connect(f"/ws/super/terminal?unlock={_unlock(phone)}") as viewer, \
            laptop.websocket_connect(f"/ws/super/terminal?type=1&unlock={_unlock(laptop)}") as browser:
        for ws in (viewer, browser):
            assert json.loads(_recv(ws.receive_text)) == {"size": [80, 24]}
            _recv(ws.receive_bytes)
        browser.send_text(json.dumps({"resize": [100, 30]}))
        _wait(lambda: proc.size == (100, 30))
        app.portal.call(proc.feed, b"redrawn")
        assert json.loads(_recv(viewer.receive_text)) == {"size": [100, 30]}
        assert _recv(viewer.receive_bytes) == b"redrawn"
        # The window that resized knows its size: an echo could undo a newer one while it is dragged.
        assert _recv(browser.receive_bytes) == b"redrawn"
        app.portal.call(proc.feed, b"more")
        assert _recv(viewer.receive_bytes) == b"more"  # told once


def test_asking_to_type_needs_the_unlock(app):
    _start_here(app)
    with _phone(app).websocket_connect("/ws/super/terminal?type=1") as ws:
        assert _close_code(ws) == 4423


def test_remote_keys_after_the_unlock_lapsed_are_not_typed(app, mono, monkeypatch):
    monkeypatch.setattr(shell_api, "CHECK_S", 60)  # the keystroke's own check is what refuses it
    proc = _start_here(app)
    phone = _phone(app)
    with phone.websocket_connect(f"/ws/super/terminal?type=1&unlock={_unlock(phone)}") as ws:
        _recv(ws.receive_text)
        _recv(ws.receive_bytes)
        mono.t += IDLE_S + 1
        ws.send_text(json.dumps({"resize": [10, 5]}))
        ws.send_bytes(b"rm -rf ~\r")
        assert _close_code(ws) == 4423
    assert proc.writes == [] and proc.size == (80, 24)


def test_remote_typing_keeps_the_unlock_alive(app, mono):
    proc = _start_here(app)
    phone = _phone(app)
    with phone.websocket_connect(f"/ws/super/terminal?type=1&unlock={_unlock(phone)}") as ws:
        _recv(ws.receive_text)
        _recv(ws.receive_bytes)
        for n in range(1, 4):
            mono.t += IDLE_S - 10
            ws.send_bytes(b"x")
            _wait(lambda n=n: len(proc.writes) == n)


def test_remote_terminal_closes_when_the_unlock_lapses(app, mono, monkeypatch):
    monkeypatch.setattr(shell_api, "CHECK_S", 0.1)
    _start_here(app)
    phone = _phone(app)
    with phone.websocket_connect(f"/ws/super/terminal?unlock={_unlock(phone)}") as ws:
        _recv(ws.receive_text)
        _recv(ws.receive_bytes)
        mono.t += IDLE_S + 1
        assert _close_code(ws) == 4423


def test_local_terminal_still_types(app):
    proc = _start_here(app)
    with app.websocket_connect("/ws/super/terminal") as ws:
        _recv(ws.receive_text)
        _recv(ws.receive_bytes)
        ws.send_bytes(b"hello\r")
        ws.send_text(json.dumps({"resize": [100, 30]}))
        _wait(lambda: proc.writes == [b"hello\r"] and proc.size == (100, 30))


# -- text ----------------------------------------------------------------------

def test_super_text_is_pasted_with_enter(app):
    proc = _start_here(app)
    phone = _phone(app)
    r = phone.post("/api/super/text", json={"text": "check the build"}, headers={"X-Shell-Unlock": _unlock(phone)})
    assert r.status_code == 204, r.text
    assert proc.writes == [paste_bytes("check the build"), b"\r"]
    assert app.post("/api/super/text", json={"text": "from here"}).status_code == 204
    assert proc.writes[2:] == [paste_bytes("from here"), b"\r"]


def test_super_text_strips_escapes(app):
    proc = _start_here(app)
    assert app.post("/api/super/text", json={"text": "hi\x1b[2J\x03there"}).status_code == 204
    assert proc.writes == [b"\x1b[200~hi[2Jthere\x1b[201~", b"\r"]


def test_super_text_length_and_blank(app):
    proc = _start_here(app)
    r = app.post("/api/super/text", json={"text": " " * (TEXT_MAX + 1)})
    assert r.status_code == 413  # the length check first, even for a blank text
    assert app.post("/api/super/text", json={"text": " \n\t "}).status_code == 422
    # Only control characters: the paste would carry nothing, so it is blank too (no bare Enter).
    assert app.post("/api/super/text", json={"text": "\x1b"}).status_code == 422
    assert app.post("/api/super/text", json={"text": "\x1b\x03 \x7f\x9b"}).status_code == 422
    assert app.post("/api/super/text", json={"text": "x" * TEXT_MAX}).status_code == 204
    assert proc.writes == [paste_bytes("x" * TEXT_MAX), b"\r"]


def test_super_text_remote_locked_is_403(app):
    proc = _start_here(app)
    r = _phone(app).post("/api/super/text", json={"text": "hi"})
    assert r.status_code == 403 and r.json()["detail"] == LOCKED
    assert proc.writes == []


def test_super_text_when_stopped_is_409(app):
    r = app.post("/api/super/text", json={"text": "hi"})
    assert r.status_code == 409 and r.json()["detail"] == "the super-operator is not running"


def test_super_text_refuses_operator_and_super_tokens(app):
    proc = _start_here(app)
    from runs_helpers import human_workflow

    human_workflow(app, name="flow")
    op = OperatorClient(app, "flow")
    assert op.post("/api/super/text", json={"text": "hi"}).status_code == 403
    token = (app.app.state.settings.tokens_dir / "super" / "token").read_text()
    r = app.post("/api/super/text", json={"text": "hi"}, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401
    assert proc.writes == []


def test_two_texts_do_not_interleave(app):
    proc = _start_here(app)
    service = app.app.state.superop

    async def both():
        await asyncio.gather(service.say("A"), service.say("B"))

    app.portal.call(both)
    assert proc.writes == [paste_bytes("A"), b"\r", paste_bytes("B"), b"\r"]


# -- menu keys -------------------------------------------------------------------

def test_super_key_answers_a_menu(app):
    """A tap on the phone's menu button: the digit (or Esc) is written as one keystroke."""
    proc = _start_here(app)
    phone = _phone(app)
    r = phone.post("/api/super/key", json={"key": "1"}, headers={"X-Shell-Unlock": _unlock(phone)})
    assert r.status_code == 204, r.text
    assert app.post("/api/super/key", json={"key": "esc"}).status_code == 204
    assert proc.writes == [b"1", b"\x1b"]


def test_super_key_takes_only_menu_keys(app):
    proc = _start_here(app)
    for key in ("0", "10", "\r", "a", ""):
        assert app.post("/api/super/key", json={"key": key}).status_code == 422
    assert proc.writes == []


def test_super_key_remote_locked_is_403(app):
    proc = _start_here(app)
    r = _phone(app).post("/api/super/key", json={"key": "1"})
    assert r.status_code == 403 and r.json()["detail"] == LOCKED
    assert proc.writes == []


def test_super_key_when_stopped_is_409(app):
    assert app.post("/api/super/key", json={"key": "1"}).status_code == 409


# -- the conversation ----------------------------------------------------------

FEED = "/ws/super/transcript"
SID = "11111111-2222-3333-4444-555555555555"


def _rec(type_, uuid, parent=None, **more):
    return {"type": type_, "uuid": uuid, "parentUuid": parent, "isSidechain": False,
            "timestamp": "2027-01-15T08:00:00.000Z", **more}


def typed(uuid, text, parent=None):
    return _rec("user", uuid, parent, message={"role": "user", "content": text},
                origin={"kind": "human"}, promptSource="typed")


def said(uuid, text, parent=None):
    return _rec("assistant", uuid, parent, message={"role": "assistant", "content": [{"type": "text", "text": text}]})


def operator_to_super(text, kind="operator", uuid="w1", parent=None):
    from app.superop.service import frame

    made = frame({"id": 3, "workflow_slug": "demo", "kind": kind, "text": text})
    attrs = " ".join(f'{k}="{v}"' for k, v in made["meta"].items())
    body = f'<channel source="super" {attrs}>\n{made["content"]}\n</channel>'
    return _rec("user", uuid, parent, isMeta=True, origin={"kind": "channel", "server": "super"},
                promptSource="system", message={"role": "user", "content": body})


def data(*records):
    return "".join(json.dumps(r) + "\n" for r in records).encode()


@pytest.fixture
def quick(monkeypatch):
    from app.superop import service

    monkeypatch.setattr(service, "FOLLOW_S", 0.05)
    monkeypatch.setattr(service, "ERROR_WAIT_S", 0.05)


def _file(tmp_path) -> Path:
    folder = tmp_path / "projects" / "-srv-demo"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{SID}.jsonl"


def _session_file(tmp_path, status="idle") -> None:
    (tmp_path / "sessions").mkdir(exist_ok=True)
    (tmp_path / "sessions" / "4242.json").write_text(json.dumps({"sessionId": SID, "status": status}))


def _say(tmp_path, *records) -> None:
    with _file(tmp_path).open("ab") as f:
        f.write(data(*records))


def _next(ws, timeout=10.0) -> dict:
    return json.loads(_recv(ws.receive_text, timeout))


def _texts_until(ws, text: str) -> list[dict]:
    """Frames until an entry with this text has arrived; returns the entries seen."""
    seen = []
    for _ in range(50):
        frame = _next(ws)
        seen += frame.get("entries", [])
        if any(e.get("text") == text for e in seen):
            return seen
    raise AssertionError(f"{text!r} never arrived")


def _feed_closed(ws) -> int:
    for _ in range(50):
        msg = _recv(ws.receive)
        if msg["type"] == "websocket.close":
            return msg["code"]
    raise AssertionError("expected close")


def test_this_machine_gets_the_conversation(app, tmp_path, quick):
    _session_file(tmp_path)
    _say(tmp_path, typed("u1", "Hello Super"))
    _start_here(app)
    with app.websocket_connect(FEED) as ws:
        seen = _texts_until(ws, "Hello Super")
        assert seen[0]["kind"] == "owner"
        _say(tmp_path, said("a1", "Hello owner", "u1"))
        assert _texts_until(ws, "Hello owner")[-1]["kind"] == "say"


def test_messages_from_operators_and_teamai_are_events(app, tmp_path, quick):
    _session_file(tmp_path)
    _start_here(app)
    _say(tmp_path, operator_to_super("The run is ready."),
         operator_to_super("Run r1 failed.", kind="run_failed", uuid="w2", parent="w1"))
    with app.websocket_connect(FEED) as ws:
        seen = _texts_until(ws, "TeamAI notice (run_failed): Run r1 failed.")
    assert [e["kind"] for e in seen if e["kind"] != "owner"] == ["event", "event"]


def test_remote_locked_feed_closes_4423(app, tmp_path, quick):
    _start_here(app)
    with _phone(app).websocket_connect(FEED) as ws:
        assert _feed_closed(ws) == 4423


def test_remote_with_shell_handoff_off_is_closed_4403(settings, tmp_path, mono, quick):
    c = _app(_make(settings, tmp_path, shell_handoff=False), mono)
    try:
        _start_here(c)
        with _phone(c).websocket_connect(FEED) as ws:
            assert _feed_closed(ws) == 4403
    finally:
        c.__exit__(None, None, None)


def test_remote_unlocked_gets_the_conversation(app, tmp_path, quick):
    _session_file(tmp_path)
    _say(tmp_path, typed("u1", "Hello Super"))
    _start_here(app)
    phone = _phone(app)
    with phone.websocket_connect(f"{FEED}?unlock={_unlock(phone)}") as ws:
        _texts_until(ws, "Hello Super")


def test_a_lapsed_unlock_closes_the_feed_before_anything_more(app, tmp_path, mono, quick):
    _session_file(tmp_path)
    _say(tmp_path, typed("u1", "Hello Super"))
    _start_here(app)
    phone = _phone(app)
    with phone.websocket_connect(f"{FEED}?unlock={_unlock(phone)}") as ws:
        _texts_until(ws, "Hello Super")
        mono.t += IDLE_S + 1
        _say(tmp_path, said("a1", "Secret after the lapse", "u1"))
        for _ in range(50):
            msg = _recv(ws.receive)
            assert "Secret after the lapse" not in (msg.get("text") or "")
            if msg["type"] == "websocket.close":
                assert msg["code"] == 4423
                break
        else:
            raise AssertionError("not closed")


def test_opening_and_watching_do_not_keep_the_unlock_alive(app, tmp_path, mono, quick):
    _session_file(tmp_path)
    _say(tmp_path, typed("u1", "Hello Super"))
    _start_here(app)
    phone = _phone(app)
    unlock = _unlock(phone)
    mono.t += IDLE_S - 10
    with phone.websocket_connect(f"{FEED}?unlock={unlock}") as ws:  # opening is not activity
        _texts_until(ws, "Hello Super")
        mono.t += 20  # past the idle time since the unlock, though within it since the opening
        _say(tmp_path, said("a1", "Later", "u1"))
        assert _feed_closed(ws) == 4423


def test_only_the_owner_watches_super(app, tmp_path, quick):
    _start_here(app)
    state = app.app.state
    token = (state.settings.tokens_dir / "super" / "token").read_text()
    nobody = TestClient(app.app)
    state.settings.workflows_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(Path(__file__).resolve().parents[3] / "workflows" / "example-loop.json",
                state.settings.workflows_dir / "flow.json")
    tv, _ = state.tv_tokens.issue("flow")
    for bearer in (token, state.tokens.issue_box("flow", "box"), tv):
        with nobody.websocket_connect(FEED, headers={"Authorization": f"Bearer {bearer}"}) as ws:
            assert _feed_closed(ws) == 4401
    with OperatorClient(app, "flow").websocket_connect(FEED) as ws:
        assert _feed_closed(ws) == 4403


def test_stop_ends_the_follower_and_forgets_the_conversation(app, tmp_path, quick):
    _session_file(tmp_path)
    _say(tmp_path, typed("u1", "Hello Super"))
    _start_here(app)
    store = app.app.state.super_transcript
    _wait(lambda: store.epoch("super"))
    assert app.post("/api/super/stop").status_code == 200
    assert store.epoch("super") == 0
    _say(tmp_path, said("a1", "After stop", "u1"))
    time.sleep(0.3)
    assert store.epoch("super") == 0


def test_a_session_that_ends_by_itself_forgets_the_conversation(app, tmp_path, quick):
    _session_file(tmp_path)
    _say(tmp_path, typed("u1", "Hello Super"))
    proc = _start_here(app)
    store = app.app.state.super_transcript
    _wait(lambda: store.epoch("super"))
    proc._alive = False
    app.portal.call(proc.feed, b"")
    _wait(lambda: store.epoch("super") == 0)


def test_an_error_in_the_loop_does_not_touch_the_session(app, tmp_path, quick, monkeypatch):
    from app.transcript import claude

    real = claude.Follower.read
    calls = []

    def flaky(self, sid):
        calls.append(sid)
        if len(calls) == 1:
            raise RuntimeError("secret conversation text")
        return real(self, sid)

    monkeypatch.setattr(claude.Follower, "read", flaky)
    _session_file(tmp_path)
    _say(tmp_path, typed("u1", "Hello Super"))
    proc = _start_here(app)
    _wait(lambda: app.app.state.super_transcript.epoch("super"))
    assert proc.alive() and len(calls) >= 2


def test_two_reads_never_run_at_once(app, tmp_path, quick, monkeypatch):
    from app.transcript import claude

    live, worst = [0], [0]

    def slow(self, sid):
        live[0] += 1
        worst[0] = max(worst[0], live[0])
        time.sleep(0.2)
        live[0] -= 1
        return []

    monkeypatch.setattr(claude.Follower, "read", slow)
    _session_file(tmp_path)
    _start_here(app)
    time.sleep(0.8)
    assert worst[0] == 1


def test_status_says_when_super_waits(app, tmp_path):
    assert app.get("/api/super").json()["waiting"] is False
    _start_here(app)
    _session_file(tmp_path, "waiting")
    assert app.get("/api/super").json()["waiting"] is True
    _session_file(tmp_path, "busy")
    assert app.get("/api/super").json()["waiting"] is False


def test_asking_for_a_step_does_not_keep_the_unlock_alive(app, tmp_path, mono, quick):
    _session_file(tmp_path)
    ran = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}
    result = {"type": "tool_result", "tool_use_id": "t1", "content": "notes.md"}
    _say(tmp_path, typed("u1", "Hello Super"),
         _rec("assistant", "a1", "u1", message={"role": "assistant", "content": [ran]}),
         _rec("user", "r1", "a1", message={"role": "user", "content": [result]}))
    _start_here(app)
    store = app.app.state.super_transcript
    _wait(lambda: store.epoch("super"))
    step, = [e["id"] for e in store.page("super")["entries"] if e["kind"] == "step"]
    phone = _phone(app)
    with phone.websocket_connect(f"{FEED}?unlock={_unlock(phone)}") as ws:
        epoch = _next(ws)["epoch"]
        mono.t += IDLE_S - 10
        ws.send_text(json.dumps({"step": step, "epoch": epoch}))
        while (answer := _next(ws))["type"] != "step":
            pass
        assert "ls" in answer["input"] and answer["output"] == "notes.md"
        mono.t += 20
        _say(tmp_path, said("a2", "Later", "r1"))
        assert _feed_closed(ws) == 4423


def test_a_restart_after_stop_gets_a_fresh_list(app, tmp_path, quick):
    _session_file(tmp_path)
    _say(tmp_path, typed("u1", "Hello Super"))
    _start_here(app)
    store = app.app.state.super_transcript
    _wait(lambda: store.epoch("super"))
    app.post("/api/super/stop")
    assert store.epoch("super") == 0
    _start_here(app)
    _wait(lambda: store.epoch("super"))
    assert [e["id"] for e in store.page("super")["entries"]] == ["u1"]


def test_a_quickly_ended_resumed_session_stays_cleared(app, tmp_path, quick):
    _session_file(tmp_path)
    run_store = app.app.state.run_store
    app.portal.call(run_store.tg_state_set, "super_session_id", SID)
    proc = _start_here(app)
    proc._alive = False
    app.portal.call(proc.feed, b"")
    _wait(lambda: not app.app.state.superop.is_running())
    time.sleep(0.3)  # the follower, were it still running, would write the id back
    assert app.portal.call(run_store.tg_state_get, "super_session_id") is None


def test_an_error_sends_the_start_again_and_is_logged_once_per_kind(app, tmp_path, quick, monkeypatch, caplog):
    from app.transcript import claude

    real = claude.Follower.read
    calls = []

    def flaky(self, sid):
        calls.append(sid)
        frames = real(self, sid)
        if len(calls) <= 3:
            raise RuntimeError("secret conversation text")  # its frames are lost
        return frames

    monkeypatch.setattr(claude.Follower, "read", flaky)
    _session_file(tmp_path)
    _say(tmp_path, typed("u1", "Hello Super"))
    _start_here(app)
    store = app.app.state.super_transcript
    _wait(lambda: store.epoch("super") and [e["id"] for e in store.page("super")["entries"]] == ["u1"])
    warned = [r for r in caplog.records if "following its conversation failed" in r.getMessage()]
    assert len(warned) == 1 and "secret" not in caplog.text


def test_the_session_file_is_read_off_the_loop_and_once_per_status(app, tmp_path, quick, monkeypatch):
    service = app.app.state.superop
    loop_thread = app.portal.call(threading.get_ident)
    seen = []
    real = service._session_file

    def spy(pid):
        seen.append(threading.get_ident())
        return real(pid)

    monkeypatch.setattr(service, "_session_file", spy)
    _session_file(tmp_path)
    _start_here(app)
    _wait(lambda: any(t != loop_thread for t in seen))
    time.sleep(0.2)
    before = len(seen)
    app.get("/api/super")
    new = [t for t in seen[before:] if t == loop_thread]
    assert 1 <= len(new) <= 1 + (len(seen) - before - 1)  # status read it once (the follower may too, in a thread)
