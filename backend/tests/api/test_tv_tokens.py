import shutil
from pathlib import Path

import pytest
from starlette.websockets import WebSocketDisconnect

from app.superop.key import KEY
from app.tv.tokens import CHAIN_MAX_S, LIVE_PER_CHAIN, TTL_S, TooManyTokens, TvTokens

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


# --- token chains: a direct-mode TV renews its own token --------------------------------------

def test_chain_max_is_twelve_hours():
    assert CHAIN_MAX_S == 12 * 3600


def test_renew_mints_a_working_token_for_the_same_slug():
    tokens = TvTokens()
    a, _ = tokens.issue("a", now=0)
    renewed = tokens.renew(a, now=1800)
    assert renewed is not None
    b, left = renewed
    assert b != a and left == TTL_S
    assert tokens.resolve(b, now=1800 + TTL_S - 1) == "a"
    assert tokens.resolve(b, now=1800 + TTL_S + 1) is None


def test_the_renewed_from_token_still_resolves_until_its_own_expiry():
    tokens = TvTokens()
    a, _ = tokens.issue("a", now=0)
    tokens.renew(a, now=1800)
    assert tokens.resolve(a, now=TTL_S - 1) == "a"
    assert tokens.resolve(a, now=TTL_S + 1) is None


def test_renew_refuses_a_bad_expired_or_revoked_token():
    tokens = TvTokens()
    assert tokens.renew("junk") is None
    a, _ = tokens.issue("a", now=0)
    assert tokens.renew(a, now=TTL_S + 1) is None
    b, _ = tokens.issue("a")
    tokens.revoke(b)
    assert tokens.renew(b) is None


def test_renew_is_refused_past_chain_max_from_the_anchor():
    tokens = TvTokens()
    t, _ = tokens.issue("a", now=0)
    now = 0
    while now + 1800 < CHAIN_MAX_S:  # the TV renews every half hour, each from its newest token
        now += 1800
        renewed = tokens.renew(t, now=now)
        assert renewed is not None, now
        t = renewed[0]
    assert tokens.resolve(t, now=CHAIN_MAX_S - 1) == "a"
    assert tokens.renew(t, now=CHAIN_MAX_S) is None
    assert tokens.renew(t, now=CHAIN_MAX_S + 1) is None


def test_a_renewal_never_outlives_the_chain():
    tokens = TvTokens()
    t, _ = tokens.issue("a", now=0)
    for step in range(1, 24):  # every half hour up to 11 h 30 min
        t, _ = tokens.renew(t, now=step * 1800)
    near_end = CHAIN_MAX_S - 600  # 11 h 50 min after the anchor
    renewed = tokens.renew(t, now=near_end)
    assert renewed is not None
    last, left = renewed
    assert left == 600
    assert tokens.resolve(last, now=CHAIN_MAX_S - 0.001) == "a"
    assert tokens.resolve(last, now=CHAIN_MAX_S) is None  # exactly 12 h after the phone's issue


def test_renew_is_refused_with_less_than_a_second_left():
    tokens = TvTokens()
    t, _ = tokens.issue("a", now=0)
    for step in range(1, 24):
        t, _ = tokens.renew(t, now=step * 1800)
    assert tokens.renew(t, now=CHAIN_MAX_S - 0.5) is None
    renewed = tokens.renew(t, now=CHAIN_MAX_S - 1)
    assert renewed is not None and renewed[1] == 1


def test_revoking_any_token_of_a_chain_ends_the_whole_chain():
    tokens = TvTokens()
    seen = []
    tokens.on_revoke(seen.append)
    a, _ = tokens.issue("a")
    b, _ = tokens.renew(a)
    c, _ = tokens.renew(b)
    other, _ = tokens.issue("a")  # another chain of the same slug
    tokens.revoke(a)  # the phone's Stop: its own, original token
    assert all(tokens.resolve(t) is None for t in (a, b, c))
    assert tokens.resolve(other) == "a"
    assert sorted(seen) == sorted([a, b, c])
    seen.clear()
    d, _ = tokens.renew(other)
    tokens.revoke(d)  # from the middle or the end, too
    assert tokens.resolve(other) is None and tokens.resolve(d) is None
    assert sorted(seen) == sorted([other, d])


def test_revoking_an_expired_phone_token_still_ends_the_tvs_renewals():
    """The phone sleeps past its token's hour; its Stop then names a token that expired long ago."""
    tokens = TvTokens()
    seen = []
    tokens.on_revoke(seen.append)
    a, _ = tokens.issue("a", now=0)
    b, _ = tokens.renew(a, now=1800)
    c, _ = tokens.renew(b, now=3600 + 1700)
    tokens.issue("x", now=3 * 3600)  # a purge in between keeps what a revoke still needs
    assert tokens.resolve(a, now=3 * 3600) is None
    tokens.revoke(a)
    assert tokens.resolve(c, now=3 * 3600) is None
    assert c in seen


