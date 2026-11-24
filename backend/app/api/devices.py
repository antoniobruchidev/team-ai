"""Settings → Devices (spec Part 4): the owner allows, denies, renames and forgets the devices that
reach TeamAI over the network, rotates the phone's remote token, and mints Connect phone's pair
code. Owner only. (Task 7 adds the shell unlock to Allow, pair-code and Rotate from a remote device.)"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.api.identity import OWNER_COOKIE, Principal, require_owner

router = APIRouter(prefix="/devices", dependencies=[Depends(require_owner)])

PAIRED_NAME = "Paired phone"


class Named(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class PairBody(BaseModel):
    base: str | None = Field(default=None, max_length=500)


def _store(request: Request):
    return request.app.state.devices


def _known(request: Request, device_id: str) -> None:
    if _store(request).get(device_id) is None:
        raise HTTPException(404, "no such device")


# The handlers are async: Deny and Forget set an asyncio.Event that open sockets wait on, which
# must happen on the event loop.

@router.get("")
async def list_devices(request: Request) -> list[dict]:
    return _store(request).list()


@router.post("/pair-code")
async def pair_code(request: Request, body: PairBody | None = None) -> dict:
    host = request.headers.get("x-forwarded-host")
    if host:
        scheme = request.headers.get("x-forwarded-proto") or "https"
        base = f"{scheme}://{host.split(',')[0].strip()}"
    elif body is not None and body.base:
        base = body.base
    else:
        raise HTTPException(400, "no base: give {\"base\": \"https://...\"}")
    if not base.startswith(("http://", "https://")):
        raise HTTPException(400, "base must be an http(s) URL")
    code = request.app.state.pair_codes.mint()
    token = request.app.state.tokens.remote_token()
    return {"code": code, "url": f"{base.rstrip('/')}/login?token={token}&pair={code}"}


@router.post("/rotate")
async def rotate(request: Request, response: Response, p: Principal = Depends(require_owner)) -> dict:
    """A new remote token, shown once; every remote device but the caller's is forgotten."""
    token = request.app.state.tokens.rotate_remote()
    _store(request).forget_others(p.device)
    if p.via == "remote":  # the caller signed in with the old remote token: it stays signed in
        response.set_cookie(OWNER_COOKIE, token, httponly=True, samesite="lax", path="/")
    return {"remote_token": token}


@router.post("/{device_id}/allow")
async def allow(request: Request, device_id: str, body: Named) -> dict:
    _known(request, device_id)
    _store(request).allow(device_id, body.name)
    return _store(request).get(device_id)


@router.post("/{device_id}/deny")
async def deny(request: Request, device_id: str) -> dict:
    _known(request, device_id)
    _store(request).deny(device_id)
    return _store(request).get(device_id)


@router.post("/{device_id}/rename")
async def rename(request: Request, device_id: str, body: Named) -> dict:
    _known(request, device_id)
    _store(request).rename(device_id, body.name)
    return _store(request).get(device_id)


@router.delete("/{device_id}", status_code=204)
async def forget(request: Request, device_id: str) -> Response:
    _known(request, device_id)
    _store(request).forget(device_id)
    return Response(status_code=204)
