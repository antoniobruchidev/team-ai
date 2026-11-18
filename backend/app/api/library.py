import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from app.api.identity import Principal, principal, require_owner
from app.library.envs import EnvError, pins_key
from app.library.node import publish_version
from app.library.spec import LibrarySpec
from app.nodes.builtin.python_code import PythonCode, PythonCodeConfig

router = APIRouter()


def _proposal_for(p: Principal, version) -> dict | None:
    """The case of a proposal; an operator sees only those of its own workflow."""
    if p.kind == "operator" and version.proposed_by != f"operator:{p.slug}":
        return None
    return version.proposal


def _python_texts(spec: LibrarySpec) -> set[str]:
    """The texts a Python node holding this code could have had: either effect, with or without
    the network and home network, with default limits or the spec's own."""
    texts = set()
    for effect in ("read", "write"):
        for network, lan in ((False, False), (True, False), (True, True)):
            for limits in ({}, spec.limits):
                texts.update(PythonCode().code_texts(PythonCodeConfig(
                    code=spec.code, effect=effect, network=network, lan=lan, limits=limits)))
    return texts


@router.get("/library")
async def list_library(request: Request, p: Principal = Depends(principal)) -> list[dict]:
    state = request.app.state
    ran = await state.run_store.library_last_ran()
    set_names = state.secrets.names()
    rows = []
    for v in state.library.versions():
        spec = v.spec
        used_by = state.workflow_store.using_type(v.type_key)
        if p.kind == "operator":  # its token is bound to one workflow: no other workflow's names
            used_by = [s for s in used_by if s == p.slug]
        rows.append({
            "name": spec.name, "version": v.version, "type": v.type_key, "title": spec.title,
            "description": spec.description, "effect": spec.effect,
            "secrets": [{"name": n, "set": n in set_names} for n in spec.secrets],
            "services": spec.services, "packages": spec.packages, "used_by": used_by,
            "last_ran": ran.get(v.type_key), "proposal": _proposal_for(p, v),
            "proposed_by": v.proposed_by, "approved_at": v.approved_at,
        })
    return rows


@router.post("/library", status_code=201)
async def create_version(spec: LibrarySpec, request: Request, p: Principal = Depends(require_owner)) -> dict:
    state = request.app.state
    # The code of a Python node the operator wrote: only its proposal may approve it.
    if any(state.code_gate.waits(t) for t in _python_texts(spec)):
        return JSONResponse({"error": "code_waits_for_approval"}, status_code=409)
    async with state.library_lock:  # one publish at a time with the operator's approved proposals
        try:
            await state.library_envs.ensure(spec.packages)
        except EnvError as exc:
            raise HTTPException(422, str(exc))
        version = publish_version(
            state.library, state.library_envs, state.registry, state.secrets, spec,
            services=state.service_catalog, proposal=None, proposed_by="owner", proposed_at=time.time(),
            approved_by="owner",
        )
    return version.model_dump(mode="json")


@router.get("/library/{name}/{version}")
async def get_version(name: str, version: int, request: Request, p: Principal = Depends(principal)) -> dict:
    try:
        found = request.app.state.library.get(name, version)
    except KeyError:
        raise HTTPException(404, "no such library version")
    return {**found.model_dump(mode="json"), "proposal": _proposal_for(p, found)}


@router.delete("/library/{name}/{version}", status_code=204)
async def delete_version(
    name: str, version: int, request: Request, p: Principal = Depends(require_owner)
) -> Response:
    state = request.app.state
    try:
        found = state.library.get(name, version)
    except KeyError:
        raise HTTPException(404, "no such library version")
    used = [*state.workflow_store.using_type(found.type_key),
            *(f"run {r}" for r in state.run_manager.live_using_type(found.type_key))]
    if used:
        return JSONResponse({"used_by": used}, status_code=409)
    state.library.delete(name, version)
    state.registry.unregister(found.type_key)
    state.library_envs.purge({pins_key(v.spec.packages) for v in state.library.versions()})
    return Response(status_code=204)
