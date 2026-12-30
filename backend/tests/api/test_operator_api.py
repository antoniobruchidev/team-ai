import contextlib
import json
import os
import queue
import signal
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.operator import files
from app.operator.service import NO_2B
from conftest import OperatorClient
from op_user import as_operator_user
from runs_helpers import edge, human_workflow, save, start, wait_status
from test_ws import _recv

# Prints its argv once, then echoes stdin lines: stands in for `claude` in a PTY.
FAKE_CLAUDE = (
    "import os, sys\nprint('argv:' + ' '.join(sys.argv[1:]), flush=True)\n"
    "print('env:' + ','.join(sorted(k for k in os.environ if k.startswith('HARNESS_'))) + ':end', flush=True)\n"
    "for line in sys.stdin: sys.stdout.write('echo:' + line); sys.stdout.flush()"
)


@pytest.fixture
def settings(tmp_path, monkeypatch):
    s = Settings(
        workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data", env_file=tmp_path / ".env",
        tokens_dir=tmp_path / "tokens", operator_hosts=["127.0.0.1", "::1", "testclient"],
        claude_sessions_dir=tmp_path / "sessions",
    )
    return as_operator_user(s, tmp_path, monkeypatch, claude=FAKE_CLAUDE)


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        yield c


@pytest.fixture
def operator(client):
    return OperatorClient(client, "flow")


def test_boot_revokes_leftover_operator_tokens_and_mcp_configs(settings):
    """What a crash left behind is cleared: the operator token and its mcp.json."""
    from app.tokens import TokenStore

    leftover = TokenStore(settings.tokens_dir).issue_operator("flow")
    mcp = _mcp_config(settings)
    mcp.parent.mkdir(parents=True)
    mcp.write_text("{}")
    keep = mcp.parent / "settings.json"
    keep.write_text("{}")
    with TestClient(create_app(settings)) as c:
        r = c.get("/api/workflows", headers={"Authorization": f"Bearer {leftover}"})
        assert r.status_code == 401
        assert not mcp.exists() and keep.exists()


def _status(client):
    r = client.get("/api/workflows/flow/operator")
    assert r.status_code == 200, r.text
    return r.json()


def test_a_new_workflows_operator_uses_the_configured_default_agent(settings):
    with TestClient(create_app(settings.model_copy(update={"default_operator_agent": "codex"}))) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        assert _status(c)["agent"] == "codex"


