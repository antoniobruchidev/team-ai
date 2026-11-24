"""Shell handoffs over HTTP and the socket (spec Part 3): who may make, read, list, close and attach,
and the lock on a remote device."""

import queue
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from conftest import OperatorClient, RemoteClient

PW = "correct horse"
OFF = {"error": "shell_off",
       "message": "Shell handoffs are off: set HARNESS_SHELL_HANDOFF=1 in .env and restart TeamAI."}


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("SHELL", "/bin/sh")
    return h


@pytest.fixture
def shell(settings, home):
    settings.shell_handoff = True
    with TestClient(create_app(settings)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        c.app.state.shell_handoffs.home = home
        c.app.state.shell_lock.set_password(PW)
        yield c


def _body(home, command="printf 'a\\nb\\n'; exit 3"):
    return {"command": command, "reason": "Log in", "cwd": str(home)}


def _phone(client, ua="PhoneBrowser/1.0"):
    devices = client.app.state.devices
    device, _ = devices.seen(None, ua, None, quiet=True)
    devices.allow(device, "Phone")
    return RemoteClient(client, device, headers={"User-Agent": ua})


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


def _until(ws, needle: bytes) -> bytes:
    seen = b""
    for _ in range(200):
        seen += _recv(ws.receive_bytes)
        if needle in seen:
            return seen
    raise AssertionError(f"{needle!r} never arrived; got {seen!r}")


def _close_code(ws):
    try:
        _recv(ws.receive_bytes)
    except Exception as exc:  # starlette WebSocketDisconnect
        return getattr(exc, "code", None)
    raise AssertionError("expected close")


def _wait_state(client, hid, state):
    for _ in range(500):
        h = client.get(f"/api/workflows/flow/shell/{hid}").json()
        if h["state"] == state:
            return h
        time.sleep(0.02)
    raise AssertionError(f"never {state}: {h}")


def test_shell_off_is_409(client, operator, tmp_path):
    r = operator.post("/api/workflows/flow/shell", json=_body(tmp_path))
    assert r.status_code == 409 and r.json()["detail"] == OFF


def test_operator_makes_one_and_reads_it(shell, home):
    op = OperatorClient(shell, "flow")
    r = op.post("/api/workflows/flow/shell", json=_body(home))
    assert r.status_code == 201
    h = r.json()
    assert set(h) == {"id", "slug", "command", "reason", "cwd", "state", "exit", "created_at", "ended_at", "tail"}
    assert h["state"] == "waiting" and h["command"] == "printf 'a\\nb\\n'; exit 3"
    assert op.get(f"/api/workflows/flow/shell/{h['id']}").json()["state"] == "waiting"


def test_refusal_is_422(shell, home, tmp_path):
    op = OperatorClient(shell, "flow")
    r = op.post("/api/workflows/flow/shell", json={**_body(home), "cwd": str(tmp_path)})
    assert r.status_code == 422 and r.json()["detail"]["message"]
    r = op.post("/api/workflows/flow/shell", json={**_body(home), "command": "ls\x1b[2J"})
    assert r.status_code == 422


def test_unknown_handoff_is_404(shell):
    r = shell.get("/api/workflows/flow/shell/nope")
    assert r.status_code == 404 and r.json()["detail"] == {
        "error": "unknown_handoff", "message": "No such handoff: TeamAI restarted or it was dropped."}


def test_handoff_of_another_slug_is_404(shell, home):
    hid = OperatorClient(shell, "other").post("/api/workflows/other/shell", json=_body(home)).json()["id"]
    assert shell.get(f"/api/workflows/flow/shell/{hid}").status_code == 404


def test_operator_of_another_slug_is_403(shell, home):
    hid = shell.post("/api/workflows/flow/shell", json=_body(home)).json()["id"]
    other = OperatorClient(shell, "other")
    assert other.post("/api/workflows/flow/shell", json=_body(home)).status_code == 403
    assert other.get(f"/api/workflows/flow/shell/{hid}").status_code == 403
    assert other.get("/api/workflows/flow/shell").status_code == 403
    assert other.delete(f"/api/workflows/flow/shell/{hid}").status_code == 403


def test_operator_cannot_close_or_attach(shell, home):
    op = OperatorClient(shell, "flow")
    hid = op.post("/api/workflows/flow/shell", json=_body(home)).json()["id"]
    assert op.delete(f"/api/workflows/flow/shell/{hid}").status_code == 403
    with op.websocket_connect(f"/ws/shell/{hid}") as ws:
        assert _close_code(ws) == 4403


def test_allowed_in_monitor_mode(shell, home):
    assert shell.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"}).status_code == 200
    r = OperatorClient(shell, "flow").post("/api/workflows/flow/shell", json=_body(home))
    assert r.status_code == 201


def test_this_machine_attaches_runs_and_wakes(shell, home):
    hid = OperatorClient(shell, "flow").post("/api/workflows/flow/shell", json=_body(home)).json()["id"]
    with shell.websocket_connect(f"/ws/shell/{hid}") as ws:
        assert b"Enter to run, Ctrl-C to cancel" in _recv(ws.receive_bytes)
        ws.send_text('{"resize": [100, 30]}')
        ws.send_bytes(b"\r")
        _until(ws, b"[exit 3]")
    h = _wait_state(shell, hid, "exited")
    assert h["exit"] == 3 and h["tail"] == "a\nb"
    listed = shell.get("/api/workflows/flow/shell").json()
    assert [x["id"] for x in listed] == [hid] and listed[0]["command"] is not None


def test_this_machine_closes(shell, home):
    hid = shell.post("/api/workflows/flow/shell", json=_body(home)).json()["id"]
    r = shell.delete(f"/api/workflows/flow/shell/{hid}")
    assert r.status_code == 200 and r.json()["state"] == "closed"


def test_remote_locked(shell, home):
    hid = OperatorClient(shell, "flow").post("/api/workflows/flow/shell", json=_body(home)).json()["id"]
    phone = _phone(shell)
    listed = phone.get("/api/workflows/flow/shell").json()
    assert listed[0]["command"] is None and listed[0]["reason"] is None and listed[0]["locked"] is True
    one = phone.get(f"/api/workflows/flow/shell/{hid}").json()
    assert one["command"] is None and one["locked"] is True
    r = phone.delete(f"/api/workflows/flow/shell/{hid}")
    assert r.status_code == 403 and r.json()["detail"] == {"error": "shell_locked"}
    with phone.websocket_connect(f"/ws/shell/{hid}") as ws:
        assert _close_code(ws) == 4423
    with phone.websocket_connect(f"/ws/shell/{hid}?unlock=wrong") as ws:
        assert _close_code(ws) == 4423
    assert shell.get(f"/api/workflows/flow/shell/{hid}").json()["state"] == "waiting"


def test_remote_unlocked(shell, home):
    hid = OperatorClient(shell, "flow").post("/api/workflows/flow/shell", json=_body(home)).json()["id"]
    phone = _phone(shell)
    token = phone.post("/api/shell/unlock", json={"password": PW}).json()["unlock"]
    hdr = {"X-Shell-Unlock": token}
    listed = phone.get("/api/workflows/flow/shell", headers=hdr).json()
    assert listed[0]["command"] == "printf 'a\\nb\\n'; exit 3" and "locked" not in listed[0]
    with phone.websocket_connect(f"/ws/shell/{hid}?unlock={token}") as ws:
        assert b"Log in" in _recv(ws.receive_bytes)
        ws.send_bytes(b"\r")
        _until(ws, b"[exit 3]")
    second = shell.post("/api/workflows/flow/shell", json=_body(home)).json()["id"]
    r = phone.delete(f"/api/workflows/flow/shell/{second}", headers=hdr)
    assert r.status_code == 200 and r.json()["state"] == "closed"


def test_bus_message_never_carries_the_command(shell, home):
    bus = shell.app.state.workflow_bus
    q = bus.subscribe("flow")
    shell.post("/api/workflows/flow/shell", json=_body(home))
    m = q.get_nowait()
    assert m["type"] == "shell_handoff" and m["handoff"]["command"] is None and m["handoff"]["reason"] is None
    bus.unsubscribe("flow", q)


def test_shutdown_ends_a_running_command(settings, home):
    settings.shell_handoff = True
    with TestClient(create_app(settings)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        hid = c.post("/api/workflows/flow/shell", json=_body(home, "sleep 30")).json()["id"]
        with c.websocket_connect(f"/ws/shell/{hid}") as ws:
            _recv(ws.receive_bytes)
            ws.send_bytes(b"\r")
            _wait_state(c, hid, "running")
        proc = c.app.state.shell_handoffs._get(hid).proc
    assert not proc.alive()
