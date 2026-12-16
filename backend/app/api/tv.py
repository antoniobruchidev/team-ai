"""Casting the canvas to a TV: tokens that read one workflow and nothing else."""
from __future__ import annotations

import asyncio
import base64
import contextlib
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.api import handed, runs, storage
from app.engine.graph import Workflow
from app.api.thumbs import thumbnail
from app.api.identity import Principal, principal, require_owner
from app.superop.key import KEY
from app.tv import camera as cam_mod
from app.tv import feed
from app.tv.tokens import TooManyTokens

router = APIRouter()  # owner routes: mounted behind `principal`, outside /api/tv/ (the part a proxy may expose)
tv_router = APIRouter()  # TV-token routes: mounted WITHOUT `principal`, each guarded by tv_slug
ws_router = APIRouter()


def _tv_token(conn: Request | WebSocket) -> str | None:
    auth = conn.headers.get("authorization", "")
    scheme, _, value = auth.partition(" ")
    token = value.strip() if scheme.lower() == "bearer" and value.strip() else conn.query_params.get("tv")
    return token or None


def tv_slug(conn: Request | WebSocket) -> str | None:
    """The workflow a TV token names: Bearer header or `tv` query parameter only (never the owner
    cookie, never `token=`)."""
    return conn.app.state.tv_tokens.resolve(_tv_token(conn))


class IssueBody(BaseModel):
    slug: str


class RevokeBody(BaseModel):
    token: str


class CameraBody(BaseModel):
    action: Literal["focus", "open", "zoom_out", "back"]
    name: str | None = None


def _operator_of(p: Principal, slug: str) -> None:
    """Only the workflow's own Operator (not a box agent) steers the TV: not the owner, not another Operator."""
    if not (p.kind == "operator" and p.slug == slug and p.box is None):
        raise HTTPException(403, "only this workflow's Operator steers its TV")


@router.get("/workflows/{slug}/tv/casting")
async def tv_casting(slug: str, request: Request, p: Principal = Depends(principal)) -> dict:
    _operator_of(p, slug)
    return {"casting": request.app.state.tv_casts.casting(slug)}


@router.post("/workflows/{slug}/tv/camera")
async def tv_camera(slug: str, body: CameraBody, request: Request, p: Principal = Depends(principal)):
    _operator_of(p, slug)
    state = request.app.state
    casts = state.tv_casts
    if body.action in ("focus", "open") and not (body.name or "").strip():
        raise HTTPException(422, "name is required")
    if not casts.casting(slug):
        return JSONResponse({"error": "not_casting"}, status_code=409)
    try:
        wf = state.workflow_store.load(slug)
    except (FileNotFoundError, ValueError):
        raise HTTPException(404, "workflow not found")
    current = casts.camera(slug)
    try:
        if body.action == "focus":
            new = cam_mod.focus(wf, state.registry, body.name)
        elif body.action == "open":
            new = cam_mod.open_box(wf, state.registry, body.name)
        elif body.action == "zoom_out":
            new = cam_mod.zoom_out(current)
        else:
            new = cam_mod.back(current) or current
    except cam_mod.CameraError as exc:
        status = 409 if exc.code == "ambiguous" else 404
        extra = exc.detail if exc.code == "ambiguous" else {}
        return JSONResponse({"error": exc.code, **extra}, status_code=status)
    casts.set(slug, new)
    return {"camera": {"path": list(new.path), "focus": new.focus}, "changed": new != current}


@router.post("/cast/token")
def issue_token(body: IssueBody, request: Request, _: Principal = Depends(require_owner)) -> dict:
    if body.slug == KEY:  # super's files never reach a TV
        raise HTTPException(404, "workflow not found")
    try:
        request.app.state.workflow_store.load(body.slug)
    except (FileNotFoundError, ValueError):
        raise HTTPException(404, "workflow not found")
    token, left = request.app.state.tv_tokens.issue(body.slug)
    return {"token": token, "expires_in": left}


@router.delete("/cast/token", status_code=204)
def revoke_token(body: RevokeBody, request: Request, _: Principal = Depends(require_owner)) -> Response:
    request.app.state.tv_tokens.revoke(body.token)
    return Response(status_code=204)


def _slug(request: Request) -> str:
    slug = tv_slug(request)
    if slug is None:
        raise HTTPException(401, "not authorised")
    return slug


def _media_path(path: str) -> str:
    """Only the media files a Display shows (the feed's own rule): a TV never reads notes or secrets."""
    if not feed.media_path_ok(path):
        raise HTTPException(404, "file not found")
    return path


