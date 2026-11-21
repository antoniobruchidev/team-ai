"""Box tokens: they reach only /api/agent, and through it only their own box."""

import time

import pytest
from starlette.websockets import WebSocketDisconnect

from app.api.agent import in_box
from app.engine.events import RunEvent
from app.engine.graph import Workflow

GOAL = {"id": "goal", "type": "goal", "config": {"objective": "o", "criteria": ["c"]}}
OPERATOR = {"id": "operator", "type": "operator"}


def _text(nid):
    return {"id": nid, "type": "text", "config": {"text": "hi"}}


def _box(bid, *nodes, agent=None):
    box = {"id": bid, "type": "group", "config": {"nodes": list(nodes), "edges": [], "inputs": [], "outputs": []}}
    if agent is not None:
        box["agent"] = agent
    return box


def _save_flow(client, *nodes):
    got = client.get("/api/workflows/flow")
    wf = got.json()["workflow"] if got.status_code == 200 else client.post("/api/workflows", json={"name": "Flow"}).json()
    wf["nodes"] = [GOAL, OPERATOR, *nodes]
    wf["edges"] = []
    r = client.put("/api/workflows/flow", json=wf)
    assert r.status_code == 200, r.text


@pytest.fixture
def flow(client):
    """flow: b1 (agent `watch`) holds a, b1x holds a, c stands alone."""
    assert client.put("/api/agent-profiles/watch", json={"actions": ["run_tests"]}).status_code == 200
    _save_flow(client, _box("b1", _text("a"), agent={"profile": "watch"}), _box("b1x", _text("a")), _text("c"))
    return client


def _agent(client, box="b1"):
    return {"Authorization": f"Bearer {client.app.state.tokens.issue_box('flow', box)}"}


def _run(client, *node_ids) -> str:
    store = client.app.state.run_store
    wf = Workflow.model_validate({"name": "Flow", "slug": "flow", "nodes": [], "edges": []})

    async def make():
        run = await store.create_run(wf)
        await store.append(RunEvent(seq=0, run_id=run.id, ts=time.time(), type="run_started"))
        for nid in node_ids:
            await store.append(RunEvent(seq=0, run_id=run.id, ts=time.time(), type="node_started", node_id=nid))
        await store.append(RunEvent(seq=0, run_id=run.id, ts=time.time(), type="log", payload={"m": "x"}))
        await store.append(RunEvent(seq=0, run_id=run.id, ts=time.time(), type="run_finished"))
        return run.id

    return client.portal.call(make)


def test_in_box():
    assert in_box("b1", "b1") and in_box("b1", "b1.a") and in_box("b1", "b1.x.y")
    assert not in_box("b1", "b1x.a") and not in_box("b1", "c") and not in_box("b1.a", "b1")


def test_a_box_token_is_refused_everywhere_but_the_agent_api(flow):
    h = _agent(flow)
    r = flow.get("/api/workflows/flow", headers=h)
    assert r.status_code == 403
    assert r.json()["detail"] == "box agents use /api/agent only"
    assert flow.post("/api/workflows/flow/runs", headers=h, json={}).status_code == 403
    assert flow.get("/api/runs?workflow=flow", headers=h).status_code == 403
    assert flow.get("/api/sandbox", headers=h).status_code == 403
    with pytest.raises(WebSocketDisconnect):
        with flow.websocket_connect("/ws/operator/flow/channel", headers=h) as ws:
            ws.receive_text()
    with pytest.raises(WebSocketDisconnect):
        with flow.websocket_connect("/ws/workflows/flow", headers=h) as ws:
            ws.receive_text()
    me = flow.get("/api/agent/me", headers=h)
    assert me.status_code == 200
    assert me.json() == {"slug": "flow", "box": "b1", "profile": "watch", "actions": ["run_tests"],
                         "monitor": False}


def test_the_owner_and_the_operator_are_not_box_agents(flow):
    assert flow.get("/api/agent/me").status_code == 403
    op = {"Authorization": f"Bearer {flow.app.state.tokens.issue_operator('flow')}"}
    r = flow.get("/api/agent/me", headers=op)
    assert (r.status_code, r.json()["detail"]) == (403, "box agents only")


def test_the_box_view_is_the_boxes_get(flow):
    h = _agent(flow)
    got = flow.get("/api/agent/box", headers=h).json()
    assert got == flow.get("/api/workflows/flow/box/b1").json()
    assert got["agent"] == {"profile": "watch", "instructions": ""}


def test_events_of_other_boxes_are_hidden(flow):
    run_id = _run(flow, "b1.a", "b1x.a", "c")
    h = _agent(flow)
    got = flow.get(f"/api/agent/runs/{run_id}", headers=h).json()
    assert [(e["type"], e["node_id"]) for e in got["events"]] == [
        ("run_started", None), ("node_started", "b1.a"), ("run_finished", None)]
    assert got["run"]["id"] == run_id and "workflow_snapshot" not in got["run"]
    assert got["services"] == []
    assert [r["id"] for r in flow.get("/api/agent/runs", headers=h).json()["runs"]] == [run_id]


def test_a_run_of_another_workflow_is_404(flow):
    other = flow.post("/api/workflows", json={"name": "Other"}).json()
    store = flow.app.state.run_store
    run = flow.portal.call(store.create_run, Workflow.model_validate(other))
    assert flow.get(f"/api/agent/runs/{run.id}", headers=_agent(flow)).status_code == 404
    assert flow.get(f"/api/agent/runs/{run.id}/services/b1.a/logs", headers=_agent(flow)).status_code == 404


