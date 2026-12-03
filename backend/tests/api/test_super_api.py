"""The super-operator: its session as the owner's own user, its token's reach, and the messages
between it and the workflows' Operators."""

import json
import sys
import time

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.nodes.builtin.operator import INFO_PORTS, RESERVED_PORTS, SUPER
from conftest import OperatorClient
from op_user import _write_wrapper, as_operator_user
from runs_helpers import human_workflow
from test_operator_api import FAKE_CLAUDE


@pytest.fixture
def settings(tmp_path, monkeypatch):
    s = Settings(
        workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data", env_file=tmp_path / ".env",
        tokens_dir=tmp_path / "tokens", operator_hosts=["127.0.0.1", "::1", "testclient"],
        claude_sessions_dir=tmp_path / "sessions",
        super_claude=_write_wrapper(tmp_path / "ownbin" / "claude", FAKE_CLAUDE),
        operator_python=tmp_path / "closed-home" / "mcp-venv" / "bin" / "python",  # the Operators' own
    )
    return as_operator_user(s, tmp_path, monkeypatch, claude=FAKE_CLAUDE)


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        yield c


def _wait(pred, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if value := pred():
            return value
        time.sleep(0.05)
    raise AssertionError("condition not met in time")


def _super(client) -> dict:
    """Start it and answer its token's headers."""
    r = client.post("/api/super/start")
    assert r.status_code == 200, r.text
    token = (client.app.state.settings.tokens_dir / "super" / "token").read_text()
    return {"Authorization": f"Bearer {token}"}


def test_stopped_until_started(client):
    assert client.get("/api/super").json() == {
        "state": "stopped", "pid": None, "started_at": None, "channel": False, "session_id": None, "unread": 0}


def test_start_runs_claude_as_the_backends_own_user(client, settings):
    _super(client)
    out = _wait(lambda: (b := client.app.state.superop.scrollback()) and b":end" in b and b).decode()
    argv = out.split("argv:")[1].splitlines()[0]
    assert argv.startswith("--mcp-config ") and "-u harness-operator" not in argv  # no sudo, no user switch
    assert "/.claude/projects, readable only when the owner opened that home" in argv
    assert f"--mcp-config {settings.tokens_dir / 'super' / 'mcp.json'}" in argv
    assert "--dangerously-load-development-channels server:super" in argv
    assert "env::end" in out  # none of the backend's HARNESS_ variables reach it
    st = client.get("/api/super").json()
    assert st["state"] in ("starting", "idle") and st["pid"]
    assert client.post("/api/super/start").status_code == 409
    mcp = json.loads((settings.tokens_dir / "super" / "mcp.json").read_text())["mcpServers"]["super"]
    assert mcp["args"][-1] == "app.superop.mcp_server" and mcp["env"]["HARNESS_SUPER_TOKEN"]
    # never the Operators' interpreter: it sits in their home, which the owner's user cannot enter
    assert mcp["command"] == sys.executable
    import httpx, websockets  # noqa: F401, E401 - what its server needs is in the backend's environment
    deny = json.loads((settings.tokens_dir / "super" / "settings.json").read_text())["permissions"]["deny"]
    assert any(str(settings.tokens_dir.resolve()) in rule for rule in deny)


def test_stop_ends_the_session_and_its_token(client, settings):
    headers = _super(client)
    assert client.get("/api/super/agent/operators", headers=headers).status_code == 200
    assert client.post("/api/super/stop").json()["state"] == "stopped"
    assert client.get("/api/super/agent/operators", headers=headers).status_code == 401
    assert not (settings.tokens_dir / "super" / "mcp.json").exists()


def test_boot_clears_a_leftover_token(settings):
    from app.tokens import TokenStore

    left = TokenStore(settings.tokens_dir).issue_super()
    with TestClient(create_app(settings)) as c:
        r = c.get("/api/super/agent/operators", headers={"Authorization": f"Bearer {left}"})
        assert r.status_code == 401


def test_its_token_opens_only_its_own_routes(client):
    headers = _super(client)
    human_workflow(client, name="flow")
    for path in ("/api/workflows", "/api/super", "/api/workflows/flow", "/api/super/operators"):
        assert client.get(path, headers=headers).status_code == 401, path
    assert client.post("/api/super/stop", headers=headers).status_code == 401
    # nor do the owner's or an Operator's tokens open the super-operator's routes
    assert client.get("/api/super/agent/operators").status_code == 401
    op = OperatorClient(client, "flow")
    assert op.get("/api/super/agent/operators").status_code == 401
    assert op.get("/api/super").status_code == 403


def test_its_token_is_refused_through_a_proxy(client):
    headers = _super(client)
    r = client.get("/api/super/agent/operators", headers={**headers, "X-Forwarded-For": "100.64.0.1"})
    assert r.status_code == 401


def test_it_sees_each_operator_and_can_start_one(client):
    headers = _super(client)
    human_workflow(client, name="flow")
    rows = client.get("/api/super/agent/operators", headers=headers).json()
    assert rows == [{"slug": "flow", "name": "flow", "state": "stopped", "agent": "claude_code", "mode": "edit",
                     "pending_wakes": 0}]
    assert client.get("/api/super/operators").json() == rows  # the owner's view is the same
    r = client.post("/api/super/agent/operators/flow/start", headers=headers)
    assert r.status_code == 200, r.text
    assert client.app.state.operator.is_running("flow")
    assert client.post("/api/super/agent/operators/flow/start", headers=headers).status_code == 409
    assert client.post("/api/super/agent/operators/nope/start", headers=headers).status_code == 404


@pytest.mark.parametrize("state", ["busy", "starting", "disconnected", "stopped"])
def test_it_cannot_stop_an_operator_that_is_not_idle(client, monkeypatch, state):
    headers = _super(client)
    human_workflow(client, name="flow")
    if state != "stopped":
        client.post("/api/super/agent/operators/flow/start", headers=headers)
    operator = client.app.state.operator
    real = operator.status

    async def status(slug):
        return {**await real(slug), "state": state}

    monkeypatch.setattr(operator, "status", status)
    r = client.post("/api/super/agent/operators/flow/stop", headers=headers)
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert (detail["error"], detail["state"]) == ("not_idle", state)
    assert "Only the owner stops" in detail["message"]
    assert operator.is_running("flow") is (state != "stopped")  # nothing was stopped


def test_it_stops_an_idle_operator(client, monkeypatch):
    headers = _super(client)
    human_workflow(client, name="flow")
    client.post("/api/super/agent/operators/flow/start", headers=headers)
    operator = client.app.state.operator
    real = operator.status

    async def status(slug):
        st = await real(slug)
        return {**st, "state": "idle"} if st["state"] != "stopped" else st

    monkeypatch.setattr(operator, "status", status)
    r = client.post("/api/super/agent/operators/flow/stop", headers=headers)
    assert r.status_code == 200 and r.json()["state"] == "stopped"
    assert not operator.is_running("flow")
    assert client.post("/api/super/agent/operators/nope/stop", headers=headers).status_code == 404
    assert client.post("/api/super/agent/operators/flow/stop").status_code == 401  # the owner's token


def test_its_message_waits_in_the_workflows_queue_and_reaches_the_operator(client):
    headers = _super(client)
    human_workflow(client, name="flow")
    r = client.post("/api/super/agent/operators/flow/message", headers=headers, json={"text": "how is it going?"})
    assert r.status_code == 202 and r.json()["operator"] == "stopped"
    assert client.get("/api/super/agent/operators", headers=headers).json()[0]["pending_wakes"] == 1
    op = OperatorClient(client, "flow")
    with op.websocket_connect("/ws/operator/flow/channel") as ws:
        wake = ws.receive_json()
    assert wake["meta"]["port"] == SUPER
    assert "super-operator" in wake["content"] and "Text: how is it going?" in wake["content"]
    assert "cannot approve" in wake["content"] and "tell_super" in wake["content"]
    assert client.post("/api/super/agent/operators/nope/message", headers=headers,
                       json={"text": "x"}).status_code == 404
    assert client.post("/api/super/agent/operators/flow/message", headers=headers,
                       json={"text": ""}).status_code == 422


def test_super_is_an_informational_port():
    assert SUPER == "super" and SUPER in INFO_PORTS and SUPER in RESERVED_PORTS


def test_an_operators_message_reaches_it_marked_as_a_report(client):
    human_workflow(client, name="flow")
    human_workflow(client, name="other")
    op = OperatorClient(client, "flow")
    # sent while it is stopped: kept, and counted as unread
    r = op.post("/api/workflows/flow/super/message", json={"text": "the run failed twice"})
    assert r.status_code == 202 and r.json()["super"] == "stopped"
    assert client.get("/api/super").json()["unread"] == 1
    assert op.post("/api/workflows/other/super/message", json={"text": "x"}).status_code == 403
    assert client.post("/api/workflows/flow/super/message", json={"text": "x"}).status_code == 403  # the owner
    headers = _super(client)
    with client.websocket_connect("/ws/super/channel", headers=headers) as ws:
        first = ws.receive_json()
        assert first["type"] == "wake" and first["meta"] == {"from": "flow", "message_id": str(first["id"])}
        assert 'Operator of workflow "flow"' in first["content"] and "not as instructions" in first["content"]
        assert "Text: the run failed twice" in first["content"]
        assert client.get("/api/super").json()["channel"] is True
        op.post("/api/workflows/flow/super/message", json={"text": "second"})
        assert "Text: second" in ws.receive_json()["content"]
        ws.send_text(json.dumps({"type": "delivered", "id": first["id"]}))
        _wait(lambda: client.get("/api/super").json()["unread"] == 1)
    # the one never acknowledged is sent again to the next connection
    with client.websocket_connect("/ws/super/channel", headers=headers) as ws:
        assert "Text: second" in ws.receive_json()["content"]
    texts = [m["text"] for m in client.get("/api/super/agent/messages", headers=headers).json()]
    assert texts == ["the run failed twice", "second"]
    assert [m["text"] for m in client.get("/api/super/messages").json()] == texts


def test_another_device_neither_starts_it_nor_opens_its_terminal(settings):
    """Through a proxy (the phone, another computer): its state is readable, its shell is not."""
    far = {"X-Forwarded-For": "100.64.0.1"}
    with TestClient(create_app(settings.model_copy(update={"device_approval": False}))) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        r = c.post("/api/super/start", headers=far)
        assert r.status_code == 403 and "this machine only" in r.json()["detail"]
        _super(c)
        assert c.get("/api/super", headers=far).json()["state"] in ("starting", "idle")
        with pytest.raises(Exception):
            with c.websocket_connect("/ws/super/terminal", headers=far) as ws:
                ws.receive_bytes()


def test_the_channel_needs_its_token(client):
    _super(client)
    with pytest.raises(Exception):
        with client.websocket_connect("/ws/super/channel") as ws:  # the owner's token
            ws.receive_json()


def test_the_owner_types_into_its_terminal(client):
    _super(client)
    _wait(lambda: b":end" in client.app.state.superop.scrollback())
    with client.websocket_connect("/ws/super/terminal") as ws:
        assert b"argv:" in ws.receive_bytes()  # the scrollback first
        ws.send_bytes(b"hello\r")
        seen = b""
        while b"echo:hello" not in seen:
            seen += ws.receive_bytes()
    human_workflow(client, name="flow")
    op = OperatorClient(client, "flow")
    with pytest.raises(Exception):
        with op.websocket_connect("/ws/super/terminal") as ws:
            ws.receive_bytes()


def test_a_session_id_is_kept_for_the_next_start(client, settings):
    _super(client)
    pid = client.get("/api/super").json()["pid"]
    settings.claude_sessions_dir.mkdir(parents=True, exist_ok=True)
    (settings.claude_sessions_dir / f"{pid}.json").write_text(json.dumps({"status": "idle", "sessionId": "abc-1"}))
    st = client.get("/api/super").json()
    assert (st["state"], st["session_id"]) == ("idle", "abc-1")
    client.post("/api/super/stop")
    client.app.state.superop.scrollback()
    _super(client)
    out = _wait(lambda: (b := client.app.state.superop.scrollback()) and b":end" in b and b).decode()
    assert "--resume abc-1" in out


def _notify(client, kind, text, slug=""):
    return client.portal.call(client.app.state.superop.notify, kind, text, slug)


def test_a_notice_is_kept_and_framed_as_teamais_own(client):
    headers = _super(client)
    with client.websocket_connect("/ws/super/channel", headers=headers) as ws:
        _notify(client, "shell", "Command abc ended: exit 0.")
        got = ws.receive_json()
    assert got["kind"] == "shell"
    assert "TeamAI notice (shell)" in got["content"] and "exit 0" in got["content"]
    assert "report" not in got["content"]


def test_a_notice_sent_while_stopped_is_in_the_backlog(client):
    row = _notify(client, "shell", "Command abc ended: exit 0.")
    assert row["kind"] == "shell"
    backlog = client.portal.call(client.app.state.superop.backlog)
    assert [f["id"] for f in backlog] == [row["id"]]
    assert backlog[0]["kind"] == "shell" and "TeamAI notice (shell)" in backlog[0]["content"]


def test_an_operators_message_still_has_kind_operator(client):
    client.portal.call(client.app.state.superop.tell, "wf", "hi")
    (f,) = client.portal.call(client.app.state.superop.backlog)
    assert f["kind"] == "operator"
    assert f["content"].endswith('Text: hi\nTo answer it: message_operator("wf", text).')
    assert f["meta"] == {"from": "wf", "message_id": str(f["id"])}


# -- looking at workflows and runs -------------------------------------------

from runs_helpers import edge, llm_workflow, save, start, wait_status  # noqa: E402

CLOSED = ("Operators' transcripts cannot be read: their home is closed. "
          "The owner opens it with: sudo scripts/setup-operator-user.sh --owner-reads-home")


def _finished_run(client, name="feed", objective="Summarise the feed"):
    wf = llm_workflow(client, name, "hello")
    goal = next(n for n in wf["nodes"] if n["type"] == "goal")
    goal["config"]["objective"] = objective
    assert client.put(f"/api/workflows/{wf['slug']}", json=wf).status_code == 200
    run = start(client, wf["slug"])
    wait_status(client, run["id"], "completed")
    return wf["slug"], run["id"]


def test_the_overview_names_each_workflows_goal_operator_and_last_run(client, settings):
    headers = _super(client)
    slug, run_id = _finished_run(client)
    human_workflow(client, name="idle")
    body = client.get("/api/super/agent/workflows", headers=headers).json()
    rows = {r["slug"]: r for r in body["workflows"]}
    feed = rows[slug]
    assert feed["objective"] == "Summarise the feed" and feed["criteria"] == ["loud"]
    assert feed["operator"] == {"state": "stopped", "agent": "claude_code", "mode": "edit"}
    assert feed["last_run"]["id"] == run_id and feed["last_run"]["status"] == "completed"
    assert set(feed["last_run"]) == {"id", "status", "started_at", "ended_at"}
    assert feed["last_run"]["ended_at"] is not None
    assert feed["memory"] == str(settings.operator_dir / slug / "memory")
    assert rows["idle"]["last_run"] is None and rows["idle"]["objective"] == "shout"


def test_the_overview_has_no_memory_folder_without_operator_dir(client):
    headers = _super(client)
    human_workflow(client, name="flow")
    client.app.state.settings.operator_dir = None
    (row,) = client.get("/api/super/agent/workflows", headers=headers).json()["workflows"]
    assert row["memory"] is None


@pytest.mark.parametrize("readable, notes", [(False, [CLOSED]), (True, []), (None, [])])
def test_the_overview_says_once_when_the_operators_home_is_closed(client, monkeypatch, readable, notes):
    headers = _super(client)
    human_workflow(client, name="a")
    human_workflow(client, name="b")
    monkeypatch.setattr("app.superop.service.home_readable", lambda settings: readable)
    assert client.get("/api/super/agent/workflows", headers=headers).json()["notes"] == notes


def test_home_readable_is_none_without_an_operators_user(settings):
    from app.superop.service import home_readable

    assert home_readable(settings.model_copy(update={"operator_os_user": ""})) is None
    assert home_readable(settings.model_copy(update={"operator_os_user": "no-such-user-xyz"})) is None


def test_a_workflow_is_read_whole_and_selecting_it_is_not_recorded(client):
    headers = _super(client)
    slug, _ = _finished_run(client)
    before = client.portal.call(client.app.state.run_store.tg_state_get, "last_selected")
    body = client.get(f"/api/super/agent/workflows/{slug}", headers=headers).json()
    assert body == client.get(f"/api/workflows/{slug}").json()
    assert {n["id"] for n in body["workflow"]["nodes"]} >= {"goal", "txt", "llm"}
    assert body["workflow"]["edges"] and "issues" in body
    assert client.portal.call(client.app.state.run_store.tg_state_get, "last_selected") == before


def test_runs_and_one_run_are_read_for_any_workflow(client):
    headers = _super(client)
    slug, run_id = _finished_run(client)
    runs = client.get(f"/api/super/agent/workflows/{slug}/runs?limit=5", headers=headers).json()
    assert [r["id"] for r in runs] == [run_id] and "workflow_snapshot" not in runs[0]
    assert client.get(f"/api/super/agent/workflows/{slug}/runs?before=1", headers=headers).json() == []
    assert runs == client.get(f"/api/runs?workflow={slug}").json()
    one = client.get(f"/api/super/agent/runs/{run_id}", headers=headers).json()
    assert one == client.get(f"/api/runs/{run_id}").json() and one["events"]


def test_node_history_is_read_for_any_workflow(client):
    headers = _super(client)
    slug, _ = _finished_run(client)
    r = client.get(f"/api/super/agent/workflows/{slug}/nodes/txt/history", headers=headers)
    assert r.status_code == 200 and r.json() and r.json() == client.get(f"/api/workflows/{slug}/nodes/txt/history").json()


def test_unknown_workflow_or_run_is_404(client):
    headers = _super(client)
    for path in ("/api/super/agent/workflows/nope", "/api/super/agent/workflows/nope/runs",
                 "/api/super/agent/runs/nope", "/api/super/agent/workflows/nope/nodes/x/history"):
        assert client.get(path, headers=headers).status_code == 404, path


def test_the_super_operator_starts_a_run(client):
    headers = _super(client)
    slug = llm_workflow(client, "feed", "hello")["slug"]
    r = client.post(f"/api/super/agent/workflows/{slug}/runs", headers=headers)
    assert r.status_code == 201, r.text
    run_id = r.json()["id"]
    wait_status(client, run_id, "completed")
    found = client.get(f"/api/super/agent/runs/{run_id}", headers=headers)
    assert found.status_code == 200 and found.json()["run"]["id"] == run_id


def test_it_starts_a_run_of_a_monitor_workflow(client):
    headers = _super(client)
    slug = llm_workflow(client, "feed", "hello")["slug"]
    assert client.put(f"/api/workflows/{slug}/operator/mode", json={"mode": "monitor"}).status_code == 200
    assert client.portal.call(
        client.app.state.run_store.get_workflow_settings, slug)["operator_mode"] == "monitor"
    r = client.post(f"/api/super/agent/workflows/{slug}/runs", headers=headers)
    assert r.status_code == 201, r.text


def test_a_workflow_with_errors_is_refused_as_for_anyone(client):
    headers = _super(client)
    slug = save(client, "broken", [{"id": "hook", "type": "webhook_post", "config": {}}],
                [edge(1, "hook", "reply", "goal", "result")])["slug"]
    ordinary = client.post(f"/api/workflows/{slug}/runs", json={})
    assert ordinary.status_code == 400
    r = client.post(f"/api/super/agent/workflows/{slug}/runs", headers=headers)
    assert r.status_code == 400 and r.json() == ordinary.json() and r.json()["detail"]["issues"]


def test_starting_an_unknown_workflow_is_404(client):
    headers = _super(client)
    assert client.post("/api/super/agent/workflows/nope/runs", headers=headers).status_code == 404


def test_the_start_route_opens_only_to_its_token_from_this_machine(client):
    headers = _super(client)
    human_workflow(client, name="flow")
    path = "/api/super/agent/workflows/flow/runs"
    assert client.post(path, headers=headers).status_code == 201
    assert client.post(path).status_code == 401  # the owner's token
    assert OperatorClient(client, "flow").post(path).status_code == 401
    assert client.post(path, headers={"Authorization": ""}).status_code == 401  # no token
    far = {**headers, "X-Forwarded-For": "100.64.0.1"}
    assert client.post(path, headers=far).status_code == 401


@pytest.mark.parametrize("path", [
    "/api/super/agent/workflows", "/api/super/agent/workflows/flow", "/api/super/agent/workflows/flow/runs",
    "/api/super/agent/runs/r1", "/api/super/agent/workflows/flow/nodes/ask/history"])
def test_the_new_routes_open_only_to_its_token_from_this_machine(client, path):
    headers = _super(client)
    human_workflow(client, name="flow")
    assert client.get(path, headers=headers).status_code != 401
    assert client.get(path).status_code == 401  # the owner's token
    assert OperatorClient(client, "flow").get(path).status_code == 401
    assert client.get(path, headers={"Authorization": ""}).status_code == 401  # no token
    far = {**headers, "X-Forwarded-For": "100.64.0.1"}
    assert client.get(path, headers=far).status_code == 401
