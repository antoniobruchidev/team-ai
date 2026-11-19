"""Owner-only Settings API for paid services, their prices and keys. A key value never leaves in a response."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.identity import require_owner
from app.pods.manager import LIVE
from app.providers.catalog_store import CatalogEditError, DriftError
from app.services.catalog import GpuSpec, Source
from app.services.local import LocalServiceFields, run_problem, test_problem, where

router = APIRouter(prefix="/settings/services", dependencies=[Depends(require_owner)])


class ServiceBody(BaseModel):
    title: str = ""
    charge: Literal["hour", "unit"]
    unit: str | None = None
    per: int = Field(default=1, ge=1)
    price: float | None = None
    key: str | None = None
    provider: str | None = None
    gpu: GpuSpec | None = None
    sites: list[str] = []
    file: Literal["shared", "local"] = "local"
    create: bool = False


class ProviderBody(BaseModel):
    title: str = ""
    kind: Literal["plain", "runpod"] = "plain"
    key: str | None = None
    file: Literal["shared", "local"] = "local"
    create: bool = False


class LocalServiceBody(LocalServiceFields):
    create: bool = False


class MoveBody(BaseModel):
    id: str
    to: Source


def _key_state(key: str | None, names: set[str]) -> str:
    return "not_needed" if key is None else ("set" if key in names else "none")


def _payload(request: Request) -> dict:
    s = request.app.state
    cat = s.service_catalog
    names = s.secrets.names()
    providers = [
        {**info.model_dump(), "source": cat.provider_source(info.id), "key_state": _key_state(info.key, names)}
        for info in cat.providers.values()
    ]
    # A service's own key only: one under a provider shows not_needed, its key is on the provider.
    services = [
        {**info.model_dump(), "source": cat.source(info.id), "key_state": _key_state(info.key, names)}
        for info in cat.services.values()
    ]
    local = [
        {
            **info.model_dump(),
            "host": info.host,
            "port": info.port,
            "where": where(info.host),
            "key_state": _key_state(info.key, names),
            "test_key_state": _key_state(info.test_key, names),
            "test_problem": test_problem(info, names),
            "run_problem": run_problem(info, names),
        }
        for info in cat.local.values()
    ]
    return {"providers": providers, "services": services, "local_services": local, "errors": list(cat.errors)}


def _key_in_use(request: Request, name: str) -> bool:
    cat = request.app.state.service_catalog
    return (
        any(s.key == name for s in cat.services.values())
        or any(p.key == name for p in cat.providers.values())
        or any(name in (loc.key, loc.test_key) for loc in cat.local.values())
    )


def _run(fn, *args):
    try:
        return fn(*args)
    except DriftError as err:
        raise HTTPException(409, str(err)) from None
    except (CatalogEditError, ValueError) as err:
        raise HTTPException(422, str(err)) from None


def _service(request: Request, id: str):
    info = request.app.state.service_catalog.find(id)
    if info is None:
        raise HTTPException(404, f"no service {id!r}")
    return info


@router.get("")
def get_all(request: Request) -> dict:
    return _payload(request)


@router.post("/reload")
def reload(request: Request) -> dict:
    request.app.state.service_store.reload()
    return _payload(request)


@router.put("/services/{id}")
def put_service(id: str, body: ServiceBody, request: Request) -> dict:
    fields = body.model_dump(exclude={"file", "create"})
    _run(request.app.state.service_store.put_service, id, fields, body.file, body.create)
    return _payload(request)


@router.delete("/services/{id}")
def delete_service(id: str, request: Request, forget_key: bool = False) -> dict:
    _service(request, id)
    gone = _run(request.app.state.service_store.delete_service, id)
    if forget_key and gone.key and not _key_in_use(request, gone.key):
        request.app.state.secrets.delete(gone.key)
    return _payload(request)


@router.post("/move")
def move(body: MoveBody, request: Request) -> dict:
    _run(request.app.state.service_store.move_service, body.id, body.to)
    return _payload(request)


def _key_name(request: Request, id: str) -> str:
    info = _service(request, id)
    if info.provider is not None:
        raise HTTPException(422, f"service {id!r} uses the key of provider {info.provider}")
    if info.key is None:
        raise HTTPException(422, f"service {id!r} has no key name")
    return info.key


async def _set_key(request: Request, name: str) -> dict:
    # Parsed by hand: FastAPI's own 422 would echo the submitted value back in `input`.
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("value"), str):
        raise HTTPException(422, "value must be a string")
    _run(request.app.state.secrets.set, name, body["value"])
    return _payload(request)


@router.put("/services/{id}/key")
async def put_key(id: str, request: Request) -> dict:
    return await _set_key(request, _key_name(request, id))


@router.delete("/services/{id}/key")
def delete_key(id: str, request: Request) -> dict:
    request.app.state.secrets.delete(_key_name(request, id))
    return _payload(request)


# ---- providers ----


def _provider(request: Request, id: str):
    info = request.app.state.service_catalog.providers.get(id)
    if info is None:
        raise HTTPException(404, f"no provider {id!r}")
    return info


def _provider_key_name(request: Request, id: str) -> str:
    key = _provider(request, id).key
    if key is None:
        raise HTTPException(422, f"provider {id!r} has no key name")
    return key


async def _refuse_if_pod_live(request: Request, id: str) -> None:
    """A provider whose pod may be billing keeps its key: without it TeamAI could not stop the pod."""
    pods = await request.app.state.run_store.pods_where(status=LIVE)
    if any(p["provider"] == id for p in pods):
        raise HTTPException(409, f"{id} has a pod running; stop it first")


@router.post("/providers/move")
def move_provider(body: MoveBody, request: Request) -> dict:
    _run(request.app.state.service_store.move_provider, body.id, body.to)
    return _payload(request)


@router.put("/providers/{id}")
async def put_provider(id: str, body: ProviderBody, request: Request) -> dict:
    current = request.app.state.service_catalog.providers.get(id)
    if current is not None and body.key != current.key:
        await _refuse_if_pod_live(request, id)
    fields = body.model_dump(exclude={"file", "create"})
    _run(request.app.state.service_store.put_provider, id, fields, body.file, body.create)
    return _payload(request)


@router.delete("/providers/{id}")
async def delete_provider(id: str, request: Request, forget_key: bool = False) -> dict:
    _provider(request, id)
    await _refuse_if_pod_live(request, id)
    gone = _run(request.app.state.service_store.delete_provider, id)
    if forget_key and gone.key and not _key_in_use(request, gone.key):
        request.app.state.secrets.delete(gone.key)
    return _payload(request)


@router.put("/providers/{id}/key")
async def put_provider_key(id: str, request: Request) -> dict:
    return await _set_key(request, _provider_key_name(request, id))


@router.delete("/providers/{id}/key")
async def delete_provider_key(id: str, request: Request) -> dict:
    name = _provider_key_name(request, id)
    await _refuse_if_pod_live(request, id)
    request.app.state.secrets.delete(name)
    return _payload(request)


# ---- local services ----


def _local(request: Request, id: str):
    info = request.app.state.service_catalog.find_local(id)
    if info is None:
        raise HTTPException(404, f"no local service {id!r}")
    return info


def _local_key_name(request: Request, id: str, test: bool) -> str:
    info = _local(request, id)
    name = info.test_key if test else info.key
    if name is None:
        raise HTTPException(422, f"local service {id} has no {'test key' if test else 'key'} name")
    return name


@router.put("/local/{id}")
def put_local(id: str, body: LocalServiceBody, request: Request) -> dict:
    fields = body.model_dump(exclude={"create"})
    _run(request.app.state.service_store.put_local_service, id, fields, body.create)
    return _payload(request)


@router.delete("/local/{id}")
def delete_local(id: str, request: Request, forget_key: bool = False) -> dict:
    _local(request, id)
    gone = _run(request.app.state.service_store.delete_local_service, id)
    if forget_key:
        for name in {gone.key, gone.test_key} - {None}:
            if not _key_in_use(request, name):
                request.app.state.secrets.delete(name)
    return _payload(request)


@router.put("/local/{id}/key")
async def put_local_key(id: str, request: Request) -> dict:
    return await _set_key(request, _local_key_name(request, id, False))


@router.delete("/local/{id}/key")
def delete_local_key(id: str, request: Request) -> dict:
    request.app.state.secrets.delete(_local_key_name(request, id, False))
    return _payload(request)


@router.put("/local/{id}/test-key")
async def put_local_test_key(id: str, request: Request) -> dict:
    return await _set_key(request, _local_key_name(request, id, True))


@router.delete("/local/{id}/test-key")
def delete_local_test_key(id: str, request: Request) -> dict:
    request.app.state.secrets.delete(_local_key_name(request, id, True))
    return _payload(request)
