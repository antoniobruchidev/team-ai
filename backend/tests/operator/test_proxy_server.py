import json
import logging
from pathlib import Path

import httpx
import pytest

from app.operator.agents.opencode_config import ProviderKeyError
from app.operator.proxy.grants import Grant, Grants
from app.operator.proxy.server import ProxyServer
from app.operator.proxy.usage import Usage, cost

FX = Path(__file__).parent / "fixtures" / "proxy"
GD = dict(slug="wf", provider="p", kind="anthropic", upstream="https://u", model="m", cap_usd=None)
KEY = "sk-real-0123456789abcd"


class Source:
    def __init__(self, kind_by_provider=None):
        self.kinds = kind_by_provider or {}

    async def header(self, provider):
        if provider == "nokey":
            raise ProviderKeyError("add a key for nokey in Settings → Models")
        if self.kinds.get(provider, "anthropic") == "anthropic":
            return "x-api-key", KEY
        return "Authorization", f"Bearer {KEY}"


class Upstream:
    """A MockTransport handler that records each request and answers with a canned response."""

    def __init__(self, status=200, body=b"{}", headers=None, stream=None):
        self.seen = []
        self.status, self.body, self.headers, self.stream = status, body, headers or {}, stream

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        if self.stream is not None:
            return httpx.Response(self.status, headers=self.headers, stream=self.stream)
        return httpx.Response(self.status, headers=self.headers, content=self.body)


def anth_grant(**kw):
    d = dict(slug="wf", provider="anthropic", kind="anthropic", upstream="https://up.example/v1",
             model="claude-x", input_per_m=3.0, output_per_m=15.0, cap_usd=None)
    d.update(kw)
    return Grant(**d)


def oai_grant(**kw):
    d = dict(slug="wf", provider="deepinfra", kind="openai_compat", upstream="https://up.example/v1/openai",
             model="zai-org/GLM-4.6", input_per_m=1.0, output_per_m=2.0, cap_usd=None)
    d.update(kw)
    return Grant(**d)


def make(upstream, source=None):
    grants = Grants()
    proxy = ProxyServer(grants, source or Source({"deepinfra": "openai_compat"}),
                        transport=httpx.MockTransport(upstream))
    return grants, proxy


def client(proxy, host="127.0.0.1"):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=proxy.app, client=(host, 4321)),
                             base_url="http://proxy")


def a_headers(token):
    return {"x-api-key": token, "anthropic-version": "2023-06-01", "content-type": "application/json"}


def o_headers(token):
    return {"Authorization": f"Bearer {token}", "content-type": "application/json"}


def msg(text="hi", **kw):
    return json.dumps({"model": "claude-x", "max_tokens": 50,
                       "messages": [{"role": "user", "content": text}], **kw})


def message(resp):
    return resp.json()["error"]["message"]


async def test_non_loopback_client_refused_before_token_check():
    up = Upstream()
    grants, proxy = make(up)
    token = grants.issue(anth_grant())
    async with client(proxy, host="10.1.2.3") as c:
        r = await c.post("/p/anthropic/messages", content=msg(), headers=a_headers(token))
    assert r.status_code == 403
    assert up.seen == []
    assert token not in r.text and KEY not in r.text


async def test_unlisted_endpoint_refused():
    up = Upstream()
    grants, proxy = make(up)
    token = grants.issue(oai_grant())
    async with client(proxy) as c:
        r = await c.post("/p/deepinfra/embeddings", content="{}", headers=o_headers(token))
        g = await c.get("/p/deepinfra/responses", headers=o_headers(token))
    assert r.status_code == 403 and message(r) == "not allowed through the Operator proxy"
    assert r.json()["error"]["type"] == "harness_proxy"
    assert g.status_code == 403 and message(g) == "not allowed through the Operator proxy"
    assert up.seen == []


async def test_endpoint_not_allowed_for_the_grants_kind():
    up = Upstream()
    grants, proxy = make(up)
    token = grants.issue(anth_grant())
    async with client(proxy) as c:
        r = await c.post("/p/anthropic/chat/completions", content=msg(), headers=a_headers(token))
    assert r.status_code == 403 and message(r) == "not allowed through the Operator proxy"
    assert up.seen == []


