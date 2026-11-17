"""The Operator key proxy: a loopback listener that holds the real provider key.

The Operator (an untrusted agent under another OS user) only holds a per-Start token. The proxy
checks the token, pins provider and model, enforces the spending cap and streams the provider's
answer back unchanged. Neither the key nor the token is ever logged or echoed.
"""

import asyncio
import contextlib
import json
import logging
import re

import anyio
import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from app.operator.agents.opencode_config import ProviderKeyError
from app.operator.proxy.credentials import CredentialSource
from app.operator.proxy.grants import Grant, Grants
from app.operator.proxy.usage import StreamUsage, Usage, cost, usage_from_body

log = logging.getLogger(__name__)

LOOPBACK = {"127.0.0.1", "::1"}
ALLOWED = {
    "anthropic": {("POST", "messages"), ("GET", "models")},
    "openai_compat": {("POST", "chat/completions"), ("POST", "responses"), ("GET", "models")},
}
ANY_ALLOWED = set().union(*ALLOWED.values())
BILLED = {"messages", "chat/completions", "responses"}
NOT_ALLOWED = "not allowed through the Operator proxy"
# Not forwarded upstream: hop-by-hop, ours to recompute, or credentials.
DROP_REQUEST = {"host", "content-length", "connection", "transfer-encoding", "keep-alive", "te", "upgrade",
                "authorization", "x-api-key", "accept-encoding", "cookie", "proxy-authorization",
                # the agent must not pick which provider project is billed
                "openai-organization", "openai-project"}
DROP_RESPONSE = {"content-length", "content-encoding", "transfer-encoding", "connection", "keep-alive"}


SERVER_SIDE_ONLY = ("models", "route", "plugins", "provider")
TOOL_TYPES = {"anthropic": {None, "custom"}, "chat": {"function"}, "responses": {"function", "custom"}}


def _unpriced_feature(kind: str, rest: str, payload: dict) -> str | None:
    """The first body field that spends outside the pinned model's token usage, or None."""
    if payload.get("background"):
        return "background"
    for f in SERVER_SIDE_ONLY + (("mcp_servers", "container") if kind == "anthropic" else ()):
        if f in payload:
            return f
    tools = payload.get("tools")
    if tools is not None:
        fmt = "anthropic" if kind == "anthropic" else ("responses" if rest == "responses" else "chat")
        for t in tools if isinstance(tools, list) else [tools]:
            ty = t.get("type") if isinstance(t, dict) else "?"
            if not isinstance(t, dict) or ty not in TOOL_TYPES[fmt]:
                return f"tools: {ty}"
    return None


def _refuse(message: str, status: int = 403) -> JSONResponse:
    return JSONResponse({"error": {"type": "harness_proxy", "message": message}}, status_code=status)


def _token(request: Request, kind: str) -> str | None:
    if kind == "anthropic":
        return request.headers.get("x-api-key") or None
    auth = request.headers.get("authorization", "")
    return auth[7:].strip() or None if auth[:7].lower() == "bearer " else None


def _candidate_tokens(request: Request):
    for kind in ("anthropic", "openai_compat"):
        t = _token(request, kind)
        if t:
            yield kind, t


def _mask(text: str, secrets_: list[str]) -> str:
    """Replace the key, and any whitespace- or quote-delimited token ending in its last four characters
    (providers echo masked keys such as sk-proj-****abcd)."""
    for s in secrets_:
        text = text.replace(s, "***")
        if len(s) >= 8:
            text = re.sub(r"[^\s\"']*" + re.escape(s[-4:]) + r"[.,;:!?)\]}]*(?![^\s\"'])", "***", text)
    return text


class _Relay(StreamingResponse):
    """Owns the cleanup: Starlette may cancel before the body generator is ever entered."""

    def __init__(self, finish, gen, **kw):
        super().__init__(gen, **kw)
        self._finish, self._gen = finish, gen

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                with contextlib.suppress(Exception):
                    await self._gen.aclose()
                await self._finish()


class _Server(uvicorn.Server):
    def capture_signals(self):  # the backend owns the process's signals
        return contextlib.nullcontext()


