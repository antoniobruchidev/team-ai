import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from app.api.identity import Principal, require_owner
from app.library.envs import EnvError, pins_key
from app.library.node import publish_version
from app.library.spec import LibrarySpec
from app.nodes.builtin.python_code import PythonCode, PythonCodeConfig

router = APIRouter()


@router.get("/library")
async def list_library(request: Request) -> list[dict]:
    state = request.app.state
    ran = await state.run_store.library_last_ran()
    set_names = state.secrets.names()
    rows = []
    for v in state.library.versions():
        spec = v.spec
        rows.append({
            "name": spec.name, "version": v.version, "type": v.type_key, "title": spec.title,
            "description": spec.description, "effect": spec.effect,
            "secrets": [{"name": n, "set": n in set_names} for n in spec.secrets],
            "packages": spec.packages, "used_by": state.workflow_store.using_type(v.type_key),
            "last_ran": ran.get(v.type_key), "proposal": v.proposal,
            "proposed_by": v.proposed_by, "approved_at": v.approved_at,
        })
    return rows


@router.post("/library", status_code=201)
async def create_version(spec: LibrarySpec, request: Request, p: Principal = Depends(require_owner)) -> dict:
    state = request.app.state
    # The code of a Python node the operator wrote: only its proposal may approve it.
    if any(state.code_gate.waits(t) for e in ("read", "write")
           for t in PythonCode().code_texts(PythonCodeConfig(code=spec.code, effect=e))):
        return JSONResponse({"error": "code_waits_for_approval"}, status_code=409)
    async with state.library_lock:  # one publish at a time with the operator's approved proposals
        try:
            await state.library_envs.ensure(spec.packages)
        except EnvError as exc:
            raise HTTPException(422, str(exc))
        version = publish_version(
            state.library, state.library_envs, state.registry, state.secrets, spec,
            proposal=None, proposed_by="owner", proposed_at=time.time(), approved_by="owner",
        )
    return version.model_dump(mode="json")


@router.get("/library/{name}/{version}")
async def get_version(name: str, version: int, request: Request) -> dict:
    try:
        return request.app.state.library.get(name, version).model_dump(mode="json")
    except KeyError:
        raise HTTPException(404, "no such library version")


@router.delete("/library/{name}/{version}", status_code=204)
async def delete_version(
    name: str, version: int, request: Request, p: Principal = Depends(require_owner)
) -> Response:
    state = request.app.state
    try:
        found = state.library.get(name, version)
    except KeyError:
        raise HTTPException(404, "no such library version")
    used = state.workflow_store.using_type(found.type_key)
    if used:
        return JSONResponse({"used_by": used}, status_code=409)
    state.library.delete(name, version)
    state.registry.unregister(found.type_key)
    state.library_envs.purge({pins_key(v.spec.packages) for v in state.library.versions()})
    return Response(status_code=204)
