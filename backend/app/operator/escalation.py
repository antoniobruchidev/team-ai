"""Escalations: the backend pages the owner over the harness bot until they acknowledge.

State lives in the `escalations` table (wall-clock `next_send` and the current gap), so a
restart resumes the schedule where it was instead of going silent or starting over.
"""

import asyncio
import logging
import time
import unicodedata
from collections.abc import Awaitable, Callable

from app.operator.telegram import NotPaired, TelegramError

log = logging.getLogger(__name__)

DEFAULT_INTERVAL_S = 300
DEFAULT_CAP_S = 1800
LONGEST_S = 3600
TAKE_TIMEOUT_S = 5  # how long a reviewer may take to say it holds a page
MAX_NOTE = 500
MAX_TEXT = 4000  # Telegram refuses a message over 4096 characters


def visible(text: str) -> str:
    """Without format controls (category Cf: text-direction overrides and isolates, zero-width
    characters), which could make a line read as something it is not."""
    return "".join(c for c in text if unicodedata.category(c) != "Cf")


def clip(text: str, limit: int) -> str:
    """At most `limit` characters, cut with an ellipsis."""
    return text if len(text) <= limit else text[: limit - 1] + "…"


def escalation_text(slug: str, text: str, run_id: str | None, n: int, kind: str = "page") -> str:
    lines = [f"[{slug}] {text}"]
    if run_id:
        lines.append(f"Run {run_id}.")
    if kind == "budget":
        if n == 1:
            lines.append("I will message again every hour until you tap Keep running or Stop run.")
        else:
            lines.append(f"Reminder {n}: I will message again every hour until you tap Keep running or Stop run.")
    elif kind in DECISION_PREFIX:  # a decision, not a page: Acknowledge is not one of its buttons
        if n == 1:
            lines.append("I will keep messaging until you tap Approve or Reject.")
        else:
            lines.append(f"Reminder {n}: I will keep messaging until you tap Approve or Reject.")
    elif n == 1:
        lines.append("I will keep messaging until you reply or tap Acknowledge.")
    else:
        lines.append(f"Reminder {n}: I will keep messaging until you acknowledge.")
    # The page's own text gives way, never the reminder: the message must reach the phone.
    lines[0] = clip(lines[0], MAX_TEXT - len("\n".join(lines[1:])) - 1)
    return "\n".join(lines)


OUT_OF_DATE = "This page is out of date — use the newest message"

# Callback prefix of the approve/reject buttons per kind.
DECISION_PREFIX = {"proposal": "prop", "write": "wr", "budget": "bud", "test": "tst"}
TAKEN_KINDS = ("proposal", "write", "test")  # the pages a reviewer may hold back
_KIND_BY_PREFIX = {v: k for k, v in DECISION_PREFIX.items()}


def _buttons(row: dict) -> list[tuple[str, str]]:
    prefix = DECISION_PREFIX.get(row.get("kind") or "page")
    if prefix is None:
        return [("Acknowledge", f"ack:{row['id']}")]
    if row.get("kind") == "budget":
        return [("Keep running", f"{prefix}:a:{row['ref']}"), ("Stop run", f"{prefix}:r:{row['ref']}")]
    # A proposal's buttons name their page too: a page replaced by a newer one decides nothing.
    page = f":{row['id']}" if row.get("kind") == "proposal" else ""
    return [("Approve", f"{prefix}:a:{row['ref']}{page}"), ("Reject", f"{prefix}:r:{row['ref']}{page}")]


