from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.identity import Principal, principal, require_owner, require_write
from app.library.proposals import (
    BoxAgentProposal, CodeProposal, GroupProposal, LimitsProposal, MasterProposal, NodeProposal, ProfileProposal,
    ProposalDecided, ProposalError, ProposalNotFound, RegistryProposal, ServiceStopProposal, SitesProposal,
)

router = APIRouter()


class CodeBody(CodeProposal):
    kind: Literal["code"]


class NodeBody(NodeProposal):
    kind: Literal["node"]


class MasterBody(MasterProposal):
    kind: Literal["master"]


class LimitsBody(LimitsProposal):
    kind: Literal["limits"]


class RegistryBody(RegistryProposal):
    kind: Literal["registry"]


class SitesBody(SitesProposal):
    kind: Literal["sites"]


class GroupBody(GroupProposal):
    kind: Literal["group"]


class ServiceStopBody(ServiceStopProposal):
    kind: Literal["service_stop"]


class BoxAgentBody(BoxAgentProposal):
    kind: Literal["box_agent"]


class ProfileBody(ProfileProposal):
    kind: Literal["profile"]


class Approval(BaseModel):
    # A master proposal: the numbers the approving page showed (the row's `body.versions`).
    versions: dict | None = None


class Rejection(BaseModel):
    reason: str | None = None


@router.post("/workflows/{slug}/proposals", status_code=201)
async def submit(
    slug: str, body: Annotated[CodeBody | NodeBody | MasterBody | LimitsBody | RegistryBody | SitesBody | GroupBody
                          | ServiceStopBody | BoxAgentBody | ProfileBody,
                Field(discriminator="kind")],
    request: Request, p: Principal = Depends(require_write()),
) -> dict:
    try:
        return await request.app.state.proposals.submit(slug, body.kind, body.model_dump(mode="json", exclude={"kind"}))
    except ProposalError as exc:
        raise HTTPException(422, str(exc))


def _visible(p: Principal, row: dict) -> dict:
    if p.kind == "operator" and p.slug != row["workflow_slug"]:
        raise HTTPException(403, "operator token is bound to another workflow")
    return row


@router.get("/proposals")
async def list_proposals(request: Request, status: str | None = None, p: Principal = Depends(principal)) -> list[dict]:
    return await request.app.state.proposals.list(p.slug if p.kind == "operator" else None, status)


@router.get("/proposals/{id}")
async def get_proposal(id: int, request: Request, p: Principal = Depends(principal)) -> dict:
    try:
        return _visible(p, await request.app.state.proposals.get(id))
    except ProposalNotFound:
        raise HTTPException(404, "no such proposal")


async def _decide(request: Request, p: Principal, id: int, approved: bool, reason: str | None,
                  versions: dict | None = None) -> dict:
    try:
        return await request.app.state.proposals.decide(id, approved, reason, "canvas", versions=versions)
    except ProposalNotFound:
        raise HTTPException(404, "no such proposal")
    except ProposalDecided:
        raise HTTPException(409, "the proposal is already decided")


@router.post("/proposals/{id}/approve")
async def approve(
    id: int, request: Request, body: Approval | None = None, p: Principal = Depends(require_owner)
) -> dict:
    return await _decide(request, p, id, True, None, body.versions if body else None)


@router.post("/proposals/{id}/reject")
async def reject(
    id: int, request: Request, body: Rejection | None = None, p: Principal = Depends(require_owner)
) -> dict:
    return await _decide(request, p, id, False, body.reason if body else None)
