"""The shell lock over HTTP (spec Part 3, "The lock"): a remote device unlocks with the shell
password, locks again, and reads where it stands. Owner only; this machine never needs an unlock."""

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.api.identity import Principal, from_this_machine, require_owner
from app.shell.lock import (
    UNLOCK_HEADER, UNLOCK_QUERY, CountersCorrupt, CountersUnwritable, HostLimit, LockedOut, Locked, NoPassword,
    shell_allowed,
)

router = APIRouter(prefix="/shell", dependencies=[Depends(require_owner)])


class UnlockBody(BaseModel):
    password: str = Field(max_length=1024)


def _refuse(status: int, error: str) -> HTTPException:
    return HTTPException(status, {"error": error})


@router.post("/unlock")
async def unlock(request: Request, body: UnlockBody, p: Principal = Depends(require_owner)) -> dict:
    if not request.app.state.settings.shell_handoff:
        raise _refuse(409, "shell_off")
    if from_this_machine(request):
        raise HTTPException(400, "this machine never needs an unlock")
    if p.device is None:  # device approval is off: there is no device to hold an unlock
        raise _refuse(409, "shell_no_device")
    lock = request.app.state.shell_lock
    try:
        # scrypt takes a while on purpose: not on the event loop.
        token = await asyncio.to_thread(lock.unlock, p.device, body.password)
    except NoPassword:
        raise _refuse(409, "shell_no_password")
    except CountersCorrupt:
        raise _refuse(409, "shell_counters_corrupt")
    except CountersUnwritable:
        raise _refuse(409, "shell_counters_unwritable")
    except LockedOut:
        raise _refuse(423, "shell_locked_out")
    except Locked:
        raise _refuse(403, "shell_wrong")
    except HostLimit:
        raise _refuse(429, "shell_host_limit")
    return {"unlock": token}


@router.post("/lock", status_code=204)
async def lock(request: Request, p: Principal = Depends(require_owner)) -> Response:
    """Ends the unlock of the tab that sent it: the `X-Shell-Unlock` header, or `?unlock=` from a
    pagehide beacon, which cannot set headers (uvicorn's log masks it). No token ends nothing: the
    device's other tabs keep theirs."""
    token = request.headers.get(UNLOCK_HEADER) or request.query_params.get(UNLOCK_QUERY)
    if p.device is not None and token:
        request.app.state.shell_lock.end(p.device, token)
    return Response(status_code=204)


@router.get("/state")
async def state(request: Request, p: Principal = Depends(require_owner)) -> dict:
    lock = request.app.state.shell_lock
    return {
        "on": bool(request.app.state.settings.shell_handoff),
        "local": from_this_machine(request),
        # Reading the state is not activity: it does not keep an unlock alive.
        "unlocked": shell_allowed(request, p, lock, refresh=False),
        "has_password": lock.has_password(),
    }
