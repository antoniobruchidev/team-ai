"""Group proposals: the Operator asks to put nodes of its workflow into one plain box. It changes
no step, so it needs no test; the owner approves or refuses it like any proposal."""

from tests.api.runs_helpers import edge, save


def n(id_, type_, **kw):
    return {"id": id_, "type": type_, "position": {"x": 0, "y": 0}, **kw}


def flow(client):
    return save(client, "Flow", [n("a", "text", title="Prompt", config={"text": "hi"}),
                                 n("b", "text", title="Size", config={"text": "512"})],
                [edge(1, "a", "text", "goal", "result")])


def propose(operator, nodes, title="Stills", why="the canvas is crowded"):
    return operator.post("/api/workflows/flow/proposals",
                         json={"kind": "group", "nodes": nodes, "title": title, "why": why})


def _page(client):
    [page] = client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal")
    return page["text"]


def _wf(client):
    return client.get("/api/workflows/flow").json()["workflow"]


def test_a_group_proposal_names_the_nodes_and_groups_them_on_approval(client, operator):
    before = flow(client)
    r = propose(operator, ["a", "b"])
    assert r.status_code == 201, r.text
    assert _page(client) == ("wants to group nodes Prompt (a), Size (b) into one box, Stills. "
                             "Nothing inside changes: every node runs as before. Why: the canvas is crowded")
    assert [x["id"] for x in _wf(client)["nodes"]] == [x["id"] for x in before["nodes"]]  # nothing until approved

    r = client.post(f"/api/proposals/{r.json()['id']}/approve", json={})
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    wf = _wf(client)
    [box] = [x for x in wf["nodes"] if x["type"] == "group"]
    assert box["title"] == "Stills" and r.json()["result"] == {"box": box["id"]}
    assert sorted(x["id"] for x in box["config"]["nodes"]) == ["a", "b"]
    assert wf["revision"] == before["revision"] + 1


def test_a_group_the_canvas_would_refuse_is_refused_with_its_reason(client, operator):
    flow(client)
    r = propose(operator, ["a", "operator"])
    assert r.status_code == 422 and "cannot go in a box" in r.json()["detail"]
    r = propose(operator, ["a", "b"], title=" \u200b ")
    assert r.status_code == 422 and r.json()["detail"] == "name the box: give it a title"
    r = propose(operator, ["a", "nope"])
    assert r.status_code == 422 and r.json()["detail"] == "no node nope"


def test_a_group_whose_node_is_gone_at_approval_is_rejected(client, operator):
    wf = flow(client)
    pid = propose(operator, ["a", "b"]).json()["id"]
    wf["nodes"] = [x for x in wf["nodes"] if x["id"] != "b"]
    assert client.put("/api/workflows/flow", json=wf).status_code == 200
    r = client.post(f"/api/proposals/{pid}/approve", json={})
    assert r.json()["status"] == "rejected" and r.json()["reason"] == "no node b"
