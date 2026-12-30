import asyncio

import app.sandbox
from app.main import create_app
from app.sandbox import UnavailableSandbox, get_sandbox
from fastapi.testclient import TestClient


def test_status_available(client):
    r = client.get("/api/sandbox")
    assert r.status_code == 200
    assert r.json() == {"available": True, "network": True, "reason": None, "network_reason": None}


def test_status_unavailable(settings, monkeypatch):
    async def start(s):
        return UnavailableSandbox("bubblewrap not installed")

    monkeypatch.setattr(app.sandbox, "start_sandbox", start)
    with TestClient(create_app(settings)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        assert c.get("/api/sandbox").json() == {
            "available": False, "network": False, "reason": "bubblewrap not installed",
            "network_reason": "bubblewrap not installed"}
        assert c.get("/healthz").status_code == 200
        assert get_sandbox().reason == "bubblewrap not installed"  # set for the runner too


def test_status_names_why_the_network_is_missing(client):
    box = client.app.state.sandbox
    box.network = False
    box.network_reason = "network helper failed: no nft command to block the home network"
    assert client.get("/api/sandbox").json() == {
        "available": True, "network": False, "reason": None,
        "network_reason": "network helper failed: no nft command to block the home network"}


def test_status_has_a_missing_network_looked_at_again(client):
    box, asked = client.app.state.sandbox, []
    box.look_again = lambda: asked.append(asyncio.get_running_loop())  # it starts a task, so it needs the loop
    client.get("/api/sandbox")
    assert asked == []
    box.network = False
    client.get("/api/sandbox")
    assert len(asked) == 1


def test_status_needs_a_token(client):
    assert client.get("/api/sandbox", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_operator_may_read_it(client, operator):
    assert operator.get("/api/sandbox").status_code == 200
