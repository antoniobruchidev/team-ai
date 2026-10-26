from typing import Literal

from fastapi import Depends, HTTPException, Request, WebSocket
from pydantic import BaseModel

Identity = Literal["owner", "operator"]
OWNER_COOKIE = "harness_owner"


class Principal(BaseModel):
    kind: Identity
    slug: str | None = None  # operator principals carry their workflow slug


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


def _resolve(conn: Request | WebSocket) -> Principal | None:
    token = token_from(conn)
    return conn.app.state.tokens.resolve(token) if token else None


async def principal(request: Request) -> Principal:
    found = _resolve(request)
    if found is None:
        raise HTTPException(status_code=401, detail="not signed in")
    return found


async def principal_ws(ws: WebSocket) -> Principal | None:
    """None when nobody; the caller closes with code 4401."""
    return _resolve(ws)


def require_owner(p: Principal = Depends(principal)) -> Principal:
    if p.kind != "owner":
        raise HTTPException(status_code=403, detail="owner only")
    return p
