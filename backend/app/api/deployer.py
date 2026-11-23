"""The deployer's servers: add one, prepare it with the setup script, pin its host key, test it."""

import time
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator

from app.api.identity import Principal, require_owner
from app.deployer import servers as S
from app.deployer.transport import TransportError, check_address

router = APIRouter(prefix="/deployer")


class ServerBody(BaseModel):
    name: str
    address: str
    port: int = Field(default=22, ge=1, le=65535)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if v == S.LOCAL:
            raise ValueError("the name local is this machine's")
        if not S.valid_name(v):
            raise ValueError("a server name is a lowercase letter then up to 15 lowercase letters, digits or dashes")
        return v

    @field_validator("address")
    @classmethod
    def _address(cls, v: str) -> str:
        return check_address(v)  # a host name or an IP literal: no scheme, user, port or path


class ConfirmBody(BaseModel):
    fingerprint: str = Field(max_length=200)


class UrlBody(BaseModel):
    teamai_url: str = Field(max_length=500)

    @field_validator("teamai_url")
    @classmethod
    def _url(cls, v: str) -> str:
        if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in v):
            raise ValueError("TeamAI's address may not hold spaces or control characters")
        parts = urlsplit(v)
        if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
            raise ValueError("TeamAI's address is an http:// or https:// URL without a user name")
        try:
            parts.port
        except ValueError:
            raise ValueError("TeamAI's address has a bad port") from None
        return v


def _not_found() -> HTTPException:
    return HTTPException(404, "no such server")


@router.post("/servers", status_code=201)
async def add_server(body: ServerBody, request: Request, p: Principal = Depends(require_owner)) -> dict:
    state = request.app.state
    async with S.lock(state, body.name):
        if await state.run_store.deploy_server_get(body.name) is not None:
            raise HTTPException(409, "a server with this name exists")
        await state.run_store.deploy_server_put(
            {"name": body.name, "address": body.address, "port": body.port, "state": "new",
             "created_at": time.time()})
    return S.public_row(await state.run_store.deploy_server_get(body.name))


@router.get("/servers")
async def list_servers(request: Request, p: Principal = Depends(require_owner)) -> list[dict]:
    rows = [S.public_row(r) for r in await request.app.state.run_store.deploy_servers_list()]
    return [*rows, {"name": S.LOCAL, "state": await S.local_state()}]


@router.get("/servers/{name}/setup")
async def setup(name: str, request: Request, p: Principal = Depends(require_owner)) -> dict:
    try:
        return {"script": await S.script_for(request.app.state, name)}
    except S.NotFound:
        raise _not_found() from None
    except TransportError as exc:
        raise HTTPException(500, str(exc)) from None


@router.post("/servers/{name}/scan")
async def scan(name: str, request: Request, p: Principal = Depends(require_owner)) -> dict:
    try:
        return {"fingerprint": await S.scan(request.app.state, name)}
    except S.NotFound:
        raise _not_found() from None
    except TransportError as exc:
        raise HTTPException(502, str(exc)) from None


@router.post("/servers/{name}/confirm")
async def confirm(name: str, body: ConfirmBody, request: Request, p: Principal = Depends(require_owner)) -> dict:
    try:
        row, info = await S.confirm(request.app.state, name, body.fingerprint)
    except S.NotFound:
        raise _not_found() from None
    except S.Conflict as exc:
        raise HTTPException(409, str(exc)) from None
    except TransportError as exc:
        raise HTTPException(502, str(exc)) from None
    return {**row, "info": info}


@router.post("/servers/{name}/test")
async def test_connection(name: str, request: Request, p: Principal = Depends(require_owner)) -> dict:
    try:
        return await S.test(request.app.state, name)
    except S.NotFound:
        raise _not_found() from None
    except S.Conflict as exc:
        raise HTTPException(409, str(exc)) from None


@router.put("/servers/{name}")
async def set_teamai_url(name: str, body: UrlBody, request: Request, p: Principal = Depends(require_owner)) -> dict:
    state = request.app.state
    if not S.valid_name(name):
        raise _not_found()
    async with S.lock(state, name):
        if await state.run_store.deploy_server_get(name) is None:
            raise _not_found()
        await state.run_store.deploy_server_update(name, teamai_url=body.teamai_url)
        return S.public_row(await state.run_store.deploy_server_get(name))


@router.delete("/servers/{name}", status_code=204)
async def delete_server(name: str, request: Request, p: Principal = Depends(require_owner)) -> Response:
    state = request.app.state
    if not S.valid_name(name):
        raise _not_found()
    async with S.lock(state, name):
        try:
            gone = await state.run_store.deploy_server_delete(name)
        except ValueError:
            raise HTTPException(409, f"{name} still has deployments: remove them first") from None
        if not gone:
            raise _not_found()
        S.pin_path(state, name).unlink(missing_ok=True)
    return Response(status_code=204)


@router.post("/local/setup")
async def setup_local(request: Request, p: Principal = Depends(require_owner)) -> dict:
    try:
        return await S.setup_local(request.app.state)
    except (S.NoPolkitAgent, S.Busy) as exc:
        raise HTTPException(409, str(exc)) from None
    except TransportError as exc:
        raise HTTPException(500, str(exc)) from None
