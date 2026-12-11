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
CHAIN_MAX_S = 12 * 3600  # a TV renews its own token for this long after the phone last issued one
LIVE_PER_CHAIN = 3  # a renewal that would make a fourth unexpired token in one chain is refused


class TooManyTokens(Exception):
    """The chain already holds LIVE_PER_CHAIN unexpired tokens: renew again once one has expired."""


class TvTokens:
    """Thread-safe: the token routes run in the threadpool, the TV feed on the event loop.
    Revoke callbacks run outside the lock, on the revoking thread.

    Every token belongs to a chain: `issue` (the phone) starts one, `renew` (the TV) adds to it, no
    token outlives CHAIN_MAX_S after the chain's anchor, and revoking any token of a chain ends all of
    it. A token is kept after it expires (it no longer resolves) until its chain is over, so a phone
    that slept past its own token's hour still ends the TV's renewals when it revokes that token."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tokens: dict[str, tuple[str, float, int]] = {}  # token -> (slug, expiry, chain)
        self._chains: dict[int, float] = {}  # chain -> anchor (when the phone issued its first token)
        self._chain_tokens: dict[int, set[str]] = {}  # chain -> its tokens, expired ones included
        self._next_chain = 0
        self._on_revoke: list[Callable[[str], None]] = []

    def issue(self, slug: str, now: float | None = None) -> tuple[str, int]:
        now = time.time() if now is None else now
        token = secrets.token_urlsafe(32)
        with self._lock:
            self._purge(now)
            self._next_chain += 1
            self._chains[self._next_chain] = now
            self._chain_tokens[self._next_chain] = {token}
            self._tokens[token] = (slug, now + TTL_S, self._next_chain)
        return token, TTL_S

    def renew(self, token: str | None, now: float | None = None) -> tuple[str, int] | None:
        """A new token for the same workflow, in the same chain, and its lifetime in whole seconds. It
        never outlives the chain: its expiry is capped at the anchor + CHAIN_MAX_S. None if `token` does
        not resolve or less than a second of the chain is left. Raises TooManyTokens when the chain already
        holds LIVE_PER_CHAIN unexpired tokens. `token` stays valid until its own expiry."""
        if not token:
            return None
        now = time.time() if now is None else now
        fresh = secrets.token_urlsafe(32)
        with self._lock:
            found = self._tokens.get(token)
            if found is None or now >= found[1]:
                return None
            slug, _, chain = found
            expiry = min(now + TTL_S, self._chains[chain] + CHAIN_MAX_S)
            if expiry - now < 1:
                return None
            members = self._chain_tokens[chain]
            if sum(1 for t in members if now < self._tokens[t][1]) >= LIVE_PER_CHAIN:
                raise TooManyTokens
            self._purge(now)
            self._tokens[fresh] = (slug, expiry, chain)
            members.add(fresh)
        return fresh, int(expiry - now)

    def resolve(self, token: str | None, now: float | None = None) -> str | None:
        if not token:
            return None
        now = time.time() if now is None else now
        with self._lock:
            found = self._tokens.get(token)
            if found is None or now >= found[1]:
                return None
            return found[0]

    def revoke(self, token: str) -> None:
        """Ends the whole chain `token` belongs to."""
        with self._lock:
            found = self._tokens.get(token)
            gone = [] if found is None else self._drop_chain(found[2])
            callbacks = list(self._on_revoke)
        self._fire(callbacks, gone)

    def revoke_slug(self, slug: str) -> None:
        with self._lock:
            chains = {c for s, _, c in self._tokens.values() if s == slug}
            gone = [t for c in chains for t in self._drop_chain(c)]
            callbacks = list(self._on_revoke)
        self._fire(callbacks, gone)

    def on_revoke(self, cb: Callable[[str], None]) -> None:
        with self._lock:
            self._on_revoke.append(cb)

    def off_revoke(self, cb: Callable[[str], None]) -> None:
        with self._lock:
            if cb in self._on_revoke:
                self._on_revoke.remove(cb)

    @staticmethod
    def _fire(callbacks: list[Callable[[str], None]], tokens: list[str]) -> None:
        for token in tokens:
            for cb in callbacks:
                try:
                    cb(token)
                except Exception:  # noqa: BLE001 - one broken listener never stops the others
                    log.exception("TV token revoke callback failed")

    def _drop_chain(self, chain: int) -> list[str]:  # caller holds the lock
        gone = list(self._chain_tokens.pop(chain, ()))
        for token in gone:
            del self._tokens[token]
        self._chains.pop(chain, None)
        return gone

    def _purge(self, now: float) -> None:  # caller holds the lock
        """Drops chains that can hold no live token any more: no token outlives anchor + CHAIN_MAX_S."""
        for chain in [c for c, anchor in self._chains.items() if now >= anchor + CHAIN_MAX_S]:
            self._drop_chain(chain)
