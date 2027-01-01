from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError

from app.api.identity import Principal, from_this_machine, principal, require_owner, require_write
from app.deployer.inputs import DeployRefused
from app.deployer.transport import TransportError
from app.deployer.proposals import AgentsChoice, DeployProposal, PushProposal, RemoveProposal, UpdateProposal
from app.library.proposals import (
    ApprovalRefused, BoxAgentProposal, CodeProposal, GroupProposal, LimitsProposal, MasterProposal, NodeProposal,
    ProfileProposal, ProposalDecided, ProposalError, ProposalNotFound, RegistryProposal, ServiceStopProposal,
    SitesProposal,
)
from app.shell.lock import shell_allowed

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


class DeployBody(DeployProposal):
    kind: Literal["deploy"]


class UpdateBody(UpdateProposal):
    kind: Literal["update"]


class SettingsPushBody(PushProposal):
    kind: Literal["settings_push"]


class RemoveBody(RemoveProposal):
    kind: Literal["remove"]


class Approval(BaseModel):
    # A master proposal: the numbers the approving page showed (the row's `body.versions`).
    versions: dict | None = None
    # A deploy, update or settings push: the keys the owner pasted (never stored) and the agents.
    keys: dict[str, str] | None = None
    agents: AgentsChoice | None = None


async def read_approval(request: Request) -> Approval:
    """By hand: FastAPI's own 422 echoes the request body, which holds the pasted keys."""
    raw = await request.body()
    if not raw.strip():
        return Approval()
    try:
        return Approval.model_validate_json(raw)
    except ValidationError as exc:
        where = sorted({".".join(str(p) for p in e["loc"][:1]) or "body" for e in exc.errors()})
        raise HTTPException(422, f"the approval is not valid: {', '.join(where)}") from None


class Rejection(BaseModel):
    reason: str | None = None


@router.post("/workflows/{slug}/proposals", status_code=201)
async def submit(
    slug: str, body: Annotated[CodeBody | NodeBody | MasterBody | LimitsBody | RegistryBody | SitesBody | GroupBody
                          | ServiceStopBody | BoxAgentBody | ProfileBody | DeployBody | UpdateBody
                          | SettingsPushBody | RemoveBody,
                Field(discriminator="kind")],
    request: Request, p: Principal = Depends(require_write()),
) -> dict:
    try:
        return await request.app.state.proposals.submit(
            slug, body.kind, body.model_dump(mode="json", exclude={"kind"}), operator=p.kind == "operator")
    except ProposalError as exc:
        raise HTTPException(422, str(exc))
    except DeployRefused as exc:
        raise HTTPException(422, {"problems": exc.problems}) from None
    except TransportError as exc:  # the owner's submit asks the server; it did not answer
        raise HTTPException(502, str(exc)) from None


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
                  approval: Approval | None = None) -> dict:
    approval = approval or Approval()
    try:
        return await request.app.state.proposals.decide(
            id, approved, reason, "canvas", versions=approval.versions, keys=approval.keys,
            agents=approval.agents.model_dump() if approval.agents else None)
    except ApprovalRefused as exc:
        raise HTTPException(exc.status, exc.detail) from None
    except ProposalNotFound:
        raise HTTPException(404, "no such proposal")
    except ProposalDecided:
        raise HTTPException(409, "the proposal is already decided")


# The phone app looks for "the shell password" in it (mobile/src/proposals.ts).
LOCKED_FOLDER = ("This gives the workflow access to a folder of the computer, {}. From another device that needs the shell "
                 "password: unlock the shell here first, then approve again.")
DESK_FOLDER = ("This gives the workflow access to a folder of the computer, {}. Approve it on the computer that TeamAI "
               "runs on.")


@router.post("/proposals/{id}/approve")
async def approve(id: int, request: Request, p: Principal = Depends(require_owner)) -> dict:
    state = request.app.state
    if not from_this_machine(request) and (new := await state.proposals.new_folders(id)):
        shell = state.settings.shell_handoff
        if not (shell and shell_allowed(request, p, state.shell_lock)):
            raise HTTPException(403, (LOCKED_FOLDER if shell else DESK_FOLDER).format(", ".join(new)))
    return await _decide(request, p, id, True, None, await read_approval(request))


@router.post("/proposals/{id}/reject")
async def reject(
    id: int, request: Request, body: Rejection | None = None, p: Principal = Depends(require_owner)
) -> dict:
    return await _decide(request, p, id, False, body.reason if body else None)