@tv_router.post("/tv/token/renew")
def tv_renew_token(request: Request) -> dict:
    """A direct-mode TV renews its own token, so it keeps going while the phone sleeps. Only a TV token
    renews (never the owner's or an Operator's), and only within its chain's limit from the phone's last
    issue (tokens.CHAIN_MAX_S); 429 while the chain holds tokens.LIVE_PER_CHAIN unexpired tokens. Under /api/tv/ on purpose: the TV calls it through the proxy."""
    try:
        renewed = request.app.state.tv_tokens.renew(_tv_token(request))
    except TooManyTokens:  # renewing in a loop: try again once one has expired
        raise HTTPException(429, "too many live tokens") from None
    if renewed is None:
        raise HTTPException(401, "not authorised")
    token, left = renewed
    return {"token": token, "expires_in": left}


@tv_router.get("/tv/storage/{node_id}/files/{path:path}")
async def tv_download(node_id: str, path: str, request: Request):
    slug = _slug(request)
    return await storage.download(slug, node_id, _media_path(path), request)


@tv_router.get("/tv/storage/{node_id}/thumbs/{path:path}")
async def tv_thumb(node_id: str, path: str, request: Request):
    slug = _slug(request)
    return await storage.thumb(slug, node_id, _media_path(path), request)


@tv_router.get("/tv/files/{file_id}")
async def tv_file(file_id: str, request: Request):
    return await handed.get_file(_slug(request), file_id, request)


@tv_router.get("/tv/nodes/{node_id}/last-run")
async def tv_node_last_run(node_id: str, request: Request) -> dict | None:
    """The node's latest finished execution in the token's workflow, as a Display window shows it."""
    return await runs.node_last_run(_slug(request), node_id, request)


@tv_router.get("/tv/runs/{run_id}/blobs/{blob_id}")
async def tv_blob(run_id: str, blob_id: str, request: Request) -> dict:
    slug = _slug(request)
    try:
        run = await request.app.state.run_store.get_run(run_id)
    except KeyError:
        raise HTTPException(404, "run not found")
    if run.workflow_slug != slug:
        raise HTTPException(404, "run not found")
    return await runs.get_blob(run_id, blob_id, request)


# --- the feed ---------------------------------------------------------------------------------

def _node_types(workflow: dict) -> dict[str, str]:
    return {n["id"]: n["type"] for n in workflow.get("nodes") or () if "id" in n and "type" in n}


class _Gone(Exception):
    pass


async def _drain(ws: WebSocket) -> None:
    """Runs until the TV goes away; whatever it sends is ignored (a TV only reads)."""
    while (await ws.receive())["type"] != "websocket.disconnect":
        pass


def _load(state, slug: str) -> dict:
    try:
        return state.workflow_store.load(slug).model_dump(mode="json")
    except (FileNotFoundError, ValueError):
        raise _Gone from None


async def _current_run(manager, slug: str):
    """The workflow's live run, else its newest."""
    recent = await manager.run_store.list_runs(slug, limit=20)
    return next((r for r in recent if manager.is_live(r.id)), recent[0] if recent else None)


async def _newer_live_run(manager, slug: str, current: str | None):
    """A live run to move to, as a desktop tab's follow does: never off a live one."""
    if slug not in manager.live_by_slug() or (current is not None and manager.is_live(current)):
        return None
    newest = await manager.run_store.list_runs(slug, limit=1)
    if newest and newest[0].id != current and manager.is_live(newest[0].id):
        return newest[0]
    return None


class _Run:
    """The run the TV shows: subscribed before its replay (if live), deduped by seq."""

    def __init__(self, manager) -> None:
        self.manager = manager
        self.id: str | None = None
        self.queue: asyncio.Queue | None = None
        self.last = -1

    async def attach(self, record) -> list[dict]:
        self.detach()
        self.id = record.id
        self.queue = self.manager.subscribe(record.id) if self.manager.is_live(record.id) else None
        events = await self.manager.run_store.events(record.id)
        self.last = events[-1].seq if events else -1
        return feed.tv_events(events)

    def detach(self) -> None:
        if self.queue is not None and self.id is not None:
            self.manager.unsubscribe(self.id, self.queue)
        self.queue = None


