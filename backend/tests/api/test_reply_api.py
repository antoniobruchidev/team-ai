import json

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from conftest import OperatorClient
from op_user import as_operator_user
from test_operator_api import CHANNEL, _wait

URL = "/api/workflows/flow/operator/reply"


@pytest.fixture
def settings(tmp_path, monkeypatch):
    s = Settings(
        workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data", env_file=tmp_path / ".env",
        tokens_dir=tmp_path / "tokens", operator_hosts=["127.0.0.1", "::1", "testclient"],
        claude_sessions_dir=tmp_path / "sessions", claude_projects_dir=tmp_path / "projects",
    )
    return as_operator_user(s, tmp_path, monkeypatch, claude="pass\n")


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        yield c


def test_reply_route_operator_same_slug_only(client):
    mine = OperatorClient(client, "flow")
    assert mine.post(URL, json={"text": "hi"}).status_code == 204
    assert OperatorClient(client, "other").post(URL, json={"text": "no"}).status_code == 403
    assert client.post(URL, json={"text": "no"}).status_code == 403  # the owner token
    assert [r["text"] for r in client.app.state.replies.list("flow")] == ["hi"]


def test_reply_text_limit(client):
    mine = OperatorClient(client, "flow")
    assert mine.post(URL, json={"text": "x" * 100_000}).status_code == 204
    assert mine.post(URL, json={"text": "x" * 100_001}).status_code == 422


def test_replies_list_owner_only(client):
    OperatorClient(client, "flow").post(URL, json={"text": "hi"})
    r = client.get("/api/workflows/flow/operator/replies")
    assert r.status_code == 200 and [x["text"] for x in r.json()] == ["hi"]
    assert OperatorClient(client, "flow").get("/api/workflows/flow/operator/replies").status_code == 403


def test_delivered_ack_notes_wake_cause(client):
    wake = client.app.state.wake
    wid = client.portal.call(wake.enqueue, "flow", "r1", "guard", 1, {"why": "x"}, "edit")
    with OperatorClient(client, "flow").websocket_connect(CHANNEL) as ws:
        ws.receive_text()
        ws.send_text(json.dumps({"type": "delivered", "id": wid}))
        _wait(lambda: client.app.state.replies.pending_causes("flow"))
    assert client.app.state.replies.pending_causes("flow") == {"guard"}


def test_reply_returns_204_when_telegram_blows_up(client):
    class Boom:
        async def send(self, *a, **k):
            raise RuntimeError("boom")

    client.app.state.replies._telegram = Boom()
    client.app.state.replies.note_cause("flow", "owner")
    assert OperatorClient(client, "flow").post(URL, json={"text": "hi"}).status_code == 204
    assert [r["text"] for r in client.app.state.replies.list("flow")] == ["hi"]


def test_delivered_ack_with_malformed_value_notes_cause_with_none(client, caplog):
    wake = client.app.state.wake
    wid = client.portal.call(wake.enqueue, "flow", "r1", "guard", 1, {"why": "x"}, "edit")

    async def corrupt():
        db = client.app.state.run_store.db
        await db.execute("UPDATE wake_queue SET value_json = ? WHERE id = ?", ("{not json", wid))
        await db.commit()

    with OperatorClient(client, "flow").websocket_connect(CHANNEL) as ws:
        ws.receive_text()
        client.portal.call(corrupt)  # after the replay, which cannot read a corrupt value
        ws.send_text(json.dumps({"type": "delivered", "id": wid}))
        _wait(lambda: client.app.state.replies.pending_causes("flow"))
    assert client.app.state.replies.pending_causes("flow") == {"guard"}
    assert "malformed" in caplog.text
