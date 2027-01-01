import asyncio
import logging
import re
from typing import Literal

from fastapi import Depends, HTTPException, Request, Response, WebSocket
from pydantic import BaseModel

from app.browser_sessions import Session

log = logging.getLogger(__name__)

Identity = Literal["owner", "operator"]
SESSION_COOKIE = "teamai_session"  # one half of a browser's sign-in; the page key is the other (app/browser_sessions.py)
OLD_COOKIE = "harness_owner"  # held the owner token until 0.5.0: no longer read, and deleted wherever it still is
KEY_HEADER = "x-teamai-key"
WS_PROTOCOL = "teamai"  # what a socket that gives the page key as a subprotocol is answered with
WS_KEY_PREFIX = "teamai-key."
# A picture, a video or a download link sends no header: these routes, and no others, take the media key instead.
MEDIA_PATHS = re.compile(r"/api/(workflows/[^/]+/(storage/[^/]+/(files|thumbs)/.+|files/[^/]+)|packages/[^/]+/[^/]+/archive)")
SIGN_IN_MAX_AGE = 30 * 24 * 3600  # survives a browser close; device approval guards remote use
DEVICE_COOKIE = "harness_device"
DEVICE_COOKIE_MAX_AGE = 400 * 24 * 3600
WS_DEVICE_REFUSED = 4409  # pending or denied, at the handshake or when denied while open
WS_DEVICE_FORGOTTEN = 4410  # forgotten while open
WS_SIGNED_OUT = 4401  # nobody signed in, or signed out while open


class Principal(BaseModel):
    kind: Identity
    slug: str | None = None  # operator principals carry their workflow slug
    via: Literal["local", "remote"] = "local"  # "remote": the owner on the phone's token
    box: str | None = None  # a box agent: an operator principal bound to this box path of its workflow
    device: str | None = None  # an owner on another device: its approved device id


def token_from(conn: Request | WebSocket) -> str | None:
    """A real token: the Bearer header, then (WebSocket only) the `token` query param. Never a browser's sign-in."""
    auth = conn.headers.get("authorization", "")
    scheme, _, value = auth.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip()
    if isinstance(conn, WebSocket):
        return conn.query_params.get("token") or None
    return None


SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
SESSION_KEY = "teamai.session"  # in the scope: the id of the browser session a request is signed in with


def session_of(conn: Request | WebSocket) -> str | None:
    return conn.scope.get(SESSION_KEY)


def _browser_session(conn: Request | WebSocket) -> Session | None:
    """The sign-in of a browser: its cookie, which every port of this host gets, and with it the page key, which only
    TeamAI's own page has."""
    cookie = conn.cookies.get(SESSION_COOKIE)
    if not cookie:
        return None
    sessions = conn.app.state.browser_sessions
    if isinstance(conn, WebSocket):
        offered = [p for p in conn.scope.get("subprotocols") or [] if p.startswith(WS_KEY_PREFIX)]
        return sessions.find(cookie, offered[0].removeprefix(WS_KEY_PREFIX)) if offered else None
    if key := conn.headers.get(KEY_HEADER):
        return sessions.find(cookie, key)
    if conn.method in ("GET", "HEAD") and MEDIA_PATHS.fullmatch(conn.scope["path"]):
        return sessions.find(cookie, conn.query_params.get("media"), "media")
    return None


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
    if token := token_from(conn):
        found = conn.app.state.tokens.resolve(token)
        if found is not None and found.kind == "operator" and not from_this_machine(conn):
            return None
        return found
    session = _browser_session(conn)
    if session is None:
        return None
    if not origin_allowed(conn):
        if isinstance(conn, Request):
            raise HTTPException(status_code=403, detail="origin not allowed")
        return None
    conn.scope[SESSION_KEY] = session.id
    return Principal(kind="owner", via=session.via)


def _denied_device(conn: Request | WebSocket) -> bool:
    """A browser whose sign-in ended because the owner denied its device: it is told that, not to sign in again."""
    if not conn.cookies.get(SESSION_COOKIE) or not device_gated(conn):
        return False
    row = conn.app.state.devices.get(conn.cookies.get(DEVICE_COOKIE, ""))
    return row is not None and row["status"] == "denied"


def over_https(conn: Request | WebSocket) -> bool:
    """A cookie given over https is never sent over http. A proxy (tailscale serve) says what the browser used."""
    forwarded = conn.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return (forwarded or conn.url.scheme) in ("https", "wss")


