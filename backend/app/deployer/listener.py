"""The listener for servers: a second HTTP server on 0.0.0.0:<port>, off until the owner turns it on,
that serves only POST /hooks/{name} and POST /package-health/{name}. Its app is its own: the two
routers on a FastAPI app with no docs, behind a guard that answers every other request with one
tiny 404 before FastAPI sees it, and refuses a declared body past the route's cap before it is read.
No route of the main app, no cookie and no token reach it: a post's signature is its only identity.

It faces the internet, inside TeamAI's process, so every connection is bounded: h11 with a 16 KB
limit on an incomplete request line or header block; HEAD_DEADLINE_S for the request line and headers
and REQUEST_DEADLINE_S for the whole request; one request per connection (every answer carries
`Connection: close`); at most MAX_PER_ADDRESS connections open from one source address and
MAX_CONNECTIONS in all (one more is closed at once, not answered). A POST must declare its length.

Known limit: many source addresses together can still fill MAX_CONNECTIONS and crowd the servers
out. For Task 13's docs: "for a public listener, allow only your servers' addresses in the firewall"."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import socket

import h11
import uvicorn
from fastapi import FastAPI
from starlette.requests import ClientDisconnect
from uvicorn.protocols.http.h11_impl import H11Protocol

from app.api import hooks, package_health
from app.webhooks import WEBHOOK_MAX_BYTES

log = logging.getLogger(__name__)

PORT_MIN, PORT_MAX = 1024, 65535
BIND_HOST = "0.0.0.0"  # tests bind loopback
MAX_HEADER_BYTES = 16 * 1024  # an incomplete request line or header block past this closes the connection
HEAD_DEADLINE_S = 3.0  # the request line and headers must arrive within this
REQUEST_DEADLINE_S = 10.0  # one request's line, headers and body must arrive within this
MAX_CONNECTIONS = 64  # open at once; one more is closed straight away
MAX_PER_ADDRESS = 4  # open at once from one source address; one more is closed straight away
_CLOSE = (b"connection", b"close")
_ROUTES = (
    (re.compile(r"/hooks/[^/]+"), WEBHOOK_MAX_BYTES, hooks.TOO_BIG),
    (re.compile(r"/package-health/[^/]+"), package_health.HEALTH_MAX_BYTES, package_health.TOO_BIG),
)
NOT_FOUND = b'{"detail":"Not Found"}'
UNKNOWN = b'{"detail":"bad signature"}'  # an unknown name answers as a bad signature: names are not probed


class PortInUse(Exception):
    def __init__(self, port: int):
        super().__init__(f"port {port} is in use")
        self.port = port


def valid_port(port, own: int) -> bool:
    return isinstance(port, int) and not isinstance(port, bool) and PORT_MIN <= port <= PORT_MAX and port != own


def sub_app(app_state) -> FastAPI:
    """The two routers, sharing the main app's state, with no docs or schema routes."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state = app_state
    app.include_router(hooks.router)
    app.include_router(package_health.router)
    return app


def _start(status: int, body: bytes) -> dict:
    return {"type": "http.response.start", "status": status,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]}


def _closing(message: dict) -> dict:
    """A response start that says the connection ends with it: posts are one-shot."""
    headers = [(k, v) for k, v in message.get("headers") or [] if k.lower() != b"connection"]
    return {**message, "headers": [*headers, _CLOSE]}


async def _answer(send, status: int, body: bytes) -> None:
    await send(_start(status, body))
    await send({"type": "http.response.body", "body": body})


