import json
import time

import pytest
from runs_helpers import human_workflow, save, start, wait_status
from test_ws import _recv


def _tv(client, slug):
    return client.app.state.tv_tokens.issue(slug)[0]


def _connect(client, token, query=False):
    if query:  # an empty Authorization replaces the test client's owner Bearer
        return client.websocket_connect(f"/ws/tv?tv={token}&media=url", headers={"Authorization": ""})
    return client.websocket_connect("/ws/tv", headers={"Authorization": f"Bearer {token}"})


def _next(ws, timeout=10.0):
    """The next feed message that is not a keepalive."""
    while True:
        msg = json.loads(_recv(ws, timeout))
        assert msg["v"] == 1
        if msg["type"] != "keepalive":
            return msg


def _opening(ws):
    """hello, snapshot and the camera that follows it."""
    hello, snap, camera = _next(ws), _next(ws), _next(ws)
    assert hello["type"] == "hello" and snap["type"] == "snapshot" and camera["type"] == "camera"
    return hello, snap


def _closed_with(ws, code, timeout=10.0):
    try:
        while True:
            _recv(ws, timeout)
    except AssertionError:
        raise
    except Exception as exc:  # starlette WebSocketDisconnect
        assert getattr(exc, "code", None) == code, exc


def _publish(client, slug, payload):
    async def go():
        client.app.state.workflow_bus.publish(slug, payload)
    client.portal.call(go)


def test_hello_then_snapshot(client):
    save(client, "Flow", [{"id": "t", "type": "text", "config": {"text": "hi"}}], [])
    with _connect(client, _tv(client, "flow"), query=True) as ws:
        hello, snap = _opening(ws)
    assert hello == {"type": "hello", "v": 1, "slug": "flow"}
    assert snap["workflow"]["slug"] == "flow" and {n["id"] for n in snap["workflow"]["nodes"]} >= {"t"}
    assert any(t["name"] == "text" for t in snap["registry"])
    assert [p["name"] for p in snap["ports"]["t"]["outputs"]] == ["text"]
    assert snap["run"] is None and snap["events"] == []


def test_snapshot_carries_the_newest_run_and_its_events(client):
    human_workflow(client)
    run = start(client, "human")
    wait_status(client, run["id"], "waiting")
    with _connect(client, _tv(client, "human")) as ws:
        _, snap = _opening(ws)
        assert snap["run"]["id"] == run["id"]
        assert snap["events"] and snap["events"][0]["type"] == "run_started"
        client.post(f"/api/runs/{run['id']}/input", json={"node_id": "ask", "value": "yes"})
        types = []
        while "run_finished" not in types:
            msg = _next(ws)
            assert msg["type"] == "run_event" and msg["run_id"] == run["id"]
            types.append(msg["event"]["type"])
        seqs = [e["seq"] for e in snap["events"]]
        assert "node_input_received" in types and len(seqs) == len(set(seqs))


def test_saved_edit_arrives_with_ports(client):
    wf = save(client, "Flow", [], [])
    with _connect(client, _tv(client, "flow")) as ws:
        _opening(ws)
        wf["nodes"].append({"id": "t2", "type": "text", "config": {"text": "new"}})
        assert client.put("/api/workflows/flow", json=wf).status_code == 200
        msg = _next(ws)
    assert msg["type"] == "workflow_changed" and msg["revision"] == wf["revision"] + 1
    assert "t2" in {n["id"] for n in msg["workflow"]["nodes"]} and "t2" in msg["ports"]
    assert "by" not in msg


def test_shell_handoff_and_operator_reply_never_arrive(client):
    save(client, "Flow", [], [])
    with _connect(client, _tv(client, "flow")) as ws:
        _opening(ws)
        _publish(client, "flow", {"type": "shell_handoff", "handoff": {"id": 1, "title": "sudo"}})
        _publish(client, "flow", {"type": "operator_reply", "text": "private"})
        _publish(client, "flow", {"type": "file_handed", "file": {"id": "f1", "name": "r.md"}})
        msg = _next(ws)
    assert msg == {"type": "file_handed", "v": 1, "file": {"id": "f1", "name": "r.md"}}


def test_wakes_are_on_another_bus(client):
    """Wake messages go to the wake service's own Bus (key wake:<slug>), never the workflow bus."""
    from app.operator.wake import bus_key

    assert bus_key("flow") != "flow"
    assert client.app.state.operator.wake.bus is not client.app.state.workflow_bus