class _Media:
    """Inline previews for the cast relay, each key sent once per connection, always before the
    message that refers to it. Paths resolve exactly as the owner's thumb route does."""

    def __init__(self, conn: WebSocket, slug: str, send, node_types: dict[str, str]) -> None:
        # storage's helpers only read `.app.state`, which a WebSocket has as a Request does
        self.conn, self.state, self.slug, self.send, self.node_types = conn, conn.app.state, slug, send, node_types
        self.sent: set[str] = set()

    async def events(self, events: list[dict]) -> None:
        for event in events:
            for storage_id, path in feed.event_refs(self.node_types, event):
                await self.storage(storage_id, path)

    async def storage(self, node_id: str, path: str) -> None:
        key = f"storage:{node_id}:{path}"
        if key in self.sent:
            return
        self.sent.add(key)  # a refused or failed file is not retried on every event
        try:
            wf, node, cfg = storage._find(self.conn, self.slug, node_id)
            root = storage._readable_root(self.conn, wf, node, cfg, self.slug, node_id)
            file = storage._inside_file(root, path)
            made = await thumbnail(file, storage.kind_of(file.name), f"{self.slug}\0{node_id}\0{file.relative_to(root)}",
                                   self.state.settings.data_dir / "cache" / "thumbs")
            data = await asyncio.to_thread(made.read_bytes)
        except (HTTPException, OSError):
            return
        await self.send("media", key=key, mime="image/jpeg", data=base64.b64encode(data).decode())

    async def handed(self, file: dict) -> None:
        key = f"file:{file.get('id')}"
        if key in self.sent or not isinstance(file.get("id"), str):
            return
        self.sent.add(key)
        store = self.state.handed
        try:
            entry, data = await asyncio.to_thread(store.content, self.slug, file["id"])
            if entry["kind"] == "image":
                made = await thumbnail(store.root / self.slug / file["id"], "image", f"{self.slug}\0handed\0{file['id']}",
                                       self.state.settings.data_dir / "cache" / "thumbs")
                mime, data = "image/jpeg", await asyncio.to_thread(made.read_bytes)
            elif len(data) <= feed.INLINE_TEXT_MAX:
                mime = handed.TYPES[entry["kind"]]
            else:
                return  # too big to inline: the TV shows the name only
        except (KeyError, OSError):
            return
        await self.send("media", key=key, mime=mime, data=base64.b64encode(data).decode())


