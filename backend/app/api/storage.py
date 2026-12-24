"""Storage nodes' files: list, upload, download, delete, and the folders no workflow owns any more."""
from __future__ import annotations

import asyncio
import heapq
import mimetypes
import os
import time
import stat
from email.message import Message
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from python_multipart import MultipartParser
from python_multipart.multipart import MultipartState
from fastapi.responses import FileResponse

from app.api.identity import require_owner, require_same_slug
from app.api.thumbs import thumbnail
from app.api.workflows import _refuse_live
from app.engine.runner import MIN_FREE_BYTES
from app.engine.wiring import storage_wiring
from app.serving import volumes as volumes_mod
from app.nodes.subprocess_runner import cap_text
from app.nolinks import Folder, PathChanged, StoragePath, one_lookup, path_problem, real_path
from app.sandbox.paths import managed_storage, refused_reason

router = APIRouter()

MAX_UPLOAD = 2 * 1024 ** 3  # per file
MAX_LISTED = 500
ENVELOPE = 64 * 1024  # multipart framing around the file
DISK_CHECK = 8 * 1024 * 1024  # bytes written between free-disk checks
TMP_PREFIX = ".upload-"

KINDS = {
    "image": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".avif", ".tif", ".tiff", ".ico", ".heic"},
    "audio": {".mp3", ".wav", ".ogg", ".oga", ".flac", ".m4a", ".aac", ".opus", ".wma"},
    "video": {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".mpg", ".mpeg"},
    "text": {".txt", ".md", ".json", ".csv", ".tsv", ".log", ".yaml", ".yml", ".xml", ".html", ".htm",
             ".py", ".js", ".ts", ".css", ".ini", ".toml", ".sql", ".sh", ".rst"},
}


RASTER = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
HARDENING = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"}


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


def _managed(request: Request, slug: str, node_id: str) -> StoragePath:
    """The managed folder (it need not exist yet); 404 when it leads outside data/storage, or that cannot be told."""
    try:
        where = managed_storage(request.app.state.settings, slug, node_id)
    except PathChanged:
        where = None
    if where is None:
        raise HTTPException(404, "storage folder not found")
    return where


def _readable(request: Request, wf, node, cfg, slug: str, node_id: str) -> StoragePath:
    """The folder to list or serve from; a folder Storage must be approved and not refused."""
    if cfg.kind == "managed":
        return _managed(request, slug, node_id)
    state = request.app.state
    if why := path_problem(cfg.path):
        raise HTTPException(409, why)
    # The real path is looked up once and is the one judged; a link put there later is not followed.
    try:
        with one_lookup():
            real = real_path(cfg.path)
            texts = state.registry.get("storage").code_texts(cfg)
    except PathChanged as exc:
        raise HTTPException(409, str(exc)) from None
    if not all(state.code_gate.is_approved(t) for t in texts):
        raise HTTPException(409, "the folder is not approved yet")
    if cfg.kind == "server":
        raise HTTPException(400, "a server folder is read on the server, not here")
    why = path_problem(real) or refused_reason(real, state.settings)
    if why:
        raise HTTPException(409, why)
    return StoragePath(real)


def _open(where: StoragePath) -> Folder | None:
    """The folder, open; None when there is none."""
    try:
        return where.open()
    except OSError:
        return None


def _walk(root: Folder, count: list[int]):
    for rel, st in root.walk():
        if os.path.basename(rel).startswith(TMP_PREFIX):
            continue
        count[0] += 1
        yield {"name": rel, "size": st.st_size, "modified": st.st_mtime, "kind": kind_of(rel)}


def _scan(root: Folder) -> tuple[list[dict], int]:
    """The newest MAX_LISTED files and the total, holding only that many entries in memory."""
    count = [0]
    newest = heapq.nlargest(MAX_LISTED, _walk(root, count), key=lambda f: (f["modified"], f["name"]))
    return newest, count[0]


@router.get("/workflows/{slug}/storage/{node_id}/files", dependencies=[Depends(require_same_slug())])
async def list_files(slug: str, node_id: str, request: Request) -> dict:
    wf, node, cfg = _find(request, slug, node_id)
    root = _open(_readable(request, wf, node, cfg, slug, node_id))
    if root is None:
        return {"files": [], "total": 0, "cut": False}
    with root:
        files, total = await asyncio.to_thread(_scan, root)
    return {"files": files, "total": total, "cut": total > len(files)}


async def _measure(name: str) -> int | None:
    try:
        return await volumes_mod.volume_bytes(name)
    except volumes_mod.VolumeError:
        return None


