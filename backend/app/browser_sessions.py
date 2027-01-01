"""Browser sign-ins (docs/superpowers/specs/2027-01-01-browser-sign-in-design.md).

A browser sends a cookie to every port of a host, so a cookie alone must not be enough. A session has two halves: the
cookie, which a script of the page cannot read, and the page key, which the page keeps in its localStorage, and that
belongs to one host and port. The media key stands in for the page key in the address of a picture, a video or a
download, which can send no header (app/api/identity.py says on which routes).

One cookie can have several page keys: the same browser signed in on two ports of this host (7440 and 7441) has one
cookie for both. Only hashes are kept, in `<tokens_dir>/browser-sign-ins.json`. That file also says that the owner token
was made by a version whose cookie does not hold it: see TokenStore.replace_old_owner_token.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal

from app.devices import public_id
from app.store.private_file import write_private_json

log = logging.getLogger(__name__)

FILE = "browser-sign-ins.json"
MAX_AGE_S = 30 * 24 * 3600
MOST = 50  # of the local ones, and of the remote ones: the phone token alone must not sign out the computer
MOST_KEYS = 50  # of one session: one for each port and sign-in


@dataclass(frozen=True)
class SignedIn:
    """The three values of a new sign-in, which only the browser keeps."""
    cookie: str
    key: str
    media: str


@dataclass(frozen=True)
class Session:
    id: str
    via: Literal["local", "remote"]


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class BrowserSessions:
    def __init__(self, tokens_dir: Path, clock: Callable[[], float] = time.time):
        self.path = tokens_dir / FILE
        self._clock = clock
        self._lock = threading.Lock()
        self._rows: dict[str, dict] = {}  # id, the hash of the cookie -> row
        self._read_at: tuple | None = None  # the file as last read or written
        self._watches: dict[str, asyncio.Event] = {}
        with self._lock:
            self._load()

    def _stamp(self) -> tuple | None:
        try:
            st = self.path.stat()
        except OSError:
            return None
        return st.st_ino, st.st_mtime_ns, st.st_size

    def _load(self) -> None:
        """Again when another program changed it: `python -m app.tokens rotate-owner` with TeamAI running. What is open
        for a session that is gone is closed then."""
        stamp = self._stamp()
        if stamp == self._read_at and self._read_at is not None:
            return
        self._read_at, rows = stamp, []
        try:
            rows = json.loads(self.path.read_text())
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            log.exception("%s cannot be read: every browser has to sign in again", self.path)
        before = set(self._rows)
        self._rows = {r["id"]: r for r in rows if _usable(r)} if isinstance(rows, list) else {}
        self._fire(before - set(self._rows))

    def _save(self) -> None:
        write_private_json(self.path, list(self._rows.values()))
        self._read_at = self._stamp()

    def _fresh(self, row: dict | None) -> bool:
        return row is not None and 0 <= self._clock() - row["made"] < MAX_AGE_S

    def sign_in(self, via: Literal["local", "remote"], cookie: str | None = None, device: str | None = None) -> SignedIn:
        """A new session, or one more page key for the session this browser's cookie is of."""
        key, media = secrets.token_hex(32), secrets.token_hex(32)
        pair = {"key": _hash(key), "media": _hash(media)}
        with self._lock:
            self._load()
            row = self._rows.get(_hash(cookie)) if cookie else None
            if not self._fresh(row) or row["via"] != via:
                cookie = secrets.token_hex(32)
                row = {"id": _hash(cookie), "via": via, "keys": [], "device": None}
            row = {**row, "made": self._clock(), "keys": [*row["keys"], pair][-MOST_KEYS:],
                   "device": public_id(device) if device else row["device"]}
            rows = {**self._rows, row["id"]: row}
            fresh = sorted((r for r in rows.values() if self._fresh(r)), key=lambda r: r["made"])
            kept = [r for v in ("local", "remote") for r in [r for r in fresh if r["via"] == v][-MOST:]]
            gone = set(rows) - {r["id"] for r in kept}
            self._rows = {r["id"]: r for r in kept}
            self._save()
        self._fire(gone)
        return SignedIn(cookie, key, media)

    def find(self, cookie: str | None, value: str | None, kind: Literal["key", "media"] = "key") -> Session | None:
        """The session of this cookie, when the value is a page key (or a media key) of it."""
        if not cookie or not value:
            return None
        with self._lock:
            self._load()
            row = self._rows.get(_hash(cookie))
        if not self._fresh(row):
            return None
        given = _hash(value)
        if not any(hmac.compare_digest(given, k[kind]) for k in row["keys"]):
            return None
        return Session(row["id"], row["via"])

    def bind(self, session: str, device: str) -> None:
        """The device this session is used from, so that it ends with it."""
        public = public_id(device)
        with self._lock:
            self._load()
            row = self._rows.get(session)
            if row is not None and row["device"] != public:
                self._rows[session] = {**row, "device": public}
                self._save()

    def _end(self, which: Callable[[dict], bool]) -> None:
        with self._lock:
            self._load()
            gone = [i for i, row in self._rows.items() if which(row)]
            if not gone:  # and no file is made: one says that the owner token is a new one
                return
            for i in gone:
                del self._rows[i]
            self._save()
        self._fire(gone)

    def end_device(self, device: str) -> None:
        public = public_id(device)
        self._end(lambda row: row["device"] == public)

    def end_remote(self, keep: str | None = None) -> None:
        self._end(lambda row: row["via"] == "remote" and row["id"] != keep)

    def end_all(self) -> None:
        self._end(lambda row: True)

    def watch(self, session: str) -> asyncio.Event:
        """Set when the session ends. Call it, and what ends a session, on the event loop."""
        return self._watches.setdefault(session, asyncio.Event())

    def _fire(self, sessions) -> None:
        for session in sessions:
            if (event := self._watches.pop(session, None)) is not None:
                event.set()


def _usable(row) -> bool:
    return (isinstance(row, dict) and isinstance(row.get("id"), str) and row.get("via") in ("local", "remote")
            and isinstance(row.get("made"), (int, float)) and not isinstance(row.get("made"), bool)
            and "device" in row and isinstance(row.get("keys"), list)
            and all(isinstance(k, dict) and isinstance(k.get("key"), str) and isinstance(k.get("media"), str)
                    for k in row["keys"]))
