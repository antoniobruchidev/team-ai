from fastapi import APIRouter, Depends, HTTPException, Request
from urllib.parse import urlsplit

from app.agents.profiles import NAME_RE
from app.api.identity import Principal, require_owner
from app.deployer.proposals import used_by

router = APIRouter()


def _check_name(name: str) -> None:
    if not NAME_RE.fullmatch(name):
        raise HTTPException(422, "a destination name is a lowercase letter then up to 23 lowercase letters, digits or dashes")


def _url_ok(url) -> bool:
    if not isinstance(url, str) or len(url) > 2000:
        return False
    try:
        parts = urlsplit(url)
        return parts.scheme.lower() in ("http", "https") and bool(parts.hostname)
    except ValueError:
        return False


@router.get("/destinations")
async def list_destinations(request: Request, _: Principal = Depends(require_owner)):
    return {"destinations": request.app.state.destinations.list()}


@router.put("/destinations/{name}")
async def put_destination(name: str, request: Request, _: Principal = Depends(require_owner)):
    # By hand: FastAPI's own 422 echoes the request body, which holds the secret.
    _check_name(name)
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise HTTPException(422, "a destination is an http(s) address")
    url, secret = body.get("url"), body.get("secret")
    if not _url_ok(url):
        raise HTTPException(422, "a destination is an http(s) address")
    if secret is not None and (not isinstance(secret, str) or not secret):
        raise HTTPException(422, "a secret is text")
    try:
        request.app.state.destinations.put(name, url, secret)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return {"name": name, "url": url}


@router.delete("/destinations/{name}")
async def delete_destination(name: str, request: Request, _: Principal = Depends(require_owner)):
    if (who := await used_by(request.app.state, destination=name)) is not None:
        raise HTTPException(409, f"used by the deployed package {who}")
    request.app.state.destinations.delete(name)
    return {"deleted": name}