@router.get("/workflows/{slug}/storage/{node_id}/volume", dependencies=[Depends(require_same_slug())])
async def volume_status(slug: str, node_id: str, request: Request) -> dict:
    """A container's volume behind a Storage box: its size, the cap, and the Docker box using it."""
    wf, node, cfg = _find(request, slug, node_id)
    name = request.app.state.volumes.get(slug, node_id)
    if name is None:
        raise HTTPException(404, "this storage holds no container data")
    registry = request.app.state.registry
    used_by = next(
        (d.title or d.id for d in wf.nodes if d.type == "docker_service"
         and any(w.storage_id == node_id for w in storage_wiring(wf, d.id, registry))), None)
    return {"bytes": await _measure(name), "cap_bytes": int(cfg.cap_gb * 1024 ** 3), "used_by": used_by}


@router.delete("/workflows/{slug}/storage/{node_id}/volume", status_code=204, dependencies=[Depends(require_owner)])
async def delete_volume(slug: str, node_id: str, request: Request) -> Response:
    """The owner's Delete data: the volume goes, then its record entry; never while the workflow is live."""
    state = request.app.state
    async with state.operator.lock(slug):
        _refuse_live(state, slug)
        name = state.volumes.get(slug, node_id)
        if name is None:
            raise HTTPException(404, "this storage holds no container data")
        try:
            await volumes_mod.remove_volume(name)
        except volumes_mod.VolumeError as exc:
            raise HTTPException(502, str(exc))
        state.volumes.forget(slug, node_id)
    return Response(status_code=204)


def _safe_name(raw: str | None) -> str:
    name = os.path.basename((raw or "").replace("\\", "/"))
    if not name or name.startswith(".") or "\x00" in name:
        raise HTTPException(422, "that file name is not allowed")
    return name


class _Sink:
    """Receives the multipart body in a worker thread and writes the one `file` part straight into
    a temp file beside its destination (`root`: the open folder), enforcing the limits chunk by chunk."""

    def __init__(self, root: Folder, cap: int, cap_gb: float, used: int, free_floor: int):
        self.root, self.cap, self.cap_gb, self.used, self.floor = root, cap, cap_gb, used, free_floor
        self.headers: dict[str, str] = {}
        self._field = b""
        self._value = b""
        self.out = None
        self.tmp: str | None = None
        self.name: str | None = None
        self.written = 0
        self.checked = 0
        self.taken = False

    # parser callbacks
    def on_part_begin(self) -> None:
        self.headers, self._field, self._value = {}, b"", b""

    def on_header_field(self, data, start, end) -> None:
        self._field += data[start:end]

    def on_header_value(self, data, start, end) -> None:
        self._value += data[start:end]

    def on_header_end(self) -> None:
        self.headers[self._field.decode("latin-1").lower()] = self._value.decode("utf-8", "replace")
        self._field, self._value = b"", b""

    def on_headers_finished(self) -> None:
        msg = Message()
        msg["content-disposition"] = self.headers.get("content-disposition", "")
        if msg.get_param("name", header="content-disposition") != "file" or self.taken:
            return
        filename = msg.get_filename()
        if filename is None:
            return
        self.taken = True
        self.name = _safe_name(filename)
        there = self.root.look(self.name)
        if there is not None and stat.S_ISREG(there.st_mode):
            self.used -= there.st_size
        self.out, self.tmp = self.root.new_file(TMP_PREFIX)

    def on_part_data(self, data, start, end) -> None:
        if self.out is None:
            return
        n = end - start
        self.written += n
        if self.written > MAX_UPLOAD:
            raise HTTPException(413, "file too large (limit 2 GB)")
        if self.used + self.written > self.cap:
            raise HTTPException(413, cap_message(self.cap_gb))
        if self.written - self.checked >= DISK_CHECK:
            self.checked = self.written
            if self.root.free() < self.floor:
                raise HTTPException(507, "not enough free disk (under 2 GB free)")
        self.out.write(data[start:end])

    def on_part_end(self) -> None:
        if self.out is not None:
            self.out.close()
            self.out = None

    def discard(self) -> None:
        if self.out is not None:
            self.out.close()
            self.out = None
        if self.tmp is not None:
            self.root.drop(self.tmp)


def _sweep_stale(root: Folder) -> None:
    """Temp files a crash left behind (older than an hour) go before the folder is measured."""
    cutoff = time.time() - 3600
    try:
        for name in root.names():
            if name.startswith(TMP_PREFIX) and (st := root.look(name)) and stat.S_ISREG(st.st_mode) and st.st_mtime < cutoff:
                root.drop(name)
    except OSError:
        pass


def _boundary(request: Request) -> str:
    msg = Message()
    msg["content-type"] = request.headers.get("content-type", "")
    if msg.get_content_type() != "multipart/form-data" or not (b := msg.get_param("boundary")):
        raise HTTPException(422, "expected a multipart form with a file")
    return str(b)


