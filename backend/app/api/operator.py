import asyncio
import json
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from app.api.identity import Principal, principal_ws, require_owner, require_same_slug
from app.operator.agents.opencode_config import ProviderKeyError
from app.operator import wake_feed
from app.operator.replies import REPLY_MAX
from app.operator.telegram import NotPaired, TelegramError
from app.operator.wake import bus_key as wake_bus_key

log = logging.getLogger(__name__)

router = APIRouter()
_same_slug = require_same_slug()


def require_operator_of_slug(p: Principal = Depends(_same_slug)) -> Principal:
    if p.kind != "operator":
        raise HTTPException(403, "operator only")
    return p


ws_router = APIRouter()


class ModeRequest(BaseModel):
    mode: Literal["edit", "monitor"]


class AgentRequest(BaseModel):
    agent: Literal["claude_code", "opencode", "codex"]
    model: str = ""
    cap_usd: float | None = Field(5.0, ge=0)


class NotifyRequest(BaseModel):
    text: str
    escalate: bool = False
    run_id: str | None = None


@router.get("/operator/models", dependencies=[Depends(require_owner)])
async def operator_models(request: Request) -> list[str]:
    """`provider/id` of each model an OpenCode Operator could use: a provider with a key or a local one."""
    catalog, keys = request.app.state.catalog, request.app.state.keys
    out: list[str] = []
    for m in catalog.models:
        prov = catalog.providers.get(m.provider)
        if prov is None or prov.kind == "fake" or m.media:  # image/video models are not chat models
            continue
        if not (prov.local or keys.state(m.provider) in ("saved", "env")):
            continue
        out.append(m.id if m.id.startswith(f"{m.provider}/") else f"{m.provider}/{m.id}")
    return out


@router.get("/workflows/{slug}/operator", dependencies=[Depends(require_same_slug())])
async def get_operator(slug: str, request: Request) -> dict:
    out = await request.app.state.operator.status(slug)
    out["open_escalations"] = len(await request.app.state.run_store.esc_open(slug))
    return out


@router.post("/workflows/{slug}/notify", status_code=202, dependencies=[Depends(require_same_slug())])
async def notify(slug: str, body: NotifyRequest, request: Request) -> dict:
    state = request.app.state
    if body.run_id is not None:
        try:
            run = await state.run_store.get_run(body.run_id)
        except KeyError:
            run = None
        if run is None or run.workflow_slug != slug:
            raise HTTPException(404, "run not found")
    if not state.telegram.status()["paired"]:
        raise HTTPException(409, {"error": "telegram_not_paired"})
    if body.escalate:
        return {"escalation_id": await state.escalations.open(slug, body.text, body.run_id)}
    try:
        message_id = await state.telegram.send(body.text, slug=slug, run_id=body.run_id)
    except NotPaired:
        raise HTTPException(409, {"error": "telegram_not_paired"})
    except TelegramError as exc:
        raise HTTPException(502, {"error": "telegram_unreachable", "message": str(exc)})
    if body.run_id is not None:
        await state.run_manager.record_event(
            body.run_id, "notified", {"message_id": message_id, "text": body.text, "escalate": False}
        )
    return {"message_id": message_id}


@router.post("/workflows/{slug}/escalations/ack")
async def ack_escalations(slug: str, request: Request, p: Principal = Depends(require_owner)) -> dict:
    via = "remote" if p.via == "remote" else "canvas"
    return {"acked": await request.app.state.escalations.ack_workflow(slug, via)}


class ReplyRequest(BaseModel):
    text: str = Field(max_length=REPLY_MAX)


@router.post("/workflows/{slug}/operator/reply", status_code=204, dependencies=[Depends(require_operator_of_slug)])
async def post_reply(slug: str, body: ReplyRequest, request: Request) -> Response:
    session = request.app.state.operator.session_for(slug)
    check = session is not None and session.agent.name == "claude_code"
    await request.app.state.replies.add(slug, body.text, check=check)
    return Response(status_code=204)


@router.get("/workflows/{slug}/operator/replies", dependencies=[Depends(require_owner)])
async def list_replies(slug: str, request: Request) -> list[dict]:
    return request.app.state.replies.list(slug)


@router.post("/workflows/{slug}/operator/start", status_code=202)
async def start_operator(slug: str, request: Request, p: Principal = Depends(require_owner)) -> dict:
    try:
        return await request.app.state.operator.start(slug, p.kind)
    except (RuntimeError, ProviderKeyError) as exc:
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


@router.put("/workflows/{slug}/operator/agent")
async def set_agent(
    slug: str, body: AgentRequest, request: Request, p: Principal = Depends(require_owner)
) -> dict:
    operator = request.app.state.operator
    async with operator.lock(slug):  # never under a Start in progress
        if operator.is_running(slug):
            raise HTTPException(409, "stop the Operator first")
        await request.app.state.run_store.set_operator_agent(slug, body.agent, body.model, p.kind,
                                                           body.cap_usd)
    return await operator.status(slug)


