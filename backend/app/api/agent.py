"""The box agent's API: what a box token can reach, and only for its own box.

A box token is an operator principal with `box` set; `principal()` refuses it everywhere but
here. Every call reloads the workflow and the profile, so an agent the owner removed, or a
profile the owner narrowed, takes effect on the next call. An action (rerun a step, run the
box's tests, restart or stop one of its services) needs its entry in that profile."""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.agents.profiles import Profile
from app.api.boxes import box_view
from app.api.identity import Principal, _refuse_in_monitor, principal
from app.api.runs import StartRequest, _manager, _services, launch_run, list_runs
from app.engine.boxes import SEP, box_agents
from app.engine.graph import BoxAgent
from app.library.tester import TestError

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
async def me(request: Request, who=Depends(agent_of)) -> dict:
    """`actions` are those the agent may take now: none while the Operator is in monitor mode."""
    p, agent, profile = who
    monitor = (await request.app.state.run_store.get_workflow_settings(p.slug))["operator_mode"] == "monitor"
    return {"slug": p.slug, "box": p.box, "profile": profile.name,
            "actions": [] if monitor else profile.actions, "monitor": monitor}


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
    if services is None or not any(s["node_id"] == node for s in services.services(run_id)):
        # an empty log would read as "it printed nothing": say where a step's errors are instead
        raise HTTPException(404, f"{node} is not a running service of run {run_id}: "
                                 "a step's output and errors are in the run's events (get_run)")
    return {"logs": services.logs(run_id, node)}


# --- actions: none in monitor mode; each needs its entry in the profile as stored now

class RerunRequest(BaseModel):
    node: str


class StopRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


async def _allowed(request: Request, p: Principal, profile: Profile, action: str) -> None:
    """In monitor mode no action at all, refused as the Operator's writes are; then the profile."""
    await _refuse_in_monitor(request, p, p.slug)
    if action not in profile.actions:
        raise HTTPException(403, f"your profile does not allow {action}")


def _mine(p: Principal, node: str) -> None:
    if not in_box(p.box, node):
        raise HTTPException(403, f"node {node} is not in box {p.box}")


def _serving(request: Request, run_id: str, node: str):
    services = _services(request)
    if services is None or not services.serves(run_id, node):
        raise HTTPException(404, f"{node} is not a service of this run")
    return services


@router.post("/agent/runs/{run_id}/rerun", status_code=201)
async def rerun(run_id: str, body: RerunRequest, request: Request, who=Depends(agent_of)) -> dict:
    """Run one node of the box again on its inputs recorded in run_id, and nothing after it: a new
    run, as the canvas's Run this node starts it."""
    p, _, profile = who
    await _allowed(request, p, profile, "rerun_step")
    _mine(p, body.node)
    await _own_run(request, p, run_id)
    record = await launch_run(request, p.slug, StartRequest(
        from_node=body.node, parent_run_id=run_id, continue_downstream=False))
    return run_view(record.model_dump(), p.box)


@router.post("/agent/tests")
async def tests(request: Request, who=Depends(agent_of)) -> dict:
    """Run again each test of the box's published version that passed last time."""
    p, _, profile = who
    await _allowed(request, p, profile, "run_tests")
    view = box_view(_load(request, p.slug), p.box, request.app.state.registry)
    if not view["published"]:
        raise HTTPException(409, "this box is not published: it has no tests")
    lib = request.app.state.registry.get(view["type"]).library()
    try:
        return {"tests": await request.app.state.tester.rerun_passed(p.slug, lib["name"], lib["version"])}
    except TestError as exc:
        raise HTTPException(409, str(exc))


@router.get("/agent/tests/{id}")
async def get_test(id: int, request: Request, who=Depends(agent_of)) -> dict:
    """One test of the box's published version, as run_box_tests started it: how it ended."""
    p = who[0]
    try:
        row = await request.app.state.tester.get(id)
    except TestError:
        raise HTTPException(404, "no such test")
    if row["workflow_slug"] != p.slug:
        raise HTTPException(404, "no such test")
    view = box_view(_load(request, p.slug), p.box, request.app.state.registry)
    lib = request.app.state.registry.get(view["type"]).library() if view["published"] else None
    target = row["body"].get("target") if isinstance(row.get("body"), dict) else None
    if lib is None or not isinstance(target, dict) or target.get("library") != {
            "name": lib["name"], "version": lib["version"]}:
        raise HTTPException(403, f"test {id} is not a test of box {p.box}")
    return row


@router.post("/agent/runs/{run_id}/services/{node}/restart", status_code=202)
async def restart_service(run_id: str, node: str, request: Request, who=Depends(agent_of)) -> dict:
    """A new service in place of the running one, on the same ports; the run keeps serving."""
    p, _, profile = who
    await _allowed(request, p, profile, "restart_service")
    _mine(p, node)
    await _own_run(request, p, run_id)
    services = _serving(request, run_id, node)
    try:
        await services.restart(run_id, node)
    except KeyError:
        raise HTTPException(404, f"{node} is not a service of this run")
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    except Exception as exc:  # noqa: BLE001 - the relaunch failed: the node has failed with it
        raise HTTPException(409, f"the service could not restart: {exc}")
    return {}


@router.post("/agent/runs/{run_id}/services/{node}/stop", status_code=202)
async def stop_service(run_id: str, node: str, body: StopRequest, request: Request,
                       who=Depends(agent_of)) -> dict:
    p, _, profile = who
    await _allowed(request, p, profile, "stop_service")
    _mine(p, node)
    await _own_run(request, p, run_id)
    await _serving(request, run_id, node).stop(run_id, node, f"stopped by the {p.box} agent: {body.reason}")
    return {}