class EscalationService:
    def __init__(self, run_store, telegram, workflow_store, record_event: Callable[..., Awaitable[None]], *,
                 clock: Callable[[], float] = time.time, tick_s: float = 5.0):
        self.run_store = run_store
        self.telegram = telegram
        self.workflow_store = workflow_store
        self.record_event = record_event
        self.clock = clock
        self.tick_s = tick_s
        self._background: set[asyncio.Task] = set()
        # (kind, ref, approved) -> whether the decision took effect; set by whoever owns
        # proposals and write approvals.
        # (kind, ref, approved, page): `page` is the escalation the tapped buttons were on, or None.
        self.on_decision: Callable[[str, int, bool, int | None], Awaitable[bool | str]] | None = None
        # (kind, ref, slug, text): True means someone else holds this page back and will `release` it.
        self.take: Callable[[str, int, str, str], Awaitable[bool]] | None = None

    def _timing(self, slug: str) -> tuple[int, int]:
        try:
            wf = self.workflow_store.load(slug)
        except (FileNotFoundError, ValueError):
            return DEFAULT_INTERVAL_S, DEFAULT_CAP_S
        op = next((n for n in wf.nodes if n.type == "operator"), None)
        cfg = (op.config if op is not None else None) or {}
        # The Operator can edit its own node: it may not put the owner's reminders off for longer than this.
        return (min(int(cfg.get("escalation_interval_s", DEFAULT_INTERVAL_S)), LONGEST_S),
                min(int(cfg.get("escalation_cap_s", DEFAULT_CAP_S)), LONGEST_S))

    async def _create(self, slug: str, text: str, run_id: str | None, kind: str = "page",
                      ref: int | None = None, interval_s: float | None = None, held: bool = False) -> dict:
        interval, cap = self._timing(slug) if interval_s is None else (interval_s, interval_s)
        id = await self.run_store.esc_add(slug, run_id, text, interval, cap, self.clock(), kind, ref, held)
        row = await self.run_store.esc_get(id)
        if not held:
            await self._notify(row)
        return row

    async def open(self, slug: str, text: str, run_id: str | None = None, *, kind: str = "page",
                   ref: int | None = None, interval_s: float | None = None) -> int:
        taken = self.take is not None and kind in TAKEN_KINDS and ref is not None
        row = await self._create(slug, text, run_id, kind, ref, interval_s, held=taken)
        if taken:
            try:
                keep = bool(await asyncio.wait_for(self.take(kind, ref, slug, text), TAKE_TIMEOUT_S))
            except asyncio.CancelledError:
                # Never leave the page held: the timer sends it at its next tick.
                await asyncio.shield(self.run_store.esc_release(row["id"], self.clock()))
                raise
            except Exception:  # noqa: BLE001 - a broken or slow reviewer must never silence a page
                log.exception("take failed for %s %s: paging as usual", kind, ref)
                keep = False
            if keep:
                return row["id"]
            # The un-hold is the single winner: a release that got there first has sent it already.
            if not await self.run_store.esc_release(row["id"], self.clock()):
                return row["id"]
            row = await self.run_store.esc_get(row["id"])
            await self._notify(row)
        await self._send(row)
        return row["id"]

    async def _notify(self, row: dict) -> None:
        if row["run_id"] is not None:
            await self.record_event(row["run_id"], "notified",
                                    {"escalation_id": row["id"], "text": row["text"], "escalate": True})

    async def _release_rows(self, rows: list[dict], note: str | None, send: bool = True) -> int:
        """send=False: un-held and due now, so the timer's next tick pages it; nothing goes out here."""
        note = clip(visible(" ".join((note or "").split())), MAX_NOTE)
        released = 0
        for row in rows:
            try:
                text = clip(f"Reviewer: {note} {row['text']}", MAX_TEXT) if note else None
                if not await self.run_store.esc_release(row["id"], self.clock(), text):
                    continue
                released += 1
                fresh = await self.run_store.esc_get(row["id"])
                await self._notify(fresh)
                if send:
                    await self._send_logged(fresh)
            except Exception:  # noqa: BLE001 - one bad row must not keep the others held
                log.exception("escalation %s: release failed", row["id"])
        return released

    async def release(self, kind: str, ref: int, note: str | None = None, *, send: bool = True) -> int:
        """Page the owner for every held page of this request (now, or at the timer's next tick
        with send=False); returns how many."""
        rows = [r for r in await self.run_store.esc_open_ref(kind, ref) if r["held"]]
        return await self._release_rows(rows, note, send)

    async def release_all(self, *, send: bool = True) -> int:
        return await self._release_rows(await self.run_store.esc_held(), None, send)

    async def _send(self, row: dict) -> None:
        """One attempt. The row is claimed first (the next slot is booked and the gap doubled), so
        the timer and an opener never both send it; a failed attempt still keeps that schedule."""
        interval, cap = row["interval_s"], row["cap_s"]
        won = await self.run_store.esc_claim(
            row["id"], row["next_send"], self.clock() + interval, min(interval * 2, cap)
        )
        if not won:
            return
        error = None
        unpaired = False
        try:
            await self.telegram.send(
                escalation_text(row["workflow_slug"], row["text"], row["run_id"], row["sends"] + 1,
                                row.get("kind") or "page"),
                slug=row["workflow_slug"], escalation_id=row["id"], run_id=row["run_id"],
                buttons=_buttons(row),
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - NotPaired and TelegramError are expected; nothing may stop the schedule
            if not isinstance(exc, (TelegramError, NotPaired)):
                log.exception("escalation %s: send failed", row["id"])
            error = str(exc) or type(exc).__name__
            unpaired = isinstance(exc, NotPaired)
        # Nobody to page yet: keep the gap, so the first page after pairing goes out within one
        # interval instead of an ever-doubling one (the slot still moves on, so no hot loop).
        await self.run_store.esc_sent(
            row["id"], next_send=self.clock() + interval,
            interval_s=interval if unpaired else min(interval * 2, cap),
            sends=row["sends"] + (error is None), error=error,
        )

    async def tick(self) -> None:
        for row in await self.run_store.esc_due(self.clock()):
            try:
                await self._send(row)
            except Exception:  # noqa: BLE001 - one bad row must not starve the others
                log.exception("escalation %s: tick failed", row["id"])

    async def on_paired(self) -> None:
        """The bot was just paired: page every open escalation that never landed, now."""
        now = self.clock()
        for row in await self.run_store.esc_open():
            if row["held"]:
                continue
            if row["sends"] == 0 and row["next_send"] > now:
                await self.run_store.esc_claim(row["id"], row["next_send"], now, row["interval_s"])
        await self.tick()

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

    async def close_ref(self, kind: str, ref: int, via: str) -> None:
        """The decision behind a proposal or write page is made: stop paging for it. The only way
        such a page ends: a reply or Acknowledge ends only a plain page."""
        for row in await self.run_store.esc_open_ref(kind, ref):
            await self.ack(row["id"], via)

    async def retext(self, kind: str, ref: int, text: str) -> None:
        """Change what the open page for a proposal or write says, so its re-sends carry it."""
        for row in await self.run_store.esc_open_ref(kind, ref):
            await self.run_store.esc_set_text(row["id"], text)

    async def say(self, slug: str, text: str) -> None:
        """One plain bot message about a workflow; a bot that is not paired or down loses it."""
        try:
            await self.telegram.send(f"[{slug}] {text}", slug=slug)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.warning("bot message for %s not sent", slug, exc_info=True)

    async def ack_workflow(self, slug: str, via: str) -> int:
        acked = 0
        for row in await self.run_store.esc_open(slug, kind="page"):
            acked += await self.ack(row["id"], via)
        return acked

    async def on_guard_tripped(self, live, event) -> None:
        """Runs inside the guard's stop path: the row is stored here, the first send is left to
        a background task so the run never waits on the network."""
        row = await self._create(live.slug, f"Guard tripped: {event.payload['message']}", live.run_id)
        task = asyncio.create_task(self._send_logged(row))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _send_logged(self, row: dict) -> None:
        try:
            await self._send(row)
        except Exception:  # noqa: BLE001 - the timer retries on schedule
            log.exception("escalation %s: first send failed", row["id"])

    async def close(self) -> None:
        tasks = list(self._background)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _slug_of(self, kind: str, ref: int) -> str | None:
        rows = await self.run_store.esc_open_ref(kind, ref)
        return rows[0]["workflow_slug"] if rows else None

    async def _is_master(self, id: int) -> bool:
        row = await self.run_store.proposal_get(id)
        return row is not None and row["kind"] == "master"

    async def on_callback(self, data: str) -> str:
        """Handle a button tap; returns the text the bot answers the tap with."""
        kind, _, arg = data.partition(":")
        if kind == "ack" and arg.isdigit():
            row = await self.run_store.esc_get(int(arg))
            if row is not None and (row.get("kind") or "page") == "page":
                await self.ack(int(arg), "telegram")
        elif kind in _KIND_BY_PREFIX and self.on_decision is not None:
            verdict, _, ref = arg.partition(":")
            ref, has_page, page = ref.partition(":")
            if has_page:  # the page the buttons were on: once closed, its taps are stale
                row = await self.run_store.esc_get(int(page)) if page.isdigit() else None
                if row is None or row["acked_at"] is not None or (ref.isdigit() and row["ref"] != int(ref)):
                    return "Already decided"
            elif kind == "prop" and ref.isdigit() and await self._is_master(int(ref)):
                # Sent before pages carried their id: it may show numbers a newer page replaced.
                return OUT_OF_DATE
            if verdict in ("a", "r") and ref.isdigit():
                tapped = int(page) if has_page else None
                done = await self.on_decision(_KIND_BY_PREFIX[kind], int(ref), verdict == "a", tapped)
                if isinstance(done, str):  # not decided here, and why: it stays on the page too, a tap's answer is brief
                    slug = await self._slug_of(_KIND_BY_PREFIX[kind], int(ref))
                    if slug is not None:
                        await self.say(slug, f"proposal {ref}: {done}")
                    return done
                if not done:
                    return "Already decided"
                if kind == "bud":
                    return "Keeping it running" if verdict == "a" else "Stopping the run"
                if kind == "prop" and verdict == "a":
                    return "Approving - installing packages if any..."  # the decision finishes in the background
                return "Approved" if verdict == "a" else "Rejected"
        return "Acknowledged"
