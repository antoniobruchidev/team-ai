"""Group and ungroup: edits of a saved workflow that the canvas asks the backend to make."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.api.identity import Principal, principal, require_write
from app.api.workflows import save_edit
from app.engine.boxes import UnpackError, group, ungroup
from app.engine.graph import Workflow, validate

router = APIRouter()


class GroupRequest(BaseModel):
    nodes: list[str]
    title: str = ""


class UngroupRequest(BaseModel):
    node: str


async def _save(request: Request, stored: Workflow, wf: Workflow, p: Principal) -> Workflow:
    """Save as a PUT would: a workflow with error issues is refused."""
    wf, issues = validate(wf, request.app.state.registry)
    if any(i.level == "error" for i in issues):
        raise HTTPException(400, {"issues": [i.model_dump() for i in issues]})
    return await save_edit(request, stored, wf, p)


def _load(request: Request, slug: str) -> Workflow:
    try:
        return request.app.state.workflow_store.load(slug)
    except FileNotFoundError:
        raise HTTPException(404, "workflow not found")


@router.post("/workflows/{slug}/group", dependencies=[Depends(require_write())])
async def group_nodes(slug: str, body: GroupRequest, request: Request,
                      p: Principal = Depends(principal)) -> dict:
    stored = _load(request, slug)
    try:
        wf, box = group(stored, body.nodes, request.app.state.registry, title=body.title)
    except UnpackError as exc:
        raise HTTPException(400, str(exc))
    wf = await _save(request, stored, wf, p)
    return {"workflow": wf.model_dump(mode="json"), "box": box}


@router.post("/workflows/{slug}/ungroup", dependencies=[Depends(require_write())])
async def ungroup_node(slug: str, body: UngroupRequest, request: Request,
                       p: Principal = Depends(principal)) -> dict:
    stored = _load(request, slug)
    try:
        wf = ungroup(stored, body.node, request.app.state.registry)
    except UnpackError as exc:
        raise HTTPException(400, str(exc))
    wf = await _save(request, stored, wf, p)
    return {"workflow": wf.model_dump(mode="json")}
