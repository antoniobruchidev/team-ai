"""Shell handoffs over HTTP and the socket (spec Part 3). The Operator of a workflow (or the owner)
hands a command over; only the owner, on this machine or on an unlocked device, sees it, runs it,
cancels it or closes it."""

import asyncio
import contextlib
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from app.api.identity import Principal, principal_ws, require_owner, require_same_slug
from app.api.operator import ViewerSize
from app.shell.handoffs import SHELL_OFF, UNKNOWN, HandoffRefused, ShellOff, UnknownHandoff, without_command
from app.shell.lock import shell_allowed
from app.superop.key import KEY

log = logging.getLogger(__name__)

router = APIRouter()
ws_router = APIRouter()
_same_slug = require_same_slug(reserved=KEY)
WS_LOCKED = 4423
CHECK_S = 5.0  # how often an open socket with no output re-checks its unlock


class HandoffBody(BaseModel):
    command: str
    reason: str
    cwd: str


def _unknown() -> HTTPException:
    return HTTPException(404, {"error": "unknown_handoff", "message": UNKNOWN})


def _of_slug(request: Request, slug: str, id: str) -> dict:
    try:
        h = request.app.state.shell_handoffs.get(id)
    except UnknownHandoff:
        raise _unknown()
    if h["slug"] != slug:
        raise _unknown()
    return h


def _shown(request: Request, p: Principal, h: dict) -> dict:
    """The Operator made it and sees it whole; the owner only where the shell is allowed."""
    if p.kind == "operator" or shell_allowed(request, p, request.app.state.shell_lock):
        return h
    return {**without_command(h), "locked": True}


def make_handoff(request: Request, slug: str, body: HandoffBody) -> dict:
    """The handoff under `slug`, or the refusal as HTTP: the workflows' route and the super-operator's."""
    try:
        return request.app.state.shell_handoffs.create(slug, body.command, body.reason, body.cwd)
    except ShellOff:
        raise HTTPException(409, {"error": "shell_off", "message": SHELL_OFF})
    except HandoffRefused as e:
        raise HTTPException(422, {"error": "shell_refused", "message": str(e)})


@router.post("/workflows/{slug}/shell", status_code=201)
async def create(slug: str, body: HandoffBody, request: Request, p: Principal = Depends(_same_slug)) -> dict:
    if slug == KEY:  # only the super-operator hands a command under its key, on its own route
        raise HTTPException(404, "workflow not found")
    # A locked device must not fill the handoff slots: the owner makes one only where the shell is allowed.
    if p.kind == "owner" and not shell_allowed(request, p, request.app.state.shell_lock):
        raise HTTPException(403, {"error": "shell_locked"})
    return make_handoff(request, slug, body)


@router.get("/workflows/{slug}/shell")
async def list_handoffs(slug: str, request: Request, p: Principal = Depends(_same_slug)) -> list[dict]:
    return [_shown(request, p, h) for h in request.app.state.shell_handoffs.list(slug)]


@router.get("/workflows/{slug}/shell/{id}")
async def get_handoff(slug: str, id: str, request: Request, p: Principal = Depends(_same_slug)) -> dict:
    return _shown(request, p, _of_slug(request, slug, id))


@router.delete("/workflows/{slug}/shell/{id}")
async def close_handoff(slug: str, id: str, request: Request, p: Principal = Depends(require_owner)) -> dict:
    if not shell_allowed(request, p, request.app.state.shell_lock):
        raise HTTPException(403, {"error": "shell_locked"})
    _of_slug(request, slug, id)
    service = request.app.state.shell_handoffs
    await service.close(id)
    return service.get(id)


async def _client_to_pty(ws: WebSocket, who: Principal, service, id: str, queue, drawn: ViewerSize) -> None:
    """Binary frames are keystrokes; text frames `{"resize": [cols, rows]}`. Runs until disconnect.
    Each keystroke is activity on the unlock, and is refused once the unlock has ended."""
    lock = ws.app.state.shell_lock
    while True:
        msg = await ws.receive()
        if msg["type"] == "websocket.disconnect":
            return
        try:
            if msg.get("bytes"):
                if not shell_allowed(ws, who, lock):
                    await ws.close(code=WS_LOCKED)
                    return
                await service.keys(id, msg["bytes"], viewer=queue)
            elif msg.get("text"):
                try:
                    cols, rows = json.loads(msg["text"])["resize"]
                    service.resize(id, int(cols), int(rows))
                    drawn.known = (int(cols), int(rows))
                except (ValueError, KeyError, TypeError):
                    continue
        except UnknownHandoff:  # dropped while attached: nothing more to send it
            continue


@ws_router.websocket("/ws/shell/{id}")
async def terminal(ws: WebSocket, id: str) -> None:
    await ws.accept()
    who = await principal_ws(ws)
    if who is None:  # refused, and already closed
        return
    if who.kind != "owner":
        await ws.close(code=4403)
        return
    if not shell_allowed(ws, who, ws.app.state.shell_lock):
        await ws.close(code=WS_LOCKED)
        return
    service = ws.app.state.shell_handoffs
    try:
        backlog, queue = service.attach(id)
    except UnknownHandoff:
        await ws.close(code=4404)
        return
    size = service.size(id)
    lock = ws.app.state.shell_lock
    drawn = ViewerSize(ws)
    receiver = asyncio.create_task(_client_to_pty(ws, who, service, id, queue, drawn))
    getter: asyncio.Task | None = None
    try:
        await drawn.tell(size)  # the scrollback was drawn for this size: the viewer replays it at that size first
        await ws.send_bytes(backlog)
        service.arm(id, queue)  # its keys count from now
        while True:
            if getter is None:
                getter = asyncio.create_task(queue.get())
            await asyncio.wait({getter, receiver}, timeout=CHECK_S, return_when=asyncio.FIRST_COMPLETED)
            if receiver.done():  # the client went away, or was closed for a lapsed unlock
                return
            # Watching is not activity: the check does not keep the unlock alive, and a lapsed one
            # ends the socket before anything more is sent.
            if not shell_allowed(ws, who, lock, refresh=False):
                await ws.close(code=WS_LOCKED)
                return
            if getter.done():
                with contextlib.suppress(UnknownHandoff):  # dropped meanwhile: its last output still goes out
                    await drawn.tell(service.size(id))
                await ws.send_bytes(getter.result()["data"])
                getter = None
    except WebSocketDisconnect:
        pass
    finally:
        if getter is not None:
            getter.cancel()
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)
        service.detach(id, queue)
