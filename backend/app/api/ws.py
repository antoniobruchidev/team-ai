import asyncio

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.api.identity import principal_ws

router = APIRouter()


async def _answer_pings(ws: WebSocket, lock: asyncio.Lock) -> None:
    """Runs until the client disconnects."""
    while True:
        if await ws.receive_text() == "ping":
            async with lock:
                await ws.send_text("pong")


@router.websocket("/ws/runs/{run_id}")
async def run_events(ws: WebSocket, run_id: str, after: int = -1) -> None:
    await ws.accept()
    who = await principal_ws(ws)
    if who is None:
        await ws.close(code=4401)
        return
    if who.kind == "operator":
        try:
            run_slug = (await ws.app.state.run_store.get_run(run_id)).workflow_slug
        except KeyError:
            run_slug = None
        if run_slug != who.slug:
            await ws.close(code=4403)
            return
    manager = ws.app.state.run_manager
    # Subscribe before replaying so nothing emitted in between is lost; dedupe by seq.
    queue = manager.subscribe(run_id) if manager.is_live(run_id) else None
    lock = asyncio.Lock()
    receiver: asyncio.Task | None = None
    try:
        last = after
        for event in await manager.run_store.events(run_id, after):
            await ws.send_json(event.model_dump())
            last = event.seq
        if queue is not None:
            receiver = asyncio.create_task(_answer_pings(ws, lock))
            while True:
                getter = asyncio.create_task(queue.get())
                await asyncio.wait({getter, receiver}, return_when=asyncio.FIRST_COMPLETED)
                if not getter.done():  # client went away
                    getter.cancel()
                    return
                event = getter.result()
                if event is None:
                    break
                if event.seq > last:
                    async with lock:
                        await ws.send_json(event.model_dump())
                    last = event.seq
        async with lock:
            await ws.send_json({"type": "eof"})
        await ws.close()
    except WebSocketDisconnect:
        pass
    finally:
        if receiver is not None:
            receiver.cancel()
            await asyncio.gather(receiver, return_exceptions=True)
        if queue is not None:
            manager.unsubscribe(run_id, queue)


@router.websocket("/ws/workflows/{slug}")
async def workflow_events(ws: WebSocket, slug: str) -> None:
    await ws.accept()
    who = await principal_ws(ws)
    if who is None:
        await ws.close(code=4401)
        return
    if who.kind == "operator" and who.slug != slug:
        await ws.close(code=4403)
        return
    bus = ws.app.state.workflow_bus
    queue = bus.subscribe(slug)
    lock = asyncio.Lock()
    receiver = asyncio.create_task(_answer_pings(ws, lock))
    try:
        while True:
            getter = asyncio.create_task(queue.get())
            await asyncio.wait({getter, receiver}, return_when=asyncio.FIRST_COMPLETED)
            if not getter.done():  # client went away
                getter.cancel()
                return
            payload = getter.result()
            async with lock:
                await ws.send_json(payload)
            if payload.get("type") == "eof":
                await ws.close()
                return
    except WebSocketDisconnect:
        pass
    finally:
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)
        bus.unsubscribe(slug, queue)
