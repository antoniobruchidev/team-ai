"""The shell lock (spec Part 3, "The lock"), the same rules as eyeball's terminal lock.

This machine's browser never asks. Every other device unlocks with the shell password, a second
secret on top of the owner sign-in and the device Allow. An unlock is an in-memory token per tab (up
to MAX_UNLOCKS per device, the oldest dropped first) that ends after IDLE_S without activity or on
that tab's Lock; every one of a device's tokens ends on Forget or Deny, and every token whenever the
password is set, changed or cleared (also from the command line, while the backend runs).

Wrong passwords count, on disk so they survive restarts: DEVICE_MAX per device locks it out until
the lockout is cleared from this machine or another unlocked device; more than HOST_MAX across the
host within HOST_WINDOW_S refuses every remote unlock, which holds even when every try comes with a
fresh device id. A counters file that cannot be read refuses every remote unlock until it is deleted.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import secrets
import threading
import time
from pathlib import Path
from typing import Callable

from starlette.requests import HTTPConnection

from app.api.identity import Principal, from_this_machine

log = logging.getLogger(__name__)

PASSWORD_FILE = "shell_password"
FAILURES_FILE = "shell_unlock_failures.json"
MIN_LENGTH = 8
IDLE_S = 600
DEVICE_MAX = 5
MAX_UNLOCKS = 5  # per device: one per tab; a sixth drops the oldest
HOST_MAX = 20  # more than this many wrong passwords in the window refuses every remote unlock
HOST_WINDOW_S = 3600
UNLOCK_HEADER = "x-shell-unlock"
UNLOCK_QUERY = "unlock"
_N, _R, _P, _SALT, _DKLEN = 2**14, 8, 1, 16, 32


class LockError(Exception):
    """An unlock refused."""


class Locked(LockError):
    """A wrong password."""


class LockedOut(Locked):
    """This device has DEVICE_MAX wrong passwords: refused until its lockout is cleared."""


class HostLimit(LockError):
    """More than HOST_MAX wrong passwords on this host in the last hour."""


class CountersCorrupt(LockError):
    """The counters file cannot be read: every remote unlock is refused until it is deleted."""


class CountersUnwritable(LockError):
    """The counters file cannot be written: no guess is checked while a failure could not be counted."""


class NoPassword(LockError):
    """No shell password is set: remote devices are refused, not let in."""


def _write_private(path: Path, text: str) -> None:
    """Atomic, mode 600: a temporary file in the same folder, then a rename over the old one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    path.chmod(0o600)


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(_SALT)
    digest = hashlib.scrypt(pw.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=_DKLEN)
    return f"scrypt${_N}${_R}${_P}${salt.hex()}${digest.hex()}"


def _verify(stored: str, pw: str) -> bool:
    try:
        kind, n, r, p, salt, digest = stored.split("$")
        if kind != "scrypt":
            return False
        want = bytes.fromhex(digest)
        got = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p),
                             dklen=len(want))
    except ValueError:
        log.error("the shell password file is not a scrypt hash: every unlock is refused")
        return False
    return hmac.compare_digest(got, want)


