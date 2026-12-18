from conftest import OperatorClient
from runs_helpers import save

TOKEN = "ExponentPushToken[abc]"



def test_register_token_stores_device(client, allowed_remote):
    r = allowed_remote.post("/api/push/tokens", json={"token": TOKEN})
    assert r.status_code == 204
    [row] = client.portal.call(client.app.state.run_store.push_tokens)
    assert row["token"] == TOKEN and row["device"] == allowed_remote.device


def test_register_rejects_non_expo_token(client):
    assert client.post("/api/push/tokens", json={"token": "https://example.com/x"}).status_code == 422
    assert client.post("/api/push/tokens", json={"token": "ExpoPushToken[]"}).status_code == 422
    assert client.post("/api/push/tokens", json={"token": "ExpoPushToken[ok_1-2]"}).status_code == 204


def test_remove_token(client):
    client.post("/api/push/tokens", json={"token": TOKEN})
    assert client.post("/api/push/tokens/remove", json={"token": TOKEN}).status_code == 204
    assert client.portal.call(client.app.state.run_store.push_tokens) == []
    assert client.post("/api/push/tokens/remove", json={"token": "unknown"}).status_code == 204


def test_notify_put_and_get(client):
    save(client, "flow", [], [])
    assert client.get("/api/push/notify").json() == {"on": []}
    r = client.put("/api/workflows/flow/notify", json={"on": True})
    assert r.status_code == 200 and r.json() == {"on": True}
    assert client.get("/api/push/notify").json() == {"on": ["flow"]}
    assert client.put("/api/workflows/flow/notify", json={"on": False}).json() == {"on": False}
    assert client.get("/api/push/notify").json() == {"on": []}


def test_notify_unknown_workflow_404(client):
    assert client.put("/api/workflows/nope/notify", json={"on": True}).status_code == 404


def test_deleting_a_workflow_turns_its_switch_off(client):
    save(client, "flow", [], [])
    client.put("/api/workflows/flow/notify", json={"on": True})
    assert client.delete("/api/workflows/flow").status_code == 204
    assert client.portal.call(client.app.state.run_store.notify_phone_slugs) == []


def test_push_routes_refuse_operator_token(client):
    save(client, "flow", [], [])
    op = OperatorClient(client, "flow")
    body = {"token": TOKEN}
    assert op.post("/api/push/tokens", json=body).status_code == 403
    assert op.post("/api/push/tokens/remove", json=body).status_code == 403
    assert op.get("/api/push/notify").status_code == 403
    assert op.put("/api/workflows/flow/notify", json={"on": True}).status_code == 403


def test_deleting_a_workflow_leaves_no_settings_row_behind(client):
    save(client, "flow", [], [])
    assert client.delete("/api/workflows/flow").status_code == 204
    assert client.portal.call(client.app.state.run_store.slug_has_rows, "flow") is False
