"""What a webhook receiver shares: the capped body read, the strict JSON parse, the signature
check, the replay memory and the post id. TeamAI's /hooks route and a package's own webhook use it."""

import hmac
import json
import re
import time
from collections.abc import Callable
from typing import Any

from fastapi import Request

from app.webhooks import WEBHOOK_MAX_BYTES, WEBHOOK_SKEW_S, sign

TAKEN_MAX = 4096  # signed posts remembered at most; the oldest is forgotten first
POST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


async def read_capped(request: Request, cap: int = WEBHOOK_MAX_BYTES) -> bytes | None:
    """The raw body, or None once it passes the cap; never reads more than one byte past."""
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk[: cap + 1 - len(raw)]
        if len(raw) > cap:
            return None
    return bytes(raw)


def _not_json(constant: str):
    raise ValueError(f"{constant} is not JSON")


def parse_body(raw: bytes) -> Any:
    """The JSON in the body. Raises ValueError or RecursionError for bad UTF-8, non-JSON, NaN,
    Infinity and too-deep nesting."""
    return json.loads(raw, parse_constant=_not_json)


def signed(get_secret: Callable[[], str | list[str] | None], request: Request, raw: bytes) -> bool:
    """True when the headers carry a fresh timestamp and the signature of raw under the secret, or
    under one of the secrets when get_secret gives a list (a rotated webhook's grace).
    get_secret is called only once the header and timestamp checks pass, so a junk post never reads
    the secret store; a missing or empty secret fails closed."""
    timestamp = request.headers.get("x-teamai-timestamp")
    signature = request.headers.get("x-teamai-signature")
    if timestamp is None or signature is None:
        return False
    if not (timestamp.isascii() and timestamp.isdigit()) or len(timestamp) > 12:
        return False
    if abs(time.time() - int(timestamp)) > WEBHOOK_SKEW_S:
        return False
    got = get_secret()
    candidates = [s for s in ([got] if got is None or isinstance(got, str) else got) if s]
    if not candidates:
        return False
    prefix, _, hexpart = signature.partition("=")
    given = f"{prefix}={hexpart.lower()}".encode("latin-1")  # upper-case hex is the same signature
    # header values arrive latin-1 decoded: compare bytes, so any value compares without raising
    matches = [hmac.compare_digest(sign(s, timestamp, raw).encode(), given) for s in candidates]
    return any(matches)


def take(taken: dict, name: str, request: Request) -> bool:
    """Mark this signed post taken; False when it already was. A post is remembered until its
    timestamp leaves the skew window, after which the signature check refuses it anyway."""
    now = time.time()
    for key in [k for k, expiry in taken.items() if expiry < now]:
        del taken[key]
    key = (name, request.headers["x-teamai-signature"].lower())
    if key in taken:
        return False
    while len(taken) >= TAKEN_MAX:
        del taken[next(iter(taken))]
    taken[key] = int(request.headers["x-teamai-timestamp"]) + WEBHOOK_SKEW_S
    return True


async def keep_taken(store, taken: dict, name: str, request: Request) -> None:
    """Right after take(), before the post does anything: a restart must not take it again."""
    signature = request.headers["x-teamai-signature"].lower()
    await store.signed_post_add(name, signature, taken[(name, signature)])


async def release(store, taken: dict, name: str, request: Request) -> None:
    """A post whose run was refused is not taken: the sender may retry it."""
    signature = request.headers["x-teamai-signature"].lower()
    taken.pop((name, signature), None)
    await store.signed_post_forget(name, signature)


def post_id(request: Request) -> str | None:
    """The X-TeamAI-Post-Id, None when absent; ValueError when present but not a valid id."""
    value = request.headers.get("x-teamai-post-id")
    if value is None:
        return None
    if not POST_ID_RE.fullmatch(value):
        raise ValueError("bad post id")
    return value


def reserve(reserved: dict, name: str, pid: str) -> bool:
    """Hold (name, post id) while its post is being taken; False when another post holds it. Call it
    with no await between the check and the mark, and unreserve on every way out."""
    key = (name, pid)
    if key in reserved:
        return False
    reserved[key] = True
    return True


def unreserve(reserved: dict, name: str, pid: str) -> None:
    reserved.pop((name, pid), None)