async def test_unknown_token_refused():
    up = Upstream()
    _, proxy = make(up)
    async with client(proxy) as c:
        r = await c.post("/p/anthropic/messages", content=msg(), headers=a_headers("nope"))
        r2 = await c.post("/p/anthropic/messages", content=msg(), headers={"content-type": "application/json"})
    for x in (r, r2):
        assert x.status_code == 403 and message(x) == "unknown or expired Operator token"
    assert up.seen == []


async def test_token_in_the_wrong_header_refused():
    up = Upstream()
    grants, proxy = make(up)
    token = grants.issue(anth_grant())
    async with client(proxy) as c:
        r = await c.post("/p/anthropic/messages", content=msg(), headers=o_headers(token))
    assert r.status_code == 403 and message(r) == "unknown or expired Operator token"
    assert up.seen == []


async def test_revoked_token_refused():
    up = Upstream()
    grants, proxy = make(up)
    token = grants.issue(anth_grant())
    grants.revoke(token)
    grants.revoke(token)  # idempotent
    async with client(proxy) as c:
        r = await c.post("/p/anthropic/messages", content=msg(), headers=a_headers(token))
    assert r.status_code == 403 and message(r) == "unknown or expired Operator token"
    assert grants.get(token) is None
    assert up.seen == []


async def test_wrong_provider_refused():
    up = Upstream()
    grants, proxy = make(up)
    token = grants.issue(anth_grant())
    async with client(proxy) as c:
        r = await c.post("/p/openai/messages", content=msg(), headers=a_headers(token))
    assert r.status_code == 403 and message(r) == "this Operator may only use provider anthropic"
    assert up.seen == []


async def test_wrong_model_refused():
    up = Upstream()
    grants, proxy = make(up)
    token = grants.issue(anth_grant())
    body = json.dumps({"model": "claude-other", "max_tokens": 5, "messages": []})
    async with client(proxy) as c:
        r = await c.post("/p/anthropic/messages", content=body, headers=a_headers(token))
        r2 = await c.post("/p/anthropic/messages", content="not json", headers=a_headers(token))
    for x in (r, r2):
        assert x.status_code == 403 and message(x) == "this Operator may only use model claude-x"
    assert up.seen == []


async def test_models_listing_needs_no_model_check():
    up = Upstream(body=b'{"data": []}')
    grants, proxy = make(up)
    token = grants.issue(anth_grant())
    async with client(proxy) as c:
        r = await c.get("/p/anthropic/models", headers=a_headers(token))
    assert r.status_code == 200 and r.json() == {"data": []}
    assert str(up.seen[0].url) == "https://up.example/v1/models"
    assert grants.get(token).spent == 0


async def test_real_key_reaches_upstream_and_token_never_does():
    up = Upstream(body=(FX / "anthropic_messages.json").read_bytes(),
                  headers={"content-type": "application/json"})
    grants, proxy = make(up)
    token = grants.issue(anth_grant())
    async with client(proxy) as c:
        r = await c.post("/p/anthropic/messages?beta=true", content=msg(), headers=a_headers(token))
    assert r.status_code == 200
    req = up.seen[0]
    assert req.headers["x-api-key"] == KEY
    assert req.headers["anthropic-version"] == "2023-06-01"
    assert str(req.url) == "https://up.example/v1/messages?beta=true"
    blob = json.dumps(dict(req.headers)) + req.content.decode()
    assert token not in blob
    assert "authorization" not in req.headers
    assert grants.get(token).spent == pytest.approx(cost(Usage(19, 7), Grant(**{**GD, 'input_per_m': 3.0, 'output_per_m': 15.0})))


