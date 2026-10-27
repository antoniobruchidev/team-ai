import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.main import create_app
from app.nodes.base import NodeType, Port
from app.store.workflows import WorkflowStore


class _Cfg(BaseModel):
    n: int = 1


def _node_type(name, inputs=(), outputs=()):
    return type(
        f"T_{name}",
        (NodeType,),
        {
            "family": "test",
            "name": name,
            "title": name,
            "inputs": list(inputs),
            "outputs": list(outputs),
            "Config": _Cfg,
        },
    )()


@pytest.fixture
def api(settings):
    app = create_app(settings)
    with TestClient(app) as c:  # lifespan registers the builtin nodes, including goal
        c.headers["Authorization"] = f"Bearer {app.state.tokens.owner_token()}"
        app.state.registry.register(
            _node_type("sink", inputs=[Port("in", "text")], outputs=[Port("out", "text")])
        )
        yield c


def _wf(api, name="Flow"):
    r = api.post("/api/workflows", json={"name": name})
    assert r.status_code == 201
    return r.json()


def test_get_nodes_lists_registered_types(api):
    names = {t["name"] for t in api.get("/api/nodes").json()}
    assert {"goal", "sink", "text", "llm_call"} <= names


def test_ports_endpoint_422_on_bad_config(api):
    assert api.post("/api/nodes/sink/ports", json={"config": {"n": "x"}}).status_code == 422
    assert api.post("/api/nodes/nope/ports", json={"config": {}}).status_code == 404
    ok = api.post("/api/nodes/sink/ports", json={"config": {}}).json()
    assert [p["name"] for p in ok["inputs"]] == ["in"]


def test_create_conflict_and_delete(api):
    _wf(api)
    assert api.post("/api/workflows", json={"name": "Flow"}).status_code == 409
    assert [w["slug"] for w in api.get("/api/workflows").json()] == ["flow"]
    assert api.delete("/api/workflows/flow").status_code == 204
    assert api.get("/api/workflows/flow").status_code == 404


def test_models_endpoint(api):
    body = api.get("/api/models").json()
    assert any(m["id"] == "claude-opus-5-5" for m in body["models"])
    assert any(p["name"] == "anthropic" for p in body["providers"])


def test_put_workflow_with_error_issue_returns_400_and_does_not_save(api):
    wf = _wf(api)
    wf["nodes"].append({"id": "x", "type": "unknown_type"})
    r = api.put("/api/workflows/flow", json=wf)
    assert r.status_code == 400
    assert r.json()["detail"]["issues"]
    assert len(api.get("/api/workflows/flow").json()["workflow"]["nodes"]) == 2


def test_put_drops_dangling_edge_with_warning(api):
    wf = _wf(api)
    wf["edges"].append(
        {"id": "e1", "source": "goal", "source_port": "nope", "target": "goal", "target_port": "x"}
    )
    r = api.put("/api/workflows/flow", json=wf)
    assert r.status_code == 200
    body = r.json()
    assert body["workflow"]["edges"] == []
    assert [i["level"] for i in body["issues"]] == ["warning"]
    assert api.get("/api/workflows/flow").json()["workflow"]["edges"] == []


def test_user_workflows_live_in_data_and_examples_stay_untouched(api, settings):
    settings.workflows_dir.mkdir(parents=True, exist_ok=True)
    example = WorkflowStore(settings.workflows_dir).create("Demo")
    before = (settings.workflows_dir / "demo.json").read_text()
    _wf(api)
    assert (settings.data_dir / "workflows" / "flow.json").exists()
    assert not (settings.workflows_dir / "flow.json").exists()
    doc = api.get("/api/workflows/demo").json()["workflow"]
    assert doc["revision"] == example.revision
    assert api.put("/api/workflows/demo", json={**doc, "name": "My demo"}).status_code == 200
    assert (settings.workflows_dir / "demo.json").read_text() == before
    assert {w["slug"]: w["name"] for w in api.get("/api/workflows").json()}["demo"] == "My demo"


def test_import_saves_an_opened_file_under_a_free_name(api):
    doc = _wf(api)
    r = api.post("/api/workflows/import", json={**doc, "slug": "ignored", "revision": 9})
    assert r.status_code == 201, r.text
    assert (r.json()["slug"], r.json()["revision"], r.json()["name"]) == ("flow-2", 0, "Flow")
    assert api.get("/api/workflows/flow-2").status_code == 200


def test_import_refuses_what_is_not_a_workflow(api):
    assert api.post("/api/workflows/import", json={"hello": 1}).status_code == 422
    doc = _wf(api)
    bad = {**doc, "nodes": [*doc["nodes"], {"id": "x", "type": "unknown_type"}]}
    r = api.post("/api/workflows/import", json=bad)
    assert r.status_code == 400 and r.json()["detail"]["issues"]
    assert [w["slug"] for w in api.get("/api/workflows").json()] == ["flow"]


def test_import_is_for_the_owner_only(api):
    doc = _wf(api)
    op = {"Authorization": f"Bearer {api.app.state.tokens.issue_operator('flow')}"}
    assert api.post("/api/workflows/import", json=doc, headers=op).status_code == 403
