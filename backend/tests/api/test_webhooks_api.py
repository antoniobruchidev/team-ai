import json

from runs_helpers import save

BASE = "/api/webhooks"
HOOK = [{"id": "hook", "type": "webhook_input", "config": {}}]


def _flow(client, name="Flow", nodes=HOOK):
    return save(client, name, nodes, [])


def _op(client, slug):
    return {"Authorization": f"Bearer {client.app.state.tokens.issue_operator(slug)}"}


def _secrets_file(client):
    path = client.app.state.settings.tokens_dir / "webhook-secrets.json"
    return json.loads(path.read_text()) if path.exists() else {}


def test_create_returns_a_secret_once(client):
    _flow(client)
    r = client.put(f"{BASE}/orders", json={"slug": "flow", "enabled": True})
    assert r.status_code == 200
    body = r.json()
    assert len(body["secret"]) == 43
    assert body["name"] == "orders" and body["slug"] == "flow" and body["posts"] == []
    got = client.get(BASE).json()
    assert [w["name"] for w in got["webhooks"]] == ["orders"]
    assert "secret" not in json.dumps(got)


def test_update_keeps_the_secret_and_rotate_changes_it(client):
    _flow(client)
    first = client.put(f"{BASE}/orders", json={"slug": "flow", "enabled": True}).json()["secret"]
    r = client.put(f"{BASE}/orders", json={"slug": "flow", "enabled": False})
    assert r.status_code == 200 and "secret" not in r.json() and r.json()["enabled"] is False
    assert _secrets_file(client)["orders"] == first
    new = client.post(f"{BASE}/orders/rotate").json()["secret"]
    assert len(new) == 43 and new != first
    assert _secrets_file(client)["orders"] == new


def test_rotate_unknown_is_404(client):
    assert client.post(f"{BASE}/nope/rotate").status_code == 404


def test_delete_removes_row_and_secret(client):
    _flow(client)
    client.put(f"{BASE}/orders", json={"slug": "flow", "enabled": True})
    assert client.delete(f"{BASE}/orders").status_code == 200
    assert client.get(BASE).json()["webhooks"] == []
    assert "orders" not in _secrets_file(client)


def test_operator_reads_its_own_and_cannot_write(client):
    _flow(client)
    _flow(client, "Other")
    client.put(f"{BASE}/orders", json={"slug": "flow", "enabled": True})
    client.put(f"{BASE}/other-hook", json={"slug": "other", "enabled": True})
    h = _op(client, "flow")
    assert [w["name"] for w in client.get(BASE, headers=h).json()["webhooks"]] == ["orders"]
    assert client.put(f"{BASE}/x", headers=h, json={"slug": "flow", "enabled": True}).status_code == 403
    assert client.post(f"{BASE}/orders/rotate", headers=h).status_code == 403
    assert client.delete(f"{BASE}/orders", headers=h).status_code == 403


def test_input_count_messages(client):
    _flow(client, "Bare", [])
    r = client.put(f"{BASE}/a", json={"slug": "bare", "enabled": True})
    assert r.status_code == 400 and r.json()["detail"] == "workflow bare has no Webhook input"
    _flow(client, "Twice", HOOK + [{"id": "hook2", "type": "webhook_input", "config": {}}])
    r = client.put(f"{BASE}/a", json={"slug": "twice", "enabled": True})
    assert r.status_code == 400 and r.json()["detail"] == "workflow twice has 2 Webhook inputs: keep one"
    assert client.get(BASE).json()["webhooks"] == []


def test_missing_workflow_and_bad_name(client):
    r = client.put(f"{BASE}/a", json={"slug": "ghost", "enabled": True})
    assert r.status_code == 404 and r.json()["detail"] == "workflow not found"
    _flow(client)
    r = client.put(f"{BASE}/Bad", json={"slug": "flow", "enabled": True})
    assert r.status_code == 422
    assert "a webhook name is a lowercase letter" in r.json()["detail"]


def test_rename_moves_the_webhook(client):
    _flow(client)
    client.put(f"{BASE}/orders", json={"slug": "flow", "enabled": True})
    r = client.post("/api/workflows/flow/rename", json={"name": "Flow two"})
    assert r.status_code == 200 and r.json()["warnings"] == []
    assert client.get(BASE).json()["webhooks"][0]["slug"] == "flow-two"


def test_delete_workflow_drops_its_webhooks(client):
    _flow(client)
    client.put(f"{BASE}/orders", json={"slug": "flow", "enabled": True})
    assert client.delete("/api/workflows/flow").status_code == 204
    assert client.get(BASE).json()["webhooks"] == []
    assert "orders" not in _secrets_file(client)


def test_switching_off_works_once_the_workflow_lost_its_webhook_input(client):
    _flow(client)
    client.put(f"{BASE}/orders", json={"slug": "flow", "enabled": True})
    wf = client.get("/api/workflows/flow").json()
    wf = wf.get("workflow", wf)
    wf["nodes"] = [n for n in wf["nodes"] if n["type"] != "webhook_input"]
    assert client.put("/api/workflows/flow", json=wf).status_code == 200
    r = client.put(f"{BASE}/orders", json={"slug": "flow", "enabled": False})
    assert r.status_code == 200, r.text
    assert client.get(BASE).json()["webhooks"][0]["enabled"] is False
    r = client.put(f"{BASE}/orders", json={"slug": "flow", "enabled": True})
    assert r.status_code == 400 and r.json()["detail"] == "workflow flow has no Webhook input"
