"""Short-lived tokens that let a TV read one workflow. In memory only: a restart ends every cast.
Kept apart from TokenStore on purpose: the generic principal never resolves one."""
from __future__ import annotations

import secrets
import time
from collections.abc import Callable

TTL_S = 3600


class TvTokens:
    def __init__(self) -> None:
        self._tokens: dict[str, tuple[str, float]] = {}  # token -> (slug, expiry)
        self._on_revoke: list[Callable[[str], None]] = []

    def issue(self, slug: str, now: float | None = None) -> tuple[str, int]:
        now = time.time() if now is None else now
        self._purge(now)
        token = secrets.token_urlsafe(32)
        self._tokens[token] = (slug, now + TTL_S)
        return token, TTL_S

    def resolve(self, token: str | None, now: float | None = None) -> str | None:
        if not token:
            return None
        found = self._tokens.get(token)
        if found is None:
            return None
        now = time.time() if now is None else now
        if now >= found[1]:
            self._tokens.pop(token, None)
            return None
        return found[0]

    def revoke(self, token: str) -> None:
        if self._tokens.pop(token, None) is not None:
            for cb in self._on_revoke:
                cb(token)

    def revoke_slug(self, slug: str) -> None:
        for token in [t for t, (s, _) in self._tokens.items() if s == slug]:
            self.revoke(token)

    def on_revoke(self, cb: Callable[[str], None]) -> None:
        self._on_revoke.append(cb)

    def _purge(self, now: float) -> None:
        for token in [t for t, (_, exp) in self._tokens.items() if now >= exp]:
            del self._tokens[token]
