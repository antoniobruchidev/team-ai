import io
import tarfile

GOAL = {"id": "goal", "type": "goal", "config": {"objective": "x", "criteria": ["y"]}}
OPERATOR = {"id": "operator", "type": "operator"}
HOOK = {"id": "hook", "type": "webhook_input", "config": {}}


def _save(client, name, nodes):
    wf = client.post("/api/workflows", json={"name": name}).json()
    wf["nodes"], wf["edges"] = [GOAL, OPERATOR, *nodes], []
    r = client.put(f"/api/workflows/{wf['slug']}", json=wf)
    assert r.status_code == 200, r.text
    return r.json()["workflow"]


def test_refused_workflow_is_422_with_problems(client):
    _save(client, "flow", [{"id": "ask", "type": "human_input", "config": {"prompt": "?"}}])
    r = client.post("/api/packages/flow")
    assert r.status_code == 422
    problems = r.json()["detail"]["problems"]
    assert any(p.startswith("workflow:") for p in problems) and any("ask (human_input)" in p for p in problems)
    assert client.get("/api/packages").json() == []


def test_unknown_workflow_is_404(client):
    assert client.post("/api/packages/nope").status_code == 404


def test_build_list_and_download(client):
    _save(client, "flow", [HOOK])
    r = client.post("/api/packages/flow", json={"webhook": "intake"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["version"] == 1 and body["manifest"]["webhook"] == "intake" and body["size"] > 0
    assert client.post("/api/packages/flow").json()["version"] == 2  # no body at all is fine
    assert [p["version"] for p in client.get("/api/packages?slug=flow").json()] == [2, 1]
    assert client.get("/api/packages?slug=other").json() == []
    got = client.get("/api/packages/flow/1/archive")
    assert got.status_code == 200 and len(got.content) == body["size"]
    with tarfile.open(fileobj=io.BytesIO(got.content)) as tar:
        assert "teamai-package/manifest.json" in tar.getnames()
    assert client.get("/api/packages/flow/9/archive").status_code == 404
    assert client.post("/api/packages/flow", json={"webhook": "Bad Name"}).status_code == 422


def test_operator_builds_its_own_only(client, operator):
    _save(client, "flow", [HOOK])
    _save(client, "other", [HOOK])
    own = operator.post("/api/packages/flow")  # the operator fixture is bound to "flow"
    assert own.status_code == 201, own.text
    assert operator.post("/api/packages/other").status_code == 403
    client.post("/api/packages/other")
    assert [p["slug"] for p in operator.get("/api/packages").json()] == ["flow"]
    assert operator.get("/api/packages?slug=flow").status_code == 200
    assert operator.get("/api/packages?slug=other").status_code == 403


def test_operator_in_monitor_mode_cannot_build(client, operator):
    _save(client, "flow", [HOOK])
    assert client.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"}).status_code == 200
    assert operator.post("/api/packages/flow").status_code == 403


def test_archive_download_is_owner_only(client, operator):
    _save(client, "flow", [HOOK])
    client.post("/api/packages/flow")
    assert operator.get("/api/packages/flow/1/archive").status_code == 403
