import json
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from app.api.identity import (
    Principal,
    principal,
    require_same_slug,
    require_owner,
    require_same_slug_for_run,
    require_write,
    require_write_for_run,
)
from app.engine.graph import validate
from app.engine.paid import refusal_text, unpriced
from app.engine.runner import RunNotLive

router = APIRouter()


class StartRequest(BaseModel):
    step: bool = False
    from_node: str | None = None
    continue_downstream: bool = True
    parent_run_id: str | None = None


class InputRequest(BaseModel):
    node_id: str
    value: Any = None
    iteration: int | None = None  # the wait's iteration: a stale answer to an earlier wait is refused


class RelayRequest(BaseModel):
    node_id: str
    message_id: int


class DecisionRequest(BaseModel):
    approve: bool
    reason: str | None = None


class StopRequest(BaseModel):
    reason: str | None = None


class BudgetAnswer(BaseModel):
    keep: bool


class EmitRequest(BaseModel):
    port: str
    value: Any = None
    iteration: int | None = None  # the wake being answered; the oldest open one when absent


class DoneRequest(BaseModel):
    iteration: int | None = None


def _manager(request: Request):
    return request.app.state.run_manager


@router.post("/workflows/{slug}/runs", status_code=201, dependencies=[Depends(require_write())])
async def start_run(slug: str, body: StartRequest, request: Request) -> dict:
    return (await launch_run(request, slug, body)).model_dump()


async def launch_run(request: Request, slug: str, body: StartRequest, types: dict | None = None):
    """Start a run of the stored workflow as POST /workflows/{slug}/runs does, refusals included; the
    new run's record. types: node types this run alone sees (a webhook's given body)."""
    try:
        wf = request.app.state.workflow_store.load(slug)
    except FileNotFoundError:
        raise HTTPException(404, "workflow not found")
    wf, issues = validate(wf, request.app.state.registry, for_run=True)
    if any(i.level == "error" for i in issues):
        raise HTTPException(400, {"issues": [i.model_dump() for i in issues]})
    if body.parent_run_id is not None:
        try:
            parent = await request.app.state.run_store.get_run(body.parent_run_id)
        except KeyError:
            raise HTTPException(404, "parent run not found")
        if parent.workflow_slug != slug:
            raise HTTPException(404, "parent run not found")  # a run of another workflow
    await refuse_unpriced(request, slug, wf)
    services = _services(request)  # a run holding a service refuses, waiting, paused or serving
    if services is not None and any(services.has_services(live.run_id) for live in _manager(request).live_runs(slug)):
        raise HTTPException(409, "a run of this workflow is serving: stop it first")
    try:
        return await _manager(request).start(wf, **body.model_dump(), types=types)
    except ValueError as exc:
        raise HTTPException(400, str(exc))


async def refuse_unpriced(request: Request, slug: str, wf) -> None:
    """409 when the workflow has a budget and something it uses that can cost money has no price:
    the budget could not see that spending."""
    state = request.app.state
    if (await state.run_store.get_workflow_settings(slug))["budget_usd"] is None:
        return
    items = unpriced(wf, state.registry, state.catalog, state.service_catalog)
    if items:
        raise HTTPException(409, refusal_text(items))


@router.get("/runs")
async def list_runs(
    request: Request, workflow: str | None = None, before: float | None = None, before_id: str | None = None,
    limit: int = Query(50, ge=1, le=200), p: Principal = Depends(principal),
) -> list[dict]:
    """Runs newest first, a page at a time: `before` is the oldest started_at already shown, `before_id` its run id (runs can share a start time)."""
    if p.kind == "operator":
        if workflow not in (None, p.slug):
            raise HTTPException(403, "operator token is bound to another workflow")
        workflow = p.slug
    return await runs_page(request, workflow, before, before_id, limit)


async def runs_page(request: Request, workflow: str | None, before: float | None, before_id: str | None,
                    limit: int) -> list[dict]:
    records = await request.app.state.run_store.list_runs(workflow, before=before, before_id=before_id, limit=limit)
    # the snapshot is the heavy part of a run; GET /runs/{id} carries it for the one run that needs it
    pending = await request.app.state.run_store.runs_cost_pending([r.id for r in records])
    return [{**_manager(request).overlay(r).model_dump(exclude={"workflow_snapshot"}), "cost_pending": r.id in pending}
            for r in records]


@router.get("/runs/{run_id}", dependencies=[Depends(require_same_slug_for_run())])
async def get_run(run_id: str, request: Request) -> dict:
    return await read_run(request, run_id)


