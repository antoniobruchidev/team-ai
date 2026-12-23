"""A test's Storage: a test is a one-node run with no wires, so the Tester gives the node its mounts.

A port the Operator names reads that Storage node's real folder, always read-only, after the
checks the runner makes before mounting. Every other Storage port gets a scratch folder.
"""

from __future__ import annotations

import logging
import os
import shutil
import stat
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from app.deployer.folders import read_state, snapshot_dir
from app.engine.graph import Workflow
from app.engine.runner import CODE_WAITS
from app.engine.wiring import StorageWire, refuse_containers_storage, wire_mount
from app.library.tester import TestError
from app.nodes.base import NodeError, StorageMount

SCRATCH_CAP_GB = 1
SCRATCH_LIST_MAX = 50

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class StorageRead:
    """A real Storage folder a test reads: shown to the owner before the test runs."""

    port: str
    storage_id: str
    title: str
    kind: str  # "managed" or "folder"


def resolve_storage(*, ports: list[str], named: dict[str, str], workflow: Workflow, registry, settings,
                    code_gate, scratch_root: Path | None, title: str,
                    volumes=None) -> tuple[list[StorageMount], list[StorageRead]]:
    """The mounts of these Storage ports (a node's, or a box's Storage inputs), and the real folders
    among them. `named`: port to the id of a Storage node of `workflow`. TestError when a name or a
    check fails. `scratch_root` None: the unnamed ports are skipped and nothing is made (to read the
    folders only)."""
    by_id = {n.id: n for n in workflow.nodes}
    for port, sid in sorted(named.items()):
        if port not in ports:
            raise TestError(f"{title} has no Storage port {port}")
        if sid not in by_id or by_id[sid].type != "storage":
            raise TestError(f"{sid} is not a Storage node of this workflow")
    if named and settings is None:
        raise TestError("storage is not configured")
    mounts: list[StorageMount] = []
    reads: list[StorageRead] = []
    for port, sid in sorted(named.items()):
        node = by_id[sid]
        unapproved = f"{CODE_WAITS}: Storage node {sid} changed; propose it"
        try:
            cfg = registry.parse_config("storage", node.config)
            path = os.path.realpath(cfg.path) if cfg.kind == "folder" else ""  # looked up once: judged and mounted
            texts = registry.get(node.type).code_texts(cfg.model_copy(update={"path": path}) if path else cfg)
        except Exception:  # noqa: BLE001 - fails closed, as the runner does
            raise TestError(unapproved) from None
        if code_gate is None or not all(code_gate.is_approved(t) for t in texts):
            raise TestError(unapproved)
        if cfg.kind == "server":
            _require_copy(port, cfg, settings)
        # Read-only whatever the Storage node allows: a test never writes into real storage.
        wire = replace(StorageWire(port, sid, cfg.kind, path, cfg.access, cfg.cap_gb, cfg.server, cfg.folder),
                       access="read")
        try:
            refuse_containers_storage(wire, volumes, workflow.slug)  # before an empty folder is made
            mounts.append(wire_mount(wire, settings, workflow.slug))
        except NodeError as exc:
            raise TestError(str(exc)) from None
        reads.append(StorageRead(port=port, storage_id=sid, title=node.title or sid, kind=cfg.kind))
    for port in ports:
        if port in named or scratch_root is None:
            continue
        host = scratch_root / port
        try:
            host.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise TestError(f"storage {port}: the scratch folder cannot be made: {exc}") from None
        mounts.append(StorageMount(port, Path(os.path.realpath(host)), f"/storage/{port}", True,
                                   SCRATCH_CAP_GB * 1024 ** 3, "managed"))
    return mounts, reads


def _require_copy(port: str, cfg, settings) -> None:
    """A server folder never fetched (no copy and no recorded error): the owner runs the workflow
    once to make one. Every other case is wire_mount's to judge."""
    try:
        snap = snapshot_dir(settings, cfg.server, cfg.folder)
    except ValueError:
        return  # wire_mount refuses the name
    if not read_state(snap):
        raise TestError(f"storage {port}: server {cfg.server} has no copy of folder {cfg.folder} yet: "
                        "run the workflow once first")


