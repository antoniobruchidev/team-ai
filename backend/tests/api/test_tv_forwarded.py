"""Behind the owner's nginx every TV request carries X-Forwarded-For: none of them is this machine."""

import json

import pytest
from conftest import OperatorClient
from runs_helpers import save
from test_ws import _recv

FORWARDED = {"X-Forwarded-For": "192.0.2.50", "User-Agent": "TvProxyTest/1.0"}


@pytest.mark.parametrize("url", ["/api/workflows/x", "/api/cast/token"])
def test_forwarded_owner_token_meets_the_device_gate(client, url):
    # The client's default Bearer is the owner token, sent here from loopback with a forwarded header.
    r = client.post(url, json={"slug": "x"}, headers=FORWARDED) if url.endswith("token") else client.get(url, headers=FORWARDED)
    assert r.status_code == 403 and r.json()["detail"] == {"error": "device_pending"}


def test_forwarded_operator_token_is_refused(client):
    save(client, "Flow", [], [])
    op = OperatorClient(client, "flow")
    for url in ("/api/workflows/flow", "/api/cast/token"):
        r = op.get(url, headers=FORWARDED) if url != "/api/cast/token" else op.request("POST", url, json={"slug": "flow"}, headers=FORWARDED)
        assert r.status_code == 401, url


def test_forwarded_tv_token_works_on_the_feed_socket(client):
    save(client, "Flow", [], [])
    token, _ = client.app.state.tv_tokens.issue("flow")
    headers = {**FORWARDED, "Authorization": f"Bearer {token}"}
    with client.websocket_connect("/ws/tv", headers=headers) as ws:
        assert json.loads(_recv(ws, 10.0))["type"] == "hello"
