"""Storage nodes' files: list, upload, download, delete, and the folders no workflow owns any more."""
from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse

from app.api.identity import require_owner, require_same_slug
from app.engine.runner import MIN_FREE_BYTES
from app.nodes.subprocess_runner import cap_text, tree_size
from app.sandbox.paths import managed_dir, refused_reason

router = APIRouter()

MAX_UPLOAD = 2 * 1024 ** 3  # per file
MAX_LISTED = 500
CHUNK = 1024 * 1024

KINDS = {
    "image": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".avif", ".tif", ".tiff", ".ico", ".heic"},
    "audio": {".mp3", ".wav", ".ogg", ".oga", ".flac", ".m4a", ".aac", ".opus", ".wma"},
    "video": {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".mpg", ".mpeg"},
    "text": {".txt", ".md", ".json", ".csv", ".tsv", ".log", ".yaml", ".yml", ".xml", ".html", ".htm",
             ".py", ".js", ".ts", ".css", ".ini", ".toml", ".sql", ".sh", ".rst"},
}


def kind_of(name: str) -> str:
    ext = os.path.splitext(name)[1].lower()
    return next((k for k, exts in KINDS.items() if ext in exts), "other")


def cap_message(cap_gb: float) -> str:
    return f"storage full (limit {cap_text(int(cap_gb * 1024 ** 3))})"


def _find(request: Request, slug: str, node_id: str):
    """(workflow, node, parsed config) of a Storage node, or 404."""
    state = request.app.state
    try:
        wf = state.workflow_store.load(slug)
    except (FileNotFoundError, ValueError):
        raise HTTPException(404, "workflow not found")
    node = next((n for n in wf.nodes if n.id == node_id and n.type == "storage"), None)
    if node is None:
        raise HTTPException(404, "storage node not found")
    return wf, node, state.registry.parse_config("storage", node.config)


def _managed_root(request: Request, slug: str, node_id: str) -> Path:
    """The managed folder's real path (it need not exist yet); 404 when it leads outside data/storage."""
    settings = request.app.state.settings
    root = Path(os.path.realpath(managed_dir(settings, slug, node_id)))
    base = Path(os.path.realpath(settings.data_dir / "storage"))
    if base not in root.parents:
        raise HTTPException(404, "storage folder not found")
    return root


def _readable_root(request: Request, wf, node, cfg, slug: str, node_id: str) -> Path:
    """The folder to list or serve from; a folder Storage must be approved and not refused."""
    if cfg.kind == "managed":
        return _managed_root(request, slug, node_id)
    state = request.app.state
    texts = state.registry.get("storage").code_texts(cfg)
    if not all(state.code_gate.is_approved(t) for t in texts):
        raise HTTPException(409, "the folder is not approved yet")
    real = Path(os.path.realpath(cfg.path))
    why = refused_reason(real, state.settings)
    if why:
        raise HTTPException(409, why)
    return real


def _scan(root: Path) -> tuple[list[dict], int]:
    entries: list[dict] = []
    stack = [str(root)]
    while stack:
        d = stack.pop()
        try:
            it = list(os.scandir(d))
        except OSError:
            continue
        for e in it:
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
                elif e.is_file(follow_symlinks=False):
                    st = e.stat(follow_symlinks=False)
                    rel = os.path.relpath(e.path, root)
                    entries.append({"name": rel, "size": st.st_size, "modified": st.st_mtime, "kind": kind_of(rel)})
            except OSError:
                continue
    entries.sort(key=lambda f: (-f["modified"], f["name"]))
    return entries[:MAX_LISTED], len(entries)


@router.get("/workflows/{slug}/storage/{node_id}/files", dependencies=[Depends(require_same_slug())])
async def list_files(slug: str, node_id: str, request: Request) -> dict:
    wf, node, cfg = _find(request, slug, node_id)
    root = _readable_root(request, wf, node, cfg, slug, node_id)
    if not root.is_dir():
        return {"files": [], "total": 0, "cut": False}
    files, total = await asyncio.to_thread(_scan, root)
    return {"files": files, "total": total, "cut": total > len(files)}


def _safe_name(raw: str | None) -> str:
    name = os.path.basename((raw or "").replace("\\", "/"))
    if not name or name.startswith(".") or "\x00" in name:
        raise HTTPException(422, "that file name is not allowed")
    return name


