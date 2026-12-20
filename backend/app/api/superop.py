"""The super-operator's routes. The owner starts, stops and watches it; its own token opens only
`/api/super/agent/*` and its channel; a workflow's Operator may send it a message."""

import asyncio
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field, StrictBool, StringConstraints
from typing import Annotated

from app.aio import end_tasks
from app.api import shell as shell_api
from app.api.identity import Principal, from_this_machine, owner_ws, require_owner, require_same_slug, token_from
from app.api.handed import HandBody, store_file
from app.api.operator import ReplyRequest, ViewerSize, _client_to_pty
from app.api.shell import WS_LOCKED, HandoffBody, _of_slug, make_handoff
from app.api.transcript import serve
from app.api.runs import StartRequest, launch_run, read_run, runs_page
from app.api.voice import KeyRequest, TextRequest, check_text
from app.api.workflows import read_workflow
from app.operator.service import RESERVED_SLUG
from app.shell.lock import shell_allowed
from app.superop.incidents import NOTE_MAX, REASON_MAX, SUMMARY_MAX
from app.superop.reviews import BACK_IN, NO_SUPER
from app.superop.service import KEY, TEXT_MAX, NotIdle

log = logging.getLogger(__name__)

router = APIRouter()  # under /api, behind the usual principal
agent_router = APIRouter()  # the super-operator's own token; no Principal stands for it
ws_router = APIRouter()
_same_slug = require_same_slug()


class Message(BaseModel):
    text: str = Field(min_length=1, max_length=TEXT_MAX)


def _text(limit: int):
    """Stripped, then at least one character: a blank text is refused."""
    return Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=limit)]


class DogsBody(BaseModel):
    on: StrictBool  # only true or false: "yes", 1 or "true" is refused, never read as on


class NoteBody(BaseModel):
    text: _text(NOTE_MAX)
    fix: bool = False


class HandOverBody(BaseModel):
    reason: _text(REASON_MAX)
    summary: _text(SUMMARY_MAX)


NO_INCIDENT = "No incident is open on this workflow."


def _is_super(conn: Request | WebSocket) -> bool:
    return from_this_machine(conn) and conn.app.state.tokens.is_super(token_from(conn))


def require_super(request: Request) -> None:
    if not _is_super(request):
        raise HTTPException(401, "the super-operator's token is required")


# -- the owner ---------------------------------------------------------------

@router.get("/super")
async def status(request: Request, _: Principal = Depends(require_owner)) -> dict:
    return await _status(request)


async def _status(request: Request, out: dict | None = None) -> dict:
    """The super-operator's state, with how many workflows are handed to the owner and the
    dogs-out switch: whether it is on, while it cannot be turned on why, and whether a start is all it needs."""
    out = await request.app.state.superop.status() if out is None else out
    out["handed"] = await request.app.state.incidents.handed_count()
    reviews = request.app.state.reviews
    out["dogs"] = reviews.on
    out["dogs_blocked"] = blocked = reviews.can_turn_on()
    out["dogs_needs_start"] = blocked == NO_SUPER  # the only reason is that it is not running
    return out


@router.get("/super/incidents")
async def incidents(request: Request, _: Principal = Depends(require_owner)) -> list[dict]:
    return await request.app.state.incidents.list()


@router.post("/super/incidents/{id}/clear")
async def clear_incident(id: int, request: Request, _: Principal = Depends(require_owner)) -> list[dict]:
    if not await request.app.state.incidents.clear(id):
        raise HTTPException(404, "No live incident with that id.")
    return await request.app.state.incidents.list()


THIS_MACHINE = "The super-operator runs as your own user: start it and type in it from this machine only."


def _desk_or_unlocked(conn: Request | WebSocket, p: Principal, refresh: bool = True) -> bool:
    """A terminal as the owner's own user is a shell: this machine, or a remote owner device whose
    shell unlock holds while shell handoffs are on. The check is activity on the unlock, unless `refresh` is False."""
    if from_this_machine(conn):
        return True
    return conn.app.state.settings.shell_handoff and shell_allowed(
        conn, p, conn.app.state.shell_lock, refresh=refresh)