def _wait(pred, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = pred()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


def _scrollback(client):
    return client.app.state.operator.scrollback("flow")


def _last_session(client):
    return client.portal.call(client.app.state.run_store.last_operator_session, "flow")


def _start(client):
    r = client.post("/api/workflows/flow/operator/start")
    assert r.status_code == 202, r.text
    return r.json()


def test_status_when_never_started(client):
    assert _status(client) == {
        "agent": "claude_code", "model": "", "cap_usd": 5.0, "mode": "edit", "wake_on_run_end": True, "state": "stopped", "pid": None,
        "session_id": None, "started_at": None, "pending_wakes": 0, "open_escalations": 0,
        "os_user": None, "runs_as": "harness-operator", "has_menus": True, "waiting": False,
    }


def test_start_stop_records_session(client, settings):
    body = _start(client)
    assert body["state"] in ("starting", "idle")
    assert body["pid"] and body["mode"] == "edit" and body["started_at"]
    row = _last_session(client)
    assert row["pid"] == body["pid"] and row["mode"] == "edit" and row["started_by"] == "owner"
    assert row["stopped_at"] is None
    argv = _wait(lambda: b"argv:" in _scrollback(client) and _scrollback(client))
    assert b"--mcp-config" in argv and b"--settings" in argv and b"--append-system-prompt" in argv
    assert b"--resume" not in argv
    assert (settings.tokens_dir / "operators" / "flow").is_file()
    assert client.post("/api/workflows/flow/operator/stop").status_code == 202
    assert _status(client)["state"] == "stopped"
    assert _last_session(client)["stopped_at"] is not None
    assert not (settings.tokens_dir / "operators" / "flow").exists()


def _mcp_config(settings):
    return settings.operator_dir / "flow" / "mcp.json"


def test_operator_files_live_outside_the_repo_and_go_with_the_session(client, settings):
    from app.config import REPO

    _start(client)
    argv = _wait(lambda: b"argv:" in _scrollback(client) and _scrollback(client)).decode()
    mcp = _mcp_config(settings)
    assert mcp.is_file() and f"--mcp-config {mcp}" in argv
    assert not mcp.resolve().is_relative_to(REPO)
    assert client.app.state.tokens.resolve(json.loads(mcp.read_text())["mcpServers"]["harness"]["env"]["HARNESS_OPERATOR_TOKEN"])
    client.post("/api/workflows/flow/operator/stop")
    assert not mcp.exists()


def test_mcp_config_removed_when_process_exits_on_its_own(client, settings):
    pid = _start(client)["pid"]
    assert _mcp_config(settings).is_file()
    os.kill(pid, signal.SIGKILL)  # the sudo the session runs under; its exit is the session's
    _wait(lambda: not _mcp_config(settings).exists())


def test_harness_variables_are_not_passed_to_claude(client, monkeypatch):
    monkeypatch.setenv("HARNESS_SECRET_THING", "x")
    monkeypatch.setenv("OTHER_THING_FOR_CLAUDE", "y")
    _start(client)
    out = _wait(lambda: b":end" in _scrollback(client) and _scrollback(client))
    assert b"env::end" in out
    client.post("/api/workflows/flow/operator/stop")


def test_start_twice_conflicts(client):
    _start(client)
    assert client.post("/api/workflows/flow/operator/start").status_code == 409
    client.post("/api/workflows/flow/operator/stop")


def test_session_file_drives_idle(client, settings):
    pid = _start(client)["pid"]
    assert _status(client)["state"] == "starting"
    settings.claude_sessions_dir.mkdir(parents=True)
    (settings.claude_sessions_dir / f"{pid}.json").write_text(json.dumps({"sessionId": "s1", "status": "idle"}))
    status = _status(client)
    assert status["state"] == "idle" and status["session_id"] == "s1"
    assert _last_session(client)["session_id"] == "s1"
    (settings.claude_sessions_dir / f"{pid}.json").write_text(json.dumps({"sessionId": "s1", "status": "busy"}))
    assert _status(client)["state"] == "busy"
    client.post("/api/workflows/flow/operator/stop")


def test_restart_without_a_transcript_starts_fresh(client, settings):
    """A recorded session id whose conversation Claude never persisted (a session that
    booted to idle with no turn) must not be resumed: --resume on it aborts the CLI with
    'No conversation found with session ID'."""
    pid = _start(client)["pid"]
    settings.claude_sessions_dir.mkdir(parents=True, exist_ok=True)
    (settings.claude_sessions_dir / f"{pid}.json").write_text(json.dumps({"sessionId": "ghost", "status": "idle"}))
    assert _status(client)["session_id"] == "ghost"
    client.post("/api/workflows/flow/operator/stop")
    _start(client)  # no projects/*/ghost.jsonl exists
    argv = _wait(lambda: b"argv:" in _scrollback(client) and _scrollback(client))
    assert b"--resume" not in argv
    client.post("/api/workflows/flow/operator/stop")


def test_process_dying_on_its_own_leaves_stopped(client, settings):
    pid = _start(client)["pid"]
    os.kill(pid, signal.SIGKILL)
    status = _wait(lambda: (s := _status(client))["state"] == "stopped" and s)
    assert status["pid"] is None and status["pending_wakes"] == 0
    _wait(lambda: _last_session(client)["stopped_at"] is not None)
    assert not (settings.tokens_dir / "operators" / "flow").exists()
    assert _start(client)["pid"] != pid  # Start works again
    client.post("/api/workflows/flow/operator/stop")


def test_operator_token_cannot_start_or_stop(client, operator):
    assert operator.get("/api/workflows/flow/operator").status_code == 200
    r = operator.post("/api/workflows/flow/operator/start")
    assert r.status_code == 403 and r.json() == {"detail": "owner only"}
    _start(client)
    session_operator = OperatorClient(client, "flow")  # Start issued a fresh token for the session
    r = session_operator.post("/api/workflows/flow/operator/stop")
    assert r.status_code == 403 and r.json() == {"detail": "owner only"}
    assert _status(client)["state"] != "stopped"
    client.post("/api/workflows/flow/operator/stop")


def test_put_mode_while_running_restarts(client):
    first = _start(client)["pid"]
    r = client.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["mode"] == "monitor" and body["pid"] and body["pid"] != first
    assert body["state"] != "stopped"
    assert _last_session(client)["mode"] == "monitor"
    client.post("/api/workflows/flow/operator/stop")


def test_put_mode_while_stopped_does_not_start(client):
    r = client.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"})
    assert r.json()["mode"] == "monitor" and r.json()["state"] == "stopped"


def _recv_bytes(ws, timeout=10.0) -> bytes:
    return _recv_frame(ws.receive_bytes, timeout)


def _recv_frame(receive, timeout=10.0):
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


def _recv_until(ws, needle: bytes) -> bytes:
    seen = b""
    for _ in range(200):
        seen += _recv_bytes(ws)
        if needle in seen:
            return seen
    raise AssertionError(f"{needle!r} never arrived; got {seen!r}")


def test_terminal_ws_scrollback_and_echo(client):
    _start(client)
    _wait(lambda: b"argv:" in _scrollback(client))
    with client.websocket_connect("/ws/operator/flow/terminal") as ws:
        assert b"argv:" in _recv_bytes(ws)  # scrollback, one frame
        ws.send_text(json.dumps({"resize": [100, 40]}))
        ws.send_bytes(b"hi\n")
        assert b"echo:hi" in _recv_until(ws, b"echo:hi")
    client.post("/api/workflows/flow/operator/stop")


def test_terminal_ws_tells_a_new_viewer_the_size_before_the_scrollback(client):
    """The scrollback was drawn for the terminal's size; a viewer replays it at that size."""
    _start(client)
    _wait(lambda: b"argv:" in _scrollback(client))
    with client.websocket_connect("/ws/operator/flow/terminal") as ws:
        _recv_bytes(ws)  # no size yet: the terminal was never resized, so the scrollback comes first
        ws.send_text(json.dumps({"resize": [91, 33]}))
        ws.send_bytes(b"sized\n")
        _recv_until(ws, b"echo:sized")  # the resize, sent before, has been applied
    with client.websocket_connect("/ws/operator/flow/terminal") as ws:
        assert json.loads(_recv_frame(ws.receive_text)) == {"size": [91, 33]}
        assert b"argv:" in _recv_bytes(ws)
        with client.websocket_connect("/ws/operator/flow/terminal") as other:
            _recv_frame(other.receive_text)
            _recv_bytes(other)
            other.send_text(json.dumps({"resize": [70, 20]}))
            other.send_bytes(b"again\n")
            assert json.loads(_recv_frame(ws.receive_text)) == {"size": [70, 20]}  # before the output drawn for it
            _recv_until(ws, b"echo:again")
            _recv_until(other, b"echo:again")  # no size frame for the window that resized
    client.post("/api/workflows/flow/operator/stop")


def _close_code(ws):
    try:
        _recv_bytes(ws)
    except Exception as exc:  # starlette WebSocketDisconnect
        return getattr(exc, "code", None)
    raise AssertionError("expected close")


def test_terminal_ws_refuses_operator_and_nobody(client, operator):
    with operator.websocket_connect("/ws/operator/flow/terminal") as ws:
        assert _close_code(ws) == 4403
    with TestClient(client.app).websocket_connect("/ws/operator/flow/terminal") as ws:
        assert _close_code(ws) == 4401


# --- wake queue and channel ------------------------------------------------

CHANNEL = "/ws/operator/flow/channel"


def _flow(client, **operator_config):
    save(
        client,
        "Flow",
        [{"id": "txt", "type": "text", "config": {"text": "brief me"}}],
        [edge(1, "txt", "text", "operator", "brief"), edge(2, "operator", "answer", "goal", "result")],
        operator_config={"inputs": ["brief"], "outputs": ["answer"], **operator_config},
    )


def _open_wakes(client):
    return client.portal.call(client.app.state.run_store.wakes_open, "flow")


def _all_wakes(client, run_id):
    async def rows():
        db = client.app.state.run_store.db
        async with db.execute("SELECT * FROM wake_queue WHERE run_id = ? ORDER BY id", (run_id,)) as cur:
            return [dict(r) for r in await cur.fetchall()]

    return client.portal.call(rows)


def _waiting_run(client):
    run = start(client, "flow")
    wait_status(client, run["id"], "waiting")
    [row] = _wait(lambda: _open_wakes(client))
    assert row["run_id"] == run["id"] and row["port"] == "brief" and row["iteration"] == 1
    return run, row


def _close_code_text(ws):
    try:
        _recv(ws)
    except Exception as exc:  # starlette WebSocketDisconnect
        return getattr(exc, "code", None)
    raise AssertionError("expected close")


def test_wake_row_reaches_channel_and_done_closes_it(client):
    _flow(client, wake_on_run_end=False)
    run, row = _waiting_run(client)
    assert _status(client)["pending_wakes"] == 1
    operator = OperatorClient(client, "flow")
    with operator.websocket_connect(CHANNEL) as ws:
        msg = json.loads(_recv(ws))
        assert msg["type"] == "wake" and msg["id"] == row["id"]
        assert msg["content"].startswith(f"Wake: workflow flow, run {run['id']}, port brief, iteration 1. Mode: edit.")
        assert 'Value: "brief me"' in msg["content"]
        assert msg["meta"] == {"wake_id": str(row["id"]), "run_id": run["id"], "port": "brief",
                               "iteration": "1", "mode": "edit"}
        ws.send_text(json.dumps({"type": "delivered", "id": row["id"]}))
        _wait(lambda: (rows := _open_wakes(client)) and rows[0]["delivered"] is not None)
    assert operator.post(f"/api/runs/{run['id']}/done").status_code == 202
    wait_status(client, run["id"], "completed")
    _wait(lambda: _open_wakes(client) == [])
    assert [r["closed_by"] for r in _all_wakes(client, run["id"])] == ["operator_done"]
    assert _status(client)["pending_wakes"] == 0


def test_channel_live_wake_after_connect(client):
    _flow(client, wake_on_run_end=False)
    with OperatorClient(client, "flow").websocket_connect(CHANNEL) as ws:
        run = start(client, "flow")
        msg = json.loads(_recv(ws))
        assert msg["type"] == "wake" and msg["meta"]["run_id"] == run["id"]
    client.post(f"/api/runs/{run['id']}/stop")
    wait_status(client, run["id"], "stopped")


def test_channel_refuses_owner_nobody_and_other_slug(client):
    with client.websocket_connect(CHANNEL) as ws:
        assert _close_code_text(ws) == 4403
    with TestClient(client.app).websocket_connect(CHANNEL) as ws:
        assert _close_code_text(ws) == 4401
    with OperatorClient(client, "other").websocket_connect(CHANNEL) as ws:
        assert _close_code_text(ws) == 4403


def test_emit_closes_the_wake(client):
    _flow(client, wake_on_run_end=False)
    run, row = _waiting_run(client)
    r = client.post(f"/api/runs/{run['id']}/emit", json={"port": "answer", "value": "x"})
    assert r.status_code == 202
    wait_status(client, run["id"], "completed")
    assert [r["closed_by"] for r in _all_wakes(client, run["id"])] == ["operator_emitted"]


def test_stop_while_waiting_ends_stopped_and_closes_the_wake(client):
    _flow(client, wake_on_run_end=False)
    run, row = _waiting_run(client)
    assert client.post(f"/api/runs/{run['id']}/stop").status_code == 202
    body = wait_status(client, run["id"], "stopped", "completed", "failed")
    assert body["run"]["status"] == "stopped"
    _wait(lambda: _open_wakes(client) == [])
    [closed] = _all_wakes(client, run["id"])
    assert closed["id"] == row["id"] and closed["closed"] is not None and closed["closed_by"] == "run_finished"


def test_run_end_wake_closes_on_delivery_in_monitor_mode(client):
    _flow(client)
    assert client.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"}).status_code == 200
    run, row = _waiting_run(client)
    assert client.post(f"/api/runs/{run['id']}/emit", json={"port": "answer", "value": "x"}).status_code == 202
    wait_status(client, run["id"], "completed")
    [end] = _wait(lambda: _open_wakes(client))
    assert end["port"] == "run_end" and json.loads(end["value_json"]) == {"status": "completed"}
    assert client.post(f"/api/runs/{run['id']}/done").status_code == 404
    assert _open_wakes(client) == [end]  # done on a finished run touches nothing
    assert _status(client)["pending_wakes"] == 1
    with OperatorClient(client, "flow").websocket_connect(CHANNEL) as ws:
        msg = json.loads(_recv(ws))
        assert msg["id"] == end["id"] and "Mode: monitor." in msg["content"]
        ws.send_text(json.dumps({"type": "delivered", "id": end["id"]}))
        _wait(lambda: _open_wakes(client) == [])
    assert _status(client)["pending_wakes"] == 0
    assert [r["closed_by"] for r in _all_wakes(client, run["id"])] == ["operator_emitted", "delivered"]


def test_channel_acks_ignore_another_workflows_wakes(client):
    wake = client.app.state.wake
    other = client.portal.call(wake.enqueue, "other", "r-other", "brief", 1, "a", "edit")
    mine = client.portal.call(wake.enqueue, "flow", "r-mine", "brief", 1, "b", "edit")
    with OperatorClient(client, "flow").websocket_connect(CHANNEL) as ws:
        assert json.loads(_recv(ws))["id"] == mine
        ws.send_text(json.dumps({"type": "delivered", "id": other}))
        ws.send_text(json.dumps({"type": "seen_run", "run_id": "r-other"}))
        ws.send_text(json.dumps({"type": "delivered", "id": mine}))  # acks are handled in order
        _wait(lambda: _open_wakes(client)[0]["delivered"] is not None)
    [row] = client.portal.call(client.app.state.run_store.wakes_open, "other")
    assert row["id"] == other and row["delivered"] is None
    assert "r-other" not in wake._run_call_at


def test_operator_run_call_stops_the_resend(client):
    _flow(client, wake_on_run_end=False)
    run, row = _waiting_run(client)
    wake = client.app.state.wake
    client.portal.call(wake.mark_delivered, row["id"])
    q = wake.bus.subscribe("wake:flow")
    base = time.monotonic()
    wake.clock = lambda: base + 61
    client.portal.call(wake.resend_pass)
    assert [m["id"] for m in _drain_q(q)] == [row["id"]]
    client.portal.call(wake.mark_delivered, row["id"])
    assert OperatorClient(client, "flow").get(f"/api/runs/{run['id']}").status_code == 200
    wake.clock = lambda: base + 200
    client.portal.call(wake.resend_pass)
    assert _drain_q(q) == []
    wake.bus.unsubscribe("wake:flow", q)
    client.post(f"/api/runs/{run['id']}/stop")
    wait_status(client, run["id"], "stopped")


def _drain_q(q):
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


def test_operator_dying_keeps_wakes_and_next_channel_replays_them(client):
    _flow(client, wake_on_run_end=False)
    pid = _start(client)["pid"]
    run, row = _waiting_run(client)
    os.kill(pid, signal.SIGKILL)
    _wait(lambda: _status(client)["state"] == "stopped")
    assert [r["id"] for r in _open_wakes(client)] == [row["id"]]
    assert _status(client)["pending_wakes"] == 1
    _start(client)
    with OperatorClient(client, "flow").websocket_connect(CHANNEL) as ws:
        msg = json.loads(_recv(ws))
        assert msg["type"] == "wake" and msg["id"] == row["id"]
    client.post("/api/workflows/flow/operator/stop")
    client.post(f"/api/runs/{run['id']}/stop")
    wait_status(client, run["id"], "stopped")


@pytest.fixture
def tg(client, monkeypatch):
    """The real service with a recording send and a paired chat."""
    svc = client.app.state.telegram
    sent = []

    async def send(text, *, slug=None, escalation_id=None, run_id=None, buttons=None):
        sent.append((text, slug, escalation_id, run_id))
        return len(sent)

    monkeypatch.setattr(svc, "send", send)
    monkeypatch.setattr(svc, "status", lambda: {"paired": True})
    return sent


def _event_types(client, run_id):
    return [e["type"] for e in client.get(f"/api/runs/{run_id}").json()["events"]]


def test_operator_notifies_in_monitor_and_the_run_records_it(client, operator, tg):
    save(client, "Flow", [], [])
    run = start(client, "flow")
    wait_status(client, run["id"], "completed", "failed", "stopped")
    assert client.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"}).status_code == 200
    r = operator.post("/api/workflows/flow/notify", json={"text": "hello", "run_id": run["id"]})
    assert r.status_code == 202 and r.json() == {"message_id": 1}
    assert tg == [("hello", "flow", None, run["id"])]
    [ev] = [e for e in client.get(f"/api/runs/{run['id']}").json()["events"] if e["type"] == "notified"]
    assert ev["payload"] == {"message_id": 1, "text": "hello", "escalate": False}


def test_notify_unpaired_is_409_and_opens_nothing(client, operator):
    save(client, "Flow", [], [])
    for escalate in (False, True):
        r = operator.post("/api/workflows/flow/notify", json={"text": "x", "escalate": escalate})
        assert r.status_code == 409 and r.json()["detail"] == {"error": "telegram_not_paired"}
    assert client.get("/api/workflows/flow/operator").json()["open_escalations"] == 0


def test_notify_with_a_foreign_run_is_404(client, operator, tg):
    save(client, "Flow", [], [])
    save(client, "Other", [], [])
    run = start(client, "other")
    assert operator.post("/api/workflows/flow/notify", json={"text": "x", "run_id": run["id"]}).status_code == 404
    assert operator.post("/api/workflows/flow/notify", json={"text": "x", "run_id": "nope"}).status_code == 404
    assert tg == []


def test_escalate_then_owner_acks_and_the_operator_cannot(client, operator, tg):
    save(client, "Flow", [], [])
    run = start(client, "flow")
    wait_status(client, run["id"], "completed", "failed", "stopped")
    r = operator.post("/api/workflows/flow/notify", json={"text": "help", "escalate": True, "run_id": run["id"]})
    assert r.status_code == 202 and r.json() == {"escalation_id": 1}
    assert tg[0][0].startswith("[flow] help\nRun ") and tg[0][2] == 1
    assert client.get("/api/workflows/flow/operator").json()["open_escalations"] == 1
    assert operator.post("/api/workflows/flow/escalations/ack").status_code == 403
    assert client.get("/api/workflows/flow/operator").json()["open_escalations"] == 1
    remote = client.app.state.tokens.remote_token()
    r = client.post("/api/workflows/flow/escalations/ack", headers={"Authorization": f"Bearer {remote}"})
    assert r.status_code == 200 and r.json() == {"acked": 1}
    assert client.get("/api/workflows/flow/operator").json()["open_escalations"] == 0
    types = _event_types(client, run["id"])
    assert "notified" in types and "acknowledged" in types
    row = client.portal.call(client.app.state.run_store.esc_get, 1)
    assert row["acked_via"] == "remote"


def test_owner_ack_from_the_canvas_is_via_canvas(client, operator, tg):
    save(client, "Flow", [], [])
    operator.post("/api/workflows/flow/notify", json={"text": "help", "escalate": True})
    assert client.post("/api/workflows/flow/escalations/ack").json() == {"acked": 1}
    assert client.portal.call(client.app.state.run_store.esc_get, 1)["acked_via"] == "canvas"


def test_a_guard_trip_opens_an_escalation_even_when_unpaired(client):
    save(client, "Guarded", [
        {"id": "txt", "type": "text", "config": {"text": "trip"}},
        {"id": "g", "type": "guard", "config": {
            "inputs": ["value"], "rules": [{"expression": "value == 'trip'", "message": "tripped"}]}},
    ], [edge(1, "txt", "text", "g", "value")])
    run = start(client, "guarded")
    wait_status(client, run["id"], "stopped")
    assert client.get("/api/workflows/guarded/operator").json()["open_escalations"] == 1
    row = client.portal.call(client.app.state.run_store.esc_get, 1)
    assert row["text"] == "Guard tripped: tripped" and row["last_error"] is not None


def test_notify_losing_the_pairing_race_is_409(client, operator, monkeypatch):
    from app.operator.telegram import NotPaired

    svc = client.app.state.telegram
    save(client, "Flow", [], [])

    async def send(*a, **kw):
        raise NotPaired("unpaired meanwhile")

    monkeypatch.setattr(svc, "send", send)
    monkeypatch.setattr(svc, "status", lambda: {"paired": True})
    r = operator.post("/api/workflows/flow/notify", json={"text": "x"})
    assert r.status_code == 409 and r.json()["detail"] == {"error": "telegram_not_paired"}


S9 = "5e1f0c2a-9b7d-4c3e-8a10-0123456789ab"


@contextlib.contextmanager
def _reporting(client, slug, **frame):
    """The operator's MCP server: its channel open, having sent one session frame."""
    with OperatorClient(client, slug).websocket_connect(f"/ws/operator/{slug}/channel") as ws:
        ws.send_text(json.dumps({"type": "session", "pid": 1, **frame}))
        time.sleep(0.3)
        yield ws


def _report(client, slug, **frame):
    with _reporting(client, slug, **frame):
        pass


def test_a_session_frame_drives_status_and_resume(client):
    _start(client)
    assert _status(client)["state"] == "starting"
    with _reporting(client, "flow", session_id=S9, status="idle", resumable=True):
        status = _status(client)
    assert status["state"] == "idle" and status["session_id"] == S9
    row = _last_session(client)
    assert row["session_id"] == S9 and row["resumable"] == 1
    client.post("/api/workflows/flow/operator/stop")
    assert _status(client)["session_id"] == S9
    _start(client)  # no transcript exists anywhere: the report alone says it is resumable
    argv = _wait(lambda: b"argv:" in _scrollback(client) and _scrollback(client))
    assert f"--resume {S9}".encode() in argv
    client.post("/api/workflows/flow/operator/stop")


def test_status_says_disconnected_once_the_mcp_server_is_gone(client):
    _start(client)
    with _reporting(client, "flow", session_id=S9, status="busy", resumable=True):
        assert _status(client)["state"] == "busy"
    _wait(lambda: _status(client)["state"] == "disconnected")
    with _reporting(client, "flow", session_id=S9, status="idle", resumable=True):
        assert _status(client)["state"] == "idle"  # it came back
    client.post("/api/workflows/flow/operator/stop")


def test_a_session_frame_for_another_slug_is_ignored(client):
    _start(client)
    _report(client, "other", session_id="--evil", status="idle", resumable=True)
    status = _status(client)
    assert status["state"] == "starting" and status["session_id"] is None
    assert _last_session(client)["session_id"] is None
    client.post("/api/workflows/flow/operator/stop")


def test_a_malformed_session_frame_is_ignored(client):
    _start(client)
    _report(client, "flow", session_id=7, status=["idle"], resumable="yes")
    status = _status(client)
    assert status["state"] == "starting" and status["session_id"] is None
    client.post("/api/workflows/flow/operator/stop")


def _live_report(client, **frame):
    svc = client.app.state.operator
    return client.portal.call(svc.report, "flow", {"type": "session", "status": "idle",
                                                  "resumable": True, **frame}), svc._live("flow")


def test_report_keeps_only_a_descendant_pid(client):
    pid = _start(client)["pid"]
    svc = client.app.state.operator
    svc.parent_of = {900: 800, 800: pid}.get
    for named, kept in ((pid, pid), (900, 900), (os.getpid(), None), (1, None), (True, None), ("9", None)):
        _, live = _live_report(client, pid=named, session_id=S9)
        assert live.report["pid"] == kept and live.report["session_id"] == S9
    client.post("/api/workflows/flow/operator/stop")


def test_report_ignores_a_session_id_that_is_not_a_uuid(client):
    _start(client)
    _, live = _live_report(client, session_id="--dangerously-skip-permissions")
    assert live.report["session_id"] is None
    assert _status(client)["session_id"] is None
    row = _last_session(client)
    assert row["session_id"] is None and row["resumable"] == 0
    client.post("/api/workflows/flow/operator/stop")


def test_a_resumed_session_stays_resumable_until_it_reports(client):
    _start(client)
    _report(client, "flow", session_id=S9, status="idle", resumable=True)
    client.post("/api/workflows/flow/operator/stop")
    _start(client)  # resumed; stopped before any report
    assert _last_session(client)["resumable"] == 1
    client.post("/api/workflows/flow/operator/stop")
    _start(client)
    argv = _wait(lambda: b"argv:" in _scrollback(client) and _scrollback(client))
    assert f"--resume {S9}".encode() in argv
    client.post("/api/workflows/flow/operator/stop")


# Stands in for the harness-operator's claude: prints its argv, notes and survives the
# hang-up, ignores SIGTERM (the backend may not signal another user's process), waits.
STUBBORN_CLAUDE = (
    "import os, pathlib, signal, sys, time\n"
    "with open(__file__ + '.pids', 'a') as f: f.write(f'{os.getpid()}\\n')\n"
    "signal.signal(signal.SIGHUP, lambda *_: pathlib.Path(__file__ + '.hup').touch())\n"
    "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "print('argv:' + ' '.join(sys.argv[1:]), flush=True)\n"
    "while True: time.sleep(1)\n"
)


@pytest.fixture
def os_user_client(settings, tmp_path, monkeypatch):
    s = as_operator_user(settings, tmp_path, monkeypatch, claude=STUBBORN_CLAUDE)
    s = s.model_copy(update={"operator_python": Path("/opt/mcp-venv/bin/python")})
    with TestClient(create_app(s)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        yield c
    # A stop before any report cannot kill it (that needs the reported pid): reap it here.
    pids = tmp_path / "bin" / "claude.pids"
    for pid in pids.read_text().split() if pids.exists() else []:
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(pid), signal.SIGKILL)


def test_an_os_user_session_runs_through_sudo_and_records_the_user(os_user_client, tmp_path):
    client = os_user_client
    body = _start(client)
    assert body["os_user"] == "harness-operator"
    assert _last_session(client)["os_user"] == "harness-operator"
    argv = _wait(lambda: b"argv:" in _scrollback(client) and _scrollback(client))
    assert b"--mcp-config" in argv and b"fake_sudo" not in argv
    mcp = tmp_path / "opfiles" / "flow" / "mcp.json"
    assert mcp.stat().st_mode & 0o777 == 0o640
    assert json.loads(mcp.read_text())["mcpServers"]["harness"]["command"] == "/opt/mcp-venv/bin/python"
    client.post("/api/workflows/flow/operator/stop")  # no report: the hang-up ends it
    assert _status(client)["os_user"] is None


def test_stop_hangs_up_then_kills_the_reported_pid(os_user_client, tmp_path):
    client = os_user_client
    pid = _start(client)["pid"]
    _wait(lambda: b"argv:" in _scrollback(client))
    _report(client, "flow", pid=pid, session_id=S9, status="idle", resumable=True)
    assert client.app.state.operator._live("flow").report["pid"] == pid
    started = time.monotonic()
    assert client.post("/api/workflows/flow/operator/stop").status_code == 202
    assert time.monotonic() - started < 5.0 + 2
    assert _status(client)["state"] == "stopped"
    assert (tmp_path / "bin" / "claude.hup").exists()
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


HUP_EXITS_CLAUDE = "import sys, time\nprint('argv:' + ' '.join(sys.argv[1:]), flush=True)\ntime.sleep(60)\n"


def test_os_user_stop_before_any_report_hangs_up_and_never_signals_sudo(os_user_client, tmp_path, monkeypatch):
    import app.operator.launcher as launcher

    (tmp_path / "bin" / "claude").write_text(f"#!{sys.executable}\n{HUP_EXITS_CLAUDE}")
    client = os_user_client
    _start(client)
    _wait(lambda: b"argv:" in _scrollback(client))

    def refuse(pid, sig):  # what real sudo, running as root, answers
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(launcher.os, "killpg", refuse)
    started = time.monotonic()
    assert client.post("/api/workflows/flow/operator/stop").status_code == 202
    assert time.monotonic() - started < 3
    assert _status(client)["state"] == "stopped"
    assert _last_session(client)["stopped_at"] is not None


def test_os_user_stop_when_the_kill_fails_is_bounded(os_user_client, monkeypatch, caplog):
    import app.operator.service as service

    monkeypatch.setattr(service, "STOP_GRACE_S", 0.3)
    monkeypatch.setattr(service, "KILL_WAIT_S", 0.3)
    client = os_user_client
    client.app.state.operator.settings.operator_kill = "/bin/true"  # the kill does nothing
    pid = _start(client)["pid"]
    _wait(lambda: b"argv:" in _scrollback(client))
    _report(client, "flow", pid=pid, session_id=S9, status="idle", resumable=True)
    try:
        started = time.monotonic()
        assert client.post("/api/workflows/flow/operator/stop").status_code == 202
        assert time.monotonic() - started < 0.3 + 0.3 + 2
        assert _status(client)["state"] == "stopped"
        assert _last_session(client)["stopped_at"] is not None
        assert f"{pid} still alive" in caplog.text
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


@pytest.mark.parametrize("update", [{"operator_os_user": None},
                                    {"operator_os_user": "harness-operator", "operator_dir": None}])
def test_start_refuses_without_setup_2b(settings, update):
    with TestClient(create_app(settings.model_copy(update=update))) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        r = c.post("/api/workflows/flow/operator/start")
        assert r.status_code == 409
        assert r.json() == {"detail": NO_2B}
        assert _status(c)["state"] == "stopped"
        assert _last_session(c) is None  # nothing was launched or recorded
        assert not (settings.tokens_dir / "operators" / "flow").exists()  # no operator token issued


def test_on_a_mac_start_refuses_a_setting_that_goes_around_the_launcher(settings, tmp_path, monkeypatch):
    s = as_operator_user(settings, tmp_path, monkeypatch, claude=FAKE_CLAUDE)
    monkeypatch.setattr(files, "_MAC", True)
    with TestClient(create_app(s)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        r = c.post("/api/workflows/flow/operator/start")
        assert r.status_code == 409
        assert "remove HARNESS_OPERATOR_CLAUDE, HARNESS_OPERATOR_SUDO from" in r.json()["detail"]
        assert _status(c)["state"] == "stopped"
        assert _last_session(c) is None  # nothing was launched or recorded
        assert not (settings.tokens_dir / "operators" / "flow").exists()  # no operator token issued
        assert not (s.operator_dir / "flow").exists()


def test_start_with_a_missing_os_user_is_a_clear_409(settings, tmp_path):
    s = settings.model_copy(update={"operator_os_user": "no-such-harness-user", "operator_claude": None,
                                    "operator_dir": tmp_path / "opfiles"})
    with TestClient(create_app(s)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        r = c.post("/api/workflows/flow/operator/start")
        assert r.status_code == 409
        assert "OS user no-such-harness-user does not exist" in r.text


def _seed_session(client, *, os_user, session_id, resumable):
    store = client.app.state.run_store
    row = client.portal.call(lambda: store.operator_session_start("flow", 1, "edit", "owner", os_user=os_user))
    client.portal.call(store.operator_session_set_session_id, row, session_id)
    client.portal.call(store.operator_session_set_resumable, row, resumable)
    client.portal.call(store.operator_session_stop, row)


def test_a_2a_session_row_is_not_resumed(os_user_client, settings):
    """A row an Operator running as the owner left (os_user NULL) names a conversation in the
    owner's ~/.claude: harness-operator has no such id, and --resume on it aborts the CLI with
    'No conversation found'."""
    _seed_session(os_user_client, os_user=None, session_id=S9, resumable=True)
    _start(os_user_client)
    argv = _wait(lambda: b"argv:" in _scrollback(os_user_client) and _scrollback(os_user_client))
    assert b"--resume" not in argv
    os_user_client.post("/api/workflows/flow/operator/stop")


def test_with_an_os_user_the_owners_transcripts_do_not_make_a_session_resumable(os_user_client, settings):
    _seed_session(os_user_client, os_user="harness-operator", session_id=S9, resumable=False)
    _start(os_user_client)
    argv = _wait(lambda: b"argv:" in _scrollback(os_user_client) and _scrollback(os_user_client))
    assert b"--resume" not in argv
    os_user_client.post("/api/workflows/flow/operator/stop")


def test_a_resume_that_exits_before_reporting_is_not_tried_again(settings, tmp_path, monkeypatch):
    """A claude that aborts on --resume exits on its own before its MCP server reports:
    that id is not resumable, so the next Start begins a fresh conversation."""
    s = as_operator_user(settings, tmp_path / "exits", monkeypatch,
                         claude="import sys; print('argv:' + ' '.join(sys.argv[1:]), flush=True)\n")
    with TestClient(create_app(s)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        _seed_session(c, os_user=None, session_id=S9, resumable=True)
        _start(c)
        _wait(lambda: _status(c)["state"] == "stopped")
        _wait(lambda: _last_session(c)["stopped_at"] is not None)
        assert _last_session(c)["resumable"] == 0
        _start(c)
        argv = _wait(lambda: b"argv:" in _scrollback(c) and _scrollback(c))
        assert b"--resume" not in argv


# --- workflow list --------------------------------------------------------


def _listed(client):
    return {r["slug"]: r for r in client.get("/api/workflows").json()}


def test_workflow_list_marks_live_operators_and_runs(client):
    _flow(client)
    human_workflow(client)
    assert {(r["operator"], r["run"]) for r in _listed(client).values()} == {(False, None)}

    _start(client)
    run = start(client, "human")
    wait_status(client, run["id"], "waiting")
    rows = _listed(client)
    assert (rows["flow"]["operator"], rows["flow"]["run"]) == (True, None)
    assert (rows["human"]["operator"], rows["human"]["run"]) == (False, "waiting")

    client.post(f"/api/runs/{run['id']}/stop")
    client.post("/api/workflows/flow/operator/stop")
    _wait(lambda: {(r["operator"], r["run"]) for r in _listed(client).values()} == {(False, None)})


def test_a_live_workflow_cannot_be_deleted(client):
    _flow(client)
    human_workflow(client)
    _start(client)
    run = start(client, "human")
    wait_status(client, run["id"], "waiting")
    assert client.delete("/api/workflows/flow").status_code == 409
    assert client.delete("/api/workflows/human").status_code == 409

    client.post(f"/api/runs/{run['id']}/stop")
    client.post("/api/workflows/flow/operator/stop")
    _wait(lambda: {(r["operator"], r["run"]) for r in _listed(client).values()} == {(False, None)})
    assert client.delete("/api/workflows/flow").status_code == 204
    assert client.delete("/api/workflows/human").status_code == 204


def test_set_agent_refused_while_running(client):
    _start(client)
    r = client.put("/api/workflows/flow/operator/agent", json={"agent": "opencode", "model": ""})
    assert r.status_code == 409 and "stop the Operator first" in r.text
    assert _status(client)["agent"] == "claude_code"
    client.post("/api/workflows/flow/operator/stop")


def test_status_reports_agent_and_model(client):
    assert _status(client)["agent"] == "claude_code" and _status(client)["model"] == ""
    r = client.put("/api/workflows/flow/operator/agent",
                   json={"agent": "opencode", "model": "openai/gpt-5.4-mini"})
    assert r.status_code == 200, r.text
    assert r.json()["agent"] == "opencode" and r.json()["state"] == "stopped"
    st = _status(client)
    assert st["agent"] == "opencode" and st["model"] == "openai/gpt-5.4-mini"


def test_set_agent_rejects_unknown_agent(client):
    r = client.put("/api/workflows/flow/operator/agent", json={"agent": "gemini", "model": ""})
    assert r.status_code == 422


def test_operator_models_lists_keyed_providers(client):
    client.app.state.keys.set_key("anthropic", "k")  # a provider with no key is not offered
    models = client.get("/api/operator/models").json()
    assert "anthropic/claude-haiku-5-5" in models and not any(m.startswith("fake/") for m in models)
    assert not any(m.count("/") > 1 for m in models)


def test_status_reports_has_menus_for_the_chosen_agent(client):
    assert _status(client)["has_menus"] is True
    client.put("/api/workflows/flow/operator/agent", json={"agent": "opencode", "model": ""})
    assert _status(client)["has_menus"] is False


def test_operator_models_skip_media_models(client):
    for provider in ("together", "deepinfra"):
        client.app.state.keys.set_key(provider, "k")
    models = client.get("/api/operator/models").json()
    media = {"together/black-forest-labs/FLUX.1-kontext-pro", "together/ByteDance/Seedance-2.5",
             "deepinfra/google/nano-banana-2", "deepinfra/Wan-AI/Wan2.7-I2V"}
    assert not media & set(models)


@pytest.mark.parametrize("kind", ["file", "symlink"])
def test_a_start_refused_over_the_memory_folder_leaves_no_token_and_a_later_start_works(client, settings, kind):
    mem = settings.operator_dir / "flow" / "memory"
    mem.parent.mkdir(parents=True, exist_ok=True)
    if kind == "file":
        mem.write_text("not a folder")
    else:
        (settings.operator_dir / "elsewhere").mkdir()
        mem.symlink_to(settings.operator_dir / "elsewhere")
    r = client.post("/api/workflows/flow/operator/start")
    assert r.status_code == 409 and str(mem) in r.json()["detail"]
    assert not (settings.tokens_dir / "operators" / "flow").exists()  # no operator token left
    assert _status(client)["state"] == "stopped" and _last_session(client) is None
    mem.unlink()
    _start(client)
    assert (settings.operator_dir / "flow" / "memory").is_dir()
    client.post("/api/workflows/flow/operator/stop")