class ShellLock:
    def __init__(self, tokens_dir: Path, clock: Callable[[], float] = time.time,
                 mono: Callable[[], float] = time.monotonic):
        self._pw_file = tokens_dir / PASSWORD_FILE
        self._failures_file = tokens_dir / FAILURES_FILE
        self._clock = clock  # wall time: the counters are on disk and outlive a restart
        self._mono = mono  # idle timers: in memory only
        self._lock = threading.Lock()  # the unlocks; never held across scrypt
        self._tries = threading.Lock()  # one try at a time, so parallel tries cannot race the counters
        # device id -> {unlock token: (last activity, the password hash it was unlocked under)},
        # oldest first
        self._unlocks: dict[str, dict[str, tuple[float, str]]] = {}

    # The password.

    def _stored(self) -> str | None:
        try:
            return self._pw_file.read_text().strip() or None
        except FileNotFoundError:
            return None

    def has_password(self) -> bool:
        return self._stored() is not None

    def set_password(self, pw: str) -> None:
        if len(pw) < MIN_LENGTH:
            raise ValueError(f"the shell password must be at least {MIN_LENGTH} characters")
        _write_private(self._pw_file, hash_password(pw) + "\n")
        with self._lock:
            self._unlocks.clear()

    def clear_password(self) -> None:
        self._pw_file.unlink(missing_ok=True)
        with self._lock:
            self._unlocks.clear()

    # The counters.

    def _read_failures(self) -> dict:
        try:
            data = json.loads(self._failures_file.read_text())
        except FileNotFoundError:
            return {"devices": {}, "host": []}
        except (OSError, ValueError) as e:
            raise CountersCorrupt(str(self._failures_file)) from e
        ok = (isinstance(data, dict) and isinstance(data.get("devices"), dict)
              and isinstance(data.get("host"), list)
              and all(isinstance(k, str) and isinstance(v, int) for k, v in data["devices"].items())
              and all(isinstance(t, (int, float)) for t in data["host"]))
        if not ok:
            raise CountersCorrupt(str(self._failures_file))
        data["host"] = [t for t in data["host"] if self._clock() - t < HOST_WINDOW_S]
        return data

    def _write_failures(self, data: dict) -> None:
        try:
            _write_private(self._failures_file, json.dumps(data))
        except OSError as e:
            log.error("shell unlock counters %s cannot be written: %s", self._failures_file, e)
            raise CountersUnwritable(str(self._failures_file)) from e

    # Unlocks.

    def unlock(self, device_id: str, pw: str) -> str:
        """An unlock token for this device. Blocks for one scrypt: call it in a thread."""
        with self._tries:
            stored = self._stored()
            if stored is None:
                raise NoPassword()
            try:
                failures = self._read_failures()
            except CountersCorrupt:
                log.error("shell unlock counters %s unreadable: every remote unlock is refused until "
                          "it is deleted", self._failures_file)
                raise
            if failures["devices"].get(device_id, 0) >= DEVICE_MAX:
                raise LockedOut()
            if len(failures["host"]) > HOST_MAX:
                raise HostLimit()
            # The try counts as a failure on disk before the guess is checked: if that write fails,
            # no guess is checked at all, so a full or read-only disk never means unlimited guesses.
            count = failures["devices"].get(device_id, 0) + 1
            stamp = self._clock()
            failures["devices"][device_id] = count
            failures["host"].append(stamp)
            self._write_failures(failures)  # CountersUnwritable: refused
            if not _verify(stored, pw):
                log.warning("wrong shell password from device %s… (%d of %d)", device_id[:6], count,
                            DEVICE_MAX)
                raise LockedOut() if count >= DEVICE_MAX else Locked()
            # Right: undo this try. A success resets the device's count and takes back only its own
            # host entry; the earlier wrong tries stay in the host window, so the host limit still
            # holds against fresh device ids.
            del failures["devices"][device_id]
            failures["host"].remove(stamp)
            try:
                self._write_failures(failures)
            except CountersUnwritable:
                pass  # the password was right; the try stays counted, which errs on the safe side
            token = secrets.token_urlsafe(32)
            with self._lock:
                held = self._unlocks.setdefault(device_id, {})
                held[token] = (self._mono(), stored)
                while len(held) > MAX_UNLOCKS:
                    del held[next(iter(held))]
            return token

    def check(self, device_id: str | None, unlock_token: str | None, refresh: bool = True) -> bool:
        """True while this device's unlock holds; refreshes the idle timer unless `refresh` is off."""
        if not device_id or not unlock_token:
            return False
        stored = self._stored()
        now = self._mono()
        with self._lock:
            held = self._unlocks.get(device_id)
            if not held:
                return False
            for token, (last, under) in list(held.items()):
                if now - last > IDLE_S or under != stored:
                    del held[token]  # idle, or the password changed since
            match = next((t for t in held if hmac.compare_digest(t.encode(), unlock_token.encode())), None)
            if not held:
                del self._unlocks[device_id]
            if match is None:
                return False
            if refresh:
                held[match] = (now, held[match][1])
            return True

    def touch(self, device_id: str, unlock_token: str) -> None:
        self.check(device_id, unlock_token)

    def end(self, device_id: str, unlock_token: str | None = None) -> None:
        """Ends one tab's unlock, or with no token every one of the device's (Forget, Deny)."""
        with self._lock:
            if unlock_token is None:
                self._unlocks.pop(device_id, None)
                return
            held = self._unlocks.get(device_id, {})
            for token in list(held):
                if hmac.compare_digest(token.encode(), unlock_token.encode()):
                    del held[token]
            if not held:
                self._unlocks.pop(device_id, None)

    def clear_lockout(self, device_id: str) -> None:
        """Takes the try lock, which an unlock holds across scrypt: call it in a thread."""
        with self._tries:
            failures = self._read_failures()  # CountersCorrupt: deleting the file is the way out
            if failures["devices"].pop(device_id, None) is not None:
                self._write_failures(failures)


def unlock_token_from(conn: HTTPConnection) -> str | None:
    """The `X-Shell-Unlock` header on HTTP, the `unlock` query parameter on a WebSocket."""
    if conn.scope.get("type") == "websocket":
        return conn.query_params.get(UNLOCK_QUERY) or None
    return conn.headers.get(UNLOCK_HEADER) or None


def shell_allowed(conn: HTTPConnection, principal: Principal, lock: ShellLock, refresh: bool = True) -> bool:
    """This machine always; a remote owner device only while its unlock holds."""
    if principal.kind != "owner":
        return False
    if from_this_machine(conn):
        return True
    return lock.check(principal.device, unlock_token_from(conn), refresh=refresh)
