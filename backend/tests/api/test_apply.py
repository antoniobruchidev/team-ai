"""POST /api/runs/{run_id}/apply: a live run adopts the current revision of its workflow."""

import json

from runs_helpers import human_workflow, start, wait_status


def _answer(client, run_id, value="yes"):
    r = client.post(f"/api/runs/{run_id}/input", json={"node_id": "ask", "value": value})
    assert r.status_code == 202, r.text


def test_apply_route_rejects_invalid_graph_and_leaves_run_untouched(client):
    human_workflow(client, "flow")
    run = start(client, "flow")
    wait_status(client, run["id"], "waiting")
    path = client.app.state.workflow_store.dir / "flow.json"
    doc = json.loads(path.read_text())
    doc["nodes"].append({"id": "bad", "type": "no_such_type"})
    for n in doc["nodes"]:
        if n["id"] == "py":
            n["config"]["code"] = "result = 'broken:' + inputs['input']"
    path.write_text(json.dumps(doc))

    r = client.post(f"/api/runs/{run['id']}/apply")
    assert r.status_code == 400
    assert any("no_such_type" in i["message"] for i in r.json()["detail"]["issues"])

    body = client.get(f"/api/runs/{run['id']}").json()
    assert body["run"]["status"] == "waiting"  # still live
    assert not any(e["type"] == "workflow_applied" for e in body["events"])
    _answer(client, run["id"])
    body = wait_status(client, run["id"], "completed", "failed")
    assert body["run"]["status"] == "completed" and body["run"]["goal_result"] == "old:yes"
    assert all(n["id"] != "bad" for n in body["run"]["workflow_snapshot"]["nodes"])


def test_apply_route_records_event_and_snapshot(client):
    wf = human_workflow(client, "flow")
    run = start(client, "flow")
    wait_status(client, run["id"], "waiting")
    for n in wf["nodes"]:
        if n["id"] == "py":
            n["config"]["code"] = "result = 'new:' + inputs['input']"
    saved = client.put("/api/workflows/flow", json=wf)
    assert saved.status_code == 200, saved.text
    revision = saved.json()["workflow"]["revision"]

    r = client.post(f"/api/runs/{run['id']}/apply")
    assert r.status_code == 202, r.text
    assert r.json() == {"revision": revision}

    body = client.get(f"/api/runs/{run['id']}").json()
    applied = [e for e in body["events"] if e["type"] == "workflow_applied"]
    assert [e["payload"] for e in applied] == [{"revision": revision, "by": "owner"}]
    assert body["run"]["workflow_snapshot"]["revision"] == revision

    _answer(client, run["id"])
    body = wait_status(client, run["id"], "completed", "failed")
    assert body["run"]["goal_result"] == "new:yes"  # py fires with the applied config


def test_apply_route_by_operator(client, operator):
    human_workflow(client, "flow")
    run = start(client, "flow")
    wait_status(client, run["id"], "waiting")
    assert operator.post(f"/api/runs/{run['id']}/apply").status_code == 202
    events = client.get(f"/api/runs/{run['id']}").json()["events"]
    assert [e["payload"]["by"] for e in events if e["type"] == "workflow_applied"] == ["operator"]


def test_apply_route_404_when_run_not_live(client):
    human_workflow(client, "flow")
    run = start(client, "flow")
    wait_status(client, run["id"], "waiting")
    client.post(f"/api/runs/{run['id']}/stop")
    wait_status(client, run["id"], "stopped")
    assert client.post(f"/api/runs/{run['id']}/apply").status_code == 404
    assert client.post("/api/runs/nope/apply").status_code == 404
