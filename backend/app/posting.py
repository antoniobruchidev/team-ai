"""Sending a signed webhook post to an owner-set destination."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Protocol

import httpx

from app.nodes.base import NodeError
from app.webhooks import sign

TIMEOUT_S = 30
TRIES = 3
RETRY_WAITS_S = (1, 2, 4)


async def _wait(seconds: float) -> None:
    await asyncio.sleep(seconds)


class Poster(Protocol):
    async def post(self, destination: str, body: Any, post_id: str) -> dict: ...


def build_post(destination: dict, body: Any, post_id: str, now: float) -> tuple[bytes, dict[str, str]]:
    """The raw body and the headers of one post, signed with the destination's secret."""
    raw = json.dumps(body, separators=(",", ":")).encode()
    timestamp = str(int(now))
    headers = {
        "Content-Type": "application/json",
        "X-TeamAI-Timestamp": timestamp,
        "X-TeamAI-Signature": sign(destination["secret"], timestamp, raw),
        "X-TeamAI-Post-Id": post_id,
    }
    return raw, headers


class DirectPoster:
    """Posts straight from this process. A package swaps it for an outbox."""

    def __init__(self, destinations, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._destinations = destinations
        self._transport = transport

    async def post(self, destination: str, body: Any, post_id: str) -> dict:
        found = self._destinations.get(destination)
        if found is None:
            raise NodeError(f"destination {destination} is not set in Settings → Webhooks")
        problem = ""
        async with httpx.AsyncClient(timeout=TIMEOUT_S, transport=self._transport) as client:
            for attempt in range(TRIES):
                if attempt:
                    await _wait(RETRY_WAITS_S[attempt - 1])
                raw, headers = build_post(found, body, post_id, time.time())
                try:
                    r = await client.post(found["url"], content=raw, headers=headers)
                except httpx.HTTPError as e:  # its text can carry the URL: name only the kind
                    problem = f"{destination} could not be reached ({type(e).__name__})"
                    continue
                if 200 <= r.status_code < 300:
                    try:
                        reply = r.json()
                    except ValueError:
                        return {}
                    return reply if isinstance(reply, dict) else {}
                problem = f"{destination} answered {r.status_code}: {r.text[:200]}"
                if r.status_code < 500:  # the receiver refused it; sending again will not change that
                    break
        raise NodeError(problem)