async def _watcher(ws: WebSocket, refresh: bool) -> Principal | None:
    """The owner, where they may watch its session: one check for its terminal and its conversation.
    None when refused, and the socket is already closed. `refresh`: opening it is activity on the unlock."""
    who = await owner_ws(ws)
    if who is None:
        return None
    if not _desk_or_unlocked(ws, who, refresh):
        await ws.close(code=WS_LOCKED if ws.app.state.settings.shell_handoff else 4403)
        return None
    return who


LOCKED_MESSAGE = "Unlock the shell on this device first, with the shell password."


def _refuse(request: Request, off_message: str) -> HTTPException:
    """With the shell on, a remote device is told to unlock (`error` first, as the shell routes'
    refusal; `message` for the web to show); with it off, the this-machine message."""
    if request.app.state.settings.shell_handoff:
        return HTTPException(403, {"error": "shell_locked", "message": LOCKED_MESSAGE})
    return HTTPException(403, off_message)


@router.post("/super/start")
async def start(request: Request, p: Principal = Depends(require_owner)) -> dict:
    if not _desk_or_unlocked(request, p):
        raise _refuse(request, THIS_MACHINE)
    try:
        out = await request.app.state.superop.start()
    except (RuntimeError, OSError) as exc:
        raise HTTPException(409, str(exc))
    await request.app.state.incidents.rearm()  # a new session hears again of every open incident
    return await _status(request, out)


@router.post("/super/stop")
async def stop(request: Request, _: Principal = Depends(require_owner)) -> dict:
    await request.app.state.superop.stop()
    return await _status(request)


@router.post("/super/text", status_code=204)
async def say(body: TextRequest, request: Request, p: Principal = Depends(require_owner)) -> Response:
    """Text the owner has read (a phone's transcript, possibly edited), typed into its terminal."""
    if not _desk_or_unlocked(request, p):
        raise _refuse(request, THIS_MACHINE)
    check_text(body.text)
    try:
        await request.app.state.superop.say(body.text)
    except RuntimeError:
        raise HTTPException(409, "the super-operator is not running") from None
    return Response(status_code=204)



@router.post("/super/key", status_code=204)
async def press(body: KeyRequest, request: Request, p: Principal = Depends(require_owner)) -> Response:
    """A choice of the menu on its screen (the phone's button), typed as that one key."""
    if not _desk_or_unlocked(request, p):
        raise _refuse(request, THIS_MACHINE)
    try:
        request.app.state.superop.key(b"\x1b" if body.key == "esc" else body.key.encode())
    except RuntimeError:
        raise HTTPException(409, "the super-operator is not running") from None
    return Response(status_code=204)


DOGS_HERE = "Let the dogs out from this machine only. You can bring them back in from any device."
REVIEWS_MAX = 100
# What the owner's list carries of a review: never the packet or the held page's text.
REVIEW_FIELDS = ("id", "kind", "ref", "slug", "state", "verdict", "reasons", "flags", "note", "model", "cost",
                 "created", "decided")


@router.post("/super/dogs")
async def dogs(body: DogsBody, request: Request, p: Principal = Depends(require_owner)) -> dict:
    """The dogs-out switch. On hands approvals to the reviewer: behind the same gate as starting the
    super-operator. Off is always allowed, from any device, and when already off."""
    reviews = request.app.state.reviews
    if body.on:
        if not _desk_or_unlocked(request, p):
            raise _refuse(request, DOGS_HERE)
        if (reason := reviews.can_turn_on()) is not None:
            raise HTTPException(409, reason)
        try:
            await reviews.turn_on()
        except ValueError as exc:  # it stopped between the check and the turn
            raise HTTPException(409, str(exc))
    else:
        await reviews.turn_off(BACK_IN)
    return await _status(request)


@router.get("/super/reviews")
async def reviews_list(request: Request, _: Principal = Depends(require_owner)) -> list[dict]:
    rows = await request.app.state.run_store.reviews_recent(REVIEWS_MAX)
    return [{k: r.get(k) for k in REVIEW_FIELDS} for r in rows]


@router.get("/super/operators")
async def operators(request: Request, _: Principal = Depends(require_owner)) -> list[dict]:
    return await request.app.state.superop.operators()


@router.get("/super/messages")
async def messages(request: Request, _: Principal = Depends(require_owner)) -> list[dict]:
    return await request.app.state.run_store.super_messages_recent()


# -- a workflow's Operator ---------------------------------------------------

