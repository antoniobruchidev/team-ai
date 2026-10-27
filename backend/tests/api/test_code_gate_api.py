from runs_helpers import GOAL, OPERATOR, edge, human_workflow, save, start, wait_status

from app.main import create_app
from fastapi.testclient import TestClient

PY = {"id": "py", "type": "python_code", "config": {"code": "result = 'hi'", "inputs": []}}
WAIT = {
    "level": "warning", "node_id": "py", "edge_id": None,
    "message": "code waits for the owner's approval: propose it",
}


def _wf(py=PY, name="Flow"):
    return {"name": name, "nodes": [GOAL, OPERATOR, py],
            "edges": [edge(1, "py", "result", "goal", "result")]}


def _operator_put(client, operator, py=PY):
    wf = client.post("/api/workflows", json={"name": "Flow"}).json()
    wf["nodes"], wf["edges"] = _wf(py)["nodes"], _wf(py)["edges"]
    return wf, operator.put(f"/api/workflows/{wf['slug']}", json=wf)


def test_owner_put_approves_the_code_it_saves(client):
    wf = save(client, "Flow", [PY], [edge(1, "py", "result", "goal", "result")])
    assert WAIT not in client.get(f"/api/workflows/{wf['slug']}").json()["issues"]
    run = start(client, wf["slug"])
    assert wait_status(client, run["id"], "completed", "failed")["run"]["status"] == "completed"


def test_operator_put_saves_but_does_not_approve(client, operator):
    wf, r = _operator_put(client, operator)
    assert r.status_code == 200, r.text
    assert WAIT in r.json()["issues"]
    assert WAIT in client.get(f"/api/workflows/{wf['slug']}").json()["issues"]
    run = start(client, wf["slug"])
    body = wait_status(client, run["id"], "completed", "failed")
    assert body["run"]["status"] == "failed"
    assert any(e["type"] == "node_failed" and "approval" in e["payload"]["error"] for e in body["events"])


def test_code_on_disk_at_first_start_is_approved(settings):
    from app.engine.graph import Node, Workflow
    from app.store.workflows import WorkflowStore

    store = WorkflowStore(settings.data_dir / "workflows", examples=settings.workflows_dir)
    store.dir.mkdir(parents=True, exist_ok=True)
    store.save(Workflow(name="Old", slug="old", nodes=[Node(**{**PY, "title": "py"})], edges=[]))
    with TestClient(create_app(settings)) as c:
        gate = c.app.state.code_gate
        assert gate.is_approved("effect:read\nresult = 'hi'")
    # a text written after the seed is not approved by a restart
    store.save(Workflow(name="New", slug="new", nodes=[
        Node(id="py", type="python_code", config={"code": "result = 2", "inputs": []})], edges=[]))
    with TestClient(create_app(settings)) as c:
        assert not c.app.state.code_gate.is_approved("effect:read\nresult = 2")


def _operator_edits_py(client, operator, slug, code):
    wf = client.get(f"/api/workflows/{slug}").json()["workflow"]
    for n in wf["nodes"]:
        if n["id"] == "py":
            n["config"]["code"] = code
    r = operator.put(f"/api/workflows/{slug}", json=wf)
    assert r.status_code == 200, r.text


def test_run_from_here_and_apply_check_the_gate(client, operator):
    human_workflow(client, "flow")
    first = start(client, "flow")
    wait_status(client, first["id"], "waiting")
    client.post(f"/api/runs/{first['id']}/input", json={"node_id": "ask", "value": "yes"})
    assert wait_status(client, first["id"], "completed", "failed")["run"]["status"] == "completed"

    # run from here: the operator's edit is saved but not approved
    _operator_edits_py(client, operator, "flow", "result = 'op:' + inputs['input']")
    child = start(client, "flow", from_node="py", parent_run_id=first["id"])
    body = wait_status(client, child["id"], "completed", "failed")
    assert body["run"]["status"] == "failed"
    assert any(e["type"] == "node_failed" and "approval" in e["payload"]["error"] for e in body["events"])

    # apply: a live run adopts the unapproved code, and the node is held when it launches
    run = start(client, "flow")
    wait_status(client, run["id"], "waiting")
    _operator_edits_py(client, operator, "flow", "result = 'op2:' + inputs['input']")
    assert operator.post(f"/api/runs/{run['id']}/apply").status_code == 202
    client.post(f"/api/runs/{run['id']}/input", json={"node_id": "ask", "value": "yes"})
    body = wait_status(client, run["id"], "completed", "failed")
    assert body["run"]["status"] == "failed"
    assert any(e["type"] == "node_failed" and "approval" in e["payload"]["error"] for e in body["events"])


def test_import_by_the_owner_approves_the_file_code(client):
    doc = {**_wf(name="Imported"), "slug": "x"}
    r = client.post("/api/workflows/import", json=doc)
    assert r.status_code == 201, r.text
    assert client.app.state.code_gate.is_approved("effect:read\nresult = 'hi'")


def test_owner_put_does_not_approve_operator_code_it_carries_back(client, operator):
    wf, r = _operator_put(client, operator)
    assert r.status_code == 200
    doc = client.get(f"/api/workflows/{wf['slug']}").json()["workflow"]
    for n in doc["nodes"]:
        if n["id"] == "py":
            n["position"] = {"x": 500, "y": 40}
    r = client.put(f"/api/workflows/{wf['slug']}", json=doc)
    assert r.status_code == 200, r.text
    assert WAIT in r.json()["issues"]
    run = start(client, wf["slug"])
    body = wait_status(client, run["id"], "completed", "failed")
    assert body["run"]["status"] == "failed"
    assert any(e["type"] == "node_failed" and "approval" in e["payload"]["error"] for e in body["events"])


def test_owner_put_approves_a_text_it_introduces(client, operator):
    wf, _ = _operator_put(client, operator)
    doc = client.get(f"/api/workflows/{wf['slug']}").json()["workflow"]
    for n in doc["nodes"]:
        if n["id"] == "py":
            n["config"]["code"] = "result = 'owner'"
    r = client.put(f"/api/workflows/{wf['slug']}", json=doc)
    assert WAIT not in r.json()["issues"]
    run = start(client, wf["slug"])
    assert wait_status(client, run["id"], "completed", "failed")["run"]["status"] == "completed"


def test_default_builtin_condition_placed_by_the_operator_runs(client, operator):
    cond = {"id": "py", "type": "condition", "config": {}}
    src = {"id": "src", "type": "text", "config": {"text": "x"}}
    wf = client.post("/api/workflows", json={"name": "Flow"}).json()
    wf["nodes"] = [GOAL, OPERATOR, src, cond]
    wf["edges"] = [edge(1, "src", "text", "py", "value"), edge(2, "py", "true", "goal", "result")]
    assert operator.put(f"/api/workflows/{wf['slug']}", json=wf).status_code == 200
    run = start(client, wf["slug"])
    assert wait_status(client, run["id"], "completed", "failed")["run"]["status"] == "completed"