def device_cookie_header(device: str, secure: bool = False) -> str:
    """The Set-Cookie value that gives a browser its device id."""
    r = Response()
    r.set_cookie(DEVICE_COOKIE, device, max_age=DEVICE_COOKIE_MAX_AGE, httponly=True, samesite="lax", path="/",
                 secure=secure)
    return r.headers["set-cookie"]


def device_gated(conn: Request | WebSocket) -> bool:
    """The device gate applies to an owner sign-in that is not from this machine (spec Part 4)."""
    return bool(conn.app.state.settings.device_approval) and not from_this_machine(conn)


def see_device(conn: Request | WebSocket, quiet: bool = False) -> tuple[str, str]:
    """(device id, status) of the browser behind `conn`; a new browser gets a pending record."""
    # The last hop is the one the proxy (tailscale serve) appended; earlier ones the client can write.
    forwarded = conn.headers.get("x-forwarded-for", "").split(",")[-1].strip()
    ip = forwarded or (conn.client.host if conn.client else None)
    return conn.app.state.devices.seen(
        conn.cookies.get(DEVICE_COOKIE), conn.headers.get("user-agent", ""),
        conn.headers.get("tailscale-user-login"), ip=ip, quiet=quiet,
    )


def _gate(conn: Request | WebSocket, found: Principal) -> tuple[Principal, str | None, str | None]:
    """(principal, refused status, device id the browser must be given). Only the owner is gated:
    operator and box tokens never resolve from another machine (_resolve refuses them)."""
    if found.kind != "owner" or not device_gated(conn):
        return found, None, None
    device, status = see_device(conn)
    if session := session_of(conn):
        conn.app.state.browser_sessions.bind(session, device)
    new = device if device != conn.cookies.get(DEVICE_COOKIE) else None
    if status != "allowed":
        return found, status, new
    return found.model_copy(update={"device": device}), None, new


AGENT_PREFIX = "/api/agent/"


async def principal(request: Request) -> Principal:
    found = _resolve(request)
    if found is None:
        if _denied_device(request):
            raise HTTPException(status_code=403, detail={"error": "device_denied"})
        raise HTTPException(status_code=401, detail="not signed in")
    found, refused, new = _gate(request, found)
    if refused is not None:
        headers = {"set-cookie": device_cookie_header(new, over_https(request))} if new else None
        raise HTTPException(status_code=403, detail={"error": f"device_{refused}"}, headers=headers)
    # Deny by default: a box agent's token reaches the agent API and nothing else. The path is
    # the one the router matches on (scope path, no normalising), so `..` cannot step out of it.
    if found.box is not None and not request.scope["path"].startswith(AGENT_PREFIX):
        raise HTTPException(status_code=403, detail="box agents use /api/agent only")
    return found


async def principal_ws(ws: WebSocket) -> Principal | None:
    """Call it right after accept. None when refused, and the socket is already closed: 4401 for
    nobody (a box agent is nobody here: no WebSocket is part of the agent API), 4409 for a device
    that is pending or denied. An allowed device's socket is closed by the server when the device
    is denied (4409) or forgotten (4410) while it is open."""
    found = _resolve(ws)
    if found is None or found.box is not None:
        await ws.close(code=WS_DEVICE_REFUSED if found is None and _denied_device(ws) else 4401)
        return None
    found, refused, _ = _gate(ws, found)
    if refused is not None:
        await ws.close(code=WS_DEVICE_REFUSED)
        return None
    session = session_of(ws)
    if found.device is not None or session is not None:
        cutoff = ws.scope.get(CUTOFF_KEY)
        if cutoff is None:  # every socket goes through DeviceCutoff; without it, refuse rather than leak
            log.error("socket %s has no device cutoff: refused", ws.url.path)
            await ws.close(code=WS_DEVICE_REFUSED)
            return None
        devices, device = ws.app.state.devices, found.device

        def why() -> int:  # a device that is denied or forgotten ends its sessions too: whichever comes first says so
            row = devices.get(device) if device is not None else None
            if device is None or row is not None and row["status"] == "allowed":
                return WS_SIGNED_OUT
            return WS_DEVICE_FORGOTTEN if row is None else WS_DEVICE_REFUSED

        if device is not None:
            cutoff.watch(devices.watch(device), why)
        if session is not None:
            cutoff.watch(ws.app.state.browser_sessions.watch(session), why)
    return found


