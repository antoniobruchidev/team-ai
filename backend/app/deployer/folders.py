"""A Storage on a deploy server's folder runs on the canvas against a local snapshot of it.

The snapshot lives in `snapshot_dir`: one folder per fetched version, `v-<n>/`, and `state.json`,
which names the current one in "version". Writing `state.json` (atomically) is the swap: a mount
taken before a refresh keeps its version through that refresh, since only the current version and
the one it replaced are kept; no version that may be mounted is ever renamed. Before a run,
`ServerFolders.ensure` asks the server's helper for the folder's fingerprint and fetches it again
only when it changed. An unreachable server, or one whose helper is too old to send folders, keeps
the last copy with a warning, as does an answer that cannot be read; a folder no longer listed, a
helper's refusal or a refused archive removes the copy, so a folder the owner took away is never
read again. No text stored here carries the folder's path on the server: run errors reach the
Operator.

The archive comes from the server, so its member names are untrusted: it is unpacked member by
member, refusing absolute names, `..` parts and anything but regular files and folders, counting
the bytes written against the cap."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tarfile
import time
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from app.deployer.transport import SERVER_NAME, HostKeyChanged, TransportError, parse

if TYPE_CHECKING:
    from app.config import Settings

log = logging.getLogger(__name__)

FOLDER_HELPER = 3  # the helper version that sends folders
INFO_TIMEOUT_S = 120
STATE = "state.json"
_FOLDER_NAME = re.compile(r"[a-z0-9][a-z0-9-]*")  # FolderEntry's slug; always fullmatch
_CHUNK = 1024 * 1024
_VERSION = re.compile(r"v-[0-9]+")  # always fullmatch
ARCHIVE = "fetch.tar"  # the archive being fetched, beside the versions


class _Refused(Exception):
    """The copy is removed and `state.json` holds this text as its error."""


class _Incomplete(Exception):
    """The archive has no end-of-archive marker: the helper writes it only when the whole folder
    was sent, so the transfer stopped part-way. Taken as the connection's failure."""


def _ends_complete(archive: Path, offset: int) -> bool:
    """After the last member (at `offset`), the archive has the two zero end blocks."""
    size = archive.stat().st_size
    if size % tarfile.BLOCKSIZE or size - offset < 2 * tarfile.BLOCKSIZE:
        return False
    with open(archive, "rb") as fh:
        fh.seek(offset)
        return fh.read(2 * tarfile.BLOCKSIZE) == bytes(2 * tarfile.BLOCKSIZE)


def snapshot_dir(settings: Settings, server: str, folder: str) -> Path:
    """Where the copy of `server`'s `folder` lives. ValueError for a name that is not a server
    name or a folder slug: it never leads outside server-folders/."""
    if not (isinstance(server, str) and SERVER_NAME.fullmatch(server)
            and isinstance(folder, str) and _FOLDER_NAME.fullmatch(folder)):
        raise ValueError(f"not a server folder: {server!r}/{folder!r}")
    return settings.data_dir / "server-folders" / server / folder


