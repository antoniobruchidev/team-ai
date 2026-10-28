from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.identity import Principal, principal, require_same_slug
from app.store.tickets import TicketError, TicketLimit, TicketNotFound

router = APIRouter()


class TicketBody(BaseModel):
    title: str
    kind: str
    body: str
    run_id: str | None = Field(default=None, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")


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


@router.get("/tickets/{id}")
async def get_ticket(id: int, request: Request, p: Principal = Depends(principal)) -> dict:
    try:
        row = request.app.state.tickets.get(id)
    except TicketNotFound:
        raise HTTPException(404, "no such ticket")
    if p.kind == "operator" and p.slug != row["workflow"]:
        raise HTTPException(403, "operator token is bound to another workflow")
    return row
