"""What every wake feed of a workflow does, pulled (Claude Code's channel socket) or pushed (an
agent's server): the open wakes first, then each new one, and the bookkeeping of a delivery."""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable

log = logging.getLogger(__name__)


async def send_backlog(wake, slug: str, queue: asyncio.Queue, send: Callable[[dict], Awaitable[None]]) -> None:
    """The replay of the open wakes, then what was published on `queue` meanwhile without the
    doubles. `queue` is subscribed before this is called, so nothing is missed."""
    replay = await wake.replay(slug)
    for msg in replay:
        await send(msg)
    replayed = {m["id"] for m in replay}
    while not queue.empty():  # published while the replay was read: skip the doubles
        msg = queue.get_nowait()
        if msg["id"] not in replayed:
            await send(msg)


async def delivered(wake, replies, slug: str, wake_id: int) -> bool:
    """Wake `wake_id` reached the agent: mark it delivered and note its cause for the turn's
    reply. False (nothing done) for a wake of another workflow or an unknown id."""
    ok = await wake.mark_delivered(wake_id, slug=slug)
    if ok:
        row = await wake.run_store.wake_get(wake_id)
        if row is not None:
            try:
                value = json.loads(row["value_json"] or "null")
            except ValueError:
                log.warning("wake feed %s: wake %s has a malformed value", slug, wake_id)
                value = None
            if replies is not None:
                replies.note_wake(slug, row["port"], value)
    return ok
