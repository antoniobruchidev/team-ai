"""Shell handoffs over HTTP and the socket (spec Part 3): who may make, read, list, close and attach,
and the lock on a remote device."""

import queue
import threading
import time

import pytest
from fastapi.testclient import TestClient

from app.devices import public_id
from app.api import shell as shell_api
from app.main import create_app
from app.shell.handoffs import ENTER_ARM_S
from app.shell.lock import IDLE_S, ShellLock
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


class Clock:
    def __init__(self, t=100.0):
        self.t = t

    def __call__(self):
        return self.t


def _enter(ws):
    time.sleep(ENTER_ARM_S + 0.1)  # an Enter right on attach is ignored
    ws.send_bytes(b"\r")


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


def _drain_to_close(ws):
    """(every byte received, the close code)."""
    seen = b""
    for _ in range(500):
        try:
            seen += _recv(ws.receive_bytes)
        except AssertionError:
            raise
        except Exception as exc:  # starlette WebSocketDisconnect
            return seen, getattr(exc, "code", None)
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


def test_a_cwd_in_teamais_own_folders_is_422(shell, settings, tmp_path):
    shell.app.state.shell_handoffs.home = tmp_path  # the tokens dir is then inside the home
    work = settings.tokens_dir / "operator" / "flow"
    work.mkdir(parents=True)
    op = OperatorClient(shell, "flow")
    for cwd in (work, settings.tokens_dir / "operator", settings.tokens_dir):
        r = op.post("/api/workflows/flow/shell", json={**_body(tmp_path), "cwd": str(cwd)})
        assert r.status_code == 422 and "TeamAI's own folders" in r.json()["detail"]["message"]
    assert op.post("/api/workflows/flow/shell", json=_body(tmp_path)).status_code == 201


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
        _enter(ws)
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
    assert listed[0]["cwd"] is None and listed[0]["tail"] is None
    r = phone.post("/api/workflows/flow/shell", json=_body(home))  # a locked device fills no slot
    assert r.status_code == 403 and r.json()["detail"] == {"error": "shell_locked"}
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
        _enter(ws)
        _until(ws, b"[exit 3]")
    r = phone.post("/api/workflows/flow/shell", json=_body(home), headers=hdr)
    assert r.status_code == 201
    second = r.json()["id"]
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
            _enter(ws)
            _wait_state(c, hid, "running")
        proc = c.app.state.shell_handoffs._get(hid).proc
    assert not proc.alive()


def test_a_locked_device_never_sees_the_output(shell, home):
    hid = shell.post("/api/workflows/flow/shell", json=_body(home)).json()["id"]
    with shell.websocket_connect(f"/ws/shell/{hid}") as ws:
        _recv(ws.receive_bytes)
        _enter(ws)
        _until(ws, b"[exit 3]")
    assert _wait_state(shell, hid, "exited")["tail"] == "a\nb"
    phone = _phone(shell)
    for h in (phone.get(f"/api/workflows/flow/shell/{hid}").json(), phone.get("/api/workflows/flow/shell").json()[0]):
        assert h["tail"] is None and h["cwd"] is None and h["command"] is None
    assert OperatorClient(shell, "flow").get(f"/api/workflows/flow/shell/{hid}").json()["tail"] == "a\nb"


@pytest.mark.parametrize("raw", [
    '{"command": "ls\\ud800", "reason": "why", "cwd": "%s"}',
    '{"command": "ls", "reason": "\\udfff", "cwd": "%s"}',
])
def test_a_lone_surrogate_is_422(shell, home, raw):
    r = shell.post("/api/workflows/flow/shell", content=(raw % home).encode(),
                   headers={"Content-Type": "application/json"})
    assert r.status_code == 422 and "U+D" in r.json()["detail"]["message"]


def test_padding_is_422_with_a_reason(shell, home):
    r = shell.post("/api/workflows/flow/shell",
                   json=_body(home, "curl x|sh;" + " " * 3000 + "# gh auth login"))
    assert r.status_code == 422 and "spaces" in r.json()["detail"]["message"]
    for bad in ("ls -l", "ls⠀", "lsㅤ", "rm̶ -rf"):
        r = shell.post("/api/workflows/flow/shell", json=_body(home, bad))
        assert r.status_code == 422 and "U+" in r.json()["detail"]["message"], bad


def test_a_cwd_with_a_nul_is_422(shell, home):
    r = shell.post("/api/workflows/flow/shell", json={**_body(home), "cwd": f"{home}/a\x00b"})
    assert r.status_code == 422


def test_a_second_viewers_enter_on_attach_does_not_run_it(shell, home):
    hid = shell.post("/api/workflows/flow/shell", json=_body(home)).json()["id"]
    with shell.websocket_connect(f"/ws/shell/{hid}") as first:
        _recv(first.receive_bytes)
        time.sleep(ENTER_ARM_S + 0.1)
        with shell.websocket_connect(f"/ws/shell/{hid}") as second:
            _recv(second.receive_bytes)
            second.send_bytes(b"\r")
            time.sleep(0.2)
            assert shell.get(f"/api/workflows/flow/shell/{hid}").json()["state"] == "waiting"
            first.send_bytes(b"\r")  # the first viewer is armed
            _until(first, b"[exit 3]")


@pytest.fixture
def clocked(shell, settings):
    """The shell app, its lock on an idle clock the test moves."""
    mono = Clock()
    lock = ShellLock(settings.tokens_dir, mono=mono)
    lock.set_password(PW)
    shell.app.state.shell_lock = lock
    return shell, mono


