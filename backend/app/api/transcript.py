"""The phone's side of a conversation: one socket, fed from a TranscriptStore."""

import asyncio
import json
from collections.abc import Callable

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.api.identity import principal_ws
from app.api.shell import WS_LOCKED
from app.transcript.entries import ID_MAX
from app.transcript.store import PAGE, TranscriptStore

ws_router = APIRouter()

BACKLOG_MAX = 100  # frames waiting for one phone; past it, it gets the newest page instead


def _is_id(value: object) -> bool:
    """An id an entry could have; the answer repeats it, so it must also encode."""
    if not isinstance(value, str) or len(value) > ID_MAX:
        return False
    try:
        value.encode()
    except UnicodeEncodeError:
        return False
    return True


def _answer(store: TranscriptStore, key: str, text: str | None) -> dict | None:
    """The answer to a phone's frame: `{"older": id, "epoch": n}` or `{"step": id, "epoch": n}`.
    None for anything else, and for a list that is no longer the current one. `before` repeats the id
    asked about: the phone drops an answer that doesn't join on to its oldest entry."""
    try:
        asked = json.loads(text or "")
    except (ValueError, RecursionError):
        return None
    if not isinstance(asked, dict) or type(asked.get("epoch")) is not int or asked["epoch"] != store.epoch(key):
        return None
    if _is_id(asked.get("older")):
        return {"type": "older", "epoch": asked["epoch"], "before": asked["older"], **store.page(key, asked["older"])}
    if _is_id(asked.get("step")):
        return {"type": "step", "epoch": asked["epoch"], **store.step(key, asked["step"])}
    return None


def _news(store: TranscriptStore, key: str, queue: asyncio.Queue, frame: dict) -> dict:
    """`frame`, or the newest page in place of a long backlog or of a whole conversation sent again."""
    if queue.qsize() <= BACKLOG_MAX and not (frame["type"] == "put" and len(frame["entries"]) > PAGE):
        return frame
    while not queue.empty():  # the page below holds what these say
        queue.get_nowait()
    return store.head(key)


async def serve(ws: WebSocket, store: TranscriptStore, key: str, allowed: Callable[[], bool] | None = None,
                every_s: float = 5.0) -> None:
    """The whole phone side of one accepted socket, until it closes. `allowed` is asked before every
    send and at least every `every_s`; once it says no, the socket closes with 4423.

    This is the only sender. A phone that stops reading holds up the send, and the server's keepalive
    then closes the socket, as it does for the terminal."""
    queue = store.bus.subscribe(key)  # in the same step as the first frame, so nothing is lost or doubled
    frames = [store.head(key)]
    getter: asyncio.Task | None = None
    receiver: asyncio.Task | None = None
    try:
        while True:
            if allowed is not None and not allowed():
                await ws.close(code=WS_LOCKED)
                return
            if frames:
                await ws.send_json(frames.pop(0))
                continue
            getter = getter or asyncio.create_task(queue.get())
            receiver = receiver or asyncio.create_task(ws.receive())
            await asyncio.wait({getter, receiver}, timeout=None if allowed is None else every_s,
                               return_when=asyncio.FIRST_COMPLETED)
            asked = None
            if receiver.done():
                asked, receiver = receiver.result(), None
                if asked["type"] == "websocket.disconnect":
                    return
            if getter.done():
                frames.append(_news(store, key, queue, getter.result()))
                getter = None
            if asked is not None and (answer := _answer(store, key, asked.get("text"))) is not None:
                # An older page for a list that a new first page is about to replace would leave a gap.
                if not (answer["type"] == "older" and frames and frames[0]["type"] == "start"):
                    frames.append(answer)
    except WebSocketDisconnect:
        pass
    finally:
        store.bus.unsubscribe(key, queue)  # before any wait, which a cancel could cut short
        tasks = [t for t in (getter, receiver) if t is not None]
        for task in tasks:
            task.cancel()
        if tasks:  # not gather: cancelled here, it raises a child's cancel in place of the caller's own
            await asyncio.wait(tasks)
            for task in tasks:
                task.cancelled() or task.exception()  # looked at, so asyncio doesn't report it


@ws_router.websocket("/ws/operator/{slug}/transcript")
async def transcript(ws: WebSocket, slug: str) -> None:
    """An Operator's conversation, for whoever may watch its terminal (app/api/operator.py)."""
    await ws.accept()
    who = await principal_ws(ws)
    if who is None:  # refused, and already closed
        return
    if who.kind != "owner":
        await ws.close(code=4403)
        return
    await serve(ws, ws.app.state.transcripts, slug)
