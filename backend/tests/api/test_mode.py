import pytest
from test_ws import _recv
from runs_helpers import human_workflow, save, start, wait_status

WRITES = [
    ("PUT", "/api/workflows/flow", lambda c: c.get("/api/workflows/flow").json()["workflow"]),
    ("POST", "/api/workflows/flow/runs", lambda c: {}),
    ("POST", "/api/runs/{run}/stop", None),
    ("POST", "/api/runs/{run}/step", None),
    ("POST", "/api/runs/{run}/input", lambda c: {"node_id": "ask", "value": "x"}),
    ("POST", "/api/runs/{run}/emit", lambda c: {"port": "answer", "value": "x"}),
    ("POST", "/api/runs/{run}/done", None),
    ("POST", "/api/runs/{run}/apply", None),
]


@pytest.fixture
def run_id(client):
    human_workflow(client, "flow")
    return start(client, "flow")["id"]


def _call(client, operator, run_id, method, path, body):
    path = path.format(run=run_id)
    kw = {"json": body(client)} if body else {}
    return path, operator.request(method, path, **kw)


@pytest.mark.parametrize("method,path,body", WRITES)
def test_operator_write_refused_in_monitor(client, operator, run_id, method, path, body):
    assert client.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"}).status_code == 200
    path, r = _call(client, operator, run_id, method, path, body)
    assert r.status_code == 403
    assert r.json()["detail"] == {
        "error": "monitor_mode",
        "mode": "monitor",
        "attempted": f"{method} {path}",
        "hint": "only the owner can switch the mode, from the canvas",
    }


@pytest.mark.parametrize("method,path,body", WRITES)
def test_operator_write_allowed_in_edit(client, operator, run_id, method, path, body):
    _, r = _call(client, operator, run_id, method, path, body)
    assert r.status_code not in (401, 403), r.text


def test_operator_cannot_touch_other_workflow(client, operator):
    save(client, "other", [], [])
    assert operator.get("/api/workflows/other").status_code == 403
    assert operator.put("/api/workflows/other", json={}).status_code == 403
    assert operator.delete("/api/workflows/other").status_code == 403
    assert operator.post("/api/workflows/other/runs", json={}).status_code == 403
    assert operator.get("/api/workflows/other/operator").status_code == 403
    assert operator.get("/api/runs", params={"workflow": "other"}).status_code == 403


def test_operator_cannot_touch_run_of_other_workflow(client, operator):
    human_workflow(client, "other")
    other_run = start(client, "other")["id"]
    assert operator.get(f"/api/runs/{other_run}").status_code == 403
    assert operator.post(f"/api/runs/{other_run}/stop").status_code == 403
    assert operator.get("/api/runs").status_code == 200


def test_operator_reads_own_workflow_in_monitor(client, operator):
    save(client, "flow", [], [])
    client.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"})
    assert operator.get("/api/workflows/flow").status_code == 200
    assert operator.get("/api/workflows/flow/operator").json()["mode"] == "monitor"


def test_operator_cannot_create_workflow(client, operator):
    assert operator.post("/api/workflows", json={"name": "New"}).status_code == 403


@pytest.mark.parametrize("mode", ["edit", "monitor"])
def test_operator_cannot_change_mode(client, operator, mode):
    client.put("/api/workflows/flow/operator/mode", json={"mode": mode})
    r = operator.put("/api/workflows/flow/operator/mode", json={"mode": "edit"})
    assert r.status_code == 403
    assert client.get("/api/workflows/flow/operator").json()["mode"] == mode


def test_owner_sets_mode(client):
    assert client.get("/api/workflows/flow/operator").json()["mode"] == "edit"
    r = client.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"})
    assert r.status_code == 200 and r.json()["mode"] == "monitor"
    assert client.get("/api/workflows/flow/operator").json()["mode"] == "monitor"
    assert client.put("/api/workflows/flow/operator/mode", json={"mode": "bogus"}).status_code == 422


def _close_code(ws):
    try:
        _recv(ws)
    except Exception as exc:  # starlette WebSocketDisconnect
        return getattr(exc, "code", None)
    raise AssertionError("expected close")


def test_ws_workflows_other_slug_closes_4403_for_operator(client, operator):
    save(client, "other", [], [])
    with operator.websocket_connect("/ws/workflows/other") as ws:
        assert _close_code(ws) == 4403


def test_ws_runs_of_other_workflow_closes_4403_for_operator(client, operator):
    human_workflow(client, "other")
    other_run = start(client, "other")["id"]
    with operator.websocket_connect(f"/ws/runs/{other_run}") as ws:
        assert _close_code(ws) == 4403


def test_operator_cannot_read_other_workflows_blob_via_own_run(client, operator):
    save(client, "other", [{"id": "py", "type": "python_code",
                            "config": {"code": "result = 'x' * 5000", "inputs": []}}], [])
    other = start(client, "other")
    events = wait_status(client, other["id"], "completed", "failed")["events"]
    ref = next(e for e in events if e["type"] == "node_finished" and e["node_id"] == "py")["payload"]["outputs"]["result"]
    human_workflow(client, "flow")
    own = start(client, "flow")["id"]
    assert client.get(f"/api/runs/{other['id']}/blobs/{ref['$blob']}").status_code == 200
    assert operator.get(f"/api/runs/{own}/blobs/{ref['$blob']}").status_code == 404
    assert operator.get(f"/api/runs/{other['id']}/blobs/{ref['$blob']}").status_code == 403


def test_operator_cannot_delete_its_workflow_in_any_mode(client, operator):
    human_workflow(client, "flow")
    assert operator.delete("/api/workflows/flow").status_code == 403
    client.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"})
    assert operator.delete("/api/workflows/flow").status_code == 403
    assert client.get("/api/workflows/flow").status_code == 200


def test_operator_lists_only_its_own_workflow(client, operator):
    human_workflow(client, "flow")
    client.post("/api/workflows", json={"name": "Other"})
    slugs = [r["slug"] for r in operator.get("/api/workflows").json()]
    assert slugs == ["flow"]
    assert "other" in [r["slug"] for r in client.get("/api/workflows").json()]


def test_run_from_here_requires_a_parent_run_of_the_same_workflow(client, operator):
    human_workflow(client, "flow")
    human_workflow(client, "other")
    parent = start(client, "other")
    wait_status(client, parent["id"], "waiting")
    # the operator of "flow" cannot seed its run from a run of "other"
    r = operator.post("/api/workflows/flow/runs", json={"from_node": "ask", "parent_run_id": parent["id"]})
    assert r.status_code == 404
    r = client.post("/api/workflows/flow/runs", json={"from_node": "ask", "parent_run_id": parent["id"]})
    assert r.status_code == 404