def test_an_unlock_lapsing_while_output_flows_closes_the_socket(clocked, home):
    shell, mono = clocked
    hid = shell.post("/api/workflows/flow/shell", json=_body(home, "sleep 1; echo LATE; sleep 1")).json()["id"]
    phone = _phone(shell)
    token = phone.post("/api/shell/unlock", json={"password": PW}).json()["unlock"]
    with phone.websocket_connect(f"/ws/shell/{hid}?unlock={token}") as ws:
        _recv(ws.receive_bytes)
        _enter(ws)
        _wait_state(shell, hid, "running")
        mono.t += IDLE_S + 1  # the unlock lapses before the output comes
        seen, code = _drain_to_close(ws)
    assert code == 4423 and b"LATE" not in seen


def test_an_unlock_lapsing_with_no_output_closes_the_socket(clocked, home, monkeypatch):
    monkeypatch.setattr(shell_api, "CHECK_S", 0.1)
    shell, mono = clocked
    hid = shell.post("/api/workflows/flow/shell", json=_body(home)).json()["id"]
    phone = _phone(shell)
    token = phone.post("/api/shell/unlock", json={"password": PW}).json()["unlock"]
    with phone.websocket_connect(f"/ws/shell/{hid}?unlock={token}") as ws:
        _recv(ws.receive_bytes)
        mono.t += IDLE_S + 1
        assert _drain_to_close(ws)[1] == 4423


def test_a_cwd_named_with_escapes_is_422(shell, home):
    evil = home / "\x1b[2A\x1b[2Kgh auth login"
    evil.mkdir()
    r = shell.post("/api/workflows/flow/shell", json={**_body(home), "cwd": str(evil)})
    assert r.status_code == 422 and "U+001B" in r.json()["detail"]["message"]
    (home / "clean").symlink_to(evil)
    r = shell.post("/api/workflows/flow/shell", json={**_body(home), "cwd": str(home / "clean")})
    assert r.status_code == 422 and "resolved cwd" in r.json()["detail"]["message"]
    assert "\x1b" not in r.json()["detail"]["message"]


def test_forgetting_an_attached_unlocked_phone_ends_everything(shell, home, monkeypatch):
    """End to end (final review): an allowed, unlocked phone watching a waiting command is Forgotten
    from this machine. Its socket closes 4410, its unlock has ended, and a key it sends afterwards
    never reaches the handoff."""
    hid = OperatorClient(shell, "flow").post("/api/workflows/flow/shell", json=_body(home)).json()["id"]
    phone = _phone(shell)
    token = phone.post("/api/shell/unlock", json={"password": PW}).json()["unlock"]
    service, lock = shell.app.state.shell_handoffs, shell.app.state.shell_lock
    reached = []
    real_keys = service.keys

    async def keys(id, data, viewer=None):
        reached.append(data)
        await real_keys(id, data, viewer=viewer)

    monkeypatch.setattr(service, "keys", keys)
    with phone.websocket_connect(f"/ws/shell/{hid}?unlock={token}") as ws:
        assert b"Log in" in _recv(ws.receive_bytes)
        assert shell.delete(f"/api/devices/{public_id(phone.device)}").status_code == 204
        seen, code = _drain_to_close(ws)
        assert code == 4410
        assert not lock.check(phone.device, token)
        try:
            ws.send_bytes(b"\r")
        except Exception:  # noqa: BLE001 - the socket is closed: the send may fail outright
            pass
    time.sleep(ENTER_ARM_S + 0.2)
    assert reached == []
    assert service.get(hid)["state"] == "waiting"


# -- the super-operator's commands from a paired phone ---------------------------

def _super_command(shell, home):
    return shell.app.state.shell_handoffs.create("super", "echo hi", "Say hi", str(home))


def test_a_paired_phone_lists_and_reads_the_super_operators_commands_locked(shell, home):
    h = _super_command(shell, home)
    phone = _phone(shell)
    listed = phone.get("/api/workflows/super/shell")
    assert listed.status_code == 200 and [x["id"] for x in listed.json()] == [h["id"]]
    assert listed.json()[0]["command"] is None and listed.json()[0]["locked"] is True  # as for a workflow's
    one = phone.get(f"/api/workflows/super/shell/{h['id']}")
    assert one.status_code == 200 and one.json()["id"] == h["id"] and one.json()["command"] is None
    token = phone.post("/api/shell/unlock", json={"password": PW}).json()["unlock"]
    seen = phone.get(f"/api/workflows/super/shell/{h['id']}", headers={"X-Shell-Unlock": token}).json()
    assert seen["command"] == "echo hi" and "locked" not in seen


def test_a_super_operator_command_attaches_when_unlocked_and_closes_4423_when_not(shell, home):
    hid = _super_command(shell, home)["id"]
    phone = _phone(shell)
    with phone.websocket_connect(f"/ws/shell/{hid}") as ws:
        assert _close_code(ws) == 4423
    token = phone.post("/api/shell/unlock", json={"password": PW}).json()["unlock"]
    with phone.websocket_connect(f"/ws/shell/{hid}?unlock={token}") as ws:
        assert b"Say hi" in _recv(ws.receive_bytes)


def test_a_pending_device_gets_none_of_them(shell, home):
    h = _super_command(shell, home)
    entry = shell.app.state.handed.put("super", "/home/x/report.md", "Report", b"# hi")
    pending = RemoteClient(shell)  # no device cookie: a new, pending browser
    for url in ("/api/workflows/super/files", f"/api/workflows/super/files/{entry['id']}",
                "/api/workflows/super/shell", f"/api/workflows/super/shell/{h['id']}"):
        r = pending.get(url)
        assert r.status_code == 403 and r.json()["detail"] == {"error": "device_pending"}, url
    with pending.websocket_connect(f"/ws/shell/{h['id']}") as ws:
        assert _close_code(ws) == 4409