@router.post("/workflows/{slug}/storage/{node_id}/files", dependencies=[Depends(require_owner)])
async def upload(slug: str, node_id: str, request: Request) -> dict:
    """The body is read here, after sign-in, so a stranger's data is never spooled anywhere."""
    wf, node, cfg = _find(request, slug, node_id)
    if cfg.kind != "managed":
        raise HTTPException(400, "files can only be added to a managed folder")
    length = request.headers.get("content-length")
    declared = int(length) if length and length.isdigit() else None
    if declared is not None and declared > MAX_UPLOAD + ENVELOPE:
        raise HTTPException(413, "file too large (limit 2 GB)")
    boundary = _boundary(request)
    where = _managed(request, slug, node_id)
    try:
        where.for_making().mkdir(parents=True, exist_ok=True)
        root = where.open()
    except OSError as exc:
        raise HTTPException(500, f"the storage folder cannot be made: {exc}")
    with root:
        return await _receive(request, boundary, root, cfg.cap_gb, declared)


async def _receive(request: Request, boundary: str, root: Folder, cap_gb: float, declared: int | None) -> dict:
    """The upload into the open folder `root`."""
    if root.free() - (declared or 0) < MIN_FREE_BYTES:
        raise HTTPException(507, "not enough free disk (under 2 GB free)")
    cap = int(cap_gb * 1024 ** 3)
    await asyncio.to_thread(_sweep_stale, root)
    used = await asyncio.to_thread(root.size)
    sink = _Sink(root, cap, cap_gb, used, MIN_FREE_BYTES)
    parser = MultipartParser(boundary, {
        name: getattr(sink, name) for name in (
            "on_part_begin", "on_header_field", "on_header_value", "on_header_end",
            "on_headers_finished", "on_part_data", "on_part_end")})
    pending: asyncio.Future | None = None
    try:
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > MAX_UPLOAD + ENVELOPE:
                raise HTTPException(413, "file too large (limit 2 GB)")
            pending = asyncio.ensure_future(asyncio.to_thread(parser.write, chunk))
            try:
                await asyncio.shield(pending)
            except HTTPException:
                raise
            except Exception:  # noqa: BLE001 - the parser's own errors: a broken form
                raise HTTPException(422, "the upload is not a valid multipart form") from None
        await asyncio.to_thread(parser.finalize)
        if parser.state != MultipartState.END or sink.out is not None:
            raise HTTPException(422, "the upload is incomplete")
        if sink.tmp is None or sink.name is None:
            raise HTTPException(422, "the file field is missing")
        there = root.look(sink.name)
        if there is not None and (stat.S_ISLNK(there.st_mode) or stat.S_ISDIR(there.st_mode)):
            raise HTTPException(409, "a folder or link with that name is in the way")
        await asyncio.to_thread(root.rename, sink.tmp, sink.name)
    except BaseException:
        if pending is not None and not pending.done():
            await asyncio.wait([pending])  # a write still running must end before the temp file goes
        await asyncio.to_thread(sink.discard)
        raise
    return {"name": sink.name, "size": sink.written}


def open_inside(where: StoragePath, rel: str) -> tuple[BinaryIO, PurePosixPath]:
    """The file at `rel` in the folder, open, and its path in there, links resolved; 404 when it is outside or not a
    file. The code that writes in the folder may change it at any moment: use the open file, not the path."""
    try:
        with where.open() as root:
            found = root.resolve(rel)
            return root.open_file(found), PurePosixPath(found)
    except OSError:
        raise HTTPException(404, "file not found") from None


class OpenFileResponse(FileResponse):
    """Serves a file that is already open (its ranges too), and closes it."""

    def __init__(self, file: BinaryIO, **kw) -> None:
        super().__init__(f"/dev/fd/{file.fileno()}", stat_result=os.fstat(file.fileno()), **kw)
        self._held = file

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._held.close()