def test_logs_of_a_service_outside_the_box_are_403(flow):
    run_id = _run(flow, "b1.a", "c")
    h = _agent(flow)
    assert flow.get(f"/api/agent/runs/{run_id}/services/c/logs", headers=h).status_code == 403
    assert flow.get(f"/api/agent/runs/{run_id}/services/b1x.a/logs", headers=h).status_code == 403

def test_logs_of_a_step_that_is_no_service_say_where_its_errors_are(flow):
    """An empty log would read as 'the step printed nothing'; a code step's errors are in the run's events."""
    run_id = _run(flow, "b1.a")
    r = flow.get(f"/api/agent/runs/{run_id}/services/b1.a/logs", headers=_agent(flow))
    assert r.status_code == 404
    assert r.json()["detail"] == (f"b1.a is not a running service of run {run_id}: "
                                  "a step's output and errors are in the run's events (get_run)")


def test_an_agent_removed_from_the_box_loses_access(flow):
    h = _agent(flow)
    assert flow.get("/api/agent/me", headers=h).status_code == 200
    _save_flow(flow, _box("b1", _text("a")), _box("b1x", _text("a")), _text("c"))
    r = flow.get("/api/agent/me", headers=h)
    assert (r.status_code, r.json()["detail"]) == (403, "this box has no agent now")


def test_a_box_token_is_refused_from_another_host(settings):
    from fastapi.testclient import TestClient

    from app.main import create_app

    settings.operator_hosts = ["127.0.0.1"]
    with TestClient(create_app(settings)) as c:
        t = c.app.state.tokens.issue_box("flow", "b1")
        assert c.get("/api/agent/me", headers={"Authorization": f"Bearer {t}"}).status_code == 401


def test_box_tokens_issue_resolve_and_revoke(settings):
    from app.tokens import TokenStore

    store = TokenStore(settings.tokens_dir)
    a, b, c = store.issue_box("flow", "b1"), store.issue_box("flow", "b1.b2"), store.issue_box("other", "x")
    assert (settings.tokens_dir / "boxes" / "flow" / "b1.b2").read_text() == b
    assert (settings.tokens_dir / "boxes" / "flow" / "b1").stat().st_mode & 0o777 == 0o600
    p = store.resolve(b)
    assert (p.kind, p.slug, p.box) == ("operator", "flow", "b1.b2")
    assert sorted(store.box_paths("flow")) == ["b1", "b1.b2"]
    store.revoke_box("flow", "b1")
    assert store.resolve(a) is None and store.resolve(b) is not None
    store.revoke_boxes("flow")
    assert store.resolve(b) is None and store.box_paths("flow") == []
    assert store.resolve(c) is not None
    store.revoke_all_boxes()
    assert store.resolve(c) is None
    assert store.box_paths("nobody") == []


@pytest.mark.parametrize("box", ["", "a/b", "..", "a..b", ".a", "a.", "../x", "a\0b", "a\\b"])
def test_a_box_path_cannot_leave_its_directory(settings, box):
    from app.tokens import TokenStore

    with pytest.raises(ValueError):
        TokenStore(settings.tokens_dir).issue_box("flow", box)


def test_service_manager_logs_is_the_tail():
    from app.serving.manager import ServiceManager, _Entry

    class Svc:
        addresses = {}

        def tail_text(self):
            return "last lines"

    class Bare:
        addresses = {}

    sm = ServiceManager(manager=None, install_id="t")
    sm._services[("r", "b1.a")] = _Entry("r", "b1.a", 0, Svc(), [])
    sm._services[("r", "b1.b")] = _Entry("r", "b1.b", 0, Bare(), [])
    assert sm.logs("r", "b1.a") == "last lines"
    assert sm.logs("r", "b1.b") == ""
    assert sm.logs("r", "nope") == ""


def test_the_run_record_is_cut_to_the_box(flow):
    store = flow.app.state.run_store
    wf = Workflow.model_validate({"name": "Flow", "slug": "flow", "nodes": [], "edges": []})
    unpacked = {"inputs": {}, "outputs": {}}

    async def make():
        run = await store.create_run(wf, boxes={"b1": unpacked, "b1.b2": unpacked, "b1x": unpacked})
        await store.set_status(run.id, "completed", goal_result={"met": True, "quote": "b1x said so"})
        return run.id

    run_id = flow.portal.call(make)
    h = _agent(flow)
    one = flow.get(f"/api/agent/runs/{run_id}", headers=h).json()["run"]
    [listed] = flow.get("/api/agent/runs", headers=h).json()["runs"]
    for run in (one, listed):
        assert run["boxes"] == {"b1": unpacked, "b1.b2": unpacked}
        assert "goal_result" not in run and "workflow_snapshot" not in run
        assert (run["id"], run["status"], run["workflow_slug"]) == (run_id, "completed", "flow")
    # the owner still sees the whole record
    assert flow.get(f"/api/runs/{run_id}").json()["run"]["goal_result"]["quote"] == "b1x said so"


def test_an_agent_whose_profile_is_gone_is_403(flow):
    h = _agent(flow)
    flow.portal.call(flow.app.state.profiles.delete, "watch")
    r = flow.get("/api/agent/me", headers=h)
    assert (r.status_code, r.json()["detail"]) == (403, "profile watch does not exist")


def test_an_over_long_box_path_is_a_value_error(settings):
    from app.tokens import TokenStore

    store = TokenStore(settings.tokens_dir)
    store.issue_box("flow", "b" * 200)
    with pytest.raises(ValueError):
        store.issue_box("flow", "b" * 201)
