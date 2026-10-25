import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.config import Settings
from app.main import create_app
from app.nodes.base import NodeType, Port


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
def api(tmp_path):
    app = create_app(Settings(workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data"))
    app.state.registry.register(_node_type("goal", outputs=[Port("goal", "text")]))
    app.state.registry.register(
        _node_type("sink", inputs=[Port("in", "text")], outputs=[Port("out", "text")])
    )
    with TestClient(app) as c:
        yield c


def _wf(api, name="Flow"):
    r = api.post("/api/workflows", json={"name": name})
    assert r.status_code == 201
    return r.json()


def test_get_nodes_lists_registered_types(api):
    names = {t["name"] for t in api.get("/api/nodes").json()}
    assert names == {"goal", "sink"}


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
    assert len(api.get("/api/workflows/flow").json()["workflow"]["nodes"]) == 1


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