@ws_router.websocket("/ws/tv")
async def tv_feed(ws: WebSocket, media: str = "url") -> None:
    """`media` is `url` (the TV fetches media itself) or `inline` (small previews ride the feed);
    any other value is treated as `url`."""
    inline = media == "inline"
    await ws.accept()
    state = ws.app.state
    tokens, bus, manager = state.tv_tokens, state.workflow_bus, state.run_manager
    token = _tv_token(ws)
    slug = tokens.resolve(token)
    if slug is None:
        await ws.close(code=4401)
        return
    loop = asyncio.get_running_loop()
    revoked = asyncio.Event()

    def on_revoke(gone: str) -> None:  # called on the revoking thread: the token route runs in the threadpool
        if gone == token:
            loop.call_soon_threadsafe(revoked.set)

    tokens.on_revoke(on_revoke)
    bus_q = bus.subscribe(slug)  # before the snapshot, so nothing saved in between is lost
    run = _Run(manager)
    casts = state.tv_casts
    cam_q = casts.open(slug)
    receiver = revoked_t = bus_t = run_t = cam_t = None
    wf_obj: Workflow | None = None

    async def send(type_: str, **fields) -> None:
        await ws.send_json(jsonable_encoder(feed.msg(type_, **fields)))

    try:
        if tokens.resolve(token) is None:  # revoked between the first check and on_revoke
            await ws.close(code=4401)
            return
        await send("hello", slug=slug)
        workflow = _load(state, slug)
        wf_obj = Workflow.model_validate(workflow)
        node_types = _node_types(workflow)
        previews = _Media(ws, slug, send, node_types) if inline else None
        record = await _current_run(manager, slug)
        events = await run.attach(record) if record is not None else []
        if previews is not None:
            await previews.events(events)
        await send("snapshot", workflow=workflow,
                   registry=state.registry.export(getattr(state, "service_catalog", None)),
                   ports=feed.ports_for_workflow(state.registry, workflow),
                   run=record.model_dump(mode="json") if record is not None else None, events=events)

        await ws.send_json(jsonable_encoder(cam_mod.message(
            cam_mod.reconcile(casts.camera(slug), wf_obj, state.registry), wf_obj, state.registry)))
        receiver = asyncio.create_task(_drain(ws))
        cam_t = asyncio.create_task(cam_q.get())
        revoked_t = asyncio.create_task(revoked.wait())
        bus_t = asyncio.create_task(bus_q.get())
        run_t = asyncio.create_task(run.queue.get()) if run.queue is not None else None
        next_follow = loop.time() + feed.FOLLOW_EVERY_S
        next_keepalive = loop.time() + feed.KEEPALIVE_S
        while True:
            waiting = {receiver, revoked_t, bus_t, cam_t} | ({run_t} if run_t is not None else set())
            timeout = max(0.0, min(next_follow, next_keepalive) - loop.time())
            done, _ = await asyncio.wait(waiting, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            if receiver in done:
                return
            if revoked_t in done:
                if not state.workflow_store._exists(slug):  # revoked because it was deleted or renamed
                    raise _Gone
                await ws.close(code=4401)
                return
            if bus_t in done:
                payload = bus_t.result()
                if payload.get("type") == "eof":  # TeamAI is stopping
                    await ws.close(code=1001)
                    return
                message = feed.tv_message(payload)
                refresh = False  # an edit while a box is open: send its inside again after the message
                if message is not None and message["type"] == "workflow_changed":
                    if message["workflow"].get("slug", slug) != slug:
                        raise _Gone
                    node_types.clear()
                    node_types.update(_node_types(message["workflow"]))
                    message["ports"] = feed.ports_for_workflow(state.registry, message["workflow"])
                    wf_obj = Workflow.model_validate(message["workflow"])
                    before = casts.camera(slug)
                    after = cam_mod.reconcile(before, wf_obj, state.registry)
                    casts.set(slug, after)
                    # A changed camera reaches this socket through cam_q; an unchanged one is sent here, so the
                    # TV draws the open box's edited inside (it draws boxes only from camera messages).
                    refresh = after == before and bool(after.path)
                if message is not None and previews is not None and message["type"] == "file_handed":
                    await previews.handed(message["file"])
                if message is not None:
                    await ws.send_json(jsonable_encoder(message))
                if refresh:
                    await ws.send_json(jsonable_encoder(cam_mod.message(
                        cam_mod.reconcile(casts.camera(slug), wf_obj, state.registry), wf_obj, state.registry)))
                bus_t = asyncio.create_task(bus_q.get())
            if cam_t in done:
                cam = cam_t.result()
                cam_t = asyncio.create_task(cam_q.get())
                await ws.send_json(jsonable_encoder(cam_mod.message(
                    cam_mod.reconcile(cam, wf_obj, state.registry), wf_obj, state.registry)))
            if run_t is not None and run_t in done:
                event = run_t.result()
                if event is None:  # the run ended
                    run.detach()
                    run_t = None
                else:
                    if event.seq > run.last:
                        run.last = event.seq
                        shown = feed.tv_event(event)
                        if shown is not None:
                            if previews is not None:
                                await previews.events([shown])
                            await send("run_event", run_id=run.id, event=shown)
                    run_t = asyncio.create_task(run.queue.get())
            now = loop.time()
            if now >= next_follow:
                next_follow = now + feed.FOLLOW_EVERY_S
                if tokens.resolve(token) is None:  # expired while open
                    await ws.close(code=4401)
                    return
                if not state.workflow_store._exists(slug):  # deleted, or renamed to another slug
                    raise _Gone
                newer = await _newer_live_run(manager, slug, run.id)
                if newer is not None:
                    if run_t is not None:
                        run_t.cancel()
                    events = await run.attach(newer)
                    if previews is not None:
                        await previews.events(events)
                    run_t = asyncio.create_task(run.queue.get()) if run.queue is not None else None
                    await send("run_attached", run=newer.model_dump(mode="json"), events=events)
            if now >= next_keepalive:
                next_keepalive = now + feed.KEEPALIVE_S
                await send("keepalive")
    except _Gone:
        with contextlib.suppress(WebSocketDisconnect, RuntimeError):
            await send("gone")
            await ws.close(code=4404)
    except WebSocketDisconnect:
        pass
    finally:
        try:
            tasks = [t for t in (receiver, revoked_t, bus_t, run_t, cam_t) if t is not None]
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        finally:  # runs even when this task is cancelled while waiting above
            run.detach()
            bus.unsubscribe(slug, bus_q)
            casts.close(slug, cam_q)
            tokens.off_revoke(on_revoke)
