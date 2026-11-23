"""The listener for servers: a second HTTP server on 0.0.0.0:<port>, off until the owner turns it on,
that serves only POST /hooks/{name} and POST /package-health/{name}. Its app is its own: the two
routers on a FastAPI app with no docs, behind a guard that answers every other request with one
tiny 404 before FastAPI sees it, and refuses a declared body past the route's cap before it is read.
No route of the main app, no cookie and no token reach it: a post's signature is its only identity."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import socket

import uvicorn
from fastapi import FastAPI

from app.api import hooks, package_health
from app.webhooks import WEBHOOK_MAX_BYTES

log = logging.getLogger(__name__)

PORT_MIN, PORT_MAX = 1024, 65535
_ROUTES = (
    (re.compile(r"/hooks/[^/]+"), WEBHOOK_MAX_BYTES, hooks.TOO_BIG),
    (re.compile(r"/package-health/[^/]+"), package_health.HEALTH_MAX_BYTES, package_health.TOO_BIG),
)
NOT_FOUND = b'{"detail":"Not Found"}'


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


async def _answer(send, status: int, body: bytes) -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


class _Guard:
    """Lets through only a POST to one of the two routes with no declared length past its cap."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":  # no lifespan runs and websockets are off; refuse anything else
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        route = next((r for r in _ROUTES if r[0].fullmatch(scope["path"])), None)
        if route is None or scope["method"] != "POST":
            await _answer(send, 404, NOT_FOUND)
            return
        _, cap, too_big = route
        for key, value in scope["headers"]:
            if key == b"content-length" and (not value.isdigit() or int(value) > cap):
                await _answer(send, 413, b'{"detail":"%s"}' % too_big.encode())
                return
        await self.app(scope, receive, send)


class _Server(uvicorn.Server):
    def capture_signals(self):  # the backend owns the process's signals
        return contextlib.nullcontext()


class ServerListener:
    """One uvicorn server on 0.0.0.0:<port>, started, moved and stopped while TeamAI runs."""

    def __init__(self, app_state):
        self.state = app_state
        self.app = _Guard(sub_app(app_state))
        self.port: int | None = None
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self, port: int) -> None:
        """Serve on `port`, moving off the current one only once the new one is bound. Raises
        PortInUse when the port cannot be bound; the current listener, if any, keeps serving."""
        async with self._lock:
            if self.running and self.port == port:
                return
            if self.running and self.port != port:
                sock = self._bind(port)  # bound before the old one stops: a busy port keeps the old one
                await self._stop()
            else:
                await self._stop()  # a task that ended by itself
                sock = self._bind(port)
            await self._serve(sock, port)

    async def stop(self) -> None:
        async with self._lock:
            await self._stop()

    @staticmethod
    def _bind(port: int) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # a TIME_WAIT one, never a listening one
            sock.bind(("0.0.0.0", port))
            sock.listen(128)
            sock.setblocking(False)
        except OSError:
            sock.close()
            raise PortInUse(port) from None
        return sock

    async def _serve(self, sock: socket.socket, port: int) -> None:
        config = uvicorn.Config(self.app, log_config=None, lifespan="off", ws="none", server_header=False,
                                proxy_headers=False, forwarded_allow_ips="", access_log=False,
                                limit_concurrency=100, timeout_keep_alive=5, timeout_graceful_shutdown=2)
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
        self._server, self._task, self.port = server, task, port
        log.info("the listener for servers is on 0.0.0.0:%s", port)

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
