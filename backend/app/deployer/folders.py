"""A Storage on a deploy server's folder runs on the canvas against a local snapshot of it.

The snapshot lives in `snapshot_dir`: `files/` (the content) and `state.json`. Before a run,
`ServerFolders.ensure` asks the server's helper for the folder's fingerprint and fetches it again
only when it changed. An unreachable server, or one whose helper is too old to send folders, keeps
the last copy with a warning; a folder no longer listed, a helper's refusal or a refused archive
removes the copy, so a folder the owner took away is never read again.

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


def unpack(archive: Path, dest: Path, cap_bytes: int) -> None:
    """Unpack the uncompressed tar `archive` into the new folder `dest`, member by member: files
    0644, folders 0755, nothing else. _Refused on a member not allowed or past `cap_bytes`,
    _Incomplete when it has no end-of-archive marker; the caller removes `dest` then."""
    size = archive.stat().st_size
    if size % tarfile.BLOCKSIZE or size < 2 * tarfile.BLOCKSIZE:
        raise _Incomplete()
    dest.mkdir(mode=0o755)
    total = 0
    try:
        tar = tarfile.open(archive, mode="r:")
    except (tarfile.TarError, OSError) as exc:
        raise _Refused(f"the folder's archive cannot be read: {exc}") from None
    with tar:
        try:
            for m in tar:
                parts = _member_parts(m)
                if not parts:
                    continue  # "." or "./": the folder itself
                target = dest.joinpath(*parts)
                # dest is new and only ever gets real folders: no link can sit on the way.
                target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
                if m.isdir():
                    target.mkdir(mode=0o755, exist_ok=True)
                    os.chmod(target, 0o755, follow_symlinks=False)
                    continue
                if total + m.size > cap_bytes:
                    raise _Refused(f"the folder is over its cap of {cap_bytes} bytes")
                src = tar.extractfile(m)
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
                with os.fdopen(fd, "wb") as out, src:
                    os.fchmod(out.fileno(), 0o644)
                    while chunk := src.read(_CHUNK):
                        total += len(chunk)
                        if total > cap_bytes:
                            raise _Refused(f"the folder is over its cap of {cap_bytes} bytes")
                        out.write(chunk)
            if not _ends_complete(archive, tar.offset):  # tarfile stops quietly at a member's end
                raise _Incomplete()
        except (tarfile.TarError, EOFError) as exc:
            raise _Refused(f"the folder's archive cannot be read: {exc}") from None
        except FileExistsError:
            raise _Refused("the folder's archive is refused: it names a file twice") from None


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
        lock = self._locks.setdefault((server, folder), asyncio.Lock())
        async with lock:
            try:
                await self._ensure(snap, server, folder, cap_bytes)
            except _Refused as exc:
                await asyncio.to_thread(self._remove, snap, str(exc))
            except OSError as exc:  # this machine's disk: the copy may be half-made
                log.warning("server folder %s/%s: %s", server, folder, exc)
                await asyncio.to_thread(self._remove, snap, f"server {server}: folder {folder} could not "
                                                            f"be stored here: {exc.strerror or exc}")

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
                                   f"(using the copy of {age})")
            return
        request = json.dumps({"path": entry["path"], "cap": cap_bytes}).encode()
        unreachable = f"server {server} could not be reached"
        try:
            t = await servers.transport_for(self.state, server)
            res = await t.run(["folderinfo"], stdin=request, timeout=INFO_TIMEOUT_S)
        except TransportError as exc:
            await self._mark_key(server, exc)
            self._keep(snap, f"{unreachable}: {exc}", lambda age: f"{unreachable}: using the copy of {age}")
            return
        try:
            info = parse(res)
        except TransportError as exc:  # the helper was reached and said no
            raise _Refused(f"server {server}: {exc}") from None
        fingerprint = {"path": entry["path"], **info}
        current = read_state(snap)
        if current.get("fingerprint") == fingerprint and (snap / "files").is_dir():
            if current.get("warning") is not None:
                _write_state(snap, {**current, "warning": None})
            return
        snap.mkdir(parents=True, exist_ok=True)
        archive = snap / "files.tar"
        try:
            try:
                await t.fetch(["folderget"], request, archive, cap_bytes)
            except TransportError as exc:
                # Refusals come from folderinfo, just answered: a fetch that fails is taken as the
                # connection's failure, and the copy kept.
                await self._mark_key(server, exc)
                self._keep(snap, f"{unreachable}: {exc}", lambda age: f"{unreachable}: using the copy of {age}")
                return
            try:
                await asyncio.to_thread(self._replace, snap, archive, cap_bytes, server, fingerprint)
            except _Incomplete:
                self._keep(snap, f"{unreachable}: the folder's archive ended early",
                           lambda age: f"{unreachable}: using the copy of {age}")
        finally:
            archive.unlink(missing_ok=True)

    async def _mark_key(self, server: str, exc: TransportError) -> None:
        """A changed host key marks the server, as Test connection and the Deployer do."""
        if isinstance(exc, HostKeyChanged):
            await self.state.run_store.deploy_server_update(server, state="host_key_changed")

    @staticmethod
    def _keep(snap: Path, error: str, warning) -> None:
        """The copy stays with a warning; with no copy, the error."""
        current = read_state(snap)
        if (snap / "files").is_dir() and "error" not in current:
            _write_state(snap, {**current, "warning": warning(_age(current.get("fetched_at")))})
        else:
            _write_state(snap, {"error": error})

    @staticmethod
    def _replace(snap: Path, archive: Path, cap_bytes: int, server: str, fingerprint: dict) -> None:
        new, old, files = snap / "files.new", snap / "files.old", snap / "files"
        for leftover in (new, old):
            shutil.rmtree(leftover, ignore_errors=True)
        try:
            unpack(archive, new, cap_bytes)
        except _Refused as exc:
            shutil.rmtree(new, ignore_errors=True)
            raise _Refused(f"server {server}: {exc}") from None
        except BaseException:  # _Incomplete too: the old copy stays
            shutil.rmtree(new, ignore_errors=True)
            raise
        if files.exists():
            os.rename(files, old)
        os.rename(new, files)
        shutil.rmtree(old, ignore_errors=True)
        _write_state(snap, {"fingerprint": fingerprint, "fetched_at": time.time(), "warning": None})

    @staticmethod
    def _remove(snap: Path, error: str) -> None:
        for name in ("files", "files.new", "files.old"):
            shutil.rmtree(snap / name, ignore_errors=True)
        (snap / "files.tar").unlink(missing_ok=True)
        _write_state(snap, {"error": error})