def test_a_new_issue_starts_a_fresh_anchor():
    tokens = TvTokens()
    old, _ = tokens.issue("a", now=0)
    t, _ = tokens.issue("a", now=CHAIN_MAX_S - 60)
    assert tokens.renew(old, now=CHAIN_MAX_S + 60) is None  # expired anyway
    renewed = tokens.renew(t, now=CHAIN_MAX_S + 60)
    assert renewed is not None and renewed[1] == TTL_S
    assert tokens.renew(renewed[0], now=CHAIN_MAX_S + 1800) is not None


def test_revoke_slug_ends_every_chain_of_the_slug():
    tokens = TvTokens()
    a, _ = tokens.issue("a")
    b, _ = tokens.renew(a)
    c, _ = tokens.issue("a")
    keep, _ = tokens.issue("k")
    tokens.revoke_slug("a")
    assert all(tokens.resolve(t) is None for t in (a, b, c))
    assert tokens.resolve(keep) == "k"


def test_a_chain_holds_at_most_three_live_tokens():
    assert LIVE_PER_CHAIN == 3
    tokens = TvTokens()
    a, _ = tokens.issue("a", now=0)
    b, _ = tokens.renew(a, now=1800)
    c, _ = tokens.renew(a, now=1900)  # renewals in parallel, all from the phone's token
    with pytest.raises(TooManyTokens):
        tokens.renew(a, now=2000)  # a fourth live token is refused
    with pytest.raises(TooManyTokens):
        tokens.renew(c, now=2000)
    assert tokens.resolve(b, now=2000) == "a"  # nothing else changed
    other, _ = tokens.issue("a", now=2000)
    assert tokens.renew(other, now=2000) is not None  # another chain has its own count
    d, _ = tokens.renew(b, now=TTL_S)  # the phone's token expired: room again
    assert tokens.resolve(d, now=TTL_S) == "a"


def test_dropping_a_chain_touches_only_its_tokens():
    tokens = TvTokens()
    seen = []
    tokens.on_revoke(seen.append)
    a, _ = tokens.issue("a", now=0)
    b, _ = tokens.renew(a, now=10)
    keep, _ = tokens.issue("a", now=0)
    tokens.revoke(b)
    assert sorted(seen) == sorted([a, b])
    assert tokens.renew(a, now=20) is None
    assert tokens.resolve(keep, now=20) == "a"
    tokens.issue("x", now=CHAIN_MAX_S)  # purges the chains that are over, including their index
    assert tokens._tokens == {k: v for k, v in tokens._tokens.items() if v[2] in tokens._chain_tokens}
    assert all(tokens._chain_tokens[c] == {t for t, v in tokens._tokens.items() if v[2] == c}
               for c in tokens._chain_tokens)


# --- the renew route ---------------------------------------------------------------------------

def _renew(client, token, query=False):
    if query:
        return client.post(f"/api/tv/token/renew?tv={token}", headers={"Authorization": ""})
    return client.post("/api/tv/token/renew", headers={"Authorization": f"Bearer {token}"})


@pytest.mark.parametrize("query", [False, True])
def test_renew_route_gives_a_new_token(client, tv_token, query):
    r = _renew(client, tv_token, query)
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"token", "expires_in"} and body["expires_in"] == TTL_S
    assert body["token"] != tv_token
    assert client.app.state.tv_tokens.resolve(body["token"]) == "example-loop"
    assert client.app.state.tv_tokens.resolve(tv_token) == "example-loop"


def test_renew_route_refuses_bad_owner_and_operator_tokens(client, workflow):
    owner = client.app.state.tokens.owner_token()
    operator = client.app.state.tokens.issue_operator("example-loop")
    for token in ("junk", owner, operator):
        assert _renew(client, token).status_code == 401
    client.headers.pop("Authorization")
    assert client.post("/api/tv/token/renew").status_code == 401  # nothing at all


def test_renew_route_refuses_a_chain_at_its_twelve_hours(client, workflow):
    import time

    tokens = client.app.state.tv_tokens
    anchor = time.time() - CHAIN_MAX_S + 0.5  # less than a second of the chain left
    t, _ = tokens.issue("example-loop", now=anchor)
    for step in range(1, 24):  # every half hour; the last token runs to exactly anchor + 12 h
        t, _ = tokens.renew(t, now=anchor + step * 1800)
    assert _renew(client, t).status_code == 401


def test_renew_route_gives_the_chains_remaining_time(client, workflow):
    import time

    tokens = client.app.state.tv_tokens
    anchor = time.time() - CHAIN_MAX_S + 600.5
    t, _ = tokens.issue("example-loop", now=anchor)
    for step in range(1, 24):
        t, _ = tokens.renew(t, now=anchor + step * 1800)
    r = _renew(client, t)
    assert r.status_code == 200 and 599 <= r.json()["expires_in"] <= 600


def test_renew_route_says_429_when_the_chain_is_full(client, tv_token):
    assert _renew(client, tv_token).status_code == 200
    assert _renew(client, tv_token).status_code == 200
    assert _renew(client, tv_token).status_code == 429


def test_stop_ends_the_tokens_the_tv_renewed(client, tv_token):
    renewed = _renew(client, tv_token).json()["token"]
    assert client.request("DELETE", "/api/cast/token", json={"token": tv_token}).status_code == 204
    assert _renew(client, renewed).status_code == 401
    assert client.app.state.tv_tokens.resolve(renewed) is None
