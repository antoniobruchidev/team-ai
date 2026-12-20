import base64
import json
from pathlib import Path

import httpx
import pytest

from app.operator.agents.opencode_client import OpenCodeClient, OpenCodeError

AUTH = "Basic " + base64.b64encode(b"opencode:pw").decode()


def make(handler) -> OpenCodeClient:
    http = httpx.AsyncClient(
        base_url="http://oc.test", auth=("opencode", "pw"),
        transport=httpx.MockTransport(handler),
    )
    return OpenCodeClient("http://oc.test", "pw", http=http)


def client_returning(status, body) -> OpenCodeClient:
    return make(lambda req: httpx.Response(status, json=body))


def recording(status, body):
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        return httpx.Response(status, json=body)

    return make(handler), seen


def body_of(req):
    return json.loads(req.content)


async def test_healthy():
    c, seen = recording(200, {"data": []})
    assert await c.healthy() is True
    assert (seen[0].method, seen[0].url.path) == ("GET", "/api/session")
    assert seen[0].headers["authorization"] == AUTH
    assert await client_returning(500, {}).healthy() is False


async def test_healthy_false_on_connection_error():
    def boom(req):
        raise httpx.ConnectError("down")

    assert await make(boom).healthy() is False


async def test_create_session():
    c, seen = recording(200, {"data": {"id": "ses_1"}})
    assert await c.create_session(Path("/work/dir"), "Operator") == "ses_1"
    r = seen[0]
    assert (r.method, r.url.path) == ("POST", "/api/session")
    assert body_of(r) == {"title": "Operator", "location": {"directory": "/work/dir"}}
    assert r.headers["authorization"] == AUTH


async def test_session_exists():
    c, seen = recording(200, {"data": {"id": "ses_x"}})
    assert await c.session_exists("ses_x") is True
    assert (seen[0].method, seen[0].url.path) == ("GET", "/api/session/ses_x")
    assert seen[0].headers["authorization"] == AUTH


async def test_session_exists_404_is_false():
    assert await client_returning(404, {}).session_exists("ses_x") is False


async def test_session_exists_500_raises():
    with pytest.raises(OpenCodeError):
        await client_returning(500, {}).session_exists("ses_x")


async def test_synthetic():
    c, seen = recording(200, {"data": {}})
    await c.synthetic("ses_x", "hi", "desc", "queue", {"k": 1})
    r = seen[0]
    assert (r.method, r.url.path) == ("POST", "/api/session/ses_x/synthetic")
    assert body_of(r) == {"text": "hi", "description": "desc", "delivery": "queue", "metadata": {"k": 1}}
    assert r.headers["authorization"] == AUTH


async def test_synthetic_error_raises():
    with pytest.raises(OpenCodeError):
        await client_returning(503, {}).synthetic("ses_x", "t", "d", "queue", {})


async def test_connection_error_raises():
    def boom(req):
        raise httpx.ConnectError("down")

    with pytest.raises(OpenCodeError):
        await make(boom).prompt("ses_x", "t")


async def test_prompt():
    c, seen = recording(200, {"data": {}})
    await c.prompt("ses_x", "hello")
    r = seen[0]
    assert (r.method, r.url.path) == ("POST", "/api/session/ses_x/prompt")
    assert body_of(r) == {"text": "hello", "delivery": "queue"}
    assert r.headers["authorization"] == AUTH


async def test_active_returns_keys():
    c, seen = recording(200, {"data": {"ses_a": {}, "ses_b": {"x": 1}}})
    assert await c.active() == {"ses_a", "ses_b"}
    assert (seen[0].method, seen[0].url.path) == ("GET", "/api/session/active")
    assert seen[0].headers["authorization"] == AUTH