async def read_run(request: Request, run_id: str) -> dict:
    try:
        record = _manager(request).overlay(await request.app.state.run_store.get_run(run_id))
    except KeyError:
        raise HTTPException(404, "run not found")
    events = await request.app.state.run_store.events(run_id)
    run_limits = getattr(request.app.state, "run_limits", None)
    return {"run": record.model_dump(), "events": [e.model_dump() for e in events],
            "budget_ping": run_limits.open_ping(run_id) if run_limits is not None else None,
            "services": _services(request).services(run_id) if _services(request) is not None else []}


def _services(request: Request):
    return _manager(request).service_manager


async def _control(request: Request, action: str, run_id: str, *args, **kwargs) -> None:
    try:
        await getattr(_manager(request), action)(run_id, *args, **kwargs)
    except RunNotLive:
        raise HTTPException(404, "run is not live")


@router.post("/runs/{run_id}/stop", status_code=202, dependencies=[Depends(require_write_for_run())])
async def stop_run(
    run_id: str, request: Request, body: StopRequest | None = Body(None), p: Principal = Depends(principal)
) -> dict:
    """Stopped by the owner or by the Operator's stop_run tool; the reason says which."""
    if p.kind == "operator":
        given = body.reason.strip() if body is not None and body.reason else ""
        reason = f"stopped by the Operator: {given}" if given else "stopped by the Operator"
    else:
        reason = "stopped by you"
    await _control(request, "stop", run_id, reason)
    return {}


@router.post("/runs/{run_id}/services/{node_id}/stop", status_code=202,
             dependencies=[Depends(require_write_for_run())])
async def stop_service(run_id: str, node_id: str, request: Request, p: Principal = Depends(principal)) -> dict:
    """Stop one service of a live run (the canvas's Stop service); the last one stopped ends the run."""
    services = _services(request)
    if services is None or not services.serves(run_id, node_id):
        raise HTTPException(404, f"{node_id} is not a service of this run")
    await services.stop(run_id, node_id, "stopped by the Operator" if p.kind == "operator" else "stopped by you")
    return {}


@router.post("/runs/{run_id}/budget/{ping_id}", dependencies=[Depends(require_owner)])
async def answer_budget(run_id: str, ping_id: int, body: BudgetAnswer, request: Request) -> dict:
    """Keep running or Stop run, answered on the dashboard."""
    row = await request.app.state.run_store.budget_ping_get(ping_id)
    if row is None or row["run_id"] != run_id or not await request.app.state.run_limits.answer(
            ping_id, body.keep, "canvas"):
        raise HTTPException(409, "this ping is no longer open")
    return {"status": "kept" if body.keep else "stopped"}


@router.post("/runs/{run_id}/step", status_code=202, dependencies=[Depends(require_write_for_run())])
async def step_run(run_id: str, request: Request) -> dict:
    await _control(request, "step", run_id)
    return {}


@router.post("/runs/{run_id}/input", status_code=202, dependencies=[Depends(require_write_for_run())])
async def provide_input(
    run_id: str, body: InputRequest, request: Request, p: Principal = Depends(principal)
) -> dict:
    await _answer(
        request, run_id, body.node_id, body.value, iteration=body.iteration,
        by="operator" if p.kind == "operator" else "owner",
    )
    return {}


async def _answer(
    request: Request, run_id: str, node_id: str, value: Any, *, iteration: int | None = None, **provenance
) -> None:
    try:  # a Picker's wait lists the choices shown: only one of those may answer it
        schema = _manager(request).waiting_schema(run_id, node_id)
    except (RunNotLive, KeyError):
        schema = None  # the answer below reports a missing run or wait
    if schema and "x-choices" in schema and value not in schema.get("enum", []):
        raise HTTPException(422, "not one of the choices shown")
    try:
        await _control(request, "provide_input", run_id, node_id, value, iteration=iteration, **provenance)
    except KeyError:
        raise HTTPException(409, f"node {node_id} is not waiting for input")


@router.post("/runs/{run_id}/approvals/{approval_id}", status_code=202, dependencies=[Depends(require_owner)])
async def decide_write(run_id: str, approval_id: int, body: DecisionRequest, request: Request) -> dict:
    """The owner approves or rejects a pending write of a live run."""
    try:
        await _control(request, "decide_write", run_id, approval_id, body.approve, body.reason, "canvas")
    except KeyError:
        raise HTTPException(409, f"approval {approval_id} is not pending")
    return {}


_INPUT_TYPES = {"boolean": "boolean", "object": "json"}  # a Human input's schema type -> its input_type
_TRUE = {"yes", "true"}
_FALSE = {"no", "false"}


