import json

from runs_helpers import save
from test_ws import _recv


def test_ws_workflows_receives_change_with_by_owner(client):
    save(client, "flow", [], [])
    with client.websocket_connect("/ws/workflows/flow", headers=client.headers) as ws:
        wf = client.get("/api/workflows/flow").json()["workflow"]
        wf["name"] = "renamed"
        assert client.put("/api/workflows/flow", json=wf).status_code == 200
        msg = json.loads(_recv(ws))
        assert msg["type"] == "workflow_changed" and msg["by"] == "owner"
        assert msg["revision"] == wf["revision"] + 1 and msg["workflow"]["name"] == "renamed"


def test_ws_workflows_answers_ping(client):
    save(client, "flow", [], [])
    with client.websocket_connect("/ws/workflows/flow", headers=client.headers) as ws:
        ws.send_text("ping")
        assert _recv(ws) == "pong"


def test_ws_workflows_without_identity_closes_4401(client):
    save(client, "flow", [], [])
    with client.websocket_connect("/ws/workflows/flow", headers={"Authorization": "Bearer nope"}) as ws:
        try:
            ws.receive_text()
            raise AssertionError("expected close")
        except Exception as exc:  # starlette WebSocketDisconnect
            assert getattr(exc, "code", None) == 4401
