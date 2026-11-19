from runs_helpers import edge, save


def _flow(client):
    """text -> condition c1 -> condition c2 -> goal.result"""
    return save(
        client, "flow",
        [{"id": "txt", "type": "text", "config": {"text": "hi"}},
         {"id": "c1", "type": "condition", "config": {"expression": "true"}, "position": {"x": 100, "y": 0}},
         {"id": "c2", "type": "condition", "config": {"expression": "true"}, "position": {"x": 300, "y": 0}}],
        [edge(1, "txt", "text", "c1", "value"), edge(2, "c1", "true", "c2", "value"),
         edge(3, "c2", "true", "goal", "result")],
    )


def test_group_and_ungroup_routes_save_the_workflow(client, operator):
    before = _flow(client)
    r = client.post("/api/workflows/flow/group", json={"nodes": ["c1", "c2"], "title": "Checks"})
    assert r.status_code == 200, r.text
    body = r.json()
    box = body["box"]
    assert body["workflow"]["revision"] == before["revision"] + 1
    stored = client.get("/api/workflows/flow").json()
    assert stored["workflow"] == body["workflow"]
    assert not [i for i in stored["issues"] if i["level"] == "error"]
    node = next(n for n in stored["workflow"]["nodes"] if n["id"] == box)
    assert (node["type"], node["title"]) == ("group", "Checks")
    assert {n["id"] for n in stored["workflow"]["nodes"]} == {"goal", "operator", "txt", box}

    r = operator.post("/api/workflows/flow/ungroup", json={"node": box})
    assert r.status_code == 200, r.text
    after = client.get("/api/workflows/flow").json()["workflow"]
    assert after == r.json()["workflow"]
    assert after["revision"] == before["revision"] + 2
    assert sorted(n["id"] for n in after["nodes"]) == sorted(n["id"] for n in before["nodes"])
    assert sorted(e["id"] for e in after["edges"]) == sorted(e["id"] for e in before["edges"])


def test_group_route_refusal_is_a_400_with_the_copy(client):
    _flow(client)
    r = client.post("/api/workflows/flow/group", json={"nodes": ["c1"]})
    assert r.status_code == 400
    assert r.json() == {"detail": "select two or more nodes"}
    r = client.post("/api/workflows/flow/group", json={"nodes": ["c1", "operator"]})
    assert r.status_code == 400
    assert r.json() == {"detail": "operator cannot go in a box"}
    r = client.post("/api/workflows/flow/ungroup", json={"node": "c1"})
    assert r.status_code == 400
    assert client.post("/api/workflows/nope/group", json={"nodes": ["a", "b"]}).status_code == 404


def test_group_route_refuses_a_workflow_that_does_not_validate(client, monkeypatch):
    import app.api.boxes as boxes_api

    before = _flow(client)

    def broken(wf, ids, registry, *, title=""):
        bad = wf.model_copy(update={"nodes": [*wf.nodes, wf.nodes[0].model_copy(update={"id": "x", "type": "nope"})]})
        return bad, "x"

    monkeypatch.setattr(boxes_api, "group", broken)
    r = client.post("/api/workflows/flow/group", json={"nodes": ["c1", "c2"]})
    assert r.status_code == 400
    assert any("unknown node type" in i["message"] for i in r.json()["detail"]["issues"])
    assert client.get("/api/workflows/flow").json()["workflow"]["revision"] == before["revision"]
