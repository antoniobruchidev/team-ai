"""The deployer's servers (add one, prepare it with the setup script, pin its host key, test it) and
its operations: the owner's deploy, update, push and remove clicks, each its own approval, and stop
and start, which need none."""

import asyncio
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, ValidationError, field_validator

from app.api.identity import Principal, principal, require_owner, require_same_slug
from app.deployer import servers as S
from app.deployer.entries import FolderEntry, ServiceEntry
from app.deployer import folders as server_folders
from app.deployer.inputs import DeployRefused, deploy_inputs, summary
from app.deployer.listener import PORT_MAX, PORT_MIN, PortInUse
from app.deployer.ops import NotDeployed, NotReachable, OperationRunning, can_start, update_above, update_plan
from app.deployer.proposals import AgentsChoice, hook_destinations, needs_approval
from app.deployer.transport import TransportError, check_address
from app.library.proposals import ApprovalRefused, ProposalDecided, ProposalError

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
async def list_servers(request: Request, p: Principal = Depends(principal)) -> list[dict]:
    """An Operator sees names and states only, from the stored rows: no address, no key, and no
    call to any server (this machine's state would need one, so it is "unknown" there)."""
    stored = await request.app.state.run_store.deploy_servers_list()
    if p.kind != "owner":
        return [*({"name": r["name"], "state": r["state"]} for r in stored), {"name": S.LOCAL, "state": "unknown"}]
    store = request.app.state.run_store
    rows = [{**S.public_row(r), "services": await store.deploy_server_services(r["name"]),
             "folders": await store.deploy_server_folders(r["name"])} for r in stored]
    return [*rows, {"name": S.LOCAL, "state": await S.local_state()}]


class ServiceBody(BaseModel):
    model_config = {"extra": "forbid"}

    address: str | None = None
    takes_key: bool = False
    absent: bool = False


@router.put("/servers/{name}/services/{id}")
async def put_service(name: str, id: str, body: ServiceBody, request: Request,
                      p: Principal = Depends(require_owner)) -> dict:
    state = request.app.state
    if not S.valid_name(name):
        raise _not_found()
    try:
        entry = ServiceEntry(id=id, **body.model_dump())
    except ValidationError as e:
        raise HTTPException(422, "; ".join(err["msg"].removeprefix("Value error, ") for err in e.errors())) from None
    async with S.lock(state, name):
        if await state.run_store.deploy_server_get(name) is None:
            raise _not_found()
        await state.run_store.deploy_server_service_put(name, entry.model_dump())
    return entry.model_dump()


@router.delete("/servers/{name}/services/{id}")
async def delete_service(name: str, id: str, request: Request, p: Principal = Depends(require_owner)) -> Response:
    state = request.app.state
    if not S.valid_name(name):
        raise _not_found()
    async with S.lock(state, name):
        if not await state.run_store.deploy_server_service_delete(name, id):
            raise HTTPException(404, "no such service on this server")
    return Response(status_code=204)


async def _forget_copies(state, server: str, folder: str | None = None) -> None:
    """Remove the local copies of a server's folder (all its folders when None), after the store
    changed: through the run manager's ServerFolders, which waits for a refresh running now; the
    lockless removal where there is none. Outside the server's lock: a refresh can take long."""
    folders = getattr(getattr(state, "run_manager", None), "server_folders", None)
    if folders is not None:
        await folders.forget(server, folder)
    else:
        await asyncio.to_thread(server_folders.forget, state.settings, server, folder)


class FolderBody(BaseModel):
    model_config = {"extra": "forbid"}

    path: str


@router.put("/servers/{name}/folders/{folder}")
async def put_folder(name: str, folder: str, body: FolderBody, request: Request,
                     p: Principal = Depends(require_owner)) -> dict:
    state = request.app.state
    if not S.valid_name(name):
        raise _not_found()
    try:
        entry = FolderEntry(name=folder, path=body.path)
    except ValidationError as e:
        raise HTTPException(422, "; ".join(err["msg"].removeprefix("Value error, ") for err in e.errors())) from None
    async with S.lock(state, name):
        if await state.run_store.deploy_server_get(name) is None:
            raise _not_found()
        before = next((f for f in await state.run_store.deploy_server_folders(name) if f["name"] == folder), None)
        await state.run_store.deploy_server_folder_put(name, entry.model_dump())
    if before is not None and before["path"] != entry.path:  # the copy is of the old path
        await _forget_copies(state, name, folder)
    return entry.model_dump()


