"""Owner-only Settings API for providers, models, prices and keys. A key value never leaves in a response."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.api.identity import require_owner
from app.providers.catalog_store import CatalogEditError, DriftError

router = APIRouter(prefix="/settings/models", dependencies=[Depends(require_owner)])



class ProviderBody(BaseModel):
    kind: str
    base_url: str | None = None
    file: str
    create: bool = False


class ModelBody(BaseModel):
    input_per_m: float | None = None
    output_per_m: float | None = None
    cache_write_per_m: float | None = None
    cache_read_per_m: float | None = None
    per_image: float | None = None
    per_input_image: float | None = None
    per_second: float | dict[str, float] | None = None
    free: bool | None = None  # None keeps the model's current flag
    file: str
    create: bool = False


class MoveBody(BaseModel):
    provider: str
    id: str | None = None
    to: str


def _payload(request: Request) -> dict:
    s = request.app.state
    cat, keys = s.catalog, s.keys
    providers = [
        {
            "name": p.name, "kind": p.kind, "base_url": p.base_url, "api_key_env": p.api_key_env,
            "source": cat.source_of_provider(p.name), "local": p.local, "key": keys.state(p.name),
        }
        for p in cat.providers.values() if p.kind != "fake"
    ]
    models = [
        {
            "provider": m.provider, "id": m.id, "input_per_m": m.input_per_m, "output_per_m": m.output_per_m,
            "cache_write_per_m": m.cache_write_per_m, "cache_read_per_m": m.cache_read_per_m,
            "per_image": m.per_image, "per_input_image": m.per_input_image, "per_second": m.per_second,
            "source": cat.source_of_model(m.provider, m.id), "shadows_shared": cat.shadowed(m.provider, m.id),
            "priced": m.priced, "free": m.free,
        }
        for m in cat.models if m.provider in cat.providers and cat.providers[m.provider].kind != "fake"
    ]
    return {
        "providers": providers,
        "models": models,
        "errors": {"shared": cat.errors.get("shared"), "local": cat.errors.get("local")},
    }


def _run(fn, *args):
    try:
        return fn(*args)
    except DriftError as err:
        raise HTTPException(409, str(err)) from None
    except (CatalogEditError, ValueError) as err:
        raise HTTPException(422, str(err)) from None


@router.get("")
def get_all(request: Request) -> dict:
    return _payload(request)


@router.post("/reload")
def reload(request: Request) -> dict:
    request.app.state.catalog_store.reload()
    return _payload(request)


@router.put("/providers/{name}")
def put_provider(name: str, body: ProviderBody, request: Request) -> dict:
    _run(request.app.state.catalog_store.put_provider, name, body.kind, body.base_url, body.file, body.create)
    return _payload(request)


@router.delete("/providers/{name}")
def delete_provider(name: str, request: Request) -> dict:
    if name not in request.app.state.catalog.providers:
        raise HTTPException(404, f"no provider {name!r}")
    removed = _run(request.app.state.catalog_store.delete_provider, name)
    if name not in request.app.state.catalog.providers:  # the other file may still define it
        request.app.state.keys.forget_file(name)
    return {"removed_models": removed, **_payload(request)}


@router.put("/models/{provider}/{model_id:path}")
def put_model(provider: str, model_id: str, body: ModelBody, request: Request) -> dict:
    prices = body.model_dump(exclude={"file", "create", "free"})
    _run(request.app.state.catalog_store.put_model, provider, model_id, prices, body.file, body.create, body.free)
    return _payload(request)


@router.delete("/models/{provider}/{model_id:path}")
def delete_model(provider: str, model_id: str, request: Request) -> dict:
    if request.app.state.catalog.find(provider, model_id) is None:
        raise HTTPException(404, f"no model {provider}/{model_id}")
    _run(request.app.state.catalog_store.delete_model, provider, model_id)
    return _payload(request)


@router.post("/move")
def move(body: MoveBody, request: Request) -> dict:
    store = request.app.state.catalog_store
    if body.id is None:
        _run(store.move_provider, body.provider, body.to)
    else:
        _run(store.move_model, body.provider, body.id, body.to)
    return _payload(request)


@router.put("/providers/{name}/key")
async def put_key(name: str, request: Request) -> dict:
    # Parsed by hand: FastAPI's own 422 would echo the submitted key back in `input`.
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("key"), str):
        raise HTTPException(422, "key must be a string")
    _run(request.app.state.keys.set_key, name, body["key"])
    return _payload(request)


@router.delete("/providers/{name}/key")
def delete_key(name: str, request: Request) -> dict:
    _run(request.app.state.keys.remove_key, name)
    return _payload(request)
