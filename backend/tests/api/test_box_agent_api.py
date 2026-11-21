from runs_helpers import edge, save

REFUSED = "a box's agent is the owner's: propose it with propose_box_agent"


def _checks(nid):
    return {"id": nid, "type": "condition", "config": {"expression": "true"}}


def _box(agent=None):
    graph = {"nodes": [_checks("c1")], "edges": [], "inputs": [], "outputs": []}
    node = {"id": "b1", "type": "group", "title": "Checks", "config": graph}
    return {**node, "agent": agent} if agent else node


def _profile(client, name="watch"):
    assert client.put(f"/api/agent-profiles/{name}", json={"actions": []}).status_code == 200


def _with_agent(wf, agent):
    wf = {**wf, "nodes": [dict(n) for n in wf["nodes"]]}
    next(n for n in wf["nodes"] if n["id"] == "b1")["agent"] = agent
    return wf


def test_the_owner_saves_an_agent_with_an_existing_profile(client):
    _profile(client)
    wf = save(client, "flow", [_box()], [])
    r = client.put("/api/workflows/flow", json=_with_agent(wf, {"profile": "watch", "instructions": "be calm"}))
    assert r.status_code == 200, r.text
    stored = client.get("/api/workflows/flow").json()["workflow"]
    assert next(n for n in stored["nodes"] if n["id"] == "b1")["agent"] == {"profile": "watch", "instructions": "be calm"}


def test_an_unknown_profile_is_a_400(client):
    wf = save(client, "flow", [_box()], [])
    r = client.put("/api/workflows/flow", json=_with_agent(wf, {"profile": "nope"}))
    assert r.status_code == 400 and r.json()["detail"] == "unknown profile: nope"


def test_the_operator_cannot_change_an_agent(client, operator):
    _profile(client)
    _profile(client, "fix")
    wf = save(client, "flow", [_box({"profile": "watch"})], [])
    for agent in ({"profile": "fix"}, {"profile": "watch", "instructions": "new"}, None):
        r = operator.put("/api/workflows/flow", json=_with_agent(wf, agent))
        assert r.status_code == 403 and r.json()["detail"] == REFUSED, agent
    plain = save(client, "other", [_box()], [])
    other = type(operator)(client, "other")
    r = other.put("/api/workflows/other", json=_with_agent(plain, {"profile": "watch"}))
    assert r.status_code == 403 and r.json()["detail"] == REFUSED
    # Any other edit that leaves the agents as they are saves.
    moved = {**wf, "nodes": [{**n, "title": "Renamed"} if n["id"] == "b1" else n for n in wf["nodes"]]}
    assert operator.put("/api/workflows/flow", json=moved).status_code == 200


def test_the_operator_cannot_ungroup_a_box_with_an_agent(client, operator):
    _profile(client)
    save(client, "flow", [_box({"profile": "watch"})], [])
    r = operator.post("/api/workflows/flow/ungroup", json={"node": "b1"})
    assert r.status_code == 403 and r.json()["detail"] == REFUSED
    assert client.post("/api/workflows/flow/ungroup", json={"node": "b1"}).status_code == 200


def test_get_box_carries_the_agent_and_a_published_master_its_tag(client):
    from tests.library.test_master_nodes import SHOUT, _NoEnvs, master, publish

    _profile(client)
    client.app.state.library_envs = client.app.state.proposals.envs = _NoEnvs()
    assert client.post("/api/library", json=SHOUT).status_code == 201
    publish(client, master())
    plain_name = client.app.state.registry.get("lib:loud@1").library()["registry_name"]
    save(client, "uses", [{"id": "t", "type": "text", "config": {"text": "hi"}},
                          {"id": "m", "type": "lib:loud@1", "agent": {"profile": "watch"}},
                          {"id": "n", "type": "lib:loud@1"}, _box({"profile": "watch", "instructions": "hi"})],
         [edge(1, "t", "text", "m", "text"), edge(2, "t", "text", "n", "text"), edge(3, "m", "out", "goal", "result")])
    body = client.get("/api/workflows/uses/box/m").json()
    assert body["registry_name"] == f"{plain_name}[watch]" and body["registry_name"].endswith("][watch]")
    assert body["agent"] == {"profile": "watch", "instructions": ""}
    body = client.get("/api/workflows/uses/box/n").json()
    assert body["registry_name"] == plain_name and body["agent"] is None
    body = client.get("/api/workflows/uses/box/b1").json()
    assert body["registry_name"] is None and body["agent"] == {"profile": "watch", "instructions": "hi"}


def test_deleting_a_used_profile_is_a_409(client):
    _profile(client)
    outer = {"id": "g", "type": "group", "config": {"nodes": [_box({"profile": "watch"})], "edges": [],
                                                    "inputs": [], "outputs": []}}
    save(client, "flow", [outer], [])
    r = client.delete("/api/agent-profiles/watch")
    assert r.status_code == 409 and r.json()["detail"] == "profile watch is used by box g.b1 of flow"


def test_with_profile():
    from app.library.registry_index import with_profile

    assert with_profile("orders[docker][v2]", "watch") == "orders[docker][v2][watch]"
    assert with_profile("orders[docker][v2]", None) == "orders[docker][v2]"