def read_state(snap: Path) -> dict:
    """`state.json` of a snapshot; {} when there is none or it cannot be read."""
    try:
        data = json.loads((snap / STATE).read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_state(snap: Path, data: dict) -> None:
    snap.mkdir(parents=True, exist_ok=True)
    tmp = snap / f".{STATE}.tmp"
    tmp.write_text(json.dumps(data))
    os.replace(tmp, snap / STATE)


def current_version(snap: Path, state: dict | None = None) -> Path | None:
    """The version folder `state.json` names, when it names one that exists as a real folder."""
    state = read_state(snap) if state is None else state
    name = state.get("version")
    if "error" in state or not isinstance(name, str) or not _VERSION.fullmatch(name):
        return None
    path = snap / name
    return path if path.is_dir() and not path.is_symlink() else None


def _versions(snap: Path) -> list[str]:
    try:
        return [p.name for p in snap.iterdir() if _VERSION.fullmatch(p.name)]
    except OSError:
        return []


def _clean(snap: Path, keep: set[str]) -> None:
    """Remove every version folder but `keep`, and a leftover archive."""
    for name in _versions(snap):
        if name not in keep:
            shutil.rmtree(snap / name, ignore_errors=True)
    (snap / ARCHIVE).unlink(missing_ok=True)


def _remove_copy(snap: Path, error: str) -> None:
    """The error state first, so nothing mounts a version any more; then the versions."""
    _write_state(snap, {"error": error})
    _clean(snap, set())


def _snapshots(settings: Settings, server: str, folder: str | None) -> list[Path]:
    """The snapshot folders of `server`'s `folder`, or of all its folders when None."""
    try:
        base = snapshot_dir(settings, server, folder or "x").parent
    except ValueError:
        return []
    if folder is not None:
        return [base / folder]
    try:
        return [p for p in base.iterdir() if _FOLDER_NAME.fullmatch(p.name) and p.is_dir()]
    except OSError:
        return []


def _forget_one(snap: Path, server: str) -> None:
    if snap.is_dir():
        _remove_copy(snap, f"server {server} has no folder {snap.name}")


def forget(settings: Settings, server: str, folder: str | None = None) -> None:
    """Remove the copy of `server`'s `folder` (every folder when None): the owner unlisted it,
    changed its path or deleted the server, and a stale copy must not keep being used. Without
    the lock: for where no ServerFolders runs; ServerFolders.forget waits for a running refresh."""
    for snap in _snapshots(settings, server, folder):
        _forget_one(snap, server)


def _without_path(text: str, path: str, folder: str) -> str:
    """`text` from the server with the folder's path on the server taken out: it never reaches the
    Operator through a run error. A leading "<path>: " goes (the entry's path, or any absolute path
    the helper resolved it to); the path anywhere else becomes "folder <name>"."""
    if path and text.startswith(path + ": "):
        text = text[len(path) + 2:]
    elif text.startswith("/") and ": " in text:
        text = text.split(": ", 1)[1]
    if path:
        text = text.replace(path, f"folder {folder}")
    return text


def _refusal(res) -> str | None:
    """The helper's own refusal text ({"error": ...} with exit 2), or None for any other answer."""
    try:
        data = json.loads(res.out.decode())
    except (ValueError, UnicodeDecodeError, AttributeError):
        return None
    if res.code == 2 and isinstance(data, dict) and "error" in data:
        return str(data["error"])
    return None


_INFO_KEYS = ("files", "bytes", "newest", "skipped")


def _info_shaped(info: dict) -> bool:
    """folderinfo's answer: exactly its counts, as numbers."""
    return (set(info) == set(_INFO_KEYS)
            and all(isinstance(info[k], (int, float)) and not isinstance(info[k], bool) for k in _INFO_KEYS))


def _skipped_warning(folder: str, fingerprint: object) -> str | None:
    """What the canvas is told when the copy lacks entries the server folder has."""
    n = fingerprint.get("skipped") if isinstance(fingerprint, dict) else None
    if isinstance(n, int) and not isinstance(n, bool) and n > 0:
        return f"folder {folder}: {n} entries were not copied (links, special or unreadable files)"
    return None


def _joined(*warnings: str | None) -> str | None:
    return "; ".join(w for w in warnings if w) or None


def _age(fetched_at: object) -> str:
    if not isinstance(fetched_at, (int, float)):
        return "an unknown time"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(fetched_at))


def _member_parts(m: tarfile.TarInfo) -> tuple[str, ...]:
    path = PurePosixPath(m.name)
    if (not m.name or m.name.startswith("/") or path.is_absolute() or ".." in path.parts
            or "\x00" in m.name or not (m.isreg() or m.isdir())):
        raise _Refused(f"the folder's archive is refused: member {m.name!r} is not allowed")
    return path.parts


def _members(tar: tarfile.TarFile, archive: Path, cap_bytes: int) -> list[tarfile.TarInfo]:
    """Every member, read and checked before anything is written: names allowed, sizes within
    the cap, and the end-of-archive marker after the last one."""
    try:
        members = tar.getmembers()  # seeks past each member's data: a cut anywhere shows here
    except (tarfile.TarError, EOFError):
        raise _Incomplete() from None  # unreadable is never grounds to remove the copy
    if not _ends_complete(archive, tar.offset):  # tarfile stops quietly at a member's end
        raise _Incomplete()
    total = 0
    for m in members:
        _member_parts(m)
        if m.isreg():
            total += m.size
            if total > cap_bytes:
                raise _Refused(f"the folder is over its cap of {cap_bytes} bytes")
    return members


def unpack(archive: Path, dest: Path, cap_bytes: int) -> None:
    """Unpack the uncompressed tar `archive` into the new folder `dest`: files 0644, folders 0755,
    nothing else. Every header is checked first, so nothing is written for an archive refused:
    _Incomplete for one that cannot be read through to its end marker (a transfer cut short; the
    copy is kept), _Refused for one read whole that holds a member not allowed, a collision or
    more than `cap_bytes` (the copy is removed). The bytes written are counted against the cap
    too. `dest` is never made again once made: a version removed while unpacking fails the
    unpack. The caller removes `dest` on any failure."""
    size = archive.stat().st_size
    if size % tarfile.BLOCKSIZE or size < 2 * tarfile.BLOCKSIZE:
        raise _Incomplete()
    try:
        tar = tarfile.open(archive, mode="r:")
    except (tarfile.TarError, EOFError):
        raise _Incomplete() from None
    with tar:
        members = _members(tar, archive, cap_bytes)
        dest.mkdir(mode=0o755)
        total = 0
        for m in members:
            parts = _member_parts(m)
            if not parts:
                continue  # "." or "./": the folder itself
            target = dest.joinpath(*parts)
            if not dest.is_dir():
                raise OSError(f"{dest.name} was removed while it was unpacked")
            try:
                total = _write_member(tar, m, dest, parts, total, cap_bytes)
            except (FileExistsError, NotADirectoryError, IsADirectoryError):
                raise _Refused(f"the folder's archive is refused: member {m.name!r} "
                               "collides with another") from None
            except (tarfile.TarError, EOFError):
                raise _Incomplete() from None