async def ensure_server_folders(named: dict[str, str], workflow: Workflow, registry, code_gate,
                                server_folders) -> None:
    """Bring the server folders the named Storage nodes read up to date before a test checks or
    mounts them, as a run does before it starts: only approved Storage nodes, once per (server,
    folder), with the largest cap. Never raises: what could not be is in the snapshot's state, and
    resolve_storage says so."""
    if server_folders is None or code_gate is None:
        return
    by_id = {n.id: n for n in workflow.nodes}
    caps: dict[tuple[str, str], int] = {}
    for sid in named.values():
        node = by_id.get(sid)
        if node is None or node.type != "storage":
            continue
        try:
            cfg = registry.parse_config("storage", node.config)
            texts = registry.get(node.type).code_texts(cfg)
        except Exception:  # noqa: BLE001 - resolve_storage refuses it
            continue
        if cfg.kind != "server" or not all(code_gate.is_approved(t) for t in texts):
            continue
        key = (cfg.server, cfg.folder)
        caps[key] = max(caps.get(key, 0), int(cfg.cap_gb * 1024 ** 3))
    for (server, folder), cap in caps.items():
        try:
            await server_folders.ensure(server, folder, cap)
        except Exception:  # noqa: BLE001 - the check that follows fails with the snapshot's state
            log.exception("server folder %s/%s could not be brought up to date", server, folder)


def _files(root: Path) -> list[dict]:
    """Every file under root (a symlink is an entry, never followed), by relative path."""
    out: list[dict] = []
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    stack.append(Path(e.path))
                    continue
                size = e.stat(follow_symlinks=False).st_size
            except OSError:
                continue
            out.append({"name": Path(e.path).relative_to(root).as_posix(), "size": size})
    return sorted(out, key=lambda f: f["name"])


def scratch_listing(mounts: list[StorageMount]) -> dict[str, list[dict]]:
    """What the node wrote: per writable mount, its files, at most SCRATCH_LIST_MAX, then the rest counted."""
    listing: dict[str, list[dict]] = {}
    for m in mounts:
        if not m.writable:
            continue
        files = _files(m.host)
        listing[m.port] = files[:SCRATCH_LIST_MAX] + (
            [{"more": len(files) - SCRATCH_LIST_MAX}] if len(files) > SCRATCH_LIST_MAX else [])
    return listing


def _unlock(path: str, root: str) -> None:
    """Owner read, write and search on a folder the node may have locked, only when it is `root` or
    inside it. Pinned by a descriptor that never follows a symlink, and checked under `root` where it
    really is, so a link or a swapped folder never leads the chmod outside."""
    try:
        fd = os.open(path, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return  # gone, not a folder, or a symlink
    try:
        pinned = f"/proc/self/fd/{fd}"
        where = os.readlink(pinned)
        if where == root or where.startswith(root + os.sep):
            os.chmod(pinned, stat.S_IRWXU)  # the folder the descriptor holds, not a path looked up again
    except OSError:
        pass
    finally:
        os.close(fd)


def remove_scratch(path: Path) -> None:
    """Remove a scratch tree completely, folders the node made unwritable or unreadable included.
    Never follows a symlink: the link goes, what it points at is untouched. Never changes anything
    outside the tree, the folder holding it included. Never raises: what cannot go is logged."""
    if not os.path.lexists(path):
        return
    if os.path.islink(path) or not os.path.isdir(path):
        try:
            os.unlink(path)
        except OSError:
            log.warning("could not remove the scratch entry %s", path)
        return
    root = os.path.realpath(path)
    _unlock(root, root)
    for folder, dirs, _ in os.walk(root):  # top-down: each folder is unlocked before it is entered
        for d in dirs:
            _unlock(os.path.join(folder, d), root)

    def retry(func, entry, exc) -> None:
        entry = os.path.normpath(os.path.join(root, entry))  # rmtree names the root as given
        if entry != root:
            _unlock(os.path.dirname(entry), root)
        _unlock(entry, root)
        try:
            func(entry)
        except OSError:
            log.warning("could not remove the scratch entry %s: %s", entry, exc)

    if sys.version_info >= (3, 12):
        shutil.rmtree(root, onexc=retry)
    else:
        shutil.rmtree(root, onerror=lambda func, entry, exc: retry(func, entry, exc[1]))
