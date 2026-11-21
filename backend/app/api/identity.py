from typing import Literal

from fastapi import Depends, HTTPException, Request, WebSocket
from pydantic import BaseModel

Identity = Literal["owner", "operator"]
OWNER_COOKIE = "harness_owner"


class Principal(BaseModel):
    kind: Identity
    slug: str | None = None  # operator principals carry their workflow slug
    via: Literal["local", "remote"] = "local"  # "remote": the owner on the phone's token
    box: str | None = None  # a box agent: an operator principal bound to this box path of its workflow


def token_from(conn: Request | WebSocket) -> str | None:
    """Bearer header, then the owner cookie, then (WebSocket only) the `token` query param."""
    auth = conn.headers.get("authorization", "")
    scheme, _, value = auth.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    if cookie := conn.cookies.get(OWNER_COOKIE):
        return cookie
    if isinstance(conn, WebSocket):
        return conn.query_params.get("token") or None
    return None


SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _cookie_only(conn: Request | WebSocket) -> bool:
    """True when the cookie is the credential (no Bearer header, no WebSocket token param)."""
    auth = conn.headers.get("authorization", "")
    if auth.lower().startswith("bearer ") and auth[7:].strip():
        return False
    if isinstance(conn, WebSocket) and conn.query_params.get("token"):
        return False
    return bool(conn.cookies.get(OWNER_COOKIE))


def origin_allowed(conn: Request | WebSocket) -> bool:
    """A browser sends Origin on cross-origin requests and on every WebSocket handshake.
    When the cookie is the credential, only the app's own origins may use it for anything
    but a safe read; a request with no Origin header (curl, same-origin GET) passes."""
    origin = conn.headers.get("origin")
    if origin is None:
        return True
    if isinstance(conn, Request) and conn.method in SAFE_METHODS:
        return True
    origin = origin.rstrip("/")
    if origin in set(conn.app.state.settings.allowed_origins):
        return True
    # The page's own origin, by host only: behind `tailscale serve` TLS ends at the proxy,
    # so the browser's https Origin meets an http request and a possibly rewritten Host.
    origin_host = origin.partition("://")[2]
    hosts = {conn.headers.get("host"), conn.headers.get("x-forwarded-host")}
    return bool(origin_host) and origin_host in hosts


FORWARDED_HEADERS = ("x-forwarded-for", "forwarded", "tailscale-user-login")


def from_this_machine(conn: Request | WebSocket) -> bool:
    """True for a direct connection from an allowed host: a proxy (tailscale serve) adds
    forwarding headers and connects from loopback, so those are refused as well."""
    if any(h in conn.headers for h in FORWARDED_HEADERS):
        return False
    return conn.client is not None and conn.client.host in conn.app.state.settings.operator_hosts


def _resolve(conn: Request | WebSocket) -> Principal | None:
    token = token_from(conn)
    if not token:
        return None
    if _cookie_only(conn) and not origin_allowed(conn):
        if isinstance(conn, Request):
            raise HTTPException(status_code=403, detail="origin not allowed")
        return None
    found = conn.app.state.tokens.resolve(token)
    if found is not None and found.kind == "operator" and not from_this_machine(conn):
        return None
    return found


AGENT_PREFIX = "/api/agent/"


async def principal(request: Request) -> Principal:
    found = _resolve(request)
    if found is None:
        raise HTTPException(status_code=401, detail="not signed in")
    # Deny by default: a box agent's token reaches the agent API and nothing else. The path is
    # the one the router matches on (scope path, no normalising), so `..` cannot step out of it.
    if found.box is not None and not request.scope["path"].startswith(AGENT_PREFIX):
        raise HTTPException(status_code=403, detail="box agents use /api/agent only")
    return found


async def principal_ws(ws: WebSocket) -> Principal | None:
    """None when nobody; the caller closes with code 4401. A box agent is nobody here: no
    WebSocket is part of the agent API."""
    found = _resolve(ws)
    if found is not None and found.box is not None:
        return None
    return found


def require_owner(p: Principal = Depends(principal)) -> Principal:
    if p.kind != "owner":
        raise HTTPException(status_code=403, detail="owner only")
    return p


def _forbid_other_slug(p: Principal, slug: str) -> None:
    if p.kind == "operator" and p.slug != slug:
        raise HTTPException(403, "operator token is bound to another workflow")


def require_same_slug(slug_param: str = "slug"):
    """Reads: an operator may only touch the workflow its token is bound to."""

    def dep(request: Request, p: Principal = Depends(principal)) -> Principal:
        _forbid_other_slug(p, request.path_params[slug_param])
        return p

    return dep


async def _refuse_in_monitor(request: Request, p: Principal, slug: str) -> None:
    if p.kind != "operator":
        return
    settings = await request.app.state.run_store.get_workflow_settings(slug)
    if settings["operator_mode"] == "monitor":
        raise HTTPException(
            403,
            {
                "error": "monitor_mode",
                "mode": "monitor",
                "attempted": f"{request.method} {request.url.path}",
                "hint": "only the owner can switch the mode, from the canvas",
            },
        )


def require_write(slug_param: str = "slug"):
    """Mutations: owner always; operator only on its own slug and not in monitor mode."""

    async def dep(request: Request, p: Principal = Depends(principal)) -> Principal:
        slug = request.path_params[slug_param]
        _forbid_other_slug(p, slug)
        await _refuse_in_monitor(request, p, slug)
        return p

    return dep


async def _run_slug(request: Request, run_id: str) -> str:
    try:
        return (await request.app.state.run_store.get_run(run_id)).workflow_slug
    except KeyError:
        raise HTTPException(404, "run not found")


def _note_run_call(request: Request, p: Principal, slug: str, run_id: str) -> None:
    """An operator call naming a run acknowledges that run's delivered wakes."""
    if p.kind == "operator":
        request.app.state.wake.note_run_call(slug, run_id)


def require_same_slug_for_run(run_param: str = "run_id"):
    async def dep(request: Request, p: Principal = Depends(principal)) -> Principal:
        if p.kind == "operator":
            run_id = request.path_params[run_param]
            slug = await _run_slug(request, run_id)
            _forbid_other_slug(p, slug)
            _note_run_call(request, p, slug, run_id)
        return p

    return dep


def require_write_for_run(run_param: str = "run_id"):
    async def dep(request: Request, p: Principal = Depends(principal)) -> Principal:
        run_id = request.path_params[run_param]
        slug = await _run_slug(request, run_id)
        _forbid_other_slug(p, slug)
        _note_run_call(request, p, slug, run_id)  # a refused call still shows the wake was read
        await _refuse_in_monitor(request, p, slug)
        return p

    return dep