@router.post("/workflows/{slug}/super/message", status_code=202)
async def tell(slug: str, body: Message, request: Request, p: Principal = Depends(_same_slug)) -> dict:
    if p.kind != "operator" or p.box is not None:
        raise HTTPException(403, "operator only")
    return await request.app.state.superop.tell(slug, body.text)


# -- the super-operator itself -----------------------------------------------

@agent_router.get("/api/super/agent/operators", dependencies=[Depends(require_super)])
async def agent_operators(request: Request) -> list[dict]:
    return await request.app.state.superop.operators()


@agent_router.get("/api/super/agent/messages", dependencies=[Depends(require_super)])
async def agent_messages(request: Request) -> list[dict]:
    return await request.app.state.run_store.super_messages_recent()


@agent_router.post("/api/super/agent/reply", status_code=204, dependencies=[Depends(require_super)])
async def agent_reply(body: ReplyRequest, request: Request) -> Response:
    """The final reply of a turn, from its Stop hook: only looked for in its conversation, never kept."""
    checker = request.app.state.superop.checker
    if checker is not None:
        checker.look_for(KEY, body.text)
    return Response(status_code=204)


@agent_router.get("/api/super/agent/workflows", dependencies=[Depends(require_super)])
async def agent_workflows(request: Request) -> dict:
    out = await request.app.state.superop.workflows_overview()
    incidents = request.app.state.incidents
    for entry in out["workflows"]:
        inc = await incidents.get(entry["slug"])
        entry["incident"] = None if inc is None else {k: inc[k] for k in ("id", "state", "attempts")}
    return out


@agent_router.get("/api/super/agent/workflows/{slug}", dependencies=[Depends(require_super)])
async def agent_workflow(slug: str, request: Request) -> dict:
    return read_workflow(request, slug)


@agent_router.get("/api/super/agent/workflows/{slug}/runs", dependencies=[Depends(require_super)])
async def agent_runs(slug: str, request: Request, before: float | None = None, before_id: str | None = None,
                     limit: int = Query(50, ge=1, le=200)) -> list[dict]:
    _known(request, slug)
    return await runs_page(request, slug, before, before_id, limit)


@agent_router.get("/api/super/agent/runs/{run_id}", dependencies=[Depends(require_super)])
async def agent_run(run_id: str, request: Request) -> dict:
    return await read_run(request, run_id)


@agent_router.get("/api/super/agent/workflows/{slug}/nodes/{node_id}/history", dependencies=[Depends(require_super)])
async def agent_node_history(slug: str, node_id: str, request: Request) -> list[dict]:
    _known(request, slug)
    return await request.app.state.run_store.node_history(slug, node_id)


@agent_router.post("/api/super/agent/workflows/{slug}/runs", status_code=201, dependencies=[Depends(require_super)])
async def agent_start_run(slug: str, request: Request) -> dict:
    """A run of any workflow, monitor ones too: the ordinary refusals (errors, a serving run) still hold."""
    if slug == KEY:  # a workflow file of that name from before the reservation: readable, never run
        raise HTTPException(409, RESERVED_SLUG)
    incidents = request.app.state.incidents
    if (refusal := await incidents.refusal(slug)) is not None:
        raise HTTPException(409, refusal)
    run = await launch_run(request, slug, StartRequest())
    incidents.started(run.id)
    await incidents.touched(slug)
    return run.model_dump()


def _known(request: Request, slug: str) -> None:
    try:
        request.app.state.superop._known(slug)
    except LookupError:
        raise HTTPException(404, "workflow not found")


@agent_router.get("/api/super/agent/workflows/{slug}/incident", dependencies=[Depends(require_super)])
async def agent_incident(slug: str, request: Request) -> dict | None:
    _known(request, slug)
    return await request.app.state.incidents.get(slug)


@agent_router.post("/api/super/agent/workflows/{slug}/incident/notes", status_code=201,
                   dependencies=[Depends(require_super)])
async def agent_incident_note(slug: str, body: NoteBody, request: Request) -> dict:
    _known(request, slug)
    try:
        return await request.app.state.incidents.note(slug, body.text, body.fix)
    except LookupError:
        raise HTTPException(409, NO_INCIDENT)


