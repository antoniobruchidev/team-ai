from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.identity import Principal, principal, require_owner, require_same_slug
from app.github.service import EXPOSED, GitHubError, issue_text
from app.github.watch import poll_once
from app.nodes.builtin.operator import TICKET
from app.store.tickets import TicketError, TicketLimit, TicketNotFound, TicketStateError

router = APIRouter()


class TicketBody(BaseModel):
    title: str
    kind: str
    body: str
    run_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


class Revision(BaseModel):
    title: str
    body: str


class ReturnBody(BaseModel):
    notes: str


class SendBody(BaseModel):
    auth: Literal["subscription", "api"]
    revision: int


class DismissBody(BaseModel):
    reason: str


async def _review(action):
    """Run a store call, mapping its errors onto HTTP statuses."""
    try:
        return await action
    except TicketNotFound:
        raise HTTPException(404, "no such ticket")
    except TicketStateError as exc:
        raise HTTPException(409, str(exc))
    except TicketError as exc:
        raise HTTPException(422, str(exc))


@router.post("/workflows/{slug}/tickets", status_code=201)
async def file_ticket(
    slug: str, body: TicketBody, request: Request, p: Principal = Depends(require_same_slug()),
) -> dict:
    if p.kind != "operator":
        raise HTTPException(403, "operators file tickets")
    try:
        return await request.app.state.tickets.file(slug, body.title, body.kind, body.body, body.run_id)
    except TicketLimit as exc:
        raise HTTPException(409, str(exc))
    except TicketError as exc:
        raise HTTPException(422, str(exc))


@router.get("/tickets")
async def list_tickets(request: Request, p: Principal = Depends(principal)) -> list[dict]:
    return request.app.state.tickets.list(p.slug if p.kind == "operator" else None)


@router.post("/tickets/refresh")
async def refresh_tickets(request: Request, _: Principal = Depends(require_owner)) -> list[int]:
    changed = await poll_once(request.app.state.tickets, request.app.state.github)
    if changed:  # a pull request merged since startup may already be in the running checkout
        await request.app.state.check_live()
    return changed


@router.get("/tickets/{id}")
async def get_ticket(id: int, request: Request, p: Principal = Depends(principal)) -> dict:
    try:
        row = request.app.state.tickets.get(id)
    except TicketNotFound:
        raise HTTPException(404, "no such ticket")
    if p.kind == "operator" and p.slug != row["workflow"]:
        raise HTTPException(403, "operator token is bound to another workflow")
    return row


@router.put("/tickets/{id}")
async def edit_ticket(id: int, body: Revision, request: Request, _: Principal = Depends(require_owner)) -> dict:
    return await _review(request.app.state.tickets.edit(id, body.title, body.body))


@router.post("/tickets/{id}/return")
async def return_ticket(id: int, body: ReturnBody, request: Request, _: Principal = Depends(require_owner)) -> dict:
    row = await _review(request.app.state.tickets.send_back(id, body.notes))
    slug = row["workflow"]
    mode = (await request.app.state.run_store.get_workflow_settings(slug))["operator_mode"]
    value = {"id": id, "event": "returned", "notes": body.notes}
    await request.app.state.wake.enqueue(slug, "", TICKET, None, value, mode)
    return row


@router.post("/tickets/{id}/dismiss")
async def dismiss_ticket(id: int, body: DismissBody, request: Request, _: Principal = Depends(require_owner)) -> dict:
    return await _review(request.app.state.tickets.dismiss(id, body.reason))


@router.post("/workflows/{slug}/tickets/{id}/revise")
async def revise_ticket(
    slug: str, id: int, body: Revision, request: Request, p: Principal = Depends(require_same_slug()),
) -> dict:
    if p.kind != "operator":
        raise HTTPException(403, "operators revise tickets")
    return await _review(request.app.state.tickets.revise(slug, id, body.title, body.body))


@router.get("/tickets/{id}/outgoing")
async def outgoing(
    id: int, request: Request, auth: Literal["subscription", "api"] | None = None, _: Principal = Depends(require_owner),
) -> dict:
    """Exactly what Send would post, for the confirmation."""
    try:
        ticket = request.app.state.tickets.get(id)
    except TicketNotFound:
        raise HTTPException(404, "no such ticket")
    if ticket["status"] != "open":
        raise HTTPException(409, f"ticket {id} is {ticket['status']}, not open")
    auth = auth or (await request.app.state.github.status())["default_auth"]
    title, body = issue_text(ticket)
    return {"title": title, "body": body, "labels": [f"claude:{auth}"], "revision": ticket["revisions"][-1]["n"]}


@router.post("/tickets/{id}/send")
async def send_ticket(id: int, body: SendBody, request: Request, _: Principal = Depends(require_owner)) -> dict:
    github, tickets = request.app.state.github, request.app.state.tickets
    status = await github.status()
    if not status["configured"]:
        raise HTTPException(409, "GitHub is not set up")
    if status["exposed"]:
        raise HTTPException(409, EXPOSED)
    await _review(tickets.begin_send(id, body.revision))  # the lock: a second send finds `sending`, a stale revision is refused
    try:
        title, text = issue_text(tickets.get(id))
        url = await github.create_issue(title, text, [f"claude:{body.auth}"])
    except GitHubError as exc:
        await tickets.abort_send(id)
        raise HTTPException(502, {"error": "github_failed", "message": str(exc)})
    except BaseException:
        await tickets.abort_send(id)
        raise
    return await _review(tickets.finish_send(id, url, body.auth))
