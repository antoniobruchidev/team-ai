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


X = "effect:read\nresult = 'X'"
X_CODE = "result = 'X'"


def _set_py(doc, code):
    for n in doc["nodes"]:
        if n["id"] == "py":
            n["config"]["code"] = code
    return doc


def test_owner_save_never_approves_operator_code_seen_unapproved(client, operator):
    """The final review's C1: the canvas merge keeps the owner's whole node, still carrying the
    operator's code X, after the operator moved on to X2; the owner's save must not approve X."""
    wf, r = _operator_put(client, operator, {**PY, "config": {"code": X_CODE, "inputs": []}})
    assert r.status_code == 200, r.text
    owner_copy = client.get(f"/api/workflows/{wf['slug']}").json()["workflow"]  # baseline holds X
    stored = client.get(f"/api/workflows/{wf['slug']}").json()["workflow"]
    assert operator.put(f"/api/workflows/{wf['slug']}", json=_set_py(stored, "result = 'X2'")).status_code == 200
    # the owner's stale save gets a 409, the merge keeps its whole node A (code X) and saves again
    for n in owner_copy["nodes"]:
        if n["id"] == "py":
            n["title"] = "retitled"
    assert client.put(f"/api/workflows/{wf['slug']}", json=owner_copy).status_code == 409
    owner_copy["revision"] = client.get(f"/api/workflows/{wf['slug']}").json()["workflow"]["revision"]
    r = client.put(f"/api/workflows/{wf['slug']}", json=owner_copy)
    assert r.status_code == 200, r.text
    assert not client.app.state.code_gate.is_approved(X)
    assert WAIT in r.json()["issues"]
    run = start(client, wf["slug"])
    body = wait_status(client, run["id"], "completed", "failed")
    assert body["run"]["status"] == "failed"


def test_import_never_approves_operator_code_seen_unapproved(client, operator):
    _operator_put(client, operator, {**PY, "config": {"code": X_CODE, "inputs": []}})
    doc = {**_wf({**PY, "config": {"code": X_CODE, "inputs": []}}, name="Imported"), "slug": "x"}
    r = client.post("/api/workflows/import", json=doc)
    assert r.status_code == 201, r.text
    assert not client.app.state.code_gate.is_approved(X)
    issues = client.get(f"/api/workflows/{r.json()['slug']}").json()["issues"]
    assert WAIT in issues


def test_library_post_of_code_seen_unapproved_is_409(client, operator):
    from test_library_api import SPEC, fake

    fake(client)
    _operator_put(client, operator, {**PY, "config": {"code": X_CODE, "inputs": []}})
    for effect in ("read", "write"):
        r = client.post("/api/library", json={**SPEC, "code": X_CODE, "effect": effect, "secrets": []})
        assert r.status_code == 409, r.text
        assert r.json() == {"error": "code_waits_for_approval"}
    assert client.get("/api/library").json() == []
    # code nobody saw unapproved still publishes
    assert client.post("/api/library", json={**SPEC, "code": "out = 'fresh'", "secrets": []}).status_code == 201


def test_library_post_of_code_seen_unapproved_with_network_and_limits_is_409(client, operator):
    from test_library_api import SPEC, fake

    fake(client)
    config = {"code": X_CODE, "inputs": [], "network": True, "lan": True, "limits": {"memory_mb": 2048}}
    _operator_put(client, operator, {**PY, "config": config})
    asks = {"network": True, "lan": True, "limits": {"memory_mb": 2048}}
    # as the operator wrote it, or with the home network dropped
    for spec in ({**SPEC, **asks}, {**SPEC, **asks, "lan": False}):
        r = client.post("/api/library", json={**spec, "code": X_CODE, "secrets": []})
        assert r.status_code == 409, r.text
    assert client.get("/api/library").json() == []


def test_a_decided_proposal_approves_code_seen_unapproved(client, operator):
    wf, _ = _operator_put(client, operator, {**PY, "config": {"code": X_CODE, "inputs": []}})
    gate = client.app.state.code_gate
    assert gate.is_seen(X)
    case = {"why": "w" * 200, "reach": "nothing", "effect": "read"}
    r = operator.post(f"/api/workflows/{wf['slug']}/proposals", json={"kind": "code", "node_id": "py", "case": case})
    assert r.status_code == 201, r.text
    assert client.post(f"/api/proposals/{r.json()['id']}/approve").json()["status"] == "approved"
    assert gate.is_approved(X) and not gate.is_seen(X)