@agent_router.post("/api/super/agent/workflows/{slug}/incident/hand", dependencies=[Depends(require_super)])
async def agent_incident_hand(slug: str, body: HandOverBody, request: Request) -> dict:
    _known(request, slug)
    try:
        return await request.app.state.incidents.hand(slug, body.reason, body.summary)
    except LookupError:
        raise HTTPException(409, NO_INCIDENT)
    except ValueError:
        raise HTTPException(409, "Already handed to the owner.")


@agent_router.post("/api/super/agent/operators/{slug}/start", dependencies=[Depends(require_super)])
async def agent_start(slug: str, request: Request) -> dict:
    try:
        return await request.app.state.superop.start_operator(slug)
    except LookupError:
        raise HTTPException(404, "workflow not found")
    except Exception as exc:  # noqa: BLE001 - the Operator's own refusal, in its words
        raise HTTPException(409, str(exc))


@agent_router.post("/api/super/agent/operators/{slug}/stop", dependencies=[Depends(require_super)])
async def agent_stop(slug: str, request: Request) -> dict:
    try:
        return await request.app.state.superop.stop_operator(slug)
    except LookupError:
        raise HTTPException(404, "workflow not found")
    except NotIdle as exc:
        raise HTTPException(409, {"error": "not_idle", "state": exc.state, "message": str(exc)})


@agent_router.post("/api/super/agent/operators/{slug}/message", status_code=202,
                   dependencies=[Depends(require_super)])
async def agent_message(slug: str, body: Message, request: Request) -> dict:
    try:
        out = await request.app.state.superop.message_operator(slug, body.text)
    except LookupError:
        raise HTTPException(404, "workflow not found")
    await request.app.state.incidents.messaged(slug)
    return out


@agent_router.post("/api/super/agent/reviews/{id}", dependencies=[Depends(require_super)])
async def agent_review(id: int, request: Request) -> dict:
    """Have the reviewer judge one waiting request; TeamAI applies its verdict. No body is read:
    nothing the caller sends can be a verdict. Lasts as long as the reviewer; a caller that drops
    the connection does not stop the review."""
    try:
        out = await asyncio.shield(request.app.state.reviews.start(id))
    except LookupError:
        raise HTTPException(404, "review not found")
    except ValueError as exc:
        raise HTTPException(409, str(exc))
    if not isinstance(out, dict):
        return out
    # A flag's text quotes the request's own code: the super-operator gets where it is, not the line.
    flags = [{k: f.get(k) for k in ("rule", "where", "line")} for f in out.get("flags") or [] if isinstance(f, dict)]
    # `cost` is the figure Claude Code prints for any session, at API prices, whatever the login: the
    # reviewer runs on the owner's subscription and nothing is billed, so it is not reported as a cost.
    return {**{k: v for k, v in out.items() if k != "cost"}, "flags": flags}


@agent_router.post("/api/super/agent/files", status_code=201, dependencies=[Depends(require_super)])
async def agent_hand_file(body: HandBody, request: Request, response: Response) -> dict:
    return store_file(request, KEY, body, response)


@agent_router.post("/api/super/agent/shell", status_code=201, dependencies=[Depends(require_super)])
async def agent_hand_command(body: HandoffBody, request: Request) -> dict:
    return make_handoff(request, KEY, body)


@agent_router.get("/api/super/agent/shell/{id}", dependencies=[Depends(require_super)])
async def agent_command(id: str, request: Request) -> dict:
    return _of_slug(request, KEY, id)


# -- sockets -----------------------------------------------------------------

class _One:
    """The Operator terminal's pump reads `service.process(slug)`: the super-operator has one."""

    def __init__(self, service) -> None:
        self.service = service

    def process(self, slug: str):
        return self.service.process()


async def _drop_client_frames(ws: WebSocket) -> None:
    """A remote viewer's (the phone app's) keystrokes and resizes are read and dropped, until it disconnects."""
    while (await ws.receive())["type"] != "websocket.disconnect":
        pass


async def _unlocked_to_pty(ws: WebSocket, who: Principal, service, viewer: ViewerSize) -> None:
    """A remote browser's keystrokes and resizes, each only while its unlock holds. A keystroke is
    activity on the unlock, a resize is not; the first frame after it lapsed closes the socket."""
    while True:
        msg = await ws.receive()
        if msg["type"] == "websocket.disconnect":
            return
        if not shell_allowed(ws, who, ws.app.state.shell_lock, refresh=bool(msg.get("bytes"))):
            await ws.close(code=WS_LOCKED)
            return
        proc = service.process()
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