class _Guard:
    """Lets through only a POST to one of the two routes with no declared length past its cap, and
    turns the routes' 404 (no such webhook or instance) into the bad-signature 401."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, outer_send):
        async def send(message):
            await outer_send(_closing(message) if message["type"] == "http.response.start" else message)

        if scope["type"] != "http":  # no lifespan runs and websockets are off; refuse anything else
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        route = next((r for r in _ROUTES if r[0].fullmatch(scope["path"])), None)
        if route is None or scope["method"] != "POST":
            await _answer(send, 404, NOT_FOUND)
            return
        _, cap, too_big = route
        lengths = [v for k, v in scope["headers"] if k == b"content-length"]
        # no length (a chunked body), a bad one or one past the cap: refused before routing, so a
        # known and an unknown name answer alike
        if len(lengths) != 1 or not lengths[0].isdigit() or int(lengths[0]) > cap:
            await _answer(send, 413, b'{"detail":"%s"}' % too_big.encode())
            return
        unknown = False

        async def guarded_send(message):
            nonlocal unknown
            if message["type"] == "http.response.start" and message["status"] == 404:
                unknown = True
                await send(_start(401, UNKNOWN))
                return
            if message["type"] == "http.response.body" and unknown:
                if not message.get("more_body"):
                    await send({"type": "http.response.body", "body": UNKNOWN})
                return
            await send(message)

        with contextlib.suppress(ClientDisconnect):  # the deadline closed it mid-body
            await self.app(scope, receive, guarded_send)


class _Protocol(H11Protocol):
    """uvicorn's h11 protocol with a connection cap and a deadline for each request: armed when the
    connection opens and after each response, disarmed once the whole request is in."""

    _refused = False
    _head: asyncio.TimerHandle | None = None
    _whole: asyncio.TimerHandle | None = None

    def connection_made(self, transport) -> None:  # type: ignore[override]
        peer = transport.get_extra_info("peername")
        host = peer[0] if isinstance(peer, tuple) and peer else None
        same = sum(1 for c in self.connections if getattr(c, "_host", None) == host)
        if len(self.connections) >= MAX_CONNECTIONS or same >= MAX_PER_ADDRESS:
            self._refused = True
            transport.abort()
            return
        self._host = host
        super().connection_made(transport)
        self._head = self.loop.call_later(HEAD_DEADLINE_S, self._expire)
        self._whole = self.loop.call_later(REQUEST_DEADLINE_S, self._expire)

    def connection_lost(self, exc) -> None:
        if self._refused:
            return
        self._disarm()
        super().connection_lost(exc)

    def data_received(self, data: bytes) -> None:
        super().data_received(data)
        state = self.conn.their_state
        if state is not h11.IDLE and self._head is not None:  # the request line and headers are in
            self._head.cancel()
            self._head = None
        if state in (h11.DONE, h11.MUST_CLOSE, h11.CLOSED, h11.ERROR):
            self._disarm()  # the whole request is in: the route answers it

    def on_response_complete(self) -> None:
        """One request per connection: it closes once its answer is out, never kept alive."""
        self.server_state.total_requests += 1
        self._disarm()
        if not self.transport.is_closing():
            self.transport.close()

    def _disarm(self) -> None:
        for timer in (self._head, self._whole):
            if timer is not None:
                timer.cancel()
        self._head = self._whole = None

    def _expire(self) -> None:
        self._disarm()
        if not self.transport.is_closing():
            self.transport.abort()


class _Server(uvicorn.Server):
    def capture_signals(self):  # the backend owns the process's signals
        return contextlib.nullcontext()


class ServerListener:
    """One uvicorn server on BIND_HOST:<port>, started, moved and stopped while TeamAI runs."""

    def __init__(self, app_state, host: str | None = None):
        self.state = app_state
        self.host = host
        self.app = _Guard(sub_app(app_state))
        self.port: int | None = None
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def apply(self, enabled: bool, port: int | None, settings) -> None:
        """Bind (or move to) `port`, or stop, and save the setting, under one lock. A busy port
        raises PortInUse and saves nothing; the current listener keeps serving."""
        async with self._lock:
            if enabled:
                await self._start(port)
            else:
                await self._stop()
            settings.set_listener(enabled, port)

    async def start(self, port: int) -> None:
        async with self._lock:
            await self._start(port)

    async def stop(self) -> None:
        async with self._lock:
            await self._stop()

    async def _start(self, port: int) -> None:
        if self.running and self.port == port:
            return
        server, task = await self._serve(self._bind(port), port)  # the old one serves until this one has
        await self._stop()
        self._server, self._task, self.port = server, task, port
        log.info("the listener for servers is on %s:%s", self.host or BIND_HOST, port)

    def _bind(self, port: int) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # a TIME_WAIT one, never a listening one
            sock.bind((self.host or BIND_HOST, port))
            sock.listen(128)
            sock.setblocking(False)
        except OSError:
            sock.close()
            raise PortInUse(port) from None
        return sock

    async def _serve(self, sock: socket.socket, port: int):
        config = uvicorn.Config(self.app, http=_Protocol, h11_max_incomplete_event_size=MAX_HEADER_BYTES,
                                log_config=None, lifespan="off", ws="none", server_header=False,
                                proxy_headers=False, forwarded_allow_ips="", access_log=False,
                                timeout_keep_alive=5, timeout_graceful_shutdown=2)
        server = _Server(config)

        async def serve():
            try:
                await server.serve(sockets=[sock])
            except SystemExit:  # uvicorn exits on a failed startup: never let that reach the event loop
                log.error("the listener for servers on port %s stopped", port)
            finally:
                sock.close()

        task = asyncio.create_task(serve())
        while not server.started:
            if task.done():
                raise PortInUse(port)
            await asyncio.sleep(0.01)
        return server, task

    async def _stop(self) -> None:
        if self._server is not None and self._task is not None:
            self._server.should_exit = True
            await asyncio.gather(self._task, return_exceptions=True)
            log.info("the listener for servers on port %s is off", self.port)
        self._server = self._task = None
        self.port = None

    async def restore(self, settings) -> None:
        """Turn the listener on at start when the setting says so; a bad or busy port only logs."""
        wanted = settings.listener()
        if not wanted["enabled"]:
            return
        port = wanted["port"]
        if not valid_port(port, self.state.settings.port):
            log.warning("the listener for servers is not started: port %r is not usable", port)
            return
        try:
            await self.start(port)
        except PortInUse as exc:
            log.warning("the listener for servers is not started: %s", exc)
