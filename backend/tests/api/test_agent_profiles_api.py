from app.agents.profiles import ACTIONS, TOOLS

BASE = "/api/agent-profiles"


def test_owner_put_get_delete(client):
    r = client.put(f"{BASE}/watch", json={"actions": ["run_tests", "rerun_step", "run_tests"], "tools": ["web"]})
    assert r.status_code == 200
    assert r.json() == {"name": "watch", "actions": ["rerun_step", "run_tests"], "tools": ["web"]}
    got = client.get(BASE).json()
    assert got["profiles"] == [{"name": "watch", "actions": ["rerun_step", "run_tests"], "tools": ["web"]}]
    assert got["actions"] == list(ACTIONS)
    assert got["tools"] == list(TOOLS)
    assert client.delete(f"{BASE}/watch").status_code == 200
    assert client.get(BASE).json()["profiles"] == []


def test_bad_name_or_action_is_422(client):
    assert client.put(f"{BASE}/Bad", json={"actions": []}).status_code == 422
    assert client.put(f"{BASE}/ops", json={"actions": ["deploy"]}).status_code == 422
    assert client.put(f"{BASE}/ops", json={"actions": [], "tools": ["shell"]}).status_code == 422


def test_delete_unused_missing_profile_is_ok(client):
    assert client.delete(f"{BASE}/nothing").status_code == 200


def test_delete_refused_while_a_box_uses_it(client, monkeypatch):
    from app.api import agent_profiles
    client.put(f"{BASE}/watch", json={"actions": []})
    monkeypatch.setattr(agent_profiles, "box_agent_uses", lambda store, name: [("flow", "n1")])
    r = client.delete(f"{BASE}/watch")
    assert r.status_code == 409
    assert r.json()["detail"] == "profile watch is used by box n1 of flow"
    assert len(client.get(BASE).json()["profiles"]) == 1


def test_operator_reads_but_cannot_write(client):
    client.put(f"{BASE}/watch", json={"actions": []})
    h = {"Authorization": f"Bearer {client.app.state.tokens.issue_operator('flow')}"}
    assert client.get(BASE, headers=h).status_code == 200
    assert client.put(f"{BASE}/x", headers=h, json={"actions": []}).status_code == 403
    assert client.delete(f"{BASE}/watch", headers=h).status_code == 403