def _make_dir(path: Path) -> None:
    """One folder level, made 0755 if missing; never its parents."""
    try:
        os.mkdir(path, 0o755)
    except FileExistsError:
        if path.is_symlink() or not path.is_dir():
            raise NotADirectoryError(str(path)) from None
        return
    os.chmod(path, 0o755)  # past the umask


def _write_member(tar: tarfile.TarFile, m: tarfile.TarInfo, dest: Path, parts: tuple[str, ...],
                  total: int, cap_bytes: int) -> int:
    # Folders are made one level at a time below `dest`, never `dest` itself: if it was removed,
    # the first os.mkdir or os.open fails (FileNotFoundError) instead of making it again.
    # dest is new and only ever gets real folders: no link can sit on the way.
    parent = dest
    for name in parts[:-1]:
        parent = parent / name
        _make_dir(parent)
    target = parent / parts[-1]
    if m.isdir():
        _make_dir(target)
        return total
    src = tar.extractfile(m)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
    with os.fdopen(fd, "wb") as out, src:
        os.fchmod(out.fileno(), 0o644)
        while chunk := src.read(_CHUNK):
            total += len(chunk)
            if total > cap_bytes:
                raise _Refused(f"the folder is over its cap of {cap_bytes} bytes")
            out.write(chunk)
    return total