async def test_openai_compat_credential_header():
    up = Upstream(body=(FX / "openai_chat.json").read_bytes(), headers={"content-type": "application/json"})
    grants, proxy = make(up)
    token = grants.issue(oai_grant())
    body = json.dumps({"model": "zai-org/GLM-4.6", "messages": []})
    async with client(proxy) as c:
        r = await c.post("/p/deepinfra/chat/completions", content=body, headers=o_headers(token))
    assert r.status_code == 200
    assert up.seen[0].headers["authorization"] == f"Bearer {KEY}"
    assert "x-api-key" not in up.seen[0].headers
    assert token not in up.seen[0].headers["authorization"]


async def test_stream_passes_through_and_counts():
    data = (FX / "anthropic_messages.sse").read_bytes()
    up = Upstream(body=data, headers={"content-type": "text/event-stream"})
    grants, proxy = make(up)
    g = anth_grant()
    token = grants.issue(g)
    async with client(proxy) as c:
        r = await c.post("/p/anthropic/messages", content=msg(stream=True), headers=a_headers(token))
    assert r.content == data
    assert g.spent == pytest.approx(cost(Usage(19, 7), Grant(**{**GD, 'input_per_m': 3.0, 'output_per_m': 15.0})))


async def test_chat_stream_usage_injected_and_stripped():
    data = (FX / "openai_chat.sse").read_bytes()
    up = Upstream(body=data, headers={"content-type": "text/event-stream"})
    grants, proxy = make(up)
    g = oai_grant()
    token = grants.issue(g)
    body = json.dumps({"model": "zai-org/GLM-4.6", "stream": True, "messages": []})
    async with client(proxy) as c:
        r = await c.post("/p/deepinfra/chat/completions", content=body, headers=o_headers(token))
    sent = json.loads(up.seen[0].content)
    assert sent["stream_options"]["include_usage"] is True
    assert b'"choices":[]' not in r.content and b"prompt_tokens" not in r.content
    assert b"[DONE]" in r.content
    assert g.spent == pytest.approx(cost(Usage(21, 9), Grant(**{**GD, 'input_per_m': 1.0, 'output_per_m': 2.0})))


async def test_chat_stream_usage_kept_when_client_asked_for_it():
    data = (FX / "openai_chat.sse").read_bytes()
    up = Upstream(body=data, headers={"content-type": "text/event-stream"})
    grants, proxy = make(up)
    token = grants.issue(oai_grant())
    body = json.dumps({"model": "zai-org/GLM-4.6", "stream": True, "messages": [],
                       "stream_options": {"include_usage": True}})
    async with client(proxy) as c:
        r = await c.post("/p/deepinfra/chat/completions", content=body, headers=o_headers(token))
    assert r.content == data


async def test_cap_reached_refuses_next_request():
    up = Upstream(body=(FX / "anthropic_messages.json").read_bytes(),
                  headers={"content-type": "application/json"})
    grants, proxy = make(up)
    # 19 in + 7 out at 500/1000 per M = 0.0095 + 0.007 = 0.0165 > 0.01
    g = anth_grant(input_per_m=500.0, output_per_m=1000.0, cap_usd=0.01)
    token = grants.issue(g)
    async with client(proxy) as c:
        first = await c.post("/p/anthropic/messages", content=msg(), headers=a_headers(token))
        second = await c.post("/p/anthropic/messages", content=msg(), headers=a_headers(token))
    assert first.status_code == 200
    assert second.status_code == 403
    assert message(second) == "spending cap of $0.01 for this Start reached: Stop and Start again to reset."
    assert len(up.seen) == 1


