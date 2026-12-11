import shutil
from pathlib import Path

import pytest
from starlette.websockets import WebSocketDisconnect

from app.superop.key import KEY
from app.tv.tokens import TTL_S, TvTokens

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture
def workflow(client, settings):
    settings.workflows_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(REPO / "workflows" / "example-loop.json", settings.workflows_dir / "example-loop.json")


@pytest.fixture
def tv_token(client, workflow):
    r = client.post("/api/cast/token", json={"slug": "example-loop"})
    assert r.status_code == 200
    return r.json()["token"]


def test_issue_resolves_to_slug(client, workflow):
    r = client.post("/api/cast/token", json={"slug": "example-loop"})
    assert r.status_code == 200
    body = r.json()
    assert body["expires_in"] == TTL_S
    assert client.app.state.tv_tokens.resolve(body["token"]) == "example-loop"


def test_unknown_workflow_is_404(client):
    assert client.post("/api/cast/token", json={"slug": "nope"}).status_code == 404


def test_super_slug_is_404(client, workflow):
    assert client.post("/api/cast/token", json={"slug": KEY}).status_code == 404


def test_operator_cannot_issue(client, operator, workflow):
    assert operator.post("/api/cast/token", json={"slug": "example-loop"}).status_code == 403


def test_expired_token_resolves_none():
    tokens = TvTokens()
    t, left = tokens.issue("a", now=0)
    assert left == TTL_S
    assert tokens.resolve(t, now=3599) == "a"
    assert tokens.resolve(t, now=3601) is None
    assert tokens.resolve(None) is None and tokens.resolve("junk") is None


def test_revoke_and_revoke_slug():
    tokens = TvTokens()
    seen = []
    tokens.on_revoke(seen.append)
    a, _ = tokens.issue("a")
    b, _ = tokens.issue("a")
    c, _ = tokens.issue("c")
    tokens.revoke(a)
    assert tokens.resolve(a) is None and tokens.resolve(b) == "a"
    tokens.revoke_slug("a")
    assert tokens.resolve(b) is None and tokens.resolve(c) == "c"
    assert seen == [a, b]


def test_a_raising_callback_stops_neither_listeners_nor_revocations():
    tokens = TvTokens()
    seen = []

    def boom(token):
        raise RuntimeError("listener broke")

    tokens.on_revoke(boom)
    tokens.on_revoke(seen.append)
    a, _ = tokens.issue("a")
    b, _ = tokens.issue("a")
    tokens.revoke_slug("a")
    assert sorted(seen) == sorted([a, b])
    assert tokens.resolve(a) is None and tokens.resolve(b) is None


def test_off_revoke_stops_the_callback():
    tokens = TvTokens()
    seen = []
    tokens.on_revoke(seen.append)
    tokens.off_revoke(seen.append)
    a, _ = tokens.issue("a")
    tokens.revoke(a)
    assert seen == []


def test_threads_issue_while_others_revoke_and_resolve():
    """The token routes run in the threadpool while the feed resolves on the loop: the dict is locked."""
    import sys
    import threading

    tokens = TvTokens()
    errors = []
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)  # switch threads as often as possible, so an unlocked dict breaks

    def issuer():
        try:
            for i in range(3000):
                tokens.issue("a" if i % 2 else "b", now=float(i % 7))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    def revoker():
        try:
            for _ in range(3000):
                tokens.revoke_slug("a")
                tokens.issue("c", now=100.0)  # purges everything issued at an earlier time
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    try:
        threads = [threading.Thread(target=f) for f in (issuer, issuer, revoker, revoker)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        sys.setswitchinterval(old)
    assert errors == []


def test_delete_revokes(client, tv_token):
    r = client.request("DELETE", "/api/cast/token", json={"token": tv_token})
    assert r.status_code == 204
    assert client.app.state.tv_tokens.resolve(tv_token) is None


def test_tv_slug_reads_bearer_and_tv_param_only(client, tv_token):
    from starlette.requests import Request

    from app.api.tv import tv_slug

    def req(headers=(), query=b"", cookies=None):
        h = list(headers)
        if cookies:
            h.append((b"cookie", cookies.encode()))
        return Request({"type": "http", "headers": h, "query_string": query, "app": client.app})

    assert tv_slug(req([(b"authorization", f"Bearer {tv_token}".encode())])) == "example-loop"
    assert tv_slug(req(query=f"tv={tv_token}".encode())) == "example-loop"
    assert tv_slug(req(query=f"token={tv_token}".encode())) is None
    assert tv_slug(req(cookies=f"harness_owner={tv_token}")) is None
    assert tv_slug(req()) is None


def test_tv_token_refused_by_ordinary_routes(client, tv_token):
    bare = {"Authorization": f"Bearer {tv_token}"}
    client.headers.pop("Authorization")
    assert client.get("/api/workflows/example-loop", headers=bare).status_code == 401
    assert client.get("/api/runs?slug=example-loop", headers=bare).status_code == 401
    for url in (f"/ws/workflows/example-loop?token={tv_token}", "/ws/workflows/example-loop"):
        kw = {"headers": bare} if "token=" not in url else {}
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect(url, **kw) as ws:
                ws.receive_text()
        assert exc.value.code == 4401


def test_tv_router_sits_outside_principal(client, tv_token):
    # 404 (no such route), not 401: the owner login is not in front of the TV routes
    client.headers.pop("Authorization")
    assert client.get("/api/tv/nothing-here", headers={"Authorization": f"Bearer {tv_token}"}).status_code == 404


def test_token_routes_are_not_under_the_tv_prefix(client, tv_token):
    # /api/tv/ is reachable from the internet through the owner's proxy: issuing lives elsewhere
    assert client.post("/api/tv/token", json={"slug": "example-loop"}).status_code in (404, 405)
    assert client.request("DELETE", "/api/tv/token", json={"token": tv_token}).status_code in (404, 405)
    assert client.app.state.tv_tokens.resolve(tv_token) == "example-loop"
