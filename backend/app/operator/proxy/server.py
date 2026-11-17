"""The Operator key proxy: a loopback listener that holds the real provider key.

The Operator (an untrusted agent under another OS user) only holds a per-Start token. The proxy
checks the token, pins provider and model, enforces the spending cap and streams the provider's
answer back unchanged. Neither the key nor the token is ever logged or echoed.
"""

import asyncio
import contextlib
import json
import logging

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
                "authorization", "x-api-key", "accept-encoding", "cookie", "proxy-authorization"}
DROP_RESPONSE = {"content-length", "content-encoding", "transfer-encoding", "connection", "keep-alive"}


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
        config = uvicorn.Config(self.app, host="127.0.0.1", port=port, log_level="warning",
                                lifespan="off", timeout_graceful_shutdown=2)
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
        if grant.blocked or (grant.cap_usd is not None and grant.spent >= grant.cap_usd):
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

        headers = {k: v for k, v in request.headers.items() if k.lower() not in DROP_REQUEST}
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
            text = raw.decode("utf-8", "replace")
            for s in secrets_:
                text = text.replace(s, "***")
            log.info("proxy %s %s %s cost=0", grant.slug, rest, resp.status_code)
            out_headers.pop("set-cookie", None)
            return Response(text.encode(), status_code=resp.status_code, headers=out_headers)

        return StreamingResponse(self._relay(resp, grant, rest, body, payload, strip),
                                 status_code=resp.status_code, headers=out_headers)

    async def _relay(self, resp: httpx.Response, grant: Grant, rest: str, body: bytes,
                     payload: dict | None, strip: bool):
        sse = "text/event-stream" in resp.headers.get("content-type", "")
        billed = rest in BILLED
        stream = StreamUsage(grant.kind, rest, strip_usage_chunk=strip) if sse and billed else None
        whole: list[bytes] = []
        try:
            async for chunk in resp.aiter_bytes():
                if stream is not None:
                    chunk = stream.feed(chunk)
                elif billed:
                    whole.append(chunk)
                if chunk:
                    yield chunk
            if stream is not None:
                tail = stream.flush()
                if tail:
                    yield tail
        finally:
            # Runs also when the client went away: charge what was seen, close the upstream.
            if billed:
                usage = stream.result() if stream is not None else usage_from_body(
                    grant.kind, rest, b"".join(whole))
                self._charge(grant, rest, resp.status_code, usage, body, payload)
            with anyio.CancelScope(shield=True):
                with contextlib.suppress(Exception):
                    await resp.aclose()

    def _charge(self, grant: Grant, rest: str, status: int, usage: Usage | None, body: bytes,
                payload: dict | None) -> None:
        amount = 0.0
        if usage is None:
            # No numbers in the response: estimate from the request, or fail closed under a cap.
            out = None
            for k in ("max_tokens", "max_output_tokens"):
                v = (payload or {}).get(k)
                if isinstance(v, int) and not isinstance(v, bool):
                    out = v
                    break
            if out is not None:
                usage = Usage(-(-len(body) // 4), out)
            elif grant.cap_usd is not None:
                grant.blocked = True
        if usage is not None:
            amount = cost(usage, grant.input_per_m, grant.output_per_m)
            grant.spent += amount
        log.info("proxy %s %s %s cost=%.6f", grant.slug, rest, status, amount)
