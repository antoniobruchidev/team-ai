from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ValidationError

from app.api.identity import Principal, principal
from app.engine.graph import Workflow, validate

router = APIRouter()


class CreateRequest(BaseModel):
    name: str


def _result(wf: Workflow, issues) -> dict:
    return {"workflow": wf.model_dump(mode="json"), "issues": [i.model_dump() for i in issues]}


@router.get("/workflows")
def list_workflows(request: Request) -> list[dict]:
    return request.app.state.workflow_store.list()


@router.post("/workflows", status_code=201)
def create_workflow(body: CreateRequest, request: Request) -> dict:
    try:
        wf = request.app.state.workflow_store.create(body.name)
    except FileExistsError:
        raise HTTPException(409, "workflow already exists")
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return wf.model_dump(mode="json")


@router.get("/workflows/{slug}")
def get_workflow(slug: str, request: Request) -> dict:
    try:
        wf = request.app.state.workflow_store.load(slug)
    except FileNotFoundError:
        raise HTTPException(404, "workflow not found")
    return _result(*validate(wf, request.app.state.registry))


@router.put("/workflows/{slug}")
async def put_workflow(
    slug: str, request: Request, p: Principal = Depends(principal)
) -> dict:
    try:
        wf = Workflow.model_validate(await request.json())
    except (ValidationError, ValueError) as exc:
        raise HTTPException(422, str(exc))
    wf = wf.model_copy(update={"slug": slug})
    store = request.app.state.workflow_store
    try:
        stored = store.load(slug)
    except FileNotFoundError:
        raise HTTPException(404, "workflow not found")
    if wf.revision != stored.revision:
        raise HTTPException(
            409,
            {"revision": stored.revision, "workflow": stored.model_dump(mode="json")},
        )
    wf, issues = validate(wf, request.app.state.registry)
    if any(i.level == "error" for i in issues):
        raise HTTPException(400, {"issues": [i.model_dump() for i in issues]})
    wf = wf.model_copy(update={"revision": stored.revision + 1})
    store.save(wf)
    doc = wf.model_dump(mode="json")
    request.app.state.workflow_bus.publish(
        slug,
        {"type": "workflow_changed", "revision": wf.revision, "by": p.kind, "workflow": doc},
    )
    return _result(wf, issues)


@router.delete("/workflows/{slug}", status_code=204)
def delete_workflow(slug: str, request: Request) -> Response:
    try:
        request.app.state.workflow_store.delete(slug)
    except FileNotFoundError:
        raise HTTPException(404, "workflow not found")
    return Response(status_code=204)
