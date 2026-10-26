import asyncio
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from app.api.identity import Principal, principal_ws, require_owner, require_same_slug

router = APIRouter()
ws_router = APIRouter()


class ModeRequest(BaseModel):
    mode: Literal["edit", "monitor"]


@router.get("/workflows/{slug}/operator", dependencies=[Depends(require_same_slug())])
async def get_operator(slug: str, request: Request) -> dict:
    return await request.app.state.operator.status(slug)


@router.post("/workflows/{slug}/operator/start", status_code=202)
async def start_operator(slug: str, request: Request, p: Principal = Depends(require_owner)) -> dict:
    try:
        return await request.app.state.operator.start(slug, p.kind)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))


@router.post("/workflows/{slug}/operator/stop", status_code=202)
async def stop_operator(slug: str, request: Request, p: Principal = Depends(require_owner)) -> dict:
    await request.app.state.operator.stop(slug)
    return await request.app.state.operator.status(slug)


@router.put("/workflows/{slug}/operator/mode")
async def set_mode(
    slug: str, body: ModeRequest, request: Request, p: Principal = Depends(require_owner)
) -> dict:
    return await request.app.state.operator.set_mode(slug, body.mode, p.kind)


async def _client_to_pty(ws: WebSocket, service, slug: str) -> None:
    """Binary frames are keystrokes; text frames `{"resize": [cols, rows]}`. Runs until disconnect."""
    while True:
        msg = await ws.receive()
        if msg["type"] == "websocket.disconnect":
            return
        proc = service.process(slug)
        if proc is None:
            continue
        if msg.get("bytes"):
            proc.write(msg["bytes"])
        elif msg.get("text"):
            try:
                cols, rows = json.loads(msg["text"])["resize"]
                proc.resize(int(cols), int(rows))
            except (ValueError, KeyError, TypeError):
                continue


@ws_router.websocket("/ws/operator/{slug}/terminal")
async def terminal(ws: WebSocket, slug: str) -> None:
    await ws.accept()
    who = await principal_ws(ws)
    if who is None:
        await ws.close(code=4401)
        return
    if who.kind != "owner":
        await ws.close(code=4403)
        return
    service = ws.app.state.operator
    # Subscribe and snapshot in the same step, so no chunk is lost or doubled.
    queue = service.terminal_bus.subscribe(slug)
    backlog = service.scrollback(slug)
    receiver = asyncio.create_task(_client_to_pty(ws, service, slug))
    try:
        await ws.send_bytes(backlog)
        while True:
            getter = asyncio.create_task(queue.get())
            await asyncio.wait({getter, receiver}, return_when=asyncio.FIRST_COMPLETED)
            if not getter.done():  # client went away
                getter.cancel()
                return
            await ws.send_bytes(getter.result()["data"])
    except WebSocketDisconnect:
        pass
    finally:
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)
        service.terminal_bus.unsubscribe(slug, queue)