@router.delete("/servers/{name}/folders/{folder}")
async def delete_folder(name: str, folder: str, request: Request, p: Principal = Depends(require_owner)) -> Response:
    state = request.app.state
    if not S.valid_name(name):
        raise _not_found()
    async with S.lock(state, name):
        if not await state.run_store.deploy_server_folder_delete(name, folder):
            raise HTTPException(404, "no such folder on this server")
    await _forget_copies(state, name, folder)  # its copy is not used again
    return Response(status_code=204)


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
    await _forget_copies(state, name)  # every folder's copy
    return Response(status_code=204)


@router.post("/local/setup")
async def setup_local(request: Request, p: Principal = Depends(require_owner)) -> dict:
    try:
        return await S.setup_local(request.app.state)
    except (S.NoPolkitAgent, S.Busy) as exc:
        raise HTTPException(409, str(exc)) from None
    except TransportError as exc:
        raise HTTPException(500, str(exc)) from None


# ------------------------------------------------------------------ operations (Task 8)

class _Call(BaseModel):
    server: str = Field(max_length=100)
    slug: str = Field(min_length=1, max_length=100)


class DeployCall(_Call):
    version: int = Field(ge=1)
    listen_tailnet: bool = False
    agents: AgentsChoice | None = None
    keys: dict[str, str] | None = None


class UpdateCall(_Call):
    version: int = Field(ge=1)
    keys: dict[str, str] | None = None


class PushCall(_Call):
    keys: dict[str, str] | None = None  # name -> the value pasted; only the names are stored
    destinations: bool = False
    rotate_hook: bool = False


async def _read(request: Request, model: type[BaseModel]):
    """By hand: FastAPI's own 422 echoes the request body, which holds the pasted keys."""
    try:
        return model.model_validate_json(await request.body())
    except ValidationError as exc:
        where = sorted({".".join(str(p) for p in e["loc"][:1]) or "body" for e in exc.errors()})
        raise HTTPException(422, f"not valid: {', '.join(where)}") from None


async def _submit_and_approve(request: Request, slug: str, kind: str, body: dict,
                              keys: dict[str, str] | None = None, agents: dict | None = None) -> dict:
    """The owner's click is the approval: the proposal is submitted and approved in one request,
    recorded for history but paging nobody and waking no Operator. One the Deployer refuses is
    rejected with the reason, so no click leaves a pending proposal."""
    state = request.app.state
    if not needs_approval(kind):  # a later loosening: straight to the Deployer
        try:
            result = await state.proposals.extra_kinds[kind].apply(
                {"workflow_slug": slug, "body": body}, keys=keys, agents=agents)
        except ApprovalRefused as exc:
            raise HTTPException(exc.status, exc.detail) from None
        return {"status": "applied", "result": result}
    svc = state.proposals
    try:
        sub = await svc.submit(slug, kind, body, page=False)
    except DeployRefused as exc:
        raise HTTPException(422, {"problems": exc.problems}) from None
    except TransportError as exc:  # the server did not answer: nothing was submitted
        raise HTTPException(502, str(exc)) from None
    except (ProposalError, ValidationError) as exc:
        raise HTTPException(422, str(exc)) from None
    try:
        return await svc.decide(sub["id"], True, None, "canvas", keys=keys, agents=agents, notify=False)
    except ApprovalRefused as exc:
        if not exc.final:  # a final refusal was rejected by the decision itself
            try:
                await svc.decide(sub["id"], False, f"not applied: {exc}", "canvas", notify=False)
            except ProposalDecided:  # decided meanwhile by someone else
                raise HTTPException(409, "the proposal is already decided") from None
        raise HTTPException(exc.status, exc.detail) from None
    except ProposalDecided:
        raise HTTPException(409, "the proposal is already decided") from None
    except BaseException as exc:  # anything else: the click still leaves no pending proposal
        await asyncio.shield(_reject_quietly(svc, sub["id"], f"not applied: {type(exc).__name__}"))
        raise


async def _reject_quietly(svc, pid: int, reason: str) -> None:
    try:
        await svc.decide(pid, False, reason, "canvas", notify=False)
    except Exception:  # noqa: BLE001 - decided meanwhile, or the store failed: the first error is the one to raise
        pass


