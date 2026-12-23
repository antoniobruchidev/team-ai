import logging

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.api.identity import Principal
from app.main import create_app
from app.tokens import TokenStore, main


def test_untokened_request_is_nobody(settings):
    with TestClient(create_app(settings)) as c:
        assert c.get("/api/workflows").status_code == 401
        assert c.get("/api/nodes").status_code == 401
        with pytest.raises(WebSocketDisconnect) as exc:
            with c.websocket_connect("/ws/runs/nope") as ws:
                ws.receive_text()  # accepted, then closed with 4401
        assert exc.value.code == 4401


def test_bearer_and_cookie_both_identify_owner(settings):
    with TestClient(create_app(settings)) as c:
        token = c.app.state.tokens.owner_token()
        assert c.get("/api/workflows", headers={"Authorization": f"Bearer {token}"}).status_code == 200
        r = c.get(f"/login?token={token}", follow_redirects=False)
        assert r.status_code == 303 and "harness_owner=" in r.headers["set-cookie"]
        assert c.get("/api/workflows").status_code == 200  # cookie jar now carries it


@pytest.mark.parametrize("workflow, opens", [("example-loop", "/?workflow=example-loop"), ("", "/"),
                                             ("//evil.example", "/"), ("a%26b=c", "/"), ("a%0d%0ax", "/")])