class ProxyServer:
    def __init__(self, grants: Grants, source: CredentialSource,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.grants = grants
        self.source = source
        self._client = httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(600.0, connect=30.0))
        self.app = Starlette(routes=[Route("/p/{provider}/{rest:path}", self._handle,
                                           methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"])])
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task | None = None
        self.url = ""

    async def start(self, port: int) -> None:
        config = uvicorn.Config(self.app, host="127.0.0.1", port=port, log_config=None,
                                lifespan="off", proxy_headers=False, timeout_graceful_shutdown=2)
        server = _Server(config)
        task = asyncio.create_task(server.serve())
        while not server.started:
            if task.done():
                task.result()
                raise RuntimeError("the Operator proxy listener did not start")
            await asyncio.sleep(0.01)
        self._server, self._task = server, task
        bound = server.servers[0].sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{bound}"

    async def stop(self) -> None:
        if self._server is not None and self._task is not None:
            self._server.should_exit = True
            await asyncio.gather(self._task, return_exceptions=True)
            self._server = self._task = None
        await self._client.aclose()

    async def _handle(self, request: Request) -> Response:
        client = request.client
        if client is None or client.host not in LOOPBACK:
            return _refuse("not allowed from this address")
        provider = request.path_params["provider"]
        rest = request.path_params["rest"].strip("/")
        method = request.method
        if (method, rest) not in ANY_ALLOWED:
            return _refuse(NOT_ALLOWED)
        grant = None
        for kind, token in _candidate_tokens(request):
            g = self.grants.get(token)
            if g is not None and g.kind == kind:
                grant = g
                break
        if grant is None:
            return _refuse("unknown or expired Operator token")
        if (method, rest) not in ALLOWED.get(grant.kind, set()):
            return _refuse(NOT_ALLOWED)
        if provider != grant.provider:
            return _refuse(f"this Operator may only use provider {grant.provider}")
        body = await request.body() if method == "POST" else b""
        payload = None
        if method == "POST":
            try:
                payload = json.loads(body)
            except ValueError:
                payload = None
            if not isinstance(payload, dict) or payload.get("model") != grant.model:
                return _refuse(f"this Operator may only use model {grant.model}")
            field = _unpriced_feature(grant.kind, rest, payload)
            if field is not None:
                return _refuse(f"this Operator may not use {field} through the proxy")
        if grant.blocked:
            return _refuse("the usage of a response could not be read: Stop and Start again to reset.")
        if grant.cap_usd is not None and grant.spent >= grant.cap_usd:
            return _refuse(f"spending cap of ${grant.cap_usd or 0:.2f} for this Start reached: "
                           "Stop and Start again to reset.")

        strip = False
        if (rest == "chat/completions" and payload is not None and payload.get("stream") is True):
            opts = payload.get("stream_options")
            if not isinstance(opts, dict):
                opts = {}
            if not opts.get("include_usage"):
                payload["stream_options"] = {**opts, "include_usage": True}
                body = json.dumps(payload).encode()
                strip = True

        try:
            name, value = await self.source.header(grant.provider)
        except ProviderKeyError as e:
            log.warning("proxy %s %s no provider key", grant.slug, rest)
            return _refuse(str(e), 502)
        secrets_ = [s for s in {value, value.removeprefix("Bearer ")} if s]

        headers = {k: v for k, v in request.headers.items()
                   if k.lower() not in DROP_REQUEST and not k.lower().startswith("x-forwarded-")}
        headers[name] = value
        headers["accept-encoding"] = "identity"
        url = grant.upstream.rstrip("/") + "/" + rest
        if request.url.query:
            url += "?" + request.url.query
        upstream_req = self._client.build_request(method, url, headers=headers, content=body or None)
        try:
            resp = await self._client.send(upstream_req, stream=True)
        except httpx.HTTPError as e:
            log.warning("proxy %s %s upstream %s", grant.slug, rest, type(e).__name__)
            return _refuse("the provider could not be reached", 502)

        out_headers = {k: v for k, v in resp.headers.items() if k.lower() not in DROP_RESPONSE}
        if resp.status_code >= 400:
            try:
                raw = await resp.aread()
            finally:
                await resp.aclose()
            text = _mask(raw.decode("utf-8", "replace"), secrets_)
            log.info("proxy %s %s %s cost=0", grant.slug, rest, resp.status_code)
            out_headers.pop("set-cookie", None)
            return Response(text.encode(), status_code=resp.status_code, headers=out_headers)

        relay = self._relay(resp, grant, rest, body, payload, strip)
        return _Relay(relay.finish, relay.body(), status_code=resp.status_code, headers=out_headers)

    def _relay(self, resp, grant, rest, body, payload, strip):
        return _RelayState(self, resp, grant, rest, body, payload, strip)

    def _charge(self, grant: Grant, rest: str, status: int, usage: Usage | None, body: bytes,
                payload: dict | None) -> None:
        amount = 0.0
        if usage is None:
            # No numbers in the response: estimate from the request, or fail closed under a cap.
            out = None
            for k in ("max_tokens", "max_completion_tokens", "max_output_tokens"):
                v = (payload or {}).get(k)
                if isinstance(v, int) and not isinstance(v, bool):
                    out = v
                    break
            if out is not None:
                usage = Usage(-(-len(body) // 4), out)
            elif grant.cap_usd is not None:
                grant.blocked = True
                log.warning("proxy %s blocked: the usage of a response could not be read", grant.slug)
        if usage is not None:
            amount = cost(usage, grant.input_per_m, grant.output_per_m)
            grant.spent += amount
        log.info("proxy %s %s %s cost=%.6f", grant.slug, rest, status, amount)


class _RelayState:
    def __init__(self, proxy: ProxyServer, resp: httpx.Response, grant: Grant, rest: str, body: bytes,
                 payload: dict | None, strip: bool):
        self.proxy, self.resp, self.grant, self.rest = proxy, resp, grant, rest
        self.request_body, self.payload = body, payload
        self.billed = rest in BILLED
        sse = "text/event-stream" in resp.headers.get("content-type", "")
        self.stream = StreamUsage(grant.kind, rest, strip_usage_chunk=strip) if sse and self.billed else None
        self.whole: list[bytes] = []
        self.finished = False

    async def body(self):
        try:
            async for chunk in self.resp.aiter_bytes():
                if self.stream is not None:
                    chunk = self.stream.feed(chunk)
                elif self.billed:
                    self.whole.append(chunk)
                if chunk:
                    yield chunk
            if self.stream is not None:
                tail = self.stream.flush()
                if tail:
                    yield tail
        finally:
            await self.finish()

    async def finish(self) -> None:
        """Charge what was seen and close the upstream, once, however the response ended."""
        if self.finished:
            return
        self.finished = True
        if self.billed:
            usage = self.stream.result() if self.stream is not None else usage_from_body(
                self.grant.kind, self.rest, b"".join(self.whole))
            self.proxy._charge(self.grant, self.rest, self.resp.status_code, usage, self.request_body,
                               self.payload)
        with anyio.CancelScope(shield=True):
            with contextlib.suppress(Exception):
                await self.resp.aclose()