def test_texts_left_unapproved_at_start_are_seen(settings):
    from app.engine.graph import Node, Workflow
    from app.store.workflows import WorkflowStore

    with TestClient(create_app(settings)):
        pass  # the seed runs on an empty store
    store = WorkflowStore(settings.data_dir / "workflows", examples=settings.workflows_dir)
    store.save(Workflow(name="New", slug="new", nodes=[
        Node(id="py", type="python_code", config={"code": X_CODE, "inputs": []})], edges=[]))
    with TestClient(create_app(settings)) as c:
        assert c.app.state.code_gate.is_seen(X) and not c.app.state.code_gate.is_approved(X)


def test_shipped_examples_are_approved_at_every_start(settings):
    import json as _json

    settings.workflows_dir.mkdir(parents=True, exist_ok=True)
    with TestClient(create_app(settings)):
        pass  # the seed ran before the example changed
    example = {"name": "Ex", "slug": "ex", "nodes": [
        {"id": "py", "type": "python_code", "config": {"code": "result = 'pulled'", "inputs": []}}], "edges": []}
    (settings.workflows_dir / "ex.json").write_text(_json.dumps(example))
    with TestClient(create_app(settings)) as c:
        gate = c.app.state.code_gate
        assert gate.is_approved("effect:read\nresult = 'pulled'")
        assert not gate.is_seen("effect:read\nresult = 'pulled'")


def test_waiting_lists_the_nodes_whose_code_waits(client, operator):
    wf, _ = _operator_put(client, operator, {**PY, "config": {"code": X_CODE, "inputs": []}})
    assert client.get(f"/api/workflows/{wf['slug']}/waiting").json() == {"nodes": ["py"]}
    assert operator.get(f"/api/workflows/{wf['slug']}/waiting").status_code == 200
    case = {"why": "w" * 200, "reach": "nothing", "effect": "read"}
    pid = operator.post(f"/api/workflows/{wf['slug']}/proposals",
                        json={"kind": "code", "node_id": "py", "case": case}).json()["id"]
    client.post(f"/api/proposals/{pid}/approve")
    assert client.get(f"/api/workflows/{wf['slug']}/waiting").json() == {"nodes": []}
    assert client.get("/api/workflows/nope/waiting").status_code == 404


BOX = {"id": "b1", "type": "group", "title": "Box", "config": {
    "nodes": [{**PY, "config": {"code": "result = 'boxed'", "inputs": []}}], "edges": [], "inputs": [],
    "outputs": [{"name": "result", "node": "py", "port": "result"}]}}
BOX_WAIT = {**WAIT, "node_id": "b1", "message": "b1.py: code waits for the owner's approval: propose it"}


def test_owner_put_approves_the_code_inside_a_box(client):
    wf = save(client, "Flow", [BOX], [edge(1, "b1", "result", "goal", "result")])
    assert BOX_WAIT not in client.get(f"/api/workflows/{wf['slug']}").json()["issues"]
    assert client.get(f"/api/workflows/{wf['slug']}/waiting").json() == {"nodes": []}
    run = start(client, wf["slug"])
    body = wait_status(client, run["id"], "completed", "failed")
    assert body["run"]["status"] == "completed" and body["run"]["goal_result"] == "boxed"


def test_operator_put_of_code_inside_a_box_waits_on_the_box(client, operator):
    wf = client.post("/api/workflows", json={"name": "Flow"}).json()
    wf["nodes"], wf["edges"] = [GOAL, OPERATOR, BOX], [edge(1, "b1", "result", "goal", "result")]
    r = operator.put(f"/api/workflows/{wf['slug']}", json=wf)
    assert r.status_code == 200, r.text
    assert BOX_WAIT in r.json()["issues"]
    assert client.get(f"/api/workflows/{wf['slug']}/waiting").json() == {"nodes": ["b1"]}
    assert client.app.state.code_gate.is_seen("effect:read\nresult = 'boxed'")
    run = start(client, wf["slug"])
    body = wait_status(client, run["id"], "completed", "failed")
    assert body["run"]["status"] == "failed"
