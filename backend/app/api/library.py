import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from app.api.identity import Principal, principal, require_owner
from app.library.envs import EnvError, pins_key
from app.library.node import publish_version
from app.library.registry_index import UNSORTED, RegistryError, display_name
from app.library.spec import LibrarySpec, MasterSpec
from app.library.store import KindError
from app.nodes.builtin.python_code import PythonCode, PythonCodeConfig
from app.services.local import test_problem, where

router = APIRouter()
log = logging.getLogger(__name__)

UNSORTED_DESCRIPTION = "Library nodes not sorted into a family yet"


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
    index = state.registry_index
    entries = index.entries()
    rows = []
    for v in state.library.versions():
        spec = v.spec
        entry = entries.get(spec.name)
        used_by = state.workflow_store.using_type(v.type_key)
        if p.kind == "operator":  # its token is bound to one workflow: no other workflow's names
            used_by = [s for s in used_by if s == p.slug]
        row = {
            "kind": spec.kind, "name": spec.name, "version": v.version, "type": v.type_key,
            "title": spec.title, "description": spec.description, "used_by": used_by,
            "family": entry.family if entry else None, "variant": entry.variant if entry else None,
            "registry_name": display_name(entry, v.version, name=spec.name),
            "last_ran": ran.get(v.type_key), "proposal": _proposal_for(p, v),
            "proposed_by": v.proposed_by, "approved_at": v.approved_at,
        }
        if isinstance(spec, MasterSpec):  # the inner nodes carry effects, secrets and packages
            row |= {"effect": None, "secrets": [], "services": [], "packages": [],
                    "inside": len(spec.graph.nodes)}
        else:
            row |= {"effect": spec.effect, "secrets": [{"name": n, "set": n in set_names} for n in spec.secrets],
                    "services": spec.services, "packages": spec.packages}
        rows.append(row)
    return rows


@router.get("/library/local-services")
async def list_local_services(request: Request, p: Principal = Depends(principal)) -> list[dict]:
    """The owner's local services as the Operator may know them: what each offers, the names of its
    settings and whether tests can use it now. Never an address, a value or a key name."""
    state = request.app.state
    names = state.secrets.names()
    rows = []
    for info in state.service_catalog.local.values():
        problem = test_problem(info, names)
        rows.append({
            "id": info.id, "title": info.title, "where": where(info.host), "note": info.note,
            "settings": sorted(info.settings), "test_settings": sorted(info.test_settings),
            "key": info.key is not None, "test_key": info.test_key is not None, "tests": info.tests,
            "ready_for_tests": problem is None, "problem": problem,
        })
    return rows


@router.get("/library/registry")
async def library_registry(request: Request, p: Principal = Depends(principal)) -> dict:
    """The library grouped by registry family and variant; read from the index at each request."""
    state = request.app.state
    described = state.registry_index.families()
    entries = state.registry_index.entries()
    grouped: dict[str, dict[str, tuple[str, list]]] = {}  # family -> variant -> (name, versions)
    for v in state.library.versions():
        name = v.spec.name
        entry = entries.get(name)
        family, variant = (entry.family, entry.variant) if entry else (UNSORTED, name)
        _, versions = grouped.setdefault(family, {}).setdefault(variant, (name, []))
        proposal = _proposal_for(p, v)
        versions.append({
            "version": v.version, "type": v.type_key, "kind": v.spec.kind, "title": v.spec.title,
            "description": v.spec.description, "registry_name": display_name(entry, v.version, name=name),
            "approved_at": v.approved_at, "why": proposal.get("case", {}).get("why") if proposal else None,
        })
    families = []
    for family in sorted(grouped, key=lambda f: (f == UNSORTED, f)):
        variants = [{"variant": variant, "name": name,
                     "versions": sorted(versions, key=lambda x: -x["version"])}
                    for variant, (name, versions) in sorted(grouped[family].items())]
        description = UNSORTED_DESCRIPTION if family == UNSORTED else described.get(family, "")
        families.append({"family": family, "description": description, "variants": variants})
    return {"families": families}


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
        try:
            version = publish_version(
                state.library, state.library_envs, state.registry, state.secrets, spec,
                services=state.service_catalog, proposal=None, proposed_by="owner", proposed_at=time.time(),
                approved_by="owner", index=state.registry_index,
            )
        except KindError as exc:  # the name is a master node's
            return JSONResponse({"error": str(exc)}, status_code=409)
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
    entries = state.registry_index.entries()
    pinned = [display_name(entries.get(v.spec.name), v.version, name=v.spec.name)
              for v in state.library.versions()
              if isinstance(v.spec, MasterSpec) and any(n.type == found.type_key for n in v.spec.graph.nodes)]
    if pinned:
        return JSONResponse({"pinned_by": pinned}, status_code=409)
    state.library.delete(name, version)
    state.registry.unregister(found.type_key)
    if state.library.latest(name) is None:  # the last version: the name leaves the registry
        try:
            state.registry_index.remove(name)
        except RegistryError as exc:  # the version is gone already; the stale entry is harmless
            log.warning("library %s: registry entry not removed: %s", name, exc)
    state.library_envs.purge({pins_key(v.spec.packages) for v in state.library.versions()
                              if isinstance(v.spec, LibrarySpec)})
    return Response(status_code=204)