async def owner_ws(ws: WebSocket) -> Principal | None:
    """`principal_ws`, for a socket only the owner may open: anyone else is closed with 4403."""
    who = await principal_ws(ws)
    if who is not None and who.kind != "owner":
        await ws.close(code=4403)
        return None
    return who


CUTOFF_KEY = "harness.device_cutoff"


class _Cutoff:
    """One socket's receive and send, which can be cut: then a close goes to the client, the
    handler's later sends go nowhere and its receives see a disconnect, so its own loop ends."""

    def __init__(self, receive, send):
        self._receive, self._send = receive, send
        self._cut = asyncio.Event()
        self._closed = False  # a close has gone to the client
        self._code = WS_DEVICE_REFUSED
        self._tasks: list[asyncio.Task] = []

    def watch(self, event: asyncio.Event, code) -> None:
        self._tasks.append(asyncio.create_task(self._wait(event, code)))

    async def _wait(self, event: asyncio.Event, code) -> None:
        await event.wait()
        if self._cut.is_set():
            return
        self._code = code()
        self._cut.set()
        if not self._closed:
            self._closed = True
            try:
                await self._send({"type": "websocket.close", "code": self._code, "reason": ""})
            except Exception:  # noqa: BLE001 - the client may be gone already
                pass

    async def receive(self):
        if not self._tasks:  # not watched: straight through
            return await self._receive()
        if self._cut.is_set():
            return {"type": "websocket.disconnect", "code": self._code}
        getter = asyncio.ensure_future(self._receive())
        cut = asyncio.ensure_future(self._cut.wait())
        try:
            await asyncio.wait({getter, cut}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            cut.cancel()
            if not getter.done():
                getter.cancel()
        if getter.done() and not getter.cancelled():
            return getter.result()
        return {"type": "websocket.disconnect", "code": self._code}

    async def send(self, message) -> None:
        if self._closed:
            return
        if message.get("type") == "websocket.close":
            self._closed = True
        await self._send(message)

    def stop(self) -> None:
        for task in self._tasks:
            task.cancel()  # it only waits on an Event: nothing to clean up, so no await here


class DeviceCutoff:
    """ASGI middleware: every WebSocket gets a _Cutoff that principal_ws arms for an approved device and a browser's
    sign-in, so Deny, Forget and a sign-out close the sockets they have open. It also answers a browser that gives its
    page key as a subprotocol, which wants one of its own back: never the key."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "websocket":
            return await self.app(scope, receive, send)
        cutoff = _Cutoff(receive, send)
        scope[CUTOFF_KEY] = cutoff
        answer = WS_PROTOCOL if WS_PROTOCOL in (scope.get("subprotocols") or []) else None

        async def sending(message):
            if answer and message.get("type") == "websocket.accept" and not message.get("subprotocol"):
                message = {**message, "subprotocol": answer}
            await cutoff.send(message)

        try:
            await self.app(scope, cutoff.receive, sending)
        finally:
            cutoff.stop()


class OldCookie:
    """ASGI middleware: deletes the cookie of 0.5.0 and older, which held the owner token, from a browser that still
    sends it. Every other port of this host gets it too."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not any(
                k == b"cookie" and OLD_COOKIE.encode() + b"=" in v for k, v in scope["headers"]):
            return await self.app(scope, receive, send)

        async def sending(message):
            if message["type"] == "http.response.start":
                gone = f"{OLD_COOKIE}=; Max-Age=0; Path=/; HttpOnly; SameSite=lax".encode()
                message = {**message, "headers": [*message.get("headers", []), (b"set-cookie", gone)]}
            await send(message)

        await self.app(scope, receive, sending)


def require_owner(p: Principal = Depends(principal)) -> Principal:
    if p.kind != "owner":
        raise HTTPException(status_code=403, detail="owner only")
    return p


def _forbid_other_slug(p: Principal, slug: str) -> None:
    if p.kind == "operator" and p.slug != slug:
        raise HTTPException(403, "operator token is bound to another workflow")


def require_same_slug(slug_param: str = "slug", reserved: str | None = None):
    """Reads: an operator may only touch the workflow its token is bound to, and never the `reserved` key
    (a workflow made before that name was reserved still has an Operator token bound to it)."""

    def dep(request: Request, p: Principal = Depends(principal)) -> Principal:
        slug = request.path_params[slug_param]
        if reserved is not None and p.kind == "operator" and slug == reserved:
            raise HTTPException(403, f"{reserved!r} is reserved: an Operator never reaches it")
        _forbid_other_slug(p, slug)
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
