"""Short-lived tokens that let a TV read one workflow. In memory only: a restart ends every cast.
Kept apart from TokenStore on purpose: the generic principal never resolves one."""
from __future__ import annotations

import logging
import secrets
import threading
import time
from collections.abc import Callable

log = logging.getLogger(__name__)

TTL_S = 3600


class TvTokens:
    """Thread-safe: the token routes run in the threadpool, the TV feed on the event loop.
    Revoke callbacks run outside the lock, on the revoking thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tokens: dict[str, tuple[str, float]] = {}  # token -> (slug, expiry)
        self._on_revoke: list[Callable[[str], None]] = []

    def issue(self, slug: str, now: float | None = None) -> tuple[str, int]:
        now = time.time() if now is None else now
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._purge(now)
            self._tokens[token] = (slug, now + TTL_S)
        return token, TTL_S

    def resolve(self, token: str | None, now: float | None = None) -> str | None:
        if not token:
            return None
        now = time.time() if now is None else now
        with self._lock:
            found = self._tokens.get(token)
            if found is None:
                return None
            if now >= found[1]:
                self._tokens.pop(token, None)
                return None
            return found[0]

    def revoke(self, token: str) -> None:
        with self._lock:
            gone = self._tokens.pop(token, None) is not None
            callbacks = list(self._on_revoke)
        if not gone:
            return
        for cb in callbacks:
            try:
                cb(token)
            except Exception:  # noqa: BLE001 - one broken listener never stops the others
                log.exception("TV token revoke callback failed")

    def revoke_slug(self, slug: str) -> None:
        with self._lock:
            tokens = [t for t, (s, _) in self._tokens.items() if s == slug]
        for token in tokens:
            self.revoke(token)

    def on_revoke(self, cb: Callable[[str], None]) -> None:
        with self._lock:
            self._on_revoke.append(cb)

    def off_revoke(self, cb: Callable[[str], None]) -> None:
        with self._lock:
            if cb in self._on_revoke:
                self._on_revoke.remove(cb)

    def _purge(self, now: float) -> None:  # caller holds the lock
        for token in [t for t, (_, exp) in self._tokens.items() if now >= exp]:
            del self._tokens[token]
