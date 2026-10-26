"""Escalations: the backend pages the owner over the harness bot until they acknowledge.

State lives in the `escalations` table (wall-clock `next_send` and the current gap), so a
restart resumes the schedule where it was instead of going silent or starting over.
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from app.operator.telegram import NotPaired, TelegramError

log = logging.getLogger(__name__)

DEFAULT_INTERVAL_S = 300
DEFAULT_CAP_S = 1800


def escalation_text(slug: str, text: str, run_id: str | None, n: int) -> str:
    lines = [f"[{slug}] {text}"]
    if run_id:
        lines.append(f"Run {run_id}.")
    if n == 1:
        lines.append("I will keep messaging until you reply or tap Acknowledge.")
    else:
        lines.append(f"Reminder {n}: I will keep messaging until you acknowledge.")
    return "\n".join(lines)


class EscalationService:
    def __init__(self, run_store, telegram, workflow_store, record_event: Callable[..., Awaitable[None]], *,
                 clock: Callable[[], float] = time.time, tick_s: float = 5.0):
        self.run_store = run_store
        self.telegram = telegram
        self.workflow_store = workflow_store
        self.record_event = record_event
        self.clock = clock
        self.tick_s = tick_s

    def _timing(self, slug: str) -> tuple[int, int]:
        try:
            wf = self.workflow_store.load(slug)
        except (FileNotFoundError, ValueError):
            return DEFAULT_INTERVAL_S, DEFAULT_CAP_S
        op = next((n for n in wf.nodes if n.type == "operator"), None)
        cfg = (op.config if op is not None else None) or {}
        return (int(cfg.get("escalation_interval_s", DEFAULT_INTERVAL_S)),
                int(cfg.get("escalation_cap_s", DEFAULT_CAP_S)))

    async def open(self, slug: str, text: str, run_id: str | None = None) -> int:
        interval, cap = self._timing(slug)
        id = await self.run_store.esc_add(slug, run_id, text, interval, cap, self.clock())
        if run_id is not None:
            await self.record_event(run_id, "notified", {"escalation_id": id, "text": text, "escalate": True})
        await self._send(await self.run_store.esc_get(id))
        return id

    async def _send(self, row: dict) -> None:
        """One attempt. Whether or not it lands, the next one is scheduled and the gap doubles."""
        error = None
        try:
            await self.telegram.send(
                escalation_text(row["workflow_slug"], row["text"], row["run_id"], row["sends"] + 1),
                slug=row["workflow_slug"], escalation_id=row["id"], run_id=row["run_id"],
                buttons=[("Acknowledge", f"ack:{row['id']}")],
            )
        except (TelegramError, NotPaired) as exc:
            error = str(exc) or type(exc).__name__
        await self.run_store.esc_sent(
            row["id"], next_send=self.clock() + row["interval_s"],
            interval_s=min(row["interval_s"] * 2, row["cap_s"]),
            sends=row["sends"] + (error is None), error=error,
        )

    async def tick(self) -> None:
        for row in await self.run_store.esc_due(self.clock()):
            await self._send(row)

    async def run_loop(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 - the timer must outlive any one failure
                log.exception("escalation tick failed")
            await asyncio.sleep(self.tick_s)

    async def ack(self, id: int, via: str) -> bool:
        if not await self.run_store.esc_ack(id, self.clock(), via):
            return False
        row = await self.run_store.esc_get(id)
        if row["run_id"] is not None:
            await self.record_event(row["run_id"], "acknowledged", {"escalation_id": id, "via": via})
        return True

    async def ack_workflow(self, slug: str, via: str) -> int:
        acked = 0
        for row in await self.run_store.esc_open(slug):
            acked += await self.ack(row["id"], via)
        return acked

    async def on_guard_tripped(self, live, event) -> None:
        await self.open(live.slug, f"Guard tripped: {event.payload['message']}", live.run_id)

    async def on_callback(self, data: str) -> None:
        kind, _, arg = data.partition(":")
        if kind == "ack" and arg.isdigit():
            await self.ack(int(arg), "telegram")
