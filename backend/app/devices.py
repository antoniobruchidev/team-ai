"""Device approval (spec Part 4): an owner sign-in from another device must be allowed once.

A device is a browser holding the `harness_device` cookie: a random id, which is a secret like a
token. So no answer carries it: to others a device is its `public_id`. Its record is pending until the owner allows or denies it, or a one-time pair code from
Connect phone allows it. The records live in `<tokens_dir>/devices.json` (mode 600, rewritten
atomically); pair codes are in memory only. This module decides nothing about requests: the gate
in app/api/identity.py does.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

PENDING, ALLOWED, DENIED = "pending", "allowed", "denied"
RETURN_AFTER_S = 600  # a device seen again after this much silence is marked in the list
SEEN_WRITE_S = 60  # last_seen alone is written to disk at most this often per device
NOTICE_QUIET_S = 10  # a page's parallel first requests each make a record, but tell the owner once
PENDING_CAP = 20  # pending records kept; one client that drops its cookie cannot flood the list
PAIR_TTL_S = 600
NAME_MAX = 60
UA_MAX = 300


def public_id(device_id: str) -> str:
    """The name a device has in lists and routes: it tells nothing about the cookie."""
    return hashlib.sha256(b"teamai-device:" + device_id.encode()).hexdigest()[:32]


def shown(row: dict) -> dict:
    """A record as others may see it."""
    return {**row, "id": public_id(row["id"])}


class DeviceStore:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self.path = path
        self._clock = clock
        self._lock = threading.Lock()
        self._devices: dict[str, dict] = self._load()
        self._written: dict[str, float] = {}  # id -> last_seen as last written
        # (ua, login, ip) -> when the owner was last told. Only the notice is deduped, never the
        # identity: every cookie-less request gets its own fresh id.
        self._noticed: dict[tuple, float] = {}
        self._watches: dict[str, asyncio.Event] = {}
        # Called with the new record when a device starts waiting (not for a quiet seen).
        self.on_waiting: Callable[[dict], None] | None = None
        # Called with the id when a device is denied or forgotten (also by Rotate's forget_others):
        # its shell unlock ends with it.
        self.on_forgotten: Callable[[str], None] | None = None

    def _load(self) -> dict[str, dict]:
        try:
            rows = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            log.exception("devices file %s unreadable: starting with no devices", self.path)
            return {}
        if not isinstance(rows, list):
            return {}
        kept = {r["id"]: r for r in rows if _usable(r)}
        if len(kept) < len(rows):
            log.warning("devices file %s: dropped %d rows without an id, status or last_seen",
                        self.path, len(rows) - len(kept))
        return kept

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{secrets.token_hex(4)}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(list(self._devices.values()), f, indent=1)
            os.replace(tmp, self.path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        self.path.chmod(0o600)
        self._written = {i: d["last_seen"] for i, d in self._devices.items()}

    def seen(self, device_id: str | None, user_agent: str, tailscale_login: str | None,
             ip: str | None = None, quiet: bool = False) -> tuple[str, str]:
        """(device id, status) for a request; an unknown or missing id gets a new pending record
        under a fresh id (a client never picks its own id)."""
        now = self._clock()
        created = None
        with self._lock:
            row = self._devices.get(device_id) if device_id else None
            if row is not None:
                if ip:
                    row["ip"] = ip
                if now - row["last_seen"] > RETURN_AFTER_S:
                    row["returned_after_silence"] = True
                    row["last_seen"] = now
                    self._save()
                else:
                    row["last_seen"] = now
                    if now - self._written.get(row["id"], 0) > SEEN_WRITE_S:
                        self._save()
                return row["id"], row["status"]
            new_id = secrets.token_urlsafe(24)
            pending = [d for d in self._devices.values() if d["status"] == PENDING]
            if len(pending) >= PENDING_CAP:  # the oldest waiting record makes room
                oldest = min(pending, key=lambda d: d["last_seen"])
                del self._devices[oldest["id"]]
            created = {
                "id": new_id, "name": "", "status": PENDING, "first_seen": now, "last_seen": now,
                "user_agent": (user_agent or "")[:UA_MAX], "tailscale_login": tailscale_login,
                "returned_after_silence": False, "ip": ip,
            }
            self._devices[new_id] = created
            self._save()
            if not quiet:
                key = (user_agent, tailscale_login, ip)
                self._noticed = {k: t for k, t in self._noticed.items() if now - t <= NOTICE_QUIET_S}
                quiet = key in self._noticed
                self._noticed[key] = now
        if not quiet and self.on_waiting is not None:
            try:
                self.on_waiting(dict(created))
            except Exception:  # noqa: BLE001 - telling the owner must not refuse the request
                log.exception("telling the owner about a new device failed")
        return new_id, PENDING

    def get(self, device_id: str) -> dict | None:
        row = self._devices.get(device_id)
        return dict(row) if row is not None else None

    def by_public_id(self, public: str) -> str | None:
        return next((i for i in list(self._devices) if public_id(i) == public), None)

    def _set(self, device_id: str, **fields) -> None:
        with self._lock:
            row = self._devices[device_id]  # KeyError: no such device
            row.update(fields)
            self._save()

    def allow(self, device_id: str, name: str) -> None:
        self._set(device_id, status=ALLOWED, name=_name(name), returned_after_silence=False)

    def deny(self, device_id: str) -> None:
        self._set(device_id, status=DENIED, returned_after_silence=False)
        self._forgotten(device_id)
        self._fire(device_id)

    def rename(self, device_id: str, name: str) -> None:
        self._set(device_id, name=_name(name), returned_after_silence=False)

    def forget(self, device_id: str) -> None:
        with self._lock:
            del self._devices[device_id]  # KeyError: no such device
            self._save()
        self._forgotten(device_id)
        self._fire(device_id)

    def forget_others(self, keep_id: str | None) -> None:
        with self._lock:
            gone = [i for i in self._devices if i != keep_id]
            for i in gone:
                del self._devices[i]
            self._save()
        for i in gone:
            self._forgotten(i)
            self._fire(i)

    def list(self) -> list[dict]:
        """Pending first, then the rest, most recently seen first within each."""
        rows = [dict(r) for r in self._devices.values()]
        rows.sort(key=lambda r: (r["status"] != PENDING, -r["last_seen"]))
        return rows

    def watch(self, device_id: str) -> asyncio.Event:
        """Set when the device is denied or forgotten. Call it on the event loop."""
        event = self._watches.get(device_id)
        if event is None:
            event = self._watches[device_id] = asyncio.Event()
        return event

    def _forgotten(self, device_id: str) -> None:
        if self.on_forgotten is not None:
            self.on_forgotten(device_id)

    def _fire(self, device_id: str) -> None:
        event = self._watches.pop(device_id, None)
        if event is not None:
            event.set()


def _usable(row) -> bool:
    """A row every request can read: a hand-edited one missing these is dropped, not a 500 each time."""
    if not (isinstance(row, dict) and isinstance(row.get("id"), str) and row.get("status") in (PENDING, ALLOWED, DENIED)):
        return False
    seen = row.get("last_seen")
    return isinstance(seen, (int, float)) and not isinstance(seen, bool)


def _name(name: str) -> str:
    return " ".join(str(name).split())[:NAME_MAX]


class PairCodes:
    """One-time codes that allow the device signing in with them; valid PAIR_TTL_S, kept in memory."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._codes: dict[str, float] = {}  # code -> expiry
        self._lock = threading.Lock()

    def mint(self) -> str:
        now = self._clock()
        code = secrets.token_urlsafe(12)
        with self._lock:
            self._codes = {c: t for c, t in self._codes.items() if t > now}
            self._codes[code] = now + PAIR_TTL_S
        return code

    def redeem(self, code: str) -> bool:
        if not code:
            return False
        with self._lock:
            expiry = self._codes.pop(code, None)
        return expiry is not None and expiry > self._clock()
