import pytest

from conftest import OperatorClient
from fake_telegram import FakeTelegram


@pytest.fixture
def fake(client):
    f = FakeTelegram()
    svc = client.app.state.telegram
    svc._api_factory = f.factory()
    svc._autostart = False
    svc._backoff_s = 0.001
    return f


def test_status_put_delete_roundtrip(client, fake):
    assert client.get("/api/telegram").json()["configured"] is False
    r = client.put("/api/telegram", json={"bot_token": "123:abc"})
    assert r.status_code == 200
    body = r.json()
    assert body["configured"] and body["bot"] == "harness_bot" and len(body["pairing_code"]) == 6
    assert "123:abc" not in r.text and "123:abc" not in client.get("/api/telegram").text
    assert client.delete("/api/telegram").status_code == 204
    assert client.get("/api/telegram").json()["configured"] is False


def test_rejected_token_is_a_400(client, fake):
    fake.me = None
    r = client.put("/api/telegram", json={"bot_token": "123:abc"})
    assert r.status_code == 400
    assert r.json()["detail"] == {"error": "telegram_rejected", "message": "Unauthorized"}
    assert "123:abc" not in r.text


def test_operator_token_is_refused_everywhere(client, fake):
    op = OperatorClient(client, "flow")
    assert op.get("/api/telegram").status_code == 403
    assert op.put("/api/telegram", json={"bot_token": "123:abc"}).status_code == 403
    assert op.delete("/api/telegram").status_code == 403
    assert client.get("/api/telegram").json()["configured"] is False