@router.get("/workflows/{slug}/storage/{node_id}/files/{path:path}", dependencies=[Depends(require_owner)])
async def download(slug: str, node_id: str, path: str, request: Request) -> FileResponse:
    wf, node, cfg = _find(request, slug, node_id)
    file, rel = open_inside(_readable(request, wf, node, cfg, slug, node_id), path)
    ext = rel.suffix.lower()
    kind = kind_of(rel.name)
    # Files are written by sandboxed code but served from the app's own origin: only types a
    # browser cannot run as a page are shown inline; everything else is a download.
    if ext in RASTER:
        media, inline = RASTER[ext], True
    elif kind in ("audio", "video"):
        guessed = mimetypes.guess_type(rel.name)[0] or ""
        media, inline = (guessed, True) if guessed.startswith(kind + "/") else ("application/octet-stream", False)
    elif kind == "text":
        media, inline = "text/plain; charset=utf-8", ext not in (".html", ".htm")
    else:
        media, inline = "application/octet-stream", False
    # A redo rewrites a file under the same name, so the URL never changes: make the browser
    # revalidate (FileResponse sends ETag and Last-Modified) instead of reusing a heuristic copy.
    return OpenFileResponse(file, media_type=media, headers={**HARDENING, "Cache-Control": "no-cache"}, filename=rel.name,
                            content_disposition_type="inline" if inline else "attachment")


@router.get("/workflows/{slug}/storage/{node_id}/thumbs/{path:path}", dependencies=[Depends(require_owner)])
async def thumb(slug: str, node_id: str, path: str, request: Request) -> FileResponse:
    """A small JPEG of the file (about 320 px): the image itself, a video's frame, or an icon."""
    wf, node, cfg = _find(request, slug, node_id)
    file, rel = open_inside(_readable(request, wf, node, cfg, slug, node_id), path)
    cache = request.app.state.settings.data_dir / "cache" / "thumbs"
    with file:
        made = await thumbnail(file, rel.name, kind_of(rel.name), f"{slug}\0{node_id}\0{rel}", cache)
    # The cached name carries the file's mtime and size, so a rewritten file answers with another ETag.
    return FileResponse(made, media_type="image/jpeg", headers={**HARDENING, "Cache-Control": "no-cache"})


@router.delete("/workflows/{slug}/storage/{node_id}/files/{path:path}", status_code=204,
               dependencies=[Depends(require_owner)])
async def delete_file(slug: str, node_id: str, path: str, request: Request) -> Response:
    wf, node, cfg = _find(request, slug, node_id)
    if cfg.kind != "managed":
        raise HTTPException(400, "files can only be removed from a managed folder")
    rel = os.path.normpath(path)
    try:
        with _managed(request, slug, node_id).open() as root:
            place = root.place(rel)
            parent, _, name = place.rpartition("/")
            with root.sub(parent) as folder:
                there = folder.look(name)
                if there is not None and stat.S_ISLNK(there.st_mode):  # a link that leads to a file in here
                    root.open_file(root.resolve(rel)).close()
                elif there is None or not stat.S_ISREG(there.st_mode):
                    raise HTTPException(404, "file not found")
                folder.drop(name)  # the name that was asked for: a link goes, never the file it points at
    except PermissionError:
        raise HTTPException(403, "the folder's permissions do not let TeamAI delete this file") from None
    except OSError:
        raise HTTPException(404, "file not found") from None
    return Response(status_code=204)


def _owned(request: Request, slug: str, node_id: str) -> bool:
    try:
        wf = request.app.state.workflow_store.load(slug)
    except FileNotFoundError:  # only a workflow that is gone leaves its folder behind
        return False
    except Exception:  # noqa: BLE001 - an unreadable one may come back: keep its files
        return True
    return any(n.id == node_id and n.type == "storage" for n in wf.nodes)


def _leftovers(request: Request) -> list[dict]:
    base = real_path(request.app.state.settings.data_dir / "storage")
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
                folder = _open(StoragePath(n.path))
                if folder is not None:
                    with folder:
                        out.append({"slug": s.name, "node_id": n.name, "size": folder.size()})
    return out


@router.get("/storage/leftover", dependencies=[Depends(require_owner)])
async def leftover(request: Request) -> list[dict]:
    return await asyncio.to_thread(_leftovers, request)


@router.delete("/storage/leftover/{slug}/{node_id}", status_code=204, dependencies=[Depends(require_owner)])
async def delete_leftover(slug: str, node_id: str, request: Request) -> Response:
    for seg in (slug, node_id):
        if not seg or seg in (".", "..") or "/" in seg or "\\" in seg or "\x00" in seg:
            raise HTTPException(422, "bad name")
    base = real_path(request.app.state.settings.data_dir / "storage")
    folder = base / slug / node_id
    if folder.is_symlink() or not folder.is_dir() or real_path(folder) != folder:
        raise HTTPException(409, "not a leftover folder")
    if _owned(request, slug, node_id):
        raise HTTPException(409, "a workflow still uses this folder")
    try:
        above = StoragePath(folder.parent).open()
    except OSError:
        raise HTTPException(409, "not a leftover folder") from None
    with above:
        await asyncio.to_thread(above.drop_tree, node_id)
    try:
        folder.parent.rmdir()  # the workflow's folder goes with its last node folder
    except OSError:
        pass
    return Response(status_code=204)