class ServerFolders:
    """Keeps each server folder's snapshot up to date; one fetch at a time per (server, folder)."""

    def __init__(self, state) -> None:
        self.state = state
        self._locks: dict[tuple[str, str], asyncio.Lock] = {}

    async def ensure(self, server: str, folder: str, cap_bytes: int) -> None:
        """Bring the snapshot up to date, or record why it cannot be. Never raises for an
        unreachable server; the outcome is in `state.json`, which wire_mount reads."""
        try:
            snap = snapshot_dir(self.state.settings, server, folder)
        except ValueError:
            return  # nothing can be stored for it: wire_mount refuses the name
        async with self._lock(server, folder):
            try:
                if snap.is_dir():  # what a crashed refresh left: its archive, a half-made version
                    state = read_state(snap)
                    await asyncio.to_thread(_clean, snap, {v for v in (state.get("version"), state.get("previous"))
                                                           if isinstance(v, str)})
                await self._ensure(snap, server, folder, cap_bytes)
            except _Refused as exc:
                await asyncio.to_thread(_remove_copy, snap, str(exc))
            except OSError as exc:  # this machine's disk: the copy may be half-made
                log.warning("server folder %s/%s: %s", server, folder, exc)
                await asyncio.to_thread(_remove_copy, snap, f"server {server}: folder {folder} could not "
                                                            f"be stored here: {exc.strerror or exc}")

    def _lock(self, server: str, folder: str) -> asyncio.Lock:
        return self._locks.setdefault((server, folder), asyncio.Lock())

    async def forget(self, server: str, folder: str | None = None) -> None:
        """`forget`, each folder under its lock: a refresh running now ends first, and its
        version is removed with the rest."""
        for snap in _snapshots(self.state.settings, server, folder):
            async with self._lock(server, snap.name):
                await asyncio.to_thread(_forget_one, snap, server)

    async def _ensure(self, snap: Path, server: str, folder: str, cap_bytes: int) -> None:
        from app.deployer import servers  # here: its transport_for is what tests replace

        store = self.state.run_store
        row = await store.deploy_server_get(server)
        if row is None:
            raise _Refused(f"server {server}: no such server")
        entry = next((f for f in await store.deploy_server_folders(server) if f["name"] == folder), None)
        if entry is None:
            raise _Refused(f"server {server} has no folder {folder}")
        if not isinstance(row.get("helper"), int) or row["helper"] < FOLDER_HELPER:
            self._keep(snap, f"server {server}: run its setup step again to read folders",
                       lambda age: f"server {server}: run its setup step again to read folders "
                                   f"(using the copy of {age})", folder)
            return
        request = json.dumps({"path": entry["path"], "cap": cap_bytes}).encode()
        unreachable = f"server {server} could not be reached"

        def scrub(text: object) -> str:
            return _without_path(str(text), entry["path"], folder)

        try:
            t = await servers.transport_for(self.state, server)
            res = await t.run(["folderinfo"], stdin=request, timeout=INFO_TIMEOUT_S)
        except TransportError as exc:
            await self._mark_key(server, exc)
            self._keep(snap, f"{unreachable}: {scrub(exc)}", lambda age: f"{unreachable}: using the copy of {age}",
                       folder)
            return
        refusal = _refusal(res)
        if refusal is not None:  # the helper was reached and said no: the copy goes
            raise _Refused(f"server {server}: folder {folder}: {scrub(refusal)}")
        try:
            info = parse(res)
        except TransportError:
            info = None
        if info is None or not _info_shaped(info):  # garbled on the way: taken as the connection's failure
            garbled = f"{unreachable}: the folder's fingerprint could not be read"
            self._keep(snap, garbled, lambda age: f"{garbled} (using the copy of {age})", folder)
            return
        fingerprint = {"path": entry["path"], **info}
        skipped = _skipped_warning(folder, fingerprint)
        current = read_state(snap)
        if current.get("fingerprint") == fingerprint and current_version(snap, current) is not None:
            if current.get("warning") != skipped:
                _write_state(snap, {**current, "warning": skipped})
            return
        snap.mkdir(parents=True, exist_ok=True)
        archive = snap / ARCHIVE
        try:
            try:
                await t.fetch(["folderget"], request, archive, cap_bytes)
            except TransportError as exc:
                # Refusals come from folderinfo, just answered: a fetch that fails is taken as the
                # connection's failure, and the copy kept.
                await self._mark_key(server, exc)
                self._keep(snap, f"{unreachable}: {scrub(exc)}",
                           lambda age: f"{unreachable}: using the copy of {age}", folder)
                return
            try:
                new = await asyncio.to_thread(self._unpack, snap, archive, cap_bytes, server)
            except _Incomplete:
                self._keep(snap, f"{unreachable}: the folder's archive ended early",
                           lambda age: f"{unreachable}: using the copy of {age}", folder)
                return
            # The owner may have unlisted the folder, changed its path or deleted the server
            # while it was fetched: checked again, with no await between this and naming it.
            row = await store.deploy_server_get(server)
            listed = await store.deploy_server_folders(server)
            now = next((f for f in listed if f["name"] == folder), None)
            if row is None:
                raise _Refused(f"server {server}: no such server")
            if now is None:
                raise _Refused(f"server {server} has no folder {folder}")
            if now["path"] != entry["path"]:
                raise _Refused(f"server {server}: folder {folder} changed its path while it was fetched")
            previous = self._name(snap, new, fingerprint, skipped)
            await asyncio.to_thread(_clean, snap, {new.name} | ({previous} if previous else set()))
        finally:
            archive.unlink(missing_ok=True)

    async def _mark_key(self, server: str, exc: TransportError) -> None:
        """A changed host key marks the server, as Test connection and the Deployer do."""
        if isinstance(exc, HostKeyChanged):
            await self.state.run_store.deploy_server_update(server, state="host_key_changed")

    @staticmethod
    def _keep(snap: Path, error: str, warning, folder: str) -> None:
        """The copy stays with a warning (and the one about what it lacks); with no copy, the error."""
        current = read_state(snap)
        if current_version(snap, current) is not None:
            _write_state(snap, {**current, "warning": _joined(
                warning(_age(current.get("fetched_at"))), _skipped_warning(folder, current.get("fingerprint")))})
        else:
            _write_state(snap, {"error": error})

    @staticmethod
    def _unpack(snap: Path, archive: Path, cap_bytes: int, server: str) -> Path:
        """The archive unpacked into a new version folder, not named yet."""
        n = max([time.time_ns(), *(int(v[2:]) + 1 for v in _versions(snap))])
        new = snap / f"v-{n}"
        try:
            unpack(archive, new, cap_bytes)
        except _Refused as exc:
            shutil.rmtree(new, ignore_errors=True)
            raise _Refused(f"server {server}: {exc}") from None
        except BaseException:  # _Incomplete too: the old copy stays
            shutil.rmtree(new, ignore_errors=True)
            raise
        return new

    @staticmethod
    def _name(snap: Path, new: Path, fingerprint: dict, warning: str | None) -> str | None:
        """Name `new` in `state.json`: the swap. Returns the version it replaced."""
        old = current_version(snap)
        previous = old.name if old is not None else None
        _write_state(snap, {"fingerprint": fingerprint, "fetched_at": time.time(), "warning": warning,
                            "version": new.name, "previous": previous})
        return previous
