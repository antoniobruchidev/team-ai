"""A code node's Storage wiring is part of what the owner approves with its code."""

from __future__ import annotations

import os
import pwd
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from app.deployer.folders import current_version, read_state, snapshot_dir
from app.engine.codegate import code_hash
from app.engine.graph import Node, Workflow
from app.nodes.base import NodeError, StorageMount
from app.nodes.registry import Registry
from app.nolinks import PathChanged, path_problem, real_path
from app.sandbox.paths import SOCKET, managed_dir, managed_storage, refused_reason, socket_in

if TYPE_CHECKING:
    from app.config import Settings

MIN_FREE_BYTES = 2 * 1024 ** 3  # a read-write Storage folder needs this much free disk to run


@dataclass(frozen=True)
class StorageWire:
    port: str
    storage_id: str
    kind: str
    path: str  # realpath for a folder, "" for managed (so approvals survive a rename or a moved data dir)
    access: str
    cap_gb: float
    server: str = ""  # kind "server": the deploy server and its folder; path stays ""
    folder: str = ""
    written: str = field(default="", compare=False)  # a folder's path as the Storage node names it


def refuse_containers_storage(wire: StorageWire, record, slug: str) -> None:
    """Code never opens a Storage that holds a container's volume: refused before any folder is made.
    `record` is the volume record (None: nothing is recorded, nothing to refuse)."""
    if wire.kind == "managed" and record is not None and record.get(slug, wire.storage_id):
        raise NodeError(f"Storage {wire.storage_id} holds a container's data; "
                        "delete its data first to use it from code")


def storage_wiring(wf: Workflow, node_id: str, registry: Registry) -> list[StorageWire]:
    """The Storage nodes wired into `node_id`'s storage ports, by port then storage id.
    PathChanged when it cannot be told where a chosen folder is."""
    node = next((n for n in wf.nodes if n.id == node_id), None)
    if node is None:
        return []
    try:
        inputs, _ = registry.ports_for(node.type, node.config)
    except Exception:  # noqa: BLE001 - unknown type or bad config: nothing wired
        return []
    ports = {p.name for p in inputs if p.type == "storage"}
    by_id = {n.id: n for n in wf.nodes}
    wires = []
    for e in wf.edges:
        src = by_id.get(e.source)
        if e.kind != "data" or e.target != node_id or e.target_port not in ports:
            continue
        if src is None or src.type != "storage":
            continue
        try:
            cfg = registry.parse_config("storage", src.config)
        except Exception:  # noqa: BLE001
            continue
        if cfg.kind == "managed":
            wires.append(StorageWire(e.target_port, src.id, "managed", "", cfg.access, cfg.cap_gb))
        elif cfg.kind == "server":
            wires.append(StorageWire(e.target_port, src.id, "server", "", "read", cfg.cap_gb, cfg.server, cfg.folder))
        else:
            wires.append(StorageWire(
                e.target_port, src.id, "folder", str(real_path(cfg.path)), cfg.access, cfg.cap_gb,
                written=cfg.path))
    return sorted(wires, key=lambda w: (w.port, w.storage_id))


def wire_mount(w: StorageWire, settings: Settings, slug: str) -> StorageMount:
    """The mount of one Storage wire, after the checks made right before mounting: a managed
    folder stays under data_dir/storage, a chosen folder is not refused and exists, a writable one
    has free disk. NodeError when one fails."""
    if w.kind == "server":
        return _server_mount(w, settings)
    if w.kind == "managed":
        try:
            managed_dir(settings, slug, w.storage_id).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise NodeError(f"storage {w.port}: the managed folder cannot be made: {exc}") from None
        try:
            host = managed_storage(settings, slug, w.storage_id)
        except PathChanged as exc:
            raise NodeError(f"storage {w.port}: {exc}") from None
        if host is None:
            raise NodeError(f"storage {w.port}: the managed folder leads outside the storage folder")
    else:
        host = Path(w.path)  # already the real path, and the one the owner approved
        why = path_problem(w.written, w.path) or refused_reason(host, settings)
        if why:
            raise NodeError(f"storage {w.port}: {why}")
    writable = w.access == "read-write"
    mount = StorageMount(w.port, host, f"/storage/{w.port}", writable,
                         int(w.cap_gb * 1024 ** 3), w.kind, storage_id=w.storage_id)
    try:
        folder = mount.host.open()
    except (FileNotFoundError, NotADirectoryError):
        raise NodeError(f"storage {w.port}: the folder does not exist") from None
    except OSError as exc:  # a link put there since the approval, for one
        raise NodeError(f"storage {w.port}: the folder cannot be opened ({exc.strerror})") from None
    with folder:
        if w.kind == "folder" and (found := socket_in(folder)):
            raise NodeError(f"storage {w.port}: {SOCKET.format(found)}")
        if writable and folder.free() < MIN_FREE_BYTES:
            raise NodeError(f"not enough free disk for storage {w.port} (under 2 GB free)")
    return mount