@router.post("/deploy")
async def deploy(request: Request, p: Principal = Depends(require_owner)) -> dict:
    b = await _read(request, DeployCall)
    agents = b.agents.model_dump() if b.agents else None
    body = {"server": b.server, "version": b.version, "listen_tailnet": b.listen_tailnet,
            "agents_provider": agents["provider"] if agents else None,
            "agents_model": agents["model"] if agents else None}
    return await _submit_and_approve(request, b.slug, "deploy", body, b.keys, agents)


@router.post("/update")
async def update(request: Request, p: Principal = Depends(require_owner)) -> dict:
    b = await _read(request, UpdateCall)
    return await _submit_and_approve(request, b.slug, "update", {"server": b.server, "version": b.version}, b.keys)


@router.post("/push")
async def push(request: Request, p: Principal = Depends(require_owner)) -> dict:
    b = await _read(request, PushCall)
    body = {"server": b.server, "keys": sorted(b.keys or {}), "destinations": b.destinations,
            "rotate_hook": b.rotate_hook}
    return await _submit_and_approve(request, b.slug, "settings_push", body, b.keys)


@router.post("/remove")
async def remove(request: Request, p: Principal = Depends(require_owner)) -> dict:
    b = await _read(request, _Call)
    return await _submit_and_approve(request, b.slug, "remove", {"server": b.server})


async def _service(request: Request, server: str, slug: str, verb: str) -> dict:
    deployer = request.app.state.deployer
    try:
        return await getattr(deployer, verb)(server, slug)
    except S.NotFound:
        raise HTTPException(404, f"{slug} is not deployed on {server}") from None
    except NotDeployed as exc:
        raise HTTPException(404, str(exc)) from None
    except OperationRunning as exc:
        raise HTTPException(409, str(exc)) from None
    except DeployRefused as exc:
        raise HTTPException(422, {"problems": exc.problems}) from None
    except TransportError as exc:
        raise HTTPException(502, str(exc)) from None


@router.post("/{server}/{slug}/stop")
async def stop(server: str, slug: str, request: Request, p: Principal = Depends(require_owner)) -> dict:
    return await _service(request, server, slug, "stop")  # no approval: stopping is harmless


@router.post("/{server}/{slug}/start")
async def start(server: str, slug: str, request: Request, p: Principal = Depends(require_owner)) -> dict:
    return await _service(request, server, slug, "start")  # resumes only what was approved


@router.post("/{server}/{slug}/forget")
async def forget(server: str, slug: str, request: Request, p: Principal = Depends(require_owner)) -> dict:
    """Stop tracking a deployment whose server is gone for good; the server is never contacted."""
    try:
        await request.app.state.deployer.forget(server, slug)
    except (S.NotFound, NotDeployed):
        raise HTTPException(404, f"{slug} is not deployed on {server}") from None
    except OperationRunning as exc:
        raise HTTPException(409, str(exc)) from None
    except DeployRefused as exc:
        raise HTTPException(409, "; ".join(exc.problems)) from None
    return {"forgotten": f"{server}/{slug}"}


@router.get("/{server}/{slug}/size")
async def size(server: str, slug: str, request: Request, p: Principal = Depends(require_owner)) -> dict:
    """The bytes of stored data a remove would delete, read from the server: the owner's confirmation shows it."""
    state = request.app.state
    if await state.run_store.deployment_get(server, slug) is None:
        raise HTTPException(404, f"{slug} is not deployed on {server}")
    try:
        return {"data_bytes": await state.deployer.size(server, slug)}
    except NotDeployed as exc:
        raise HTTPException(404, str(exc)) from None
    except (TransportError, ValueError) as exc:
        raise HTTPException(502, str(exc)) from None


async def _read_runs(request: Request, p: Principal, server: str, slug: str, run_id: str | None) -> dict:
    """The answer, and every refusal's text, with no server address in it; the Operator's also
    without any other IP."""
    state = request.app.state
    ips = p.kind != "owner"

    async def hide(value):
        return await S.hide_for_operator(state, value, ips)

    try:
        answer = await state.deployer.operator_read(server, slug, run_id, owner=not ips)
    except NotDeployed as exc:
        raise HTTPException(404, await hide(str(exc))) from None
    except NotReachable as exc:
        raise HTTPException(409, await hide(str(exc))) from None
    except DeployRefused as exc:
        raise HTTPException(422, {"problems": await hide(exc.problems)}) from None
    except TransportError as exc:
        raise HTTPException(502, await hide(str(exc))) from None
    return await hide(answer)


