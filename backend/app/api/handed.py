"""Files the Operator hands the owner (see app/operator/handed.py)."""
from __future__ import annotations

import base64
import binascii
import os

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from app.api.identity import Principal, principal, require_owner, require_same_slug
from app.operator.handed import FILE_MAX, kind_of
from app.superop.key import KEY

router = APIRouter()

NOSNIFF = {"X-Content-Type-Options": "nosniff"}
TYPES = {
    "md": "text/markdown; charset=utf-8",
    "text": "text/plain; charset=utf-8",
    "html": "text/html; charset=utf-8",
}
IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
KINDS_TEXT = "md, text, html, png, jpg, jpeg, webp, gif"


class HandBody(BaseModel):
    path: str
    title: str | None = None
    content_b64: str


def _known(request: Request, slug: str) -> None:
    if slug == KEY:  # the super-operator's files: it is not a workflow
        return
    try:
        request.app.state.workflow_store.load(slug)
    except (FileNotFoundError, ValueError):
        raise HTTPException(404, "workflow not found")


@router.post("/workflows/{slug}/files", status_code=201, dependencies=[Depends(require_same_slug(reserved=KEY))])
async def hand_file(slug: str, body: HandBody, request: Request, response: Response) -> dict:
    if slug == KEY:  # only the super-operator hands files under its key, on its own route
        raise HTTPException(404, "workflow not found")
    _known(request, slug)
    return store_file(request, slug, body, response)


def store_file(request: Request, slug: str, body: HandBody, response: Response) -> dict:
    """Checks, stores and announces a handed file under `slug`: the Operator's route and the super-operator's."""
    if len(body.content_b64) > FILE_MAX // 3 * 4 + 8:
        raise HTTPException(413, f"file too large (limit {FILE_MAX // 1024 // 1024} MB)")
    try:
        data = base64.b64decode(body.content_b64, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "content_b64 is not valid base64")
    if len(data) > FILE_MAX:
        raise HTTPException(413, f"file too large (limit {FILE_MAX // 1024 // 1024} MB)")
    if kind_of(body.path, data) is None:
        raise HTTPException(415, f"unsupported file type; handed files are {KINDS_TEXT}")
    title = (body.title or "").strip() or os.path.basename(body.path) or body.path
    entry = request.app.state.handed.put(slug, body.path, title, data)
    request.app.state.workflow_bus.publish(slug, {"type": "file_handed", "file": entry})
    response.headers.update(NOSNIFF)
    return entry


@router.get("/workflows/{slug}/files", dependencies=[Depends(require_same_slug(reserved=KEY))])
async def list_files(slug: str, request: Request, response: Response) -> list[dict]:
    _known(request, slug)
    response.headers.update(NOSNIFF)
    return request.app.state.handed.list(slug)


@router.get("/workflows/{slug}/files/{file_id}", dependencies=[Depends(require_same_slug(reserved=KEY))])
async def get_file(slug: str, file_id: str, request: Request) -> Response:
    _known(request, slug)
    try:
        entry, data = request.app.state.handed.content(slug, file_id)
    except KeyError:
        raise HTTPException(404, "file not found")
    headers = dict(NOSNIFF)
    if entry["kind"] == "image":
        ctype = IMAGES.get(os.path.splitext(entry["path"])[1].lower(), "application/octet-stream")
    else:
        ctype = TYPES[entry["kind"]]
    if entry["kind"] == "html":
        headers["Content-Disposition"] = "attachment"
    return Response(data, media_type=None, headers={**headers, "Content-Type": ctype})


@router.delete("/workflows/{slug}/files/{file_id}", status_code=204, dependencies=[Depends(require_owner)])
async def delete_file(slug: str, file_id: str, request: Request) -> Response:
    _known(request, slug)
    if not request.app.state.handed.remove(slug, file_id):
        raise HTTPException(404, "file not found")
    return Response(status_code=204, headers=NOSNIFF)