def test_a_run_started_after_connect_is_attached_within_3s(client):
    human_workflow(client)
    old = start(client, "human")
    wait_status(client, old["id"], "waiting")
    assert client.post(f"/api/runs/{old['id']}/stop").status_code == 202
    wait_status(client, old["id"], "stopped", "failed", "completed")
    with _connect(client, _tv(client, "human")) as ws:
        _, snap = _opening(ws)
        assert snap["run"]["id"] == old["id"]
        began = time.monotonic()
        new = start(client, "human")
        while True:
            msg = _next(ws, timeout=3.5)
            if msg["type"] == "run_attached":
                break
        assert time.monotonic() - began < 3
    assert msg["run"]["id"] == new["id"] and msg["events"][0]["type"] == "run_started"


def test_revoking_the_token_closes_4401(client):
    save(client, "Flow", [], [])
    token = _tv(client, "flow")
    with _connect(client, token) as ws:
        _opening(ws)
        assert client.request("DELETE", "/api/cast/token", json={"token": token}).status_code == 204
        _closed_with(ws, 4401, timeout=3)


def test_stop_closes_a_feed_opened_with_a_tv_renewed_token(client):
    save(client, "Flow", [], [])
    token = _tv(client, "flow")
    r = client.post("/api/tv/token/renew", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    renewed = r.json()["token"]
    with _connect(client, renewed) as ws:
        _opening(ws)
        assert client.request("DELETE", "/api/cast/token", json={"token": token}).status_code == 204  # the phone's Stop
        _closed_with(ws, 4401, timeout=3)


@pytest.mark.parametrize("token", ["", "junk", "owner", "operator"])
def test_a_bad_token_closes_4401(client, token):
    save(client, "Flow", [], [])
    if token == "owner":
        token = client.app.state.tokens.owner_token()
    elif token == "operator":
        token = client.app.state.tokens.issue_operator("flow")
    with _connect(client, token) as ws:
        _closed_with(ws, 4401)


def test_an_expired_token_closes_4401(client):
    save(client, "Flow", [], [])
    token, _ = client.app.state.tv_tokens.issue("flow", now=time.time() - 3601)
    with _connect(client, token) as ws:
        _closed_with(ws, 4401)


def test_deleting_the_workflow_sends_gone_and_closes_4404(client):
    save(client, "Flow", [], [])
    token = _tv(client, "flow")
    tv = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/tv/files/nope", headers=tv).status_code == 404  # the token reads, the file is missing
    with _connect(client, token) as ws:
        _opening(ws)
        began = time.monotonic()
        assert client.delete("/api/workflows/flow").status_code == 204
        assert _next(ws, timeout=3.5) == {"type": "gone", "v": 1}
        _closed_with(ws, 4404)
        assert time.monotonic() - began < 1  # on the revoke, not the 2 s existence poll
    assert client.app.state.tv_tokens.resolve(token) is None
    save(client, "Flow", [], [])  # a later workflow under the same slug
    assert client.get("/api/tv/files/nope", headers=tv).status_code == 401


def test_renaming_the_workflow_sends_gone(client):
    save(client, "Flow", [], [])
    token = _tv(client, "flow")
    tv = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/tv/files/nope", headers=tv).status_code == 404  # the token reads, the file is missing
    with _connect(client, token) as ws:
        _opening(ws)
        began = time.monotonic()
        assert client.post("/api/workflows/flow/rename", json={"name": "Other"}).status_code == 200
        assert _next(ws, timeout=3.5) == {"type": "gone", "v": 1}
        _closed_with(ws, 4404)
        assert time.monotonic() - began < 1  # on the revoke, not the 2 s existence poll
    assert client.app.state.tv_tokens.resolve(token) is None
    save(client, "Flow", [], [])  # a later workflow under the same slug
    assert client.get("/api/tv/files/nope", headers=tv).status_code == 401


def test_a_token_for_a_reads_only_a(client):
    save(client, "Alpha", [], [])
    save(client, "Beta", [{"id": "b", "type": "text", "config": {"text": "b"}}], [])
    with _connect(client, _tv(client, "alpha")) as ws:
        hello, snap = _opening(ws)
        _publish(client, "beta", {"type": "file_handed", "file": {"id": "fb"}})
        _publish(client, "alpha", {"type": "file_handed", "file": {"id": "fa"}})
        msg = _next(ws)
    assert hello["slug"] == "alpha" and snap["workflow"]["slug"] == "alpha"
    assert msg["file"]["id"] == "fa"

