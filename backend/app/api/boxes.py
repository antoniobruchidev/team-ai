"""Group and ungroup: edits of a saved workflow that the canvas asks the backend to make."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.api.identity import Principal, principal, require_same_slug, require_write
from app.api.workflows import save_edit
from app.engine.boxes import GROUP_TYPE, SEP, UnpackError, graph_of, group, optional_inputs, ungroup
from app.engine.graph import Workflow, validate
from app.library.registry_index import with_profile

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


@router.get("/workflows/{slug}/box/{node}", dependencies=[Depends(require_same_slug())])
async def get_box(slug: str, node: str, request: Request) -> dict:
    return box_view(_load(request, slug), node, request.app.state.registry)


def box_view(wf: Workflow, node: str, registry) -> dict:
    """A box's inner graph: a group's own, or the graph a master node's version pins. `node` may be
    a dotted path (`outer.inner`) to a box nested in another; each step is looked up in the graph
    of the box before it."""
    nodes = wf.nodes
    found, graph = None, None
    steps = node.split(SEP)
    for depth, step in enumerate(steps):
        found = next((n for n in nodes if n.id == step), None)
        if found is None:
            raise HTTPException(404, "node not found")
        graph = graph_of(found, registry)
        if graph is None:
            raise HTTPException(400, f"{SEP.join(steps[:depth + 1])} is not a box")
        nodes = graph.nodes
    registry_name = None
    if found.type != GROUP_TYPE:
        registry_name = registry.get(found.type).library().get("registry_name")
        if registry_name:
            registry_name = with_profile(registry_name, found.agent.profile if found.agent else None)
    return {"node": node, "type": found.type, "title": found.title,
            "published": found.type != GROUP_TYPE, "registry_name": registry_name,
            "agent": found.agent.model_dump() if found.agent else None,
            "optional": sorted(optional_inputs(graph, registry)),
            "graph": graph.model_dump(mode="json")}
