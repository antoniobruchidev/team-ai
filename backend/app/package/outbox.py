"""The package's durable outbox: webhook posts, failure reports and heartbeats are queued in runs.sqlite and
sent from there, so a package keeps reporting through an outage of its destination or of TeamAI."""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from typing import Any, Awaitable, Callable

import httpx

from app.nodes.base import NodeError
from app.package.home import TEAMAI_HEALTH
from app.posting import TIMEOUT_S, build_post

log = logging.getLogger(__name__)

OUTBOX_KEEP_S = 7 * 86400
BACKOFF_FIRST_S = 5
BACKOFF_CAP_S = 600
POLL_S = 1.0
HEALTH = "teamai-health"  # the destination name health rows carry; it is not in destinations.json
UNKNOWN_DESTINATION = "unknown destination"

Sender = Callable[[dict], Awaitable[int]]


class SendError(Exception):
    """A row that cannot be sent; the text is kept as its last_error."""


def new_post_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(8)}"


class Outbox:
    def __init__(self, store, send: Sender, clock: Callable[[], float] = time.time) -> None:
        self.store = store
        self._send = send
        self.clock = clock
        self.last_ok_at: float | None = None  # the last time any row was taken by its receiver
        self._wake = asyncio.Event()

    async def add(self, kind: str, destination: str, body: Any, post_id: str) -> None:
        await self.store.outbox_add(kind, destination, body, post_id, self.clock())
        self._wake.set()

    async def drain_once(self) -> int:
        """Send every row that is due, oldest first; the number sent. A row that fails holds back the
        later rows for its destination, so an outage never reorders them."""
        sent = 0
        blocked: set[str] = set()
        for row in await self.store.outbox_rows():
            now = self.clock()
            if now - row["created_at"] > OUTBOX_KEEP_S:
                await self.store.outbox_delete(row["id"])
                log.warning("outbox: dropped %s %s for %s, unsent after %d days (last error: %s)",
                            row["kind"], row["post_id"], row["destination"], OUTBOX_KEEP_S // 86400,
                            row["last_error"])
                continue
            if row["destination"] in blocked or row["next_at"] > now:
                continue
            try:
                status = await self._send(row)
                error = None if 200 <= status < 300 else f"answered {status}"
            except SendError as exc:
                error = str(exc)
            except httpx.HTTPError as exc:  # its text can carry the URL: name only the kind
                error = f"could not be reached ({type(exc).__name__})"
            except Exception as exc:  # noqa: BLE001 - a row must not stop the loop
                error = type(exc).__name__
            if error is None:
                await self.store.outbox_delete(row["id"])
                self.last_ok_at = self.clock()
                sent += 1
            else:
                delay = min(BACKOFF_FIRST_S * 2 ** min(row["tries"], 10), BACKOFF_CAP_S)
                await self.store.outbox_failed(row["id"], now + delay, error)
                blocked.add(row["destination"])
        return sent

    async def run_forever(self) -> None:
        while True:
            try:
                await self.drain_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("outbox: a pass failed")
            try:
                await asyncio.wait_for(self._wake.wait(), POLL_S)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()


def make_sender(home, package, transport: httpx.AsyncBaseTransport | None = None) -> Sender:
    """Sends a row signed: a post with its destination's secret, health with TEAMAI_HEALTH."""

    def destination_of(row: dict) -> dict:
        if row["destination"] == HEALTH:
            secret = home.secrets.get_many([TEAMAI_HEALTH]).get(TEAMAI_HEALTH)
            if package.teamai is None or not secret:
                raise SendError("health is not set up")
            base = package.teamai.url.rstrip("/")
            return {"url": f"{base}/package-health/{package.teamai.instance}", "secret": secret}
        found = home.destinations.get(row["destination"])
        if found is None:
            raise SendError(UNKNOWN_DESTINATION)
        return found

    async def send(row: dict) -> int:
        dest = destination_of(row)
        try:
            raw, headers = build_post(dest, row["body"], row["post_id"], time.time())
        except NodeError as exc:
            raise SendError(str(exc)) from None
        async with httpx.AsyncClient(timeout=TIMEOUT_S, transport=transport) as client:
            return (await client.post(dest["url"], content=raw, headers=headers)).status_code

    return send


class OutboxPoster:
    """The Poster of a package: queues the post and answers at once."""

    def __init__(self, outbox: Outbox) -> None:
        self._outbox = outbox

    async def post(self, destination: str, body: Any, post_id: str) -> dict:
        await self._outbox.add("post", destination, body, post_id)
        return {"queued": post_id}


async def heartbeat_once(engine) -> None:
    """Queue a heartbeat; it replaces any the outbox still holds."""
    outbox = engine.outbox
    post_id = new_post_id("hb")
    await outbox.add("heartbeat", HEALTH, {
        "kind": "heartbeat", "id": post_id, "at": outbox.clock(),
        "package": {"slug": engine.manifest.get("slug"), "version": engine.manifest.get("package_version")},
        "interval_s": engine.package.heartbeat_s, "last_ok_at": outbox.last_ok_at,
    }, post_id)


async def heartbeat_forever(engine) -> None:
    """One heartbeat now and one every `heartbeat_s`."""
    while True:
        await heartbeat_once(engine)
        await asyncio.sleep(engine.package.heartbeat_s)
