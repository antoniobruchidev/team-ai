from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.engine.graph import validate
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


def _manager(request: Request):
    return request.app.state.run_manager


@router.post("/workflows/{slug}/runs", status_code=201)
async def start_run(slug: str, body: StartRequest, request: Request) -> dict:
    try:
        wf = request.app.state.workflow_store.load(slug)
    except FileNotFoundError:
        raise HTTPException(404, "workflow not found")
    wf, issues = validate(wf, request.app.state.registry)
    if any(i.level == "error" for i in issues):
        raise HTTPException(400, {"issues": [i.model_dump() for i in issues]})
    try:
        record = await _manager(request).start(wf, **body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return record.model_dump()


@router.get("/runs")
async def list_runs(request: Request, workflow: str | None = None) -> list[dict]:
    records = await request.app.state.run_store.list_runs(workflow)
    return [_manager(request).overlay(r).model_dump() for r in records]


@router.get("/runs/{run_id}")
async def get_run(run_id: str, request: Request) -> dict:
    try:
        record = _manager(request).overlay(await request.app.state.run_store.get_run(run_id))
    except KeyError:
        raise HTTPException(404, "run not found")
    events = await request.app.state.run_store.events(run_id)
    return {"run": record.model_dump(), "events": [e.model_dump() for e in events]}


async def _control(request: Request, action: str, run_id: str, *args) -> None:
    try:
        await getattr(_manager(request), action)(run_id, *args)
    except RunNotLive:
        raise HTTPException(404, "run is not live")


@router.post("/runs/{run_id}/stop", status_code=202)
async def stop_run(run_id: str, request: Request) -> dict:
    await _control(request, "stop", run_id)
    return {}


@router.post("/runs/{run_id}/step", status_code=202)
async def step_run(run_id: str, request: Request) -> dict:
    await _control(request, "step", run_id)
    return {}


@router.post("/runs/{run_id}/input", status_code=202)
async def provide_input(run_id: str, body: InputRequest, request: Request) -> dict:
    try:
        await _control(request, "provide_input", run_id, body.node_id, body.value)
    except KeyError:
        raise HTTPException(409, f"node {body.node_id} is not waiting for input")
    return {}


@router.get("/runs/{run_id}/blobs/{blob_id}")
async def get_blob(run_id: str, blob_id: str, request: Request) -> dict:
    try:
        return {"value": await request.app.state.run_store.get_blob(blob_id)}
    except KeyError:
        raise HTTPException(404, "blob not found")


@router.get("/workflows/{slug}/nodes/{node_id}/history")
async def node_history(slug: str, node_id: str, request: Request) -> list[dict]:
    return await request.app.state.run_store.node_history(slug, node_id)
