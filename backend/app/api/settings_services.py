"""Owner-only Settings API for paid services, their prices and keys. A key value never leaves in a response."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.identity import require_owner
from app.providers.catalog_store import CatalogEditError, DriftError
from app.services.catalog import Source

router = APIRouter(prefix="/settings/services", dependencies=[Depends(require_owner)])


class ServiceBody(BaseModel):
    title: str = ""
    charge: Literal["hour", "unit"]
    unit: str | None = None
    per: int = Field(default=1, ge=1)
    price: float | None = None
    key: str | None = None
    file: Literal["shared", "local"] = "local"
    create: bool = False


class MoveBody(BaseModel):
    id: str
    to: Source


def _payload(request: Request) -> dict:
    s = request.app.state
    cat = s.service_catalog
    names = s.secrets.names()
    services = [
        {
            **info.model_dump(), "source": cat.source(info.id),
            "key_state": "not_needed" if info.key is None else ("set" if info.key in names else "none"),
        }
        for info in cat.services.values()
    ]
    return {"services": services, "errors": list(cat.errors)}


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
    cat = request.app.state.service_catalog
    if forget_key and gone.key and not any(s.key == gone.key for s in cat.services.values()):
        request.app.state.secrets.delete(gone.key)
    return _payload(request)


@router.post("/move")
def move(body: MoveBody, request: Request) -> dict:
    _run(request.app.state.service_store.move_service, body.id, body.to)
    return _payload(request)


def _key_name(request: Request, id: str) -> str:
    key = _service(request, id).key
    if key is None:
        raise HTTPException(422, f"service {id!r} has no key name")
    return key


@router.put("/services/{id}/key")
async def put_key(id: str, request: Request) -> dict:
    # Parsed by hand: FastAPI's own 422 would echo the submitted value back in `input`.
    name = _key_name(request, id)
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("value"), str):
        raise HTTPException(422, "value must be a string")
    _run(request.app.state.secrets.set, name, body["value"])
    return _payload(request)


@router.delete("/services/{id}/key")
def delete_key(id: str, request: Request) -> dict:
    request.app.state.secrets.delete(_key_name(request, id))
    return _payload(request)
