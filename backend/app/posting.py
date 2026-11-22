"""Sending a signed webhook post to an owner-set destination."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from typing import Any, Protocol

import httpx

from app.nodes.base import NodeError
from app.webhooks import sign

TIMEOUT_S = 30
TRIES = 3
RETRY_WAITS_S = (1, 2)  # between the tries
RETRY_STATUSES = frozenset({408, 429})
_UNSAFE = re.compile(r"[^A-Za-z0-9._:-]")
POST_ID_MAX = 128


async def _wait(seconds: float) -> None:
    await asyncio.sleep(seconds)


def make_post_id(run_id: str, node_id: str, iteration: int) -> str:
    """`<run>.<node>.<iteration>`, always a valid post id: an odd or long node id is cleaned and hashed."""
    part = _UNSAFE.sub("_", node_id)
    post_id = f"{run_id}.{part}.{iteration}"
    if part != node_id or len(post_id) > POST_ID_MAX:
        part = f"{part[:40]}-h{hashlib.sha256(node_id.encode()).hexdigest()[:10]}"
        post_id = f"{run_id}.{part}.{iteration}"
    return post_id


class Poster(Protocol):
    async def post(self, destination: str, body: Any, post_id: str) -> dict: ...


def build_post(destination: dict, body: Any, post_id: str, now: float) -> tuple[bytes, dict[str, str]]:
    """The raw body and the headers of one post, signed with the destination's secret."""
    try:
        raw = json.dumps(body, separators=(",", ":"), allow_nan=False).encode()
    except (TypeError, ValueError):
        raise NodeError("the body is not JSON") from None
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
                if r.status_code < 500 and r.status_code not in RETRY_STATUSES:  # refused: sending again will not change that
                    break
        raise NodeError(problem)
