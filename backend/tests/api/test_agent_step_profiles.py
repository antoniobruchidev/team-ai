from runs_helpers import save

REFUSED = "an agent step's profile is the owner's: leave it empty and ask the owner to set it"


def _profile(client, name="watch"):
    assert client.put(f"/api/agent-profiles/{name}", json={"actions": []}).status_code == 200


def _step(profile="", instructions="do it"):
    return {"id": "s1", "type": "agent_step", "config": {"profile": profile, "instructions": instructions}}


def _with(wf, nodes):
    return {**wf, "nodes": [n for n in wf["nodes"] if n["id"] in ("goal", "operator")] + nodes}


def test_the_operator_adds_a_step_with_an_empty_profile(client, operator):
    wf = save(client, "flow", [], [])
    r = operator.put("/api/workflows/flow", json=_with(wf, [_step()]))
    assert r.status_code == 200, r.text
    assert "pick a profile" in {i["message"] for i in r.json()["issues"]}


def test_the_operator_cannot_set_a_profile(client, operator):
    _profile(client)
    wf = save(client, "flow", [], [])
    r = operator.put("/api/workflows/flow", json=_with(wf, [_step("watch")]))
    assert r.status_code == 403 and r.json()["detail"] == REFUSED


def test_the_operator_cannot_change_a_profile_but_can_edit_instructions(client, operator):
    _profile(client)
    _profile(client, "fix")
    wf = save(client, "flow", [_step("watch")], [])
    r = operator.put("/api/workflows/flow", json=_with(wf, [_step("fix")]))
    assert r.status_code == 403 and r.json()["detail"] == REFUSED
    r = operator.put("/api/workflows/flow", json=_with(wf, [_step("watch", "new words")]))
    assert r.status_code == 200, r.text


def test_the_owner_names_an_unknown_profile(client):
    wf = save(client, "flow", [], [])
    r = client.put("/api/workflows/flow", json=_with(wf, [_step("x")]))
    assert r.status_code == 400 and r.json()["detail"] == "unknown profile: x"


def test_the_operator_removes_a_step_with_a_profile(client, operator):
    _profile(client)
    wf = save(client, "flow", [_step("watch")], [])
    assert operator.put("/api/workflows/flow", json=_with(wf, [])).status_code == 200