def _convert(text: str, input_type: str) -> Any:
    """An owner's message as an answer of the Human input's type; ValueError when it is not one."""
    if input_type == "boolean":
        word = text.strip().lower()
        if word in _TRUE:
            return True
        if word in _FALSE:
            return False
        raise ValueError(input_type)
    if input_type == "json":
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            raise ValueError(input_type)
    return text


@router.post("/runs/{run_id}/relay", status_code=202, dependencies=[Depends(require_same_slug_for_run())])
async def relay(run_id: str, body: RelayRequest, request: Request) -> dict:
    """Answer a waiting Human input with an owner message of this run's workflow, converted
    to the input's type: yes/no/true/false for a boolean, parsed for json, verbatim for text. The message
    must have come after the question was asked, and answers one question only."""
    store = request.app.state.run_store
    try:
        run = await store.get_run(run_id)
    except KeyError:
        raise HTTPException(404, "run not found")
    row = await store.tg_get(body.message_id)
    if row is None or row["direction"] != "in" or row["workflow_slug"] != run.workflow_slug:
        raise HTTPException(404, "no such owner message for this workflow")
    try:  # the type the open wait asked for: a later edit applies to the next wait, not this one
        schema = _manager(request).waiting_schema(run_id, body.node_id)
        since = _manager(request).waiting_since(run_id, body.node_id)
    except RunNotLive:
        raise HTTPException(404, "run is not live")
    except KeyError:
        raise HTTPException(409, f"node {body.node_id} is not waiting for input")
    if row["created"] < since:
        raise HTTPException(409, "this message is older than the question: ask the owner to answer it")
    input_type = _INPUT_TYPES.get((schema or {}).get("type"), "text")
    try:
        value = _convert(row["text"], input_type)
    except ValueError:
        raise HTTPException(422, f"cannot use this message as a {input_type} answer")
    if not await store.tg_take(row["id"]):
        raise HTTPException(409, "this message already answered a question: ask the owner to answer this one")
    try:
        await _answer(request, run_id, body.node_id, value, by="telegram", message_id=row["id"])
    except BaseException:
        await store.tg_give_back(row["id"])
        raise
    return {}


@router.post("/runs/{run_id}/emit", status_code=202, dependencies=[Depends(require_write_for_run())])
async def operator_emit(run_id: str, body: EmitRequest, request: Request) -> dict:
    try:
        await _control(request, "emit", run_id, body.port, body.value, body.iteration)
    except KeyError:
        raise HTTPException(409, f"operator has no output port {body.port}")
    return {}


@router.post("/runs/{run_id}/done", status_code=202, dependencies=[Depends(require_write_for_run())])
async def operator_done(run_id: str, request: Request, body: DoneRequest | None = None) -> dict:
    await _control(request, "done", run_id, body.iteration if body else None)
    return {}


@router.post("/runs/{run_id}/apply", status_code=202)
async def apply_to_run(
    run_id: str, request: Request, p: Principal = Depends(require_write_for_run())
) -> dict:
    """The live run adopts the current saved revision of its workflow; an invalid graph
    is refused with 400 and the run keeps its graph."""
    if not _manager(request).is_live(run_id):
        raise HTTPException(404, "run is not live")
    slug = (await request.app.state.run_store.get_run(run_id)).workflow_slug
    try:
        wf = request.app.state.workflow_store.load(slug)
    except FileNotFoundError:
        raise HTTPException(404, "workflow not found")
    wf, issues = validate(wf, request.app.state.registry, for_run=True)
    if any(i.level == "error" for i in issues):
        raise HTTPException(400, {"issues": [i.model_dump() for i in issues]})
    await refuse_unpriced(request, slug, wf)  # a budgeted run never picks up spending it cannot see
    await _control(request, "apply", run_id, wf, p.kind)
    return {"revision": wf.revision}


@router.get("/runs/{run_id}/blobs/{blob_id}", dependencies=[Depends(require_same_slug_for_run())])
async def get_blob(run_id: str, blob_id: str, request: Request) -> dict:
    try:
        return {"value": await request.app.state.run_store.get_blob(run_id, blob_id)}
    except KeyError:
        raise HTTPException(404, "blob not found")


@router.get("/workflows/{slug}/nodes/{node_id}/history", dependencies=[Depends(require_same_slug())])
async def node_history(slug: str, node_id: str, request: Request) -> list[dict]:
    return await request.app.state.run_store.node_history(slug, node_id)


@router.get("/workflows/{slug}/nodes/{node_id}/last-run", dependencies=[Depends(require_same_slug())])
async def node_last_run(slug: str, node_id: str, request: Request) -> dict | None:
    return await request.app.state.run_store.node_last_run(slug, node_id)
