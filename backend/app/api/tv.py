"""Casting the canvas to a TV: tokens that read one workflow and nothing else."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, WebSocket
from pydantic import BaseModel

from app.api import handed, runs, storage
from app.api.identity import Principal, require_owner
from app.superop.key import KEY

router = APIRouter()  # owner routes: mounted behind `principal`
tv_router = APIRouter()  # TV-token routes: mounted WITHOUT `principal`, each guarded by tv_slug
ws_router = APIRouter()


def tv_slug(conn: Request | WebSocket) -> str | None:
    """The workflow a TV token names: Bearer header or `tv` query parameter only (never the owner
    cookie, never `token=`)."""
    auth = conn.headers.get("authorization", "")
    scheme, _, value = auth.partition(" ")
    token = value.strip() if scheme.lower() == "bearer" and value.strip() else conn.query_params.get("tv")
    return conn.app.state.tv_tokens.resolve(token or None)


class IssueBody(BaseModel):
    slug: str


class RevokeBody(BaseModel):
    token: str


@router.post("/tv/token")
def issue_token(body: IssueBody, request: Request, _: Principal = Depends(require_owner)) -> dict:
    if body.slug == KEY:  # super's files never reach a TV
        raise HTTPException(404, "workflow not found")
    try:
        request.app.state.workflow_store.load(body.slug)
    except (FileNotFoundError, ValueError):
        raise HTTPException(404, "workflow not found")
    token, left = request.app.state.tv_tokens.issue(body.slug)
    return {"token": token, "expires_in": left}


@router.delete("/tv/token", status_code=204)
def revoke_token(body: RevokeBody, request: Request, _: Principal = Depends(require_owner)) -> Response:
    request.app.state.tv_tokens.revoke(body.token)
    return Response(status_code=204)


def _slug(request: Request) -> str:
    slug = tv_slug(request)
    if slug is None:
        raise HTTPException(401, "not authorised")
    return slug


@tv_router.get("/tv/storage/{node_id}/files/{path:path}")
async def tv_download(node_id: str, path: str, request: Request):
    return await storage.download(_slug(request), node_id, path, request)


@tv_router.get("/tv/storage/{node_id}/thumbs/{path:path}")
async def tv_thumb(node_id: str, path: str, request: Request):
    return await storage.thumb(_slug(request), node_id, path, request)


@tv_router.get("/tv/files/{file_id}")
async def tv_file(file_id: str, request: Request):
    return await handed.get_file(_slug(request), file_id, request)


@tv_router.get("/tv/runs/{run_id}/blobs/{blob_id}")
async def tv_blob(run_id: str, blob_id: str, request: Request) -> dict:
    slug = _slug(request)
    try:
        run = await request.app.state.run_store.get_run(run_id)
    except KeyError:
        raise HTTPException(404, "run not found")
    if run.workflow_slug != slug:
        raise HTTPException(404, "run not found")
    return await runs.get_blob(run_id, blob_id, request)
