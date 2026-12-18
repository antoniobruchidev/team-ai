"""A push to the owner's phone when a node starts waiting for them.

The text names the workflow and the kind of node, never the prompt or any value. The send runs in
its own task: a slow or failing Expo never holds up a run.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable

from app.devices import ALLOWED
from app.push.expo import ExpoPush, PushError
from app.store.runs import RunStore

log = logging.getLogger(__name__)

KINDS = {"human_input": "Human input", "picker": "Picker", "display": "Display"}


def compose_hooks(*hooks: Callable[..., Awaitable[None]]) -> Callable[..., Awaitable[None]]:
    """One hook that awaits each in order; one that raises is logged and the next still runs."""

    async def run(live, event) -> None:
        for hook in hooks:
            try:
                await hook(live, event)
            except Exception:  # noqa: BLE001 - one hook failing must not skip the next
                log.exception("hook %s failed", getattr(hook, "__qualname__", hook))

    return run


class PhoneNotifier:
    def __init__(self, run_store: RunStore, devices, workflow_name: Callable[[str], str],
                 sender: ExpoPush) -> None:
        self._store, self._devices, self._name, self._sender = run_store, devices, workflow_name, sender
        self._tasks: set[asyncio.Task] = set()

    async def on_waiting_input(self, live, event) -> None:
        node = next((n for n in live.workflow.nodes if n.id == event.node_id), None)
        kind = KINDS.get(node.type) if node else None
        if kind is None:
            return
        task = asyncio.create_task(self._push(live.slug, live.run_id, event.node_id, kind))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _push(self, slug: str, run_id: str, node_id: str, kind: str) -> None:
        try:
            if slug not in await self._store.notify_phone_slugs():
                return
            send, drop = [], []
            for row in await self._store.push_tokens():
                if row["device"]:
                    device = self._devices.get(row["device"])
                    if device is None or device.get("status") != ALLOWED:
                        drop.append(row["token"])
                        continue
                send.append(row["token"])
            if drop:
                await self._store.push_tokens_remove(drop)
            if not send:
                return
            title = self._name(slug)
            messages = [{"to": t, "title": title, "body": f"{kind} is waiting for you", "sound": "default",
                         "channelId": "waits", "priority": "high",
                         "data": {"slug": slug, "run_id": run_id, "node_id": node_id}} for t in send]
            tickets = await self._sender.send(messages)
            dead = [t for t, ticket in zip(send, tickets)
                    if ticket.get("status") == "error"
                    and (ticket.get("details") or {}).get("error") == "DeviceNotRegistered"]
            if dead:
                await self._store.push_tokens_remove(dead)
        except asyncio.CancelledError:
            raise
        except PushError as e:
            log.warning("phone push failed: %s", e)
        except Exception as e:  # noqa: BLE001 - a push never breaks a run; the text carries no token
            log.warning("phone push failed: %s", type(e).__name__)

    async def aclose(self) -> None:
        tasks = list(self._tasks)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
