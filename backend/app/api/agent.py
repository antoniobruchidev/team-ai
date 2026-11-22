"""The box agent's API: what a box token can reach, and only for its own box.

A box token is an operator principal with `box` set; `principal()` refuses it everywhere but
here. Every call reloads the workflow and the profile, so an agent the owner removed, or a
profile the owner narrowed, takes effect on the next call. An action (rerun a step, run the
box's tests, restart or stop one of its services) needs its entry in that profile."""

import json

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


# --- box tests: compact answers, an agent's context is what a big box's full records would fill

ACTUAL_MAX = 300  # characters of an expected or actual value in a failure
LOG_LINES = 20  # the last lines of a failed test's log
ERROR_MAX = 300


def _batches(request: Request) -> dict[tuple[str, str], dict]:
    """(slug, box) -> the latest run_box_tests batch: its test ids and how many did not start.
    In memory: a restart ends every running test anyway (as an error)."""
    state = request.app.state
    if not hasattr(state, "box_test_batches"):
        state.box_test_batches = {}
    return state.box_test_batches


def _short(value, limit: int = ACTUAL_MAX):
    """A value as it is when short; else its first characters and its length."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if len(text) <= limit:
        return value
    return f"{text[:limit]}… ({len(text)} characters)"


def _last_line(text: str | None) -> str:
    """The line that says what went wrong: a traceback's last, cut to ERROR_MAX."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return _short(lines[-1] if lines else "unknown error", ERROR_MAX)


@router.post("/agent/tests")
async def tests(request: Request, who=Depends(agent_of)) -> dict:
    """Run again each test of the box's published version that passed last time. Answers a count;
    test_summary, list_failures and get_test_failure read how the batch went."""
    p, _, profile = who
    await _allowed(request, p, profile, "run_tests")
    view = box_view(_load(request, p.slug), p.box, request.app.state.registry)
    if not view["published"]:
        raise HTTPException(409, "this box is not published: it has no tests")
    lib = request.app.state.registry.get(view["type"]).library()
    try:
        results = await request.app.state.tester.rerun_passed(p.slug, lib["name"], lib["version"])
    except TestError as exc:
        raise HTTPException(409, str(exc))
    ids = [r["id"] for r in results if "id" in r]
    refused = [r["error"] for r in results if "id" not in r]
    _batches(request)[(p.slug, p.box)] = {"ids": ids, "not_run": len(refused)}
    answer: dict = {"started": len(ids)}
    if refused:
        answer.update(not_run=len(refused), why=_short(refused[0], ERROR_MAX))
    return answer


async def _batch_rows(request: Request, p) -> tuple[list[dict], int]:
    batch = _batches(request).get((p.slug, p.box))
    if batch is None:
        raise HTTPException(404, "no box tests started since TeamAI started: run_box_tests first")
    rows = [await request.app.state.run_store.test_get(i) for i in batch["ids"]]
    return [r for r in rows if r is not None], batch["not_run"]


@router.get("/agent/tests/summary")
async def test_summary(request: Request, who=Depends(agent_of)) -> dict:
    """How the latest batch stands: passed, failed, error and running, then waiting (for the
    owner) and not_run (refused or rejected) when there are any."""
    rows, not_run = await _batch_rows(request, who[0])
    count = {s: sum(r["status"] == s for r in rows) for s in ("passed", "failed", "error", "running", "waiting")}
    not_run += sum(r["status"] == "rejected" for r in rows)
    out = {k: count[k] for k in ("passed", "failed", "error", "running")}
    if count["waiting"]:
        out["waiting"] = count["waiting"]
    if not_run:
        out["not_run"] = not_run
    return out


@router.get("/agent/tests/failures")
async def test_failures(request: Request, who=Depends(agent_of)) -> dict:
    """The latest batch's failed tests, by which outputs failed, and its errors, by their last line."""
    rows, _ = await _batch_rows(request, who[0])
    out = []
    for r in rows:
        if r["status"] == "failed":
            out.append({"id": r["id"], "failed": [c.get("output") for c in r.get("checks") or [] if not c.get("ok")]})
        elif r["status"] == "error":
            out.append({"id": r["id"], "error": _last_line(r.get("error"))})
    return {"failures": out}


@router.get("/agent/tests/{id}/failure")
async def test_failure(id: int, request: Request, who=Depends(agent_of)) -> dict:
    """One test of the box's published version: its failing checks (values cut to ACTUAL_MAX), its
    error, the last LOG_LINES of its log. Never the spec, the passing checks or the sites."""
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
    out: dict = {"id": id, "status": row["status"]}
    failing = [{"output": c.get("output"), "expected": _short(c.get("expected")), "actual": _short(c.get("actual")),
                **({"note": _short(c["note"])} if c.get("note") else {})}
               for c in row.get("checks") or [] if not c.get("ok")]
    if failing:
        out["checks"] = failing
    if row.get("error"):
        out["error"] = _short(row["error"], ERROR_MAX * 4)
    if row.get("log"):
        out["log"] = "\n".join(_short(ln, ACTUAL_MAX) for ln in row["log"].splitlines()[-LOG_LINES:])
    return out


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