async def test_missing_usage_charges_estimate():
    up = Upstream(body=b'{"content": []}', headers={"content-type": "application/json"})
    grants, proxy = make(up)
    g = anth_grant(cap_usd=5.0)
    token = grants.issue(g)
    body = msg()
    async with client(proxy) as c:
        r = await c.post("/p/anthropic/messages", content=body, headers=a_headers(token))
    assert r.status_code == 200
    est = Usage(-(-len(body.encode()) // 4), 50)
    assert g.spent == pytest.approx(cost(est, Grant(**{**GD, 'input_per_m': 3.0, 'output_per_m': 15.0})))
    assert not g.blocked


async def test_missing_usage_and_max_tokens_blocks():
    up = Upstream(body=b'{"content": []}', headers={"content-type": "application/json"})
    grants, proxy = make(up)
    g = anth_grant(cap_usd=5.0)
    token = grants.issue(g)
    body = json.dumps({"model": "claude-x", "messages": []})
    async with client(proxy) as c:
        r = await c.post("/p/anthropic/messages", content=body, headers=a_headers(token))
        r2 = await c.post("/p/anthropic/messages", content=body, headers=a_headers(token))
    assert r.status_code == 200
    assert g.blocked
    assert r2.status_code == 403 and "could not be read" in message(r2)
    assert len(up.seen) == 1


async def test_upstream_error_passes_through_uncounted():
    err = json.dumps({"error": {"message": f"Incorrect API key provided: sk-real-****{KEY[-4:]}. "
                                 f"You can find it at https://example.test/keys; key={KEY}"}}).encode()
    up = Upstream(status=401, body=err, headers={"content-type": "application/json"})
    grants, proxy = make(up)
    g = anth_grant(cap_usd=5.0)
    token = grants.issue(g)
    async with client(proxy) as c:
        r = await c.post("/p/anthropic/messages", content=msg(), headers=a_headers(token))
    assert r.status_code == 401
    assert KEY not in r.text and KEY[-4:] not in r.text and "sk-real-****" not in r.text
    assert "You can find it at https://example.test/keys" in r.text
    assert "***" in r.text
    assert g.spent == 0 and not g.blocked


async def test_missing_provider_key_is_a_502_without_secrets():
    up = Upstream()
    grants, proxy = make(up)
    g = anth_grant(provider="nokey")
    token = grants.issue(g)
    async with client(proxy) as c:
        r = await c.post("/p/nokey/messages", content=msg(), headers=a_headers(token))
    assert r.status_code == 502 and token not in r.text
    assert up.seen == []


class Hanging(httpx.AsyncByteStream):
    """One SSE event, then it waits until the proxy closes it."""

    def __init__(self):
        import asyncio
        self.closed = asyncio.Event()

    async def __aiter__(self):
        data = (FX / "anthropic_messages.sse").read_bytes()
        yield data[: data.index(b"event: content_block_start")]
        await self.closed.wait()
        yield b""

    async def aclose(self):
        self.closed.set()


async def test_client_disconnect_mid_stream_closes_upstream():
    import asyncio
    stream = Hanging()
    up = Upstream(headers={"content-type": "text/event-stream"}, stream=stream)
    grants, proxy = make(up)
    g = anth_grant()
    token = grants.issue(g)
    body = msg(stream=True).encode()
    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
             "method": "POST", "path": "/p/anthropic/messages", "raw_path": b"/p/anthropic/messages",
             "query_string": b"", "scheme": "http", "server": ("127.0.0.1", 1), "client": ("127.0.0.1", 9),
             "headers": [(k.lower().encode(), v.encode()) for k, v in a_headers(token).items()]}
    sent = []
    first_chunk = asyncio.Event()
    state = {"body": False}

    async def receive():
        if not state["body"]:
            state["body"] = True
            return {"type": "http.request", "body": body, "more_body": False}
        await first_chunk.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)
        if message["type"] == "http.response.body" and message.get("body"):
            first_chunk.set()

    await asyncio.wait_for(proxy.app(scope, receive, send), 5)
    assert stream.closed.is_set()
    assert g.spent == pytest.approx(cost(Usage(19, 1), Grant(**{**GD, 'input_per_m': 3.0, 'output_per_m': 15.0})))


async def test_grants_count_separately():
    up = Upstream(body=(FX / "anthropic_messages.json").read_bytes(),
                  headers={"content-type": "application/json"})
    grants, proxy = make(up)
    g1, g2 = anth_grant(slug="a"), anth_grant(slug="b")
    t1, t2 = grants.issue(g1), grants.issue(g2)
    assert t1 != t2
    async with client(proxy) as c:
        await c.post("/p/anthropic/messages", content=msg(), headers=a_headers(t1))
        await c.post("/p/anthropic/messages", content=msg(), headers=a_headers(t1))
        await c.post("/p/anthropic/messages", content=msg(), headers=a_headers(t2))
    one = cost(Usage(19, 7), Grant(**{**GD, 'input_per_m': 3.0, 'output_per_m': 15.0}))
    assert g1.spent == pytest.approx(2 * one) and g2.spent == pytest.approx(one)