@router.get("/{server}/{slug}/runs")
async def runs(server: str, slug: str, request: Request, p: Principal = Depends(require_same_slug())) -> dict:
    """A deployed package's recent runs, read from its server: the Operator's too, for its own slug."""
    return await _read_runs(request, p, server, slug, None)


@router.get("/{server}/{slug}/runs/{run_id}")
async def run_events(server: str, slug: str, run_id: str, request: Request,
                     p: Principal = Depends(require_same_slug())) -> dict:
    """One run's events, read from its server."""
    return await _read_runs(request, p, server, slug, run_id)


@router.get("/deployments")
async def deployments(request: Request, p: Principal = Depends(principal)) -> list[dict]:
    """An Operator sees only its own workflow's deployments, with every server address, should an
    error or log line quote one, replaced by that server's name."""
    store = request.app.state.run_store
    operator = p.kind != "owner"
    out = []
    for row in await store.deployments_list():
        if operator and row["slug"] != p.slug:
            continue
        health = await store.package_instance_get(row["instance"]) if row.get("instance") else None
        extra = {}
        if not operator:
            held = request.app.state.webhook_secrets.holding(f"{row['server']}/{row['slug']}")
            extra = {"held": held,
                     "held_destinations": await hook_destinations(request.app.state, row, held) if held else [],
                     "can_start": can_start(row), "update_above": update_above(row)}
        out.append({**row, "health": health, **extra})
    if operator:
        rows = await store.deploy_servers_list()
        out = [{**r, "error": S.hide_in(r["error"], rows), "log": S.hide_in(r["log"], rows)} for r in out]
    return out


class ListenerBody(BaseModel):
    enabled: bool
    port: int | None = Field(default=None, ge=PORT_MIN, le=PORT_MAX)


def _listener(state) -> dict:
    wanted = state.deployer_settings.listener()
    return {**wanted, "running": state.server_listener.running}


@router.get("/listener")
async def get_listener(request: Request, p: Principal = Depends(require_owner)) -> dict:
    """The listener for servers: whether it is on, its port, and whether it is bound right now."""
    return _listener(request.app.state)


@router.put("/listener")
async def put_listener(body: ListenerBody, request: Request, p: Principal = Depends(require_owner)) -> dict:
    """On binds 0.0.0.0:<port> (or moves there) at once; off closes the socket. Kept for the next start."""
    state = request.app.state
    port = body.port
    if body.enabled:
        if port is None:
            raise HTTPException(422, "the listener needs a port")
        if port == state.settings.port:
            raise HTTPException(422, f"port {port} is TeamAI's own")
    elif port is None:
        port = state.deployer_settings.listener()["port"]
    try:
        await state.server_listener.apply(body.enabled, port, state.deployer_settings)
    except PortInUse as exc:
        raise HTTPException(409, str(exc)) from None
    return _listener(state)


@router.get("/preview")
async def preview(server: str, slug: str, version: int, request: Request, agents_provider: str | None = None,
                  p: Principal = Depends(require_owner)) -> dict:
    """What the deploy dialog shows: over a package deployed or stopped there, the update's text and
    the keys it asks for; else the deploy's."""
    state = request.app.state
    try:
        row = await state.run_store.deployment_get(server, slug) if S.valid_name(server) else None
        if row is not None and row["state"] in ("deployed", "stopped"):
            inp, text, keys = await update_plan(state, server, slug, version)
        else:
            # Without a provider yet, the dialog still learns which it may choose (`agent_providers`).
            inp = await deploy_inputs(state, server, slug, version, agents_provider=agents_provider,
                                      agents_on_approval=agents_provider is None)
            text, keys = summary(inp, None), inp.keys_needed
    except DeployRefused as exc:
        return {"summary": "", "keys_needed": [], "agent_providers": [], "agent_models": {}, "problems": exc.problems}
    except (NotDeployed, TransportError) as exc:
        return {"summary": "", "keys_needed": [], "agent_providers": [], "agent_models": {}, "problems": [str(exc)]}
    return {"summary": text, "keys_needed": keys, "agent_providers": inp.agent_providers,
            "agent_models": inp.agent_models, "problems": []}


@router.get("/{server}/{slug}/hook-secret")
async def hook_secret(server: str, slug: str, request: Request, p: Principal = Depends(require_owner)) -> dict:
    secret = request.app.state.deploy_secrets.get(f"{server}/{slug}")
    if secret is None:
        raise HTTPException(404, "no webhook secret for this deployment")
    return {"secret": secret}
