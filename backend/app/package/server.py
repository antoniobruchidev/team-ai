"""The package's own webhook: POST /hooks/<name> queues a job from a signed post, GET /health says the
package is up. Mirrors TeamAI's /hooks route (app/api/hooks.py) on the shared app.hooks_common."""

from __future__ import annotations

import asyncio
import socket

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response

from app.hooks_common import keep_taken, parse_body, post_id, read_capped, release, reserve, signed, take, unreserve
from app.package.engine import Engine
from app.package.jobs import JobQueue, QueueFull

TOO_BIG = "a webhook body is at most 256 KB"
BAD_SIGNATURE = "bad signature"


def make_app(engine: Engine, jobs: JobQueue) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.reserved = {}  # (name, post id) being taken right now
    app.state.taken = None  # signed posts already taken, against replay; the store has those from before a restart
    hook_name = engine.manifest.get("webhook")

    @app.get("/health")
    async def health() -> dict:
        return {"ok": True, "package": engine.manifest["slug"], "version": engine.manifest["package_version"]}

    @app.post("/hooks/{name}", status_code=202)
    async def post_hook(name: str, request: Request, response: Response) -> dict:
        if hook_name is None or name != hook_name:
            raise HTTPException(404, "no such webhook")
        raw = await read_capped(request)
        if raw is None:
            raise HTTPException(413, TOO_BIG)
        if not signed(lambda: engine.home.hook_secrets.get(name), request, raw):
            raise HTTPException(401, BAD_SIGNATURE)
        try:
            value = parse_body(raw)
        except (ValueError, RecursionError):
            raise HTTPException(400, "the body is not JSON")
        try:
            pid = post_id(request)
        except ValueError:
            raise HTTPException(400, "bad post id")
        state = request.app.state
        if pid is None:
            return await _queue(state, name, request, value, None)
        if not reserve(state.reserved, name, pid):
            raise HTTPException(409, "this post is being taken")
        try:
            first = await engine.run_store.package_post_id_get(pid)
            if first is not None:  # a retry: answered with the first job
                response.status_code = 200
                return {"job_id": first, "duplicate": True}
            return await _queue(state, name, request, value, pid)
        finally:
            unreserve(state.reserved, name, pid)

    async def _queue(state, name: str, request: Request, value, pid: str | None) -> dict:
        if state.taken is None:
            kept = await engine.run_store.signed_posts()
            if state.taken is None:  # another post may have read them meanwhile
                state.taken = kept
        if not take(state.taken, name, request):  # no await between this check and the mark
            raise HTTPException(409, "this post was already taken")
        try:
            await keep_taken(engine.run_store, state.taken, name, request)
            return {"job_id": await jobs.submit(value, pid)}
        except QueueFull:
            await release(engine.run_store, state.taken, name, request)
            raise HTTPException(429, "the queue is full")
        except BaseException:
            await release(engine.run_store, state.taken, name, request)
            raise

    return app


def parse_listen(entry: str) -> tuple[str, int]:
    """(host, port) of a `host:port` entry; ValueError says what is wrong. An IPv6 host is bracketed, and
    every interface is named outright (`0.0.0.0:port`, `[::]:port`): an empty host is refused."""
    host, sep, port = entry.rpartition(":")
    if not sep or not host or (":" in host and not (host.startswith("[") and host.endswith("]"))):
        raise ValueError(f'listen entry "{entry}" is not host:port')
    if not host.strip("[]").strip() or any(c.isspace() for c in host):
        raise ValueError(f'listen entry "{entry}" is not host:port')
    if not (port.isascii() and port.isdigit()):
        raise ValueError(f'listen entry "{entry}" is not host:port')
    if not (1 <= int(port) <= 65535 or entry.endswith(":0")):  # port 0 picks a free port: trial runs, tests
        raise ValueError(f'listen entry "{entry}": the port is not 1-65535')
    return host.strip("[]"), int(port)


def _bind(address: str) -> socket.socket:
    host, port = parse_listen(address)
    sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if sock.family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        sock.bind((host, port))
        sock.set_inheritable(True)
    except BaseException:
        sock.close()
        raise
    return sock


def _bind_all(listen: list[str]) -> list[socket.socket]:
    socks: list[socket.socket] = []
    try:
        for address in listen:
            socks.append(_bind(address))
    except BaseException:
        for s in socks:
            s.close()
        raise
    return socks


async def serve(engine: Engine, jobs: JobQueue, listen: list[str],
                sockets: list[socket.socket] | None = None) -> None:
    """Serve the webhook on every `host:port` until cancelled. One uvicorn server over sockets bound
    here (or the `sockets` given, which a test binds to port 0)."""
    socks = sockets if sockets is not None else _bind_all(listen)
    server = uvicorn.Server(uvicorn.Config(make_app(engine, jobs), log_level="warning"))
    # Server._serve is Server.serve without its signal capture: the package's own SIGTERM handler is
    # what stops this (it cancels this task). Checked against uvicorn 0.54.
    task = asyncio.create_task(server._serve(socks))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        server.should_exit = True
        await task
        raise
    finally:
        for s in socks:
            s.close()
