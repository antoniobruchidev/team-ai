from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app.agents.profiles import NAME_RE
from app.api.identity import Principal, require_owner

router = APIRouter()


class DestinationBody(BaseModel):
    url: str
    secret: str | None = None


def _check_name(name: str) -> None:
    if not NAME_RE.match(name):
        raise HTTPException(422, "a destination name is a lowercase letter then up to 23 lowercase letters, digits or dashes")


@router.get("/destinations")
async def list_destinations(request: Request, _: Principal = Depends(require_owner)):
    return {"destinations": request.app.state.destinations.list()}


@router.put("/destinations/{name}")
async def put_destination(name: str, body: DestinationBody, request: Request, _: Principal = Depends(require_owner)):
    _check_name(name)
    if not body.url.startswith(("http://", "https://")) or len(body.url) > 2000:
        raise HTTPException(422, "a destination is an http(s) address")
    try:
        request.app.state.destinations.put(name, body.url, body.secret)
    except ValueError as e:
        raise HTTPException(422, str(e))
    return {"name": name, "url": body.url}


@router.delete("/destinations/{name}")
async def delete_destination(name: str, request: Request, _: Principal = Depends(require_owner)):
    request.app.state.destinations.delete(name)
    return {"deleted": name}
