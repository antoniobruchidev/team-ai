"""The box agent's API: what a box token can reach, and only for its own box.

A box token is an operator principal with `box` set; `principal()` refuses it everywhere but
here. Every call reloads the workflow and the profile, so an agent the owner removed, or a
profile the owner narrowed, takes effect on the next call."""

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.agents.profiles import Profile
from app.api.boxes import box_view
from app.api.identity import Principal, principal
from app.api.runs import _manager, _services, list_runs
from app.engine.boxes import SEP, box_agents
from app.engine.graph import BoxAgent

router = APIRouter()

NO_AGENT = "this box has no agent now"


def in_box(box: str, node_id: str) -> bool:
    return node_id == box or node_id.startswith(box + SEP)


def _load(request: Request, slug: str):
    try:
        return request.app.state.workflow_store.load(slug)
    except (OSError, ValueError):
        raise HTTPException(403, NO_AGENT)  # no workflow, so no box and no agent


async def agent_of(request: Request, p: Principal = Depends(principal)) -> tuple[Principal, BoxAgent, Profile]:
    if p.box is None:
        raise HTTPException(403, "box agents only")
    agent = box_agents(_load(request, p.slug)).get(p.box)
    if agent is None:
        raise HTTPException(403, NO_AGENT)
    profile = await request.app.state.profiles.get(agent.profile)
    if profile is None:
        raise HTTPException(403, f"profile {agent.profile} does not exist")
    return p, agent, profile


RUN_FIELDS = ("id", "workflow_slug", "parent_run_id", "status", "started_at", "finished_at", "stop_reason", "kind")


def run_view(run: dict, box: str) -> dict:
    """A run record cut to what one box may see: an allow-list of the run's own fields, and `boxes`
    only for this box and those inside it. Left out: the snapshot (the whole workflow), the goal's
    result (it may quote any box's outputs), the cost and anything added later."""
    view = {k: run[k] for k in RUN_FIELDS if k in run}
    view["boxes"] = {k: v for k, v in (run.get("boxes") or {}).items() if in_box(box, k)}
    return view


async def _own_run(request: Request, p: Principal, run_id: str):
    try:
        record = await request.app.state.run_store.get_run(run_id)
    except KeyError:
        raise HTTPException(404, "run not found")
    if record.workflow_slug != p.slug:
        raise HTTPException(404, "run not found")  # a run of another workflow
    return record


@router.get("/agent/me")
async def me(who=Depends(agent_of)) -> dict:
    p, agent, profile = who
    return {"slug": p.slug, "box": p.box, "profile": profile.name, "actions": profile.actions}


@router.get("/agent/box")
async def box(request: Request, who=Depends(agent_of)) -> dict:
    p = who[0]
    return box_view(_load(request, p.slug), p.box, request.app.state.registry)


@router.get("/agent/runs")
async def runs(request: Request, before: float | None = None, before_id: str | None = None,
               limit: int = Query(50, ge=1, le=200), who=Depends(agent_of)) -> dict:
    p = who[0]
    rows = await list_runs(request, workflow=p.slug, before=before, before_id=before_id, limit=limit, p=p)
    return {"runs": [run_view(r, p.box) for r in rows]}


@router.get("/agent/runs/{run_id}")
async def run(run_id: str, request: Request, who=Depends(agent_of)) -> dict:
    """The run as GET /api/runs/{id} gives it, cut to the box: its nodes' events, the run's own
    `run_*` events, and its services; the record itself is `run_view`."""
    p = who[0]
    record = _manager(request).overlay(await _own_run(request, p, run_id))
    events = [e.model_dump() for e in await request.app.state.run_store.events(run_id)
              if (e.node_id is not None and in_box(p.box, e.node_id))
              or (e.node_id is None and e.type.startswith("run_"))]
    services = _services(request)
    return {"run": run_view(record.model_dump(), p.box), "events": events,
            "services": [s for s in services.services(run_id) if in_box(p.box, s["node_id"])]
            if services is not None else []}


@router.get("/agent/runs/{run_id}/services/{node}/logs")
async def service_logs(run_id: str, node: str, request: Request, who=Depends(agent_of)) -> dict:
    p = who[0]
    await _own_run(request, p, run_id)
    if not in_box(p.box, node):
        raise HTTPException(403, f"{node} is not in box {p.box}")
    services = _services(request)
    return {"logs": services.logs(run_id, node) if services is not None else ""}