class ViewerSize:
    """The terminal size one socket's viewer draws at. Output is drawn for the PTY's size, so a viewer
    is told before output that follows a resize by another window. Its own resize is not sent back: an
    echo could undo a newer one while its window is being dragged."""

    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws
        self.known: tuple[int, int] | None = None

    async def tell(self, size) -> None:
        if size and tuple(size) != self.known:
            self.known = tuple(size)
            await self.ws.send_text(json.dumps({"size": list(size)}))


async def _client_to_pty(ws: WebSocket, service, slug: str, viewer: ViewerSize) -> None:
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
                viewer.known = (int(cols), int(rows))
            except (ValueError, KeyError, TypeError):
                continue


@ws_router.websocket("/ws/operator/{slug}/terminal")
async def terminal(ws: WebSocket, slug: str) -> None:
    await ws.accept()
    who = await principal_ws(ws)
    if who is None:  # refused, and already closed
        return
    if who.kind != "owner":
        await ws.close(code=4403)
        return
    service = ws.app.state.operator
    # Subscribe and snapshot in the same step, so no chunk is lost or doubled.
    queue = service.terminal_bus.subscribe(slug)
    backlog = service.scrollback(slug)
    proc = service.process(slug)
    size = proc.size if proc else None
    viewer = ViewerSize(ws)
    receiver = asyncio.create_task(_client_to_pty(ws, service, slug, viewer))
    try:
        await viewer.tell(size)  # the scrollback was drawn for this size: the viewer replays it at that size first
        await ws.send_bytes(backlog)
        while True:
            getter = asyncio.create_task(queue.get())
            await asyncio.wait({getter, receiver}, return_when=asyncio.FIRST_COMPLETED)
            if not getter.done():  # client went away
                getter.cancel()
                return
            if (proc := service.process(slug)) is not None:
                await viewer.tell(proc.size)
            await ws.send_bytes(getter.result()["data"])
    except WebSocketDisconnect:
        pass
    finally:
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)
        service.terminal_bus.unsubscribe(slug, queue)


CHANNEL_FRAME_MAX = 1_000_000  # characters; the MCP server keeps its frames under half of it
_TRANSCRIPT_FRAMES = ("transcript_start", "transcript", "transcript_broken")


async def _channel_acks(ws: WebSocket, wake, service, session) -> None:
    """Client text frames: `{"type": "delivered", "id": n}` and `{"type": "seen_run", "run_id": ...}`, the
    session report `{"type": "session", ...}` and the conversation (`transcript*`), acting only on the bound
    workflow's wakes, runs and conversation. Runs until disconnect; malformed or oversized frames and ids of
    another workflow are ignored, and so is the conversation of a `session` that has ended."""
    slug = ws.path_params["slug"]
    while True:
        msg = await ws.receive()
        if msg["type"] == "websocket.disconnect":
            return
        try:
            text = msg.get("text") or ""
            if len(text) > CHANNEL_FRAME_MAX:
                continue
            frame = json.loads(text)
            if frame["type"] == "delivered":
                ok = await wake_feed.delivered(wake, ws.app.state.replies, slug, int(frame["id"]))
            elif frame["type"] == "seen_run":
                ok = await wake.seen_run(slug, str(frame["run_id"]))
            elif frame["type"] == "session":
                await service.report(slug, frame)
                continue
            elif frame["type"] in _TRANSCRIPT_FRAMES:
                if session is None or session is service.session_for(slug):
                    service.transcript(slug, frame)
                continue
            else:
                continue
        except (ValueError, KeyError, TypeError, RecursionError):
            continue
        except Exception:
            log.exception("channel %s: handling an ack failed", slug)
            raise
        if not ok:
            log.warning("channel %s: ignored %s for another workflow or unknown id", slug, frame["type"])


@ws_router.websocket("/ws/operator/{slug}/channel")
async def channel(ws: WebSocket, slug: str) -> None:
    """The harness MCP server's feed of wakes: the open ones on connect, then each new one."""
    await ws.accept()
    who = await principal_ws(ws)
    if who is None:  # refused, and already closed
        return
    if who.kind != "operator" or who.slug != slug:
        await ws.close(code=4403)
        return
    wake = ws.app.state.wake
    queue = wake.bus.subscribe(wake_bus_key(slug))  # before the replay, so nothing is missed
    session = ws.app.state.operator.channel_opened(slug)
    receiver = asyncio.create_task(_channel_acks(ws, wake, ws.app.state.operator, session))
    try:
        await wake_feed.send_backlog(wake, slug, queue, ws.send_json)
        while True:
            getter = asyncio.create_task(queue.get())
            await asyncio.wait({getter, receiver}, return_when=asyncio.FIRST_COMPLETED)
            if not getter.done():  # client went away
                getter.cancel()
                return
            await ws.send_json(getter.result())
    except WebSocketDisconnect:
        pass
    finally:
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)
        wake.bus.unsubscribe(wake_bus_key(slug), queue)
        ws.app.state.operator.channel_closed(session)
