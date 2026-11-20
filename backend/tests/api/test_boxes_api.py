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


def test_get_box_returns_a_group_inner_graph(client):
    _flow(client)
    box = client.post("/api/workflows/flow/group", json={"nodes": ["c1", "c2"], "title": "Checks"}).json()["box"]
    r = client.get(f"/api/workflows/flow/box/{box}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["node"], body["type"], body["title"]) == (box, "group", "Checks")
    assert body["published"] is False and body["registry_name"] is None
    assert {n["id"] for n in body["graph"]["nodes"]} == {"c1", "c2"}
    assert {"nodes", "edges", "inputs", "outputs"} <= set(body["graph"])


def test_get_box_returns_a_master_nodes_graph(client):
    from tests.library.test_master_nodes import SHOUT, _NoEnvs, loud_graph, master, publish

    client.app.state.library_envs = client.app.state.proposals.envs = _NoEnvs()
    assert client.post("/api/library", json=SHOUT).status_code == 201
    publish(client, master())
    save(client, "uses", [{"id": "t", "type": "text", "config": {"text": "hi"}},
                          {"id": "m", "type": "lib:loud@1", "title": "Loud"},
                          {"id": "s", "type": "lib:shout@1"}],
         [edge(1, "t", "text", "m", "text"), edge(2, "t", "text", "s", "text"), edge(3, "m", "out", "goal", "result")])
    body = client.get("/api/workflows/uses/box/m").json()
    assert (body["node"], body["type"], body["published"]) == ("m", "lib:loud@1", True)
    assert body["registry_name"]
    assert body["graph"] == client.app.state.registry.get("lib:loud@1").graph.model_dump(mode="json")
    assert body["graph"]["nodes"][0]["id"] == loud_graph()["nodes"][0]["id"]
    r = client.get("/api/workflows/uses/box/s")
    assert r.status_code == 400 and r.json() == {"detail": "s is not a box"}


def test_get_box_refusals(client):
    _flow(client)
    assert client.get("/api/workflows/flow/box/c1").json() == {"detail": "c1 is not a box"}
    assert client.get("/api/workflows/flow/box/nope").status_code == 404
    assert client.get("/api/workflows/missing/box/c1").status_code == 404


def test_get_box_follows_a_dotted_path_into_nested_boxes(client):
    _flow(client)
    inner = client.post("/api/workflows/flow/group", json={"nodes": ["c1", "c2"], "title": "Checks"}).json()["box"]
    outer = client.post("/api/workflows/flow/group", json={"nodes": ["txt", inner], "title": "Outer"}).json()["box"]
    r = client.get(f"/api/workflows/flow/box/{outer}.{inner}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["node"], body["type"], body["title"]) == (f"{outer}.{inner}", "group", "Checks")
    assert {n["id"] for n in body["graph"]["nodes"]} == {"c1", "c2"}
    assert body["optional"] == []
    assert client.get(f"/api/workflows/flow/box/{outer}").json()["optional"] == []
    r = client.get(f"/api/workflows/flow/box/{outer}.txt")
    assert r.status_code == 400 and r.json() == {"detail": f"{outer}.txt is not a box"}
    assert client.get(f"/api/workflows/flow/box/{outer}.nope").status_code == 404
    assert client.get(f"/api/workflows/flow/box/{outer}.{inner}.c1").json() == {"detail": f"{outer}.{inner}.c1 is not a box"}


def test_get_box_follows_a_path_through_a_group_into_a_master(client):
    from tests.library.test_master_nodes import SHOUT, _NoEnvs, master, publish

    client.app.state.library_envs = client.app.state.proposals.envs = _NoEnvs()
    assert client.post("/api/library", json=SHOUT).status_code == 201
    publish(client, master())
    save(client, "uses", [{"id": "t", "type": "text", "config": {"text": "hi"}},
                          {"id": "m", "type": "lib:loud@1", "title": "Loud"},
                          {"id": "u", "type": "text", "config": {"text": "x"}}],
         [edge(1, "t", "text", "m", "text"), edge(3, "m", "out", "goal", "result")])
    g = client.post("/api/workflows/uses/group", json={"nodes": ["m", "u"], "title": "G"}).json()["box"]
    body = client.get(f"/api/workflows/uses/box/{g}.m").json()
    assert (body["type"], body["published"], body["title"]) == ("lib:loud@1", True, "Loud")
    assert body["registry_name"]
    assert body["graph"] == client.app.state.registry.get("lib:loud@1").graph.model_dump(mode="json")


def test_get_box_refuses_an_operator_of_another_workflow(client, operator):
    _flow(client)
    box = client.post("/api/workflows/flow/group", json={"nodes": ["c1", "c2"], "title": "Checks"}).json()["box"]
    assert operator.get(f"/api/workflows/flow/box/{box}").status_code == 200
    save(client, "other", [{"id": "a", "type": "condition", "config": {"expression": "true"}},
                           {"id": "b", "type": "condition", "config": {"expression": "true"}}],
         [edge(1, "a", "true", "b", "value")])
    other = client.post("/api/workflows/other/group", json={"nodes": ["a", "b"]}).json()["box"]
    assert operator.get(f"/api/workflows/other/box/{other}").status_code == 403