async def test_no_secret_in_logs(caplog):
    caplog.set_level(logging.DEBUG)
    up = Upstream(status=401, body=KEY.encode(), headers={"content-type": "text/plain"})
    ok = Upstream(body=(FX / "anthropic_messages.json").read_bytes(), headers={"content-type": "application/json"})
    for u in (ok, up):
        grants, proxy = make(u)
        token = grants.issue(anth_grant())
        async with client(proxy) as c:
            await c.post("/p/anthropic/messages", content=msg(), headers=a_headers(token))
            await c.post("/p/anthropic/messages", content=msg(), headers=a_headers("bad-" + token))
        assert KEY not in caplog.text and token not in caplog.text
    assert "wf" in caplog.text


async def test_listener_binds_loopback():
    up = Upstream(body=(FX / "anthropic_messages.json").read_bytes(), headers={"content-type": "application/json"})
    grants, proxy = make(up)
    token = grants.issue(anth_grant())
    await proxy.start(0)
    try:
        host, port = proxy.url.removeprefix("http://").split(":")
        assert host == "127.0.0.1" and int(port) > 0
        socks = proxy._server.servers[0].sockets
        assert {s.getsockname()[0] for s in socks} == {"127.0.0.1"}
        async with httpx.AsyncClient() as c:
            r = await c.post(f"{proxy.url}/p/anthropic/messages", content=msg(), headers=a_headers(token))
        assert r.status_code == 200
    finally:
        await proxy.stop()
    with pytest.raises(httpx.ConnectError):
        async with httpx.AsyncClient() as c:
            await c.get(f"http://127.0.0.1:{port}/p/anthropic/models")