async def test_last_assistant_text_skips_reasoning():
    body = {"data": [{"id": "msg_1", "type": "assistant", "content": [
        {"type": "reasoning", "text": "thinking"}, {"type": "text", "text": "Spike ticket — status: live."}]}]}
    c, seen = recording(200, body)
    assert await c.last_assistant_text("ses_x") == ("msg_1", "Spike ticket — status: live.")
    r = seen[0]
    assert (r.method, r.url.path) == ("GET", "/api/session/ses_x/message")
    assert dict(r.url.params) == {"type": "assistant", "order": "desc", "limit": "1"}
    assert r.headers["authorization"] == AUTH


async def test_last_assistant_text_accepts_page_form():
    body = {"data": {"items": [{"id": "msg_2", "type": "assistant",
                                "content": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}]}}
    assert await client_returning(200, body).last_assistant_text("s") == ("msg_2", "ab")


async def test_last_assistant_text_none_when_empty():
    assert await client_returning(200, {"data": []}).last_assistant_text("s") is None


async def test_last_assistant_text_on_real_sample():
    sample = Path(__file__).parent / "fixtures" / "opencode_messages.json"
    got = await client_returning(200, json.loads(sample.read_text())).last_assistant_text("s")
    assert got == ("msg_1e4356c5a0017LNPA40bQDZVCK", "I\u2019ve looked up ticket ids 26, 1, 2, 3, and 27.")


async def test_default_wiring(monkeypatch):
    seen = []

    def handler(req: httpx.Request):
        seen.append(req)
        return httpx.Response(200, json={"data": []})

    real = httpx.AsyncClient
    created = {}

    def factory(**kw):
        created.update(kw)
        return real(transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    c = OpenCodeClient("http://oc.test", "pw")
    assert await c.healthy() is True
    assert str(seen[0].url) == "http://oc.test/api/session"
    assert seen[0].headers["authorization"] == AUTH
    assert created["timeout"] == 10.0
    assert c._http.timeout == httpx.Timeout(10.0)
    await c.aclose()


async def test_pending_permissions():
    c, seen = recording(200, {"data": [{"id": "per_1"}, {"id": "per_2"}]})
    assert await c.pending_permissions("ses_x") == ["per_1", "per_2"]
    assert (seen[0].method, seen[0].url.path) == ("GET", "/api/session/ses_x/permission")
    assert seen[0].headers["authorization"] == AUTH


async def test_reject_permission():
    c, seen = recording(200, {})
    await c.reject_permission("ses_x", "per_1")
    r = seen[0]
    assert (r.method, r.url.path) == ("POST", "/api/session/ses_x/permission/per_1/reply")
    assert body_of(r) == {"decision": "reject"}
    assert r.headers["authorization"] == AUTH


async def test_messages_first_page_names_the_order():
    c, seen = recording(200, {"data": [{"id": "msg_1"}], "cursor": {"previous": "p", "next": "n"}})
    assert await c.messages("ses_x", order="asc") == ([{"id": "msg_1"}], "n")
    assert (seen[0].method, seen[0].url.path) == ("GET", "/api/session/ses_x/message")
    assert dict(seen[0].url.params) == {"order": "asc", "limit": "100"}


async def test_messages_a_cursor_replaces_the_order():
    c, seen = recording(200, {"data": [], "cursor": {"previous": None, "next": None}})
    assert await c.messages("ses_x", order="desc", limit=20, cursor="n") == ([], None)
    assert dict(seen[0].url.params) == {"cursor": "n", "limit": "20"}  # 2.3.0 refuses both together


@pytest.mark.parametrize("body", [[], {}, {"data": None}, {"data": "secret words"}, {"data": {"items": 1}}])
async def test_messages_of_an_odd_shape_raise_and_are_not_an_empty_session(body):
    with pytest.raises(OpenCodeError) as got:
        await client_returning(200, body).messages("ses_x", order="asc")
    assert "secret" not in str(got.value)


async def test_messages_odd_items_and_cursors_are_left_out():
    body = {"data": ["x", None, {"id": "msg_1"}], "cursor": {"next": 5}}
    assert await client_returning(200, body).messages("ses_x", order="asc") == ([{"id": "msg_1"}], None)