def test_a_sign_in_link_can_open_a_workflow(settings, workflow, opens):
    with TestClient(create_app(settings)) as c:
        r = c.get(f"/login?token={c.app.state.tokens.owner_token()}&workflow={workflow}", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == opens


def test_login_with_wrong_token_is_403(settings):
    with TestClient(create_app(settings)) as c:
        r = c.get("/login?token=nope", follow_redirects=False)
        assert r.status_code == 403 and "set-cookie" not in r.headers
        assert c.get("/login", follow_redirects=False).status_code == 403
        assert c.get("/api/workflows").status_code == 401


def test_websocket_accepts_query_token(settings):
    with TestClient(create_app(settings)) as c:
        token = c.app.state.tokens.owner_token()
        with c.websocket_connect(f"/ws/runs/nope?token={token}") as ws:
            assert ws.receive_json() == {"type": "eof"}


@pytest.mark.parametrize(
    ("logger", "msg", "args"),
    [  # the shapes uvicorn logs an HTTP request and a WebSocket connection in
        ("uvicorn.access", '%s - "%s %s HTTP/%s" %d', ("1.2.3.4:5", "GET", "/login?token=SECRET", "1.1", 303)),
        ("uvicorn.access", '%s - "%s %s HTTP/%s" %d',
         ("192.0.2.4:5", "GET", "/login?token=SECRET&pair=SECRET", "1.1", 303)),
        ("uvicorn.error", '%s - "WebSocket %s" [accepted]', ("1.2.3.4:5", "/ws/runs/r?x=1&token=SECRET")),
        ("uvicorn.error", '%s - "WebSocket %s" [accepted]',
         ("192.0.2.4:5", "/ws/shell/h?token=SECRET&unlock=SECRET")),  # the shell unlock (spec Part 3)
    ],
)
def test_tokens_in_urls_are_hidden_from_the_server_logs(settings, logger, msg, args):
    create_app(settings)
    record = logging.LogRecord(logger, logging.INFO, __file__, 1, msg, args, None)
    assert logging.getLogger(logger).filter(record)
    text = record.getMessage()
    assert "SECRET" not in text and "token=***" in text


def test_owner_token_file_is_created_mode_600(settings):
    store = TokenStore(settings.tokens_dir)
    t = store.owner_token()
    assert len(t) == 64 and oct((settings.tokens_dir / "owner_token").stat().st_mode)[-3:] == "600"
    assert store.owner_token() == t


def test_operator_token_resolves_to_slug_and_revokes(settings):
    store = TokenStore(settings.tokens_dir)
    t = store.issue_operator("flow")
    assert store.resolve(t) == Principal(kind="operator", slug="flow")
    store.revoke_operator("flow")
    assert store.resolve(t) is None


def test_revoke_all_operators(settings):
    store = TokenStore(settings.tokens_dir)
    a, b = store.issue_operator("a"), store.issue_operator("b")
    owner = store.owner_token()
    store.revoke_all_operators()
    assert store.resolve(a) is None and store.resolve(b) is None
    assert store.resolve(owner) == Principal(kind="owner")
    TokenStore(settings.tokens_dir / "fresh").revoke_all_operators()  # no operators dir: no-op


def test_owner_token_resolves_to_owner(settings):
    store = TokenStore(settings.tokens_dir)
    assert store.resolve(store.owner_token()) == Principal(kind="owner")
    assert store.resolve("") is None


def test_tokens_url_prints_login_url(settings, capsys):
    main(["url", "--port", "7441"], settings)
    assert capsys.readouterr().out.strip().startswith("http://localhost:7441/login?token=")


def test_url_names_the_workflow_to_open(settings, capsys):
    main(["url", "--base", "http://127.0.0.1:7440", "--workflow", "example-loop"], settings)
    out = capsys.readouterr().out.strip()
    assert out.startswith("http://127.0.0.1:7440/login?token=") and out.endswith("&workflow=example-loop")


def test_non_ascii_token_is_nobody_not_a_500(settings):
    # A non-ASCII token must not crash the byte-wise compare_digest (it would raise on str).
    store = TokenStore(settings.tokens_dir)
    store.owner_token()
    assert store.resolve("\u00e9") is None
    with TestClient(create_app(settings)) as c:
        assert c.get("/login?token=%C3%A9", follow_redirects=False).status_code == 403


def test_cookie_writes_and_websockets_need_an_allowed_origin(settings):
    with TestClient(create_app(settings)) as c:
        token = c.app.state.tokens.owner_token()
        c.get(f"/login?token={token}", follow_redirects=False)
        wf = c.post("/api/workflows", json={"name": "Flow"}, headers={"Origin": "http://localhost:7441"})
        assert wf.status_code == 201  # creates slug "flow"
        # a page from another origin cannot write with the cookie
        r = c.post("/api/workflows", json={"name": "Other"}, headers={"Origin": "http://localhost:9999"})
        assert r.status_code == 403
        # safe reads with the cookie are not origin-gated
        assert c.get("/api/workflows", headers={"Origin": "http://localhost:9999"}).status_code == 200
        # websockets are, and the cookie jar carries the owner cookie set above
        with pytest.raises(WebSocketDisconnect) as exc:
            with c.websocket_connect("/ws/workflows/flow", headers={"Origin": "http://localhost:9999"}) as ws:
                ws.receive_text()
        assert exc.value.code == 4401
        with c.websocket_connect("/ws/workflows/flow", headers={"Origin": "http://localhost:7441"}):
            pass  # an allowed origin connects
        # a Bearer client is unaffected by Origin
        r = c.post("/api/workflows", json={"name": "Third"},
                   headers={"Origin": "http://localhost:9999", "Authorization": f"Bearer {token}"})
        assert r.status_code == 201


def test_remote_token_is_the_owner_via_remote(client):
    remote = client.app.state.tokens.remote_token()
    assert client.get("/api/workflows", headers={"Authorization": f"Bearer {remote}"}).status_code == 200
    assert client.app.state.tokens.resolve(remote) == Principal(kind="owner", via="remote")


def test_operator_token_refused_from_another_host(settings):
    with TestClient(create_app(settings), client=("100.64.0.7", 41000)) as c:
        op = c.app.state.tokens.issue_operator("flow")
        assert c.get("/api/workflows/flow/operator", headers={"Authorization": f"Bearer {op}"}).status_code == 401
        owner = c.app.state.tokens.owner_token()
        # The owner token from another host is an owner on another device: it waits for Allow.
        r = c.get("/api/workflows", headers={"Authorization": f"Bearer {owner}"})
        assert r.status_code == 403 and r.json()["detail"] == {"error": "device_pending"}
        device = r.cookies["harness_device"]
        c.app.state.devices.allow(device, "Laptop")
        assert c.get("/api/workflows", headers={"Authorization": f"Bearer {owner}"}).status_code == 200


@pytest.mark.parametrize("header", ["X-Forwarded-For", "Forwarded", "Tailscale-User-Login"])
def test_operator_token_refused_when_forwarded(client, operator, header):
    assert operator.get("/api/workflows/flow/operator", headers={header: "x"}).status_code == 401


def test_login_accepts_the_remote_token(client):
    remote = client.app.state.tokens.remote_token()
    r = client.get(f"/login?token={remote}", follow_redirects=False)
    assert r.status_code == 303
    assert f"harness_owner={remote}" in r.headers["set-cookie"]


def test_rotate_remote_invalidates_the_old_one(client):
    store = client.app.state.tokens
    old = store.remote_token()
    new = store.rotate_remote()
    assert new != old
    assert store.resolve(old) is None
    assert store.resolve(new) == Principal(kind="owner", via="remote")


def test_same_origin_cookie_write_is_allowed(settings):
    with TestClient(create_app(settings)) as c:
        c.get(f"/login?token={c.app.state.tokens.remote_token()}", follow_redirects=False)
        c.headers.pop("Authorization", None)
        same = c.post("/api/workflows/nope/operator/stop", headers={"Origin": "http://testserver"})
        assert same.status_code != 403
        evil = c.post("/api/workflows/nope/operator/stop", headers={"Origin": "http://evil.example"})
        assert evil.status_code == 403


def _bounded_receive(ws, timeout=5, receive=None):
    """receive_text() (or `receive`) with a deadline, so a regression fails instead of hanging the run."""
    from concurrent.futures import ThreadPoolExecutor

    pool = ThreadPoolExecutor(max_workers=1)
    try:
        return pool.submit(receive or ws.receive_text).result(timeout=timeout)
    finally:
        pool.shutdown(wait=False)


def test_operator_channel_ws_refused_from_another_host(settings):
    with TestClient(create_app(settings), client=("100.64.0.7", 41000)) as c:
        op = c.app.state.tokens.issue_operator("flow")
        with pytest.raises(WebSocketDisconnect) as exc:
            with c.websocket_connect("/ws/operator/flow/channel", headers={"Authorization": f"Bearer {op}"}) as ws:
                _bounded_receive(ws)
        assert exc.value.code == 4401


def test_same_origin_websocket_is_allowed(settings):
    with TestClient(create_app(settings)) as c:
        c.get(f"/login?token={c.app.state.tokens.remote_token()}", follow_redirects=False)
        c.headers.pop("Authorization", None)
        with c.websocket_connect("/ws/runs/nope", headers={"Origin": "http://testserver"}) as ws:
            msg = _bounded_receive(ws, receive=ws.receive)  # past the identity check
            assert not (msg["type"] == "websocket.close" and msg.get("code") == 4401)
        with c.websocket_connect("/ws/runs/nope", headers={"Origin": "http://evil.example"}) as ws:
            with pytest.raises(WebSocketDisconnect) as exc:
                _bounded_receive(ws)
            assert exc.value.code == 4401


@pytest.mark.parametrize("origin,extra", [
    ("https://testserver", {}),
    ("https://phone.ts.net", {"X-Forwarded-Host": "phone.ts.net"}),
])
def test_origin_matching_host_ignores_scheme(settings, origin, extra):
    with TestClient(create_app(settings)) as c:
        c.get(f"/login?token={c.app.state.tokens.remote_token()}", follow_redirects=False)
        c.headers.pop("Authorization", None)
        r = c.post("/api/workflows/nope/operator/stop", headers={"Origin": origin, **extra})
        assert r.status_code != 403


def _no_backend(url, token, body):
    raise OSError("connection refused")


def test_cli_prints_the_remote_url(settings, capsys):
    main(["url", "--remote", "--base", "https://b.example.ts.net"], settings, ask=_no_backend)
    token = TokenStore(settings.tokens_dir).remote_token()
    assert capsys.readouterr().out.splitlines() == [
        f"https://b.example.ts.net/login?token={token}",
        "The backend is not running: this link will need Allow in Settings → Devices.",
    ]


def test_cli_remote_url_carries_a_pair_code_from_the_backend(settings, capsys):
    asked = []

    def ask(url, token, body):
        asked.append((url, token, body))
        return {"code": "c0de", "url": f"{body['base']}/login?token=r&pair=c0de"}

    main(["url", "--remote", "--base", "https://b.example.ts.net/"], settings, ask=ask)
    owner = TokenStore(settings.tokens_dir).owner_token()
    assert asked == [(f"http://127.0.0.1:{settings.port}/api/devices/pair-code", owner,
                      {"base": "https://b.example.ts.net", "typed": True})]
    assert capsys.readouterr().out.strip() == "https://b.example.ts.net/login?token=r&pair=c0de"


def test_cli_remote_url_without_base_lets_the_backend_use_its_public_url(settings, capsys):
    asked = []

    def ask(url, token, body):
        asked.append(body)
        return {"code": "c0de", "url": "https://box.example.ts.net/login?token=r&pair=c0de"}

    main(["url", "--remote"], settings, ask=ask)
    assert asked == [{"base": f"http://localhost:{settings.port}", "typed": False}]
    assert capsys.readouterr().out.strip() == "https://box.example.ts.net/login?token=r&pair=c0de"


def test_cli_owner_url_asks_no_backend(settings, capsys):
    main(["url", "--port", "7441"], settings, ask=_no_backend)
    token = TokenStore(settings.tokens_dir).owner_token()
    assert capsys.readouterr().out.strip() == f"http://localhost:7441/login?token={token}"


def test_cli_pair_code_against_the_real_route(client, capsys):
    """The CLI's request, as the route answers it from this machine."""
    def ask(url, token, body):
        assert url.endswith("/api/devices/pair-code")
        r = client.post("/api/devices/pair-code", json=body, headers={"Authorization": f"Bearer {token}"})
        r.raise_for_status()
        return r.json()

    main(["url", "--remote", "--base", "https://b.example.ts.net"], client.app.state.settings, ask=ask)
    link = capsys.readouterr().out.strip()
    remote = client.app.state.tokens.remote_token()
    assert link.startswith(f"https://b.example.ts.net/login?token={remote}&pair=")


def test_an_allowed_remote_principal_carries_its_device(client, allowed_remote):
    from app.api.identity import principal

    seen = []

    @client.app.get("/api/_who")
    async def who(p: Principal = Depends(principal)):
        seen.append(p)
        return {}

    routes = client.app.router.routes
    routes.insert(0, routes.pop())  # ahead of the SPA's catch-all

    assert allowed_remote.get("/api/_who").status_code == 200
    assert seen == [Principal(kind="owner", via="remote", device=allowed_remote.device)]
    assert client.get("/api/_who").status_code == 200
    assert seen[-1] == Principal(kind="owner")
