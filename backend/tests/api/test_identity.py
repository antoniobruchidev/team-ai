import pytest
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