async def test_disconnect_before_the_relay_starts_charges_once_and_closes_upstream():
    import asyncio
    stream = Hanging()
    up = Upstream(headers={"content-type": "application/json"}, stream=stream)
    grants, proxy = make(up)
    g = anth_grant(cap_usd=5.0)
    token = grants.issue(g)
    body = msg().encode()
    scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1",
             "method": "POST", "path": "/p/anthropic/messages", "raw_path": b"/p/anthropic/messages",
             "query_string": b"", "scheme": "http", "server": ("127.0.0.1", 1), "client": ("127.0.0.1", 9),
             "headers": [(k.lower().encode(), v.encode()) for k, v in a_headers(token).items()]}
    state = {"body": False}

    async def receive():
        if not state["body"]:
            state["body"] = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        await asyncio.sleep(30)  # a slow client: the disconnect lands while the response start is sent

    await asyncio.wait_for(proxy.app(scope, receive, send), 5)
    assert stream.closed.is_set()
    assert g.spent == pytest.approx(cost(Usage(-(-len(body) // 4), 50), Grant(**{**GD, 'input_per_m': 3.0, 'output_per_m': 15.0})))


async def test_start_leaves_uvicorn_logging_alone():
    def snap():
        out = {}
        for n in ("uvicorn", "uvicorn.error", "uvicorn.access", "uvicorn.asgi"):
            lg = logging.getLogger(n)
            out[n] = (lg.level, list(lg.handlers), lg.propagate, lg.disabled)
        return out

    before = snap()
    grants, proxy = make(Upstream())
    await proxy.start(0)
    try:
        assert snap() == before
    finally:
        await proxy.stop()


FEATURE_CASES = [
    ("anthropic", "messages", {"mcp_servers": [{"name": "x"}]}, "mcp_servers"),
    ("anthropic", "messages", {"container": "c1"}, "container"),
    ("anthropic", "messages", {"tools": [{"type": "web_search_20250305", "name": "web_search"}]},
     "tools: web_search_20250305"),
    ("anthropic", "messages", {"tools": [{"type": "bash_20250124", "name": "bash"}]}, "tools: bash_20250124"),
    ("openai_compat", "chat/completions", {"background": True}, "background"),
    ("openai_compat", "responses", {"background": True}, "background"),
    ("openai_compat", "chat/completions", {"models": ["a", "b"]}, "models"),
    ("openai_compat", "chat/completions", {"route": "fallback"}, "route"),
    ("openai_compat", "chat/completions", {"plugins": [{"id": "web"}]}, "plugins"),
    ("openai_compat", "chat/completions", {"provider": {"order": ["x"]}}, "provider"),
    ("openai_compat", "chat/completions", {"tools": [{"type": "web_search"}]}, "tools: web_search"),
    ("openai_compat", "responses", {"tools": [{"type": "web_search_preview"}]}, "tools: web_search_preview"),
    ("openai_compat", "responses", {"tools": [{"type": "image_generation"}]}, "tools: image_generation"),
    ("openai_compat", "responses", {"tools": [{"type": "code_interpreter"}]}, "tools: code_interpreter"),
    ("openai_compat", "responses", {"tools": [{"type": "file_search"}]}, "tools: file_search"),
]


@pytest.mark.parametrize("kind,rest,extra,field", FEATURE_CASES)
async def test_body_features_the_cap_cannot_price_are_refused(kind, rest, extra, field):
    up = Upstream()
    grants, proxy = make(up)
    if kind == "anthropic":
        token, hdr, prov, model = grants.issue(anth_grant()), a_headers, "anthropic", "claude-x"
    else:
        token, hdr, prov, model = grants.issue(oai_grant()), o_headers, "deepinfra", "zai-org/GLM-4.6"
    body = json.dumps({"model": model, "max_tokens": 5, "messages": [], **extra})
    async with client(proxy) as c:
        r = await c.post(f"/p/{prov}/{rest}", content=body, headers=hdr(token))
    assert r.status_code == 403
    assert r.json()["error"]["type"] == "harness_proxy"
    assert message(r) == f"this Operator may not use {field} through the proxy"
    assert up.seen == []


async def test_background_false_and_plain_tools_pass():
    up = Upstream(body=(FX / "anthropic_messages.json").read_bytes(), headers={"content-type": "application/json"})
    grants, proxy = make(up)
    token = grants.issue(anth_grant())
    body = msg(tools=[{"name": "t", "input_schema": {}}, {"type": "custom", "name": "u", "input_schema": {}}],
               stream=False)
    async with client(proxy) as c:
        r = await c.post("/p/anthropic/messages", content=body, headers=a_headers(token))
    assert r.status_code == 200


async def test_opencode_shaped_body_passes():
    data = (FX / "openai_chat.sse").read_bytes()
    up = Upstream(headers={"content-type": "text/event-stream"}, body=data)
    grants, proxy = make(up)
    token = grants.issue(oai_grant())
    body = json.dumps({"model": "zai-org/GLM-4.6", "stream": True, "max_tokens": 100,
                       "messages": [{"role": "user", "content": "hi"}],
                       "tools": [{"type": "function", "function": {"name": "read", "parameters": {}}}]})
    async with client(proxy) as c:
        r = await c.post("/p/deepinfra/chat/completions", content=body, headers=o_headers(token))
    assert r.status_code == 200
    resp_body = json.dumps({"model": "zai-org/GLM-4.6", "tools": [{"type": "custom", "name": "x"}], "input": "hi"})
    async with client(proxy) as c:
        r = await c.post("/p/deepinfra/responses", content=resp_body, headers=o_headers(token))
    assert r.status_code == 200


async def test_max_completion_tokens_is_an_estimate_source():
    up = Upstream(body=b'{"choices": []}', headers={"content-type": "application/json"})
    grants, proxy = make(up)
    g = oai_grant(cap_usd=5.0)
    token = grants.issue(g)
    body = json.dumps({"model": "zai-org/GLM-4.6", "max_completion_tokens": 40, "messages": []})
    async with client(proxy) as c:
        await c.post("/p/deepinfra/chat/completions", content=body, headers=o_headers(token))
    assert not g.blocked
    assert g.spent == pytest.approx(cost(Usage(-(-len(body.encode()) // 4), 40), Grant(**{**GD, 'input_per_m': 1.0, 'output_per_m': 2.0})))


async def test_blocked_grant_has_its_own_message_and_logs_the_slug(caplog):
    up = Upstream(body=b'{"content": []}', headers={"content-type": "application/json"})
    grants, proxy = make(up)
    g = anth_grant(cap_usd=5.0)
    token = grants.issue(g)
    body = json.dumps({"model": "claude-x", "messages": []})
    with caplog.at_level(logging.WARNING):
        async with client(proxy) as c:
            await c.post("/p/anthropic/messages", content=body, headers=a_headers(token))
            r2 = await c.post("/p/anthropic/messages", content=body, headers=a_headers(token))
    assert r2.status_code == 403
    assert message(r2) == "the usage of a response could not be read: Stop and Start again to reset."
    assert any(r.levelno == logging.WARNING and "wf" in r.getMessage() and "blocked" in r.getMessage()
               for r in caplog.records)
    assert KEY not in caplog.text and token not in caplog.text


async def test_capped_grant_over_its_cap_keeps_the_cap_text():
    up = Upstream()
    grants, proxy = make(up)
    token = grants.issue(anth_grant(cap_usd=0.01, spent=0.02))
    async with client(proxy) as c:
        r = await c.post("/p/anthropic/messages", content=msg(), headers=a_headers(token))
    assert message(r) == "spending cap of $0.01 for this Start reached: Stop and Start again to reset."


async def test_cap_zero_refuses_every_request():
    up = Upstream()
    grants, proxy = make(up)
    token = grants.issue(anth_grant(cap_usd=0.0))
    async with client(proxy) as c:
        r = await c.post("/p/anthropic/messages", content=msg(), headers=a_headers(token))
    assert r.status_code == 403 and "spending cap of $0.00" in message(r)
    assert up.seen == []


async def test_forwarded_for_does_not_change_the_peer():
    up = Upstream(body=(FX / "anthropic_messages.json").read_bytes(), headers={"content-type": "application/json"})
    grants, proxy = make(up)
    token = grants.issue(anth_grant())
    await proxy.start(0)
    try:
        assert proxy._server.config.proxy_headers is False
        async with httpx.AsyncClient() as c:
            r = await c.post(f"{proxy.url}/p/anthropic/messages", content=msg(),
                             headers={**a_headers(token), "X-Forwarded-For": "10.0.0.1"})
        assert r.status_code == 200
    finally:
        await proxy.stop()


async def test_billing_selection_headers_are_not_forwarded():
    up = Upstream(body=b'{"choices": []}', headers={"content-type": "application/json"})
    grants, proxy = make(up)
    token = grants.issue(oai_grant())
    body = json.dumps({"model": "zai-org/GLM-4.6", "max_tokens": 5, "messages": []})
    hdrs = {**o_headers(token), "OpenAI-Organization": "org-x", "OpenAI-Project": "proj-x",
            "X-Forwarded-For": "10.0.0.1", "X-Forwarded-Host": "evil", "x-custom": "keep"}
    async with client(proxy) as c:
        await c.post("/p/deepinfra/chat/completions", content=body, headers=hdrs)
    seen = up.seen[0].headers
    for h in ("openai-organization", "openai-project", "x-forwarded-for", "x-forwarded-host"):
        assert h not in seen
    assert seen["x-custom"] == "keep"


async def test_proxy_charges_cache_read_at_cache_price():
    body = json.dumps({"content": [], "usage": {"input_tokens": 0, "output_tokens": 0,
                                                "cache_read_input_tokens": 1_000_000}}).encode()
    up = Upstream(body=body, headers={"content-type": "application/json"})
    grants, proxy = make(up)
    g = anth_grant(input_per_m=2.0, output_per_m=10.0, cache_read_per_m=0.2, cap_usd=5.0)
    token = grants.issue(g)
    async with client(proxy) as c:
        r = await c.post("/p/anthropic/messages", content=msg(), headers=a_headers(token))
    assert r.status_code == 200
    assert g.spent == pytest.approx(0.2)