def _server_mount(w: StorageWire, settings: Settings) -> StorageMount:
    """The snapshot of a server folder (folders.ServerFolders keeps it), always read-only."""
    if settings.package_folders is not None:  # a package: this server's own folder, live
        return _package_folder_mount(w, settings.package_folders, settings)
    try:
        snap = snapshot_dir(settings, w.server, w.folder)
    except ValueError:
        raise NodeError(f"storage {w.port}: {w.server}/{w.folder} is not a server folder") from None
    state = read_state(snap)
    if "error" in state:
        raise NodeError(f"storage {w.port}: {state['error']}")
    files = current_version(snap, state)  # the version state.json names: a refresh never moves it
    if files is None:
        raise NodeError(f"storage {w.port}: server {w.server} has no copy of folder {w.folder} yet")
    return StorageMount(w.port, Path(os.path.realpath(files)), f"/storage/{w.port}", False,
                        int(w.cap_gb * 1024 ** 3), "server", storage_id=w.storage_id)


PACKAGE_SYSTEM_DIRS = ("/proc", "/sys", "/dev", "/run", "/etc", "/root", "/boot", "/var/lib")
PACKAGE_KEY_DIRS = (".ssh", ".gnupg")


def _within(inner: str, outer: str) -> bool:
    return inner == outer or inner.startswith(outer.rstrip("/") + "/")


def _homes() -> set[str]:
    """The server user's home as $HOME says and as the password database says (they may differ),
    each also resolved, as the helper judges it."""
    homes = [str(Path.home())]
    try:
        homes.append(pwd.getpwuid(os.getuid()).pw_dir)
    except KeyError:  # no passwd entry for this uid
        pass
    return {h for home in homes if home for h in (home, os.path.realpath(home))}


def package_folder_refusal(real: str, settings: Settings) -> str | None:
    """Why the resolved path `real` may not be mounted into a package's node; None when it may."""
    if real == "/":
        return "a system folder"
    for folder in PACKAGE_SYSTEM_DIRS:
        for name in {folder, os.path.realpath(folder)}:
            if _within(real, name) or _within(name, real):
                return "a system folder"
    own = [str(real_path(p)) for p in (settings.data_dir, settings.tokens_dir)]
    if any(_within(real, o) or _within(o, real) for o in own):
        return "it holds this package's secrets"
    for home in _homes():
        if _within(real, home) or _within(home, real):
            return "the server user's home"
    if set(Path(real).parts) & set(PACKAGE_KEY_DIRS):
        return "a keys folder"
    return None


def _package_folder_mount(w: StorageWire, folders: dict[str, str], settings: Settings) -> StorageMount:
    """The folder settings.json names for this folder, read-only; w.server is the canvas's name for the server."""
    path = folders.get(w.folder)
    if path is None:
        raise NodeError(f"storage {w.port}: folder {w.folder} is not in this package's settings")
    try:
        real = str(real_path(path))  # resolved once: this is the string judged and the one mounted
        why = package_folder_refusal(real, settings)
    except PathChanged as exc:
        raise NodeError(f"storage {w.port}: {exc}") from None
    if why:
        raise NodeError(f"storage {w.port}: folder {w.folder} may not be mounted: {why}")
    if not os.path.isdir(real) or not os.access(real, os.R_OK | os.X_OK):
        raise NodeError(f"storage {w.port}: folder {w.folder} cannot be read on this server")
    return StorageMount(w.port, Path(real), f"/storage/{w.port}", False,
                        int(w.cap_gb * 1024 ** 3), "server", storage_id=w.storage_id)


def texts_for_node(wf: Workflow, node: Node, registry: Registry,
                   wires: list[StorageWire] | None = None) -> list[str]:
    """The type's code texts plus one text per Storage wire (`wires`: ones already resolved,
    so the texts checked are those of the very wires about to be mounted)."""
    node_type = registry.get(node.type)
    if getattr(node_type, "graph", None) is not None:
        return []  # a master node never runs: unpacked, its inner nodes carry the texts (ticket 38)
    texts = list(node_type.code_texts(registry.parse_config(node.type, node.config)))
    if node_type.family == "library":
        code_id = f"library:{node.type}"
    elif texts:
        code_id = code_hash(texts[0])
    else:
        return texts
    for w in storage_wiring(wf, node.id, registry) if wires is None else wires:
        texts.append(
            f"storage-wire\ncode:{code_id}\nport:{w.port}\nstorage:{w.storage_id}\n"
            f"kind:{w.kind}\npath:{w.path}\naccess:{w.access}"
            + (f"\nserver:{w.server}\nfolder:{w.folder}" if w.kind == "server" else "")
        )
    return texts
