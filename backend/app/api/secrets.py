from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.api.identity import Principal, require_owner
from app.store.secrets import SECRET_NAME

router = APIRouter()


@router.get("/secrets")
async def list_secrets(request: Request, p: Principal = Depends(require_owner)) -> dict:
    """Names only; no route returns a value. `exposed`: the operator runs as the owner's OS
    user and could read the secrets file."""
    return {
        "secrets": [{"name": n, "set": True} for n in sorted(request.app.state.secrets.names())],
        "exposed": request.app.state.settings.operator_os_user is None,
    }


@router.put("/secrets/{name}", status_code=204)
async def put_secret(name: str, request: Request, p: Principal = Depends(require_owner)) -> Response:
    if not SECRET_NAME.match(name):
        raise HTTPException(422, "secret names are upper-case letters, digits and underscores")
    # Parsed by hand: a framework validation error would echo the submitted value back.
    try:
        value = (await request.json())["value"]
    except (ValueError, KeyError, TypeError):
        value = None
    if not isinstance(value, str):
        raise HTTPException(422, 'body must be {"value": "<string>"}')
    request.app.state.secrets.set(name, value)
    return Response(status_code=204)


@router.delete("/secrets/{name}", status_code=204)
async def delete_secret(name: str, request: Request, p: Principal = Depends(require_owner)) -> Response:
    request.app.state.secrets.delete(name)
    return Response(status_code=204)