@router.post("/workflows/{slug}/storage/{node_id}/files", dependencies=[Depends(require_owner)])
async def upload(slug: str, node_id: str, file: UploadFile, request: Request) -> dict:
    wf, node, cfg = _find(request, slug, node_id)
    if cfg.kind != "managed":
        raise HTTPException(400, "files can only be added to a managed folder")
    name = _safe_name(file.filename)
    root = _managed_root(request, slug, node_id)
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(500, f"the storage folder cannot be made: {exc}")
    if shutil.disk_usage(root).free < MIN_FREE_BYTES:
        raise HTTPException(507, "not enough free disk (under 2 GB free)")
    target = root / name
    cap = int(cfg.cap_gb * 1024 ** 3)
    replaced = target.stat().st_size if target.is_file() and not target.is_symlink() else 0
    used = await asyncio.to_thread(tree_size, root) - replaced
    fd, tmp_name = tempfile.mkstemp(prefix=".upload-", dir=root)
    tmp = Path(tmp_name)
    written = 0
    try:
        with os.fdopen(fd, "wb") as out:
            while chunk := await file.read(CHUNK):
                written += len(chunk)
                if written > MAX_UPLOAD:
                    raise HTTPException(413, "file too large (limit 2 GB)")
                if used + written > cap:
                    raise HTTPException(413, cap_message(cfg.cap_gb))
                out.write(chunk)
        if target.is_symlink() or target.is_dir():
            raise HTTPException(409, "a folder or link with that name is in the way")
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return {"name": name, "size": written}


def _inside_file(root: Path, rel: str) -> Path:
    """The file at `rel` under `root`, after realpath; 404 when it is outside or not a file."""
    candidate = Path(os.path.realpath(root / rel))
    if root not in candidate.parents or not candidate.is_file():
        raise HTTPException(404, "file not found")
    return candidate


@router.get("/workflows/{slug}/storage/{node_id}/files/{path:path}", dependencies=[Depends(require_owner)])
async def download(slug: str, node_id: str, path: str, request: Request) -> FileResponse:
    wf, node, cfg = _find(request, slug, node_id)
    root = _readable_root(request, wf, node, cfg, slug, node_id)
    return FileResponse(_inside_file(root, path))


@router.delete("/workflows/{slug}/storage/{node_id}/files/{path:path}", status_code=204,
               dependencies=[Depends(require_owner)])
async def delete_file(slug: str, node_id: str, path: str, request: Request) -> Response:
    wf, node, cfg = _find(request, slug, node_id)
    if cfg.kind != "managed":
        raise HTTPException(400, "files can only be removed from a managed folder")
    root = _managed_root(request, slug, node_id)
    # the link itself would be removed, not what it points at, but only real files inside are offered
    _inside_file(root, path).unlink()
    return Response(status_code=204)


def _owned(request: Request, slug: str, node_id: str) -> bool:
    try:
        wf = request.app.state.workflow_store.load(slug)
    except Exception:  # noqa: BLE001 - a missing or unreadable workflow owns nothing
        return False
    return any(n.id == node_id and n.type == "storage" for n in wf.nodes)


def _leftovers(request: Request) -> list[dict]:
    base = request.app.state.settings.data_dir / "storage"
    out = []
    try:
        slugs = sorted(os.scandir(base), key=lambda e: e.name)
    except OSError:
        return out
    for s in slugs:
        if not s.is_dir(follow_symlinks=False):
            continue
        try:
            nodes = sorted(os.scandir(s.path), key=lambda e: e.name)
        except OSError:
            continue
        for n in nodes:
            if n.is_dir(follow_symlinks=False) and not _owned(request, s.name, n.name):
                out.append({"slug": s.name, "node_id": n.name, "size": tree_size(Path(n.path))})
    return out


@router.get("/storage/leftover", dependencies=[Depends(require_owner)])
async def leftover(request: Request) -> list[dict]:
    return await asyncio.to_thread(_leftovers, request)


@router.delete("/storage/leftover/{slug}/{node_id}", status_code=204, dependencies=[Depends(require_owner)])
async def delete_leftover(slug: str, node_id: str, request: Request) -> Response:
    for seg in (slug, node_id):
        if not seg or seg in (".", "..") or "/" in seg or "\\" in seg or "\x00" in seg:
            raise HTTPException(422, "bad name")
    base = Path(os.path.realpath(request.app.state.settings.data_dir / "storage"))
    folder = base / slug / node_id
    if folder.is_symlink() or not folder.is_dir() or Path(os.path.realpath(folder)) != folder:
        raise HTTPException(409, "not a leftover folder")
    if _owned(request, slug, node_id):
        raise HTTPException(409, "a workflow still uses this folder")
    await asyncio.to_thread(shutil.rmtree, folder)
    return Response(status_code=204)
