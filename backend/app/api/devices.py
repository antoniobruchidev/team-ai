"""Settings → Devices (spec Part 4): the owner allows, denies, renames and forgets the devices that
reach TeamAI over the network, rotates the phone's remote token, and mints Connect phone's pair
code. Owner only. With the shell on, Allow, pair-code and Rotate from a remote device need the shell
unlock (spec Part 3): otherwise a locked-out device could approve new devices for more password tries."""

import asyncio
import ipaddress
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.devices import shown
from app.api.identity import Principal, from_this_machine, require_owner, session_of
from app.shell.lock import CountersCorrupt, CountersUnwritable, shell_allowed

router = APIRouter(prefix="/devices", dependencies=[Depends(require_owner)])

PAIRED_NAME = "Paired phone"


class Named(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class PairBody(BaseModel):
    base: str | None = Field(default=None, max_length=500)
    typed: bool = False  # the owner typed `base` (or gave --base): it wins over public_url


def is_loopback(base: str) -> bool:
    """Whether a link on `base` only works on this machine: a phone could never open it."""
    host = (urlsplit(base).hostname or "").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_unspecified


def _store(request: Request):
    return request.app.state.devices


def shell_gate(request: Request, p: Principal = Depends(require_owner)) -> Principal:
    """With the shell on, a remote device needs its shell unlock; with it off, nothing changes."""
    if request.app.state.settings.shell_handoff and not shell_allowed(request, p, request.app.state.shell_lock):
        raise HTTPException(403, {"error": "shell_locked"})
    return p


def _known(request: Request, public: str) -> str:
    """The device's own id, which no answer carries, for the public one in the route."""
    device_id = _store(request).by_public_id(public)
    if device_id is None:
        raise HTTPException(404, "no such device")
    return device_id


# The handlers are async: Deny and Forget set an asyncio.Event that open sockets wait on, which
# must happen on the event loop.

@router.get("")
async def list_devices(request: Request) -> list[dict]:
    return [shown(d) for d in _store(request).list()]


PUBLIC_URL_BAD = ("HARNESS_PUBLIC_URL in .env must be a full address such as "
                  "https://<machine>.<tailnet>.ts.net:7443 (with https:// and the port tailscale serve uses); "
                  "or type the address here.")


def _with_page_port(base: str, page: str | None) -> str:
    """A proxy can forward the host without its port; the page's own address, on the same host, has it."""
    if not page:
        return base
    b, p = urlsplit(base), urlsplit(page)
    if b.port is None and p.port is not None and b.hostname == p.hostname and b.scheme == p.scheme:
        return f"{b.scheme}://{b.hostname}:{p.port}"
    return base


@router.post("/pair-code", dependencies=[Depends(shell_gate)])
async def pair_code(request: Request, body: PairBody | None = None) -> dict:
    """The base, in order: the proxy's forwarded host, a base the owner typed, HARNESS_PUBLIC_URL,
    the page's own address. `loopback` says the link only works on this machine (the page then
    draws no QR code and asks for the address); `public_url` prefills that field."""
    host = request.headers.get("x-forwarded-host")
    public = request.app.state.settings.public_url
    if host:
        scheme = request.headers.get("x-forwarded-proto") or "https"
        base = f"{scheme}://{host.split(',')[0].strip()}"
        base = _with_page_port(base, body.base if body is not None else None)
    elif body is not None and body.base and body.typed:
        base = body.base
    elif public:
        if not public.startswith(("http://", "https://")):
            raise HTTPException(400, PUBLIC_URL_BAD)
        base = public
    elif body is not None and body.base:
        base = body.base
    else:
        raise HTTPException(400, "no base: give {\"base\": \"https://...\"}")
    if not base.startswith(("http://", "https://")):
        raise HTTPException(400, "base must be an http(s) URL")
    code = request.app.state.pair_codes.mint()
    token = request.app.state.tokens.remote_token()
    return {"code": code, "url": f"{base.rstrip('/')}/login?token={token}&pair={code}",
            "loopback": is_loopback(base), "public_url": public}


@router.post("/rotate")
async def rotate(request: Request, p: Principal = Depends(shell_gate)) -> dict:
    """A new remote token, shown once; every remote device but the caller's is forgotten, and signed out."""
    token = request.app.state.tokens.rotate_remote()
    _store(request).forget_others(p.device)
    request.app.state.browser_sessions.end_remote(keep=session_of(request))  # the caller stays signed in
    return {"remote_token": token}


@router.post("/sign-out-browsers", status_code=204, dependencies=[Depends(shell_gate)])
async def sign_out_browsers(request: Request) -> Response:
    """A new owner token and no browser signed in any more, the caller's neither. The phone app has the remote token:
    Rotate is for that one."""
    request.app.state.tokens.rotate_owner()
    request.app.state.browser_sessions.end_all()
    return Response(status_code=204)


@router.post("/{device_id}/allow", dependencies=[Depends(shell_gate)])
async def allow(request: Request, device_id: str, body: Named) -> dict:
    device = _known(request, device_id)
    _store(request).allow(device, body.name)
    return shown(_store(request).get(device))


@router.post("/{device_id}/clear-lockout")
async def clear_lockout(request: Request, device_id: str, p: Principal = Depends(require_owner)) -> dict:
    """Five wrong shell passwords lock a device out; this machine or another unlocked device clears
    it. A device never clears its own. Works with the shell off too, from this machine."""
    if not shell_allowed(request, p, request.app.state.shell_lock):
        raise HTTPException(403, {"error": "shell_locked"})
    device = _store(request).by_public_id(device_id)
    if not from_this_machine(request) and device is not None and device == p.device:
        raise HTTPException(403, {"error": "shell_own_lockout"})
    try:
        # In a thread: it waits for any unlock in flight, which holds the try lock across scrypt.
        await asyncio.to_thread(request.app.state.shell_lock.clear_lockout, device or device_id)
    except CountersCorrupt:
        raise HTTPException(409, {"error": "shell_counters_corrupt"})
    except CountersUnwritable:
        raise HTTPException(409, {"error": "shell_counters_unwritable"})
    return {"cleared": device_id}


@router.post("/{device_id}/deny")
async def deny(request: Request, device_id: str) -> dict:
    device = _known(request, device_id)
    _store(request).deny(device)
    return shown(_store(request).get(device))


@router.post("/{device_id}/rename")
async def rename(request: Request, device_id: str, body: Named) -> dict:
    device = _known(request, device_id)
    _store(request).rename(device, body.name)
    return shown(_store(request).get(device))


@router.delete("/{device_id}", status_code=204)
async def forget(request: Request, device_id: str) -> Response:
    device = _known(request, device_id)
    _store(request).forget(device)
    return Response(status_code=204)