@ws_router.websocket("/ws/super/terminal")
async def terminal(ws: WebSocket) -> None:
    """This machine types into it. A remote owner device needs its shell unlocked: it types when it asks
    to (`type=1`, the web page) and only watches otherwise (the phone app, whose frames never reach the
    PTY). Either way the socket closes once the unlock lapses."""
    await ws.accept()
    who = await _watcher(ws, refresh=True)
    if who is None:
        return
    local = from_this_machine(ws)
    service = ws.app.state.superop
    queue = service.terminal_bus.subscribe(KEY)  # with the snapshot, so no chunk is lost or doubled
    backlog = service.scrollback()
    proc = service.process()
    viewer = ViewerSize(ws)
    if local:
        pump = _client_to_pty(ws, _One(service), KEY, viewer)
    elif ws.query_params.get("type") == "1":
        pump = _unlocked_to_pty(ws, who, service, viewer)
    else:
        pump = _drop_client_frames(ws)
    receiver = asyncio.create_task(pump)
    getter: asyncio.Task | None = None
    try:
        if proc is not None:
            await viewer.tell(proc.size)
        await ws.send_bytes(backlog)
        while True:
            if getter is None:
                getter = asyncio.create_task(queue.get())
            await asyncio.wait({getter, receiver}, timeout=None if local else shell_api.CHECK_S,
                               return_when=asyncio.FIRST_COMPLETED)
            if receiver.done():  # the client went away
                return
            # Watching is not activity: the check does not keep the unlock alive, and a lapsed one
            # ends the socket before anything more is sent.
            if not _desk_or_unlocked(ws, who, refresh=False):
                await ws.close(code=WS_LOCKED)
                return
            if getter.done():
                if (proc := service.process()) is not None:
                    await viewer.tell(proc.size)
                await ws.send_bytes(getter.result()["data"])
                getter = None
    except WebSocketDisconnect:
        pass
    finally:
        service.terminal_bus.unsubscribe(KEY, queue)
        await end_tasks(getter, receiver)


@ws_router.websocket("/ws/super/transcript")
async def transcript(ws: WebSocket) -> None:
    """Its conversation: no typing here, so the same reach as watching the terminal. This machine
    watches; a remote owner device only while its shell unlock holds. Neither opening this socket nor
    watching it is activity on the unlock, and a lapse closes it with 4423 before anything more is sent."""
    await ws.accept()
    who = await _watcher(ws, refresh=False)
    if who is None:
        return
    allowed = None if from_this_machine(ws) else lambda: _desk_or_unlocked(ws, who, refresh=False)
    await serve(ws, ws.app.state.super_transcript, KEY, allowed)


async def _acks(ws: WebSocket, store) -> None:
    while True:
        msg = await ws.receive()
        if msg["type"] == "websocket.disconnect":
            return
        try:
            frame = json.loads(msg.get("text") or "")
            if frame["type"] == "delivered":
                await store.super_message_delivered(int(frame["id"]))
        except (ValueError, KeyError, TypeError):
            continue


@ws_router.websocket("/ws/super/channel")
async def channel(ws: WebSocket) -> None:
    """The feed of the Operators' messages: the unread ones on connect, then each new one."""
    await ws.accept()
    if not _is_super(ws):
        await ws.close(code=4401)
        return
    service = ws.app.state.superop
    queue = service.inbox_bus.subscribe(KEY)  # before the backlog, so nothing is missed
    receiver = asyncio.create_task(_acks(ws, ws.app.state.run_store))
    session = service.channel_opened()
    try:
        sent = set()
        for frame in await service.backlog():
            sent.add(frame["id"])
            await ws.send_json(frame)
        while True:
            getter = asyncio.create_task(queue.get())
            await asyncio.wait({getter, receiver}, return_when=asyncio.FIRST_COMPLETED)
            if not getter.done():
                getter.cancel()
                return
            frame = getter.result()
            if frame["id"] not in sent:  # published while the backlog was read
                await ws.send_json(frame)
    except WebSocketDisconnect:
        pass
    finally:
        service.inbox_bus.unsubscribe(KEY, queue)
        service.channel_closed(session)
        await end_tasks(receiver)
