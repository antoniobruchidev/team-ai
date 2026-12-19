import asyncio
import logging
import time
from collections import deque
from typing import Any

from app.operator.telegram import NotPaired, TelegramError

log = logging.getLogger(__name__)

REPLY_MAX = 100_000  # the route's limit, where the Stop hook cuts a longer one
NOTABLE = {"owner", "guard", "waiting_input", "ticket_live"}
_WAKE_CAUSES = {"telegram": "owner", "guard": "guard", "waiting_input": "waiting_input"}


class ReplyService:
    """The operator's final reply of each turn, tagged with what caused the turn. The ones that
    need the owner go to the page and buzz Telegram with a fixed line, never the reply text."""

    def __init__(self, bus, telegram, *, keep: int = 20, clock=time.time, transcripts=None,
                 check_s: float = 5.0):
        self._bus, self._telegram, self._keep, self._clock = bus, telegram, keep, clock
        self._causes: dict[str, set[str]] = {}
        self._replies: dict[str, deque[dict]] = {}
        self._next_id = 1
        self._buzzes: set[asyncio.Task] = set()
        self._transcripts = transcripts  # TranscriptStore, or None: replies are not checked against it
        self.check_s = check_s
        self._checks: dict[str, asyncio.Task] = {}  # one at a time per workflow

    def note_cause(self, slug: str, cause: str) -> None:
        self._causes.setdefault(slug, set()).add(cause)

    def note_wake(self, slug: str, port: str, value: Any) -> None:
        cause = _WAKE_CAUSES.get(port)
        if cause is None and port == "ticket" and isinstance(value, dict) and value.get("event") == "live":
            cause = "ticket_live"
        self.note_cause(slug, cause or "silent")

    async def add(self, slug: str, text: str, *, check: bool = False) -> dict:
        """`check`: the conversation read from the agent's own file should hold this reply too."""
        causes = sorted(self._causes.pop(slug, set()))
        row = {
            "id": self._next_id, "at": self._clock(), "text": text,
            "notable": any(c in NOTABLE for c in causes), "causes": causes,
        }
        self._next_id += 1
        self._replies.setdefault(slug, deque(maxlen=self._keep)).append(row)
        if row["notable"]:
            self._bus.publish(slug, {"type": "operator_reply", "reply": row})
            task = asyncio.get_running_loop().create_task(self._buzz(slug))
            self._buzzes.add(task)
            task.add_done_callback(self._buzzes.discard)
        if check and self._transcripts is not None and slug not in self._checks:
            epoch = self._transcripts.epoch(slug)
            if epoch and len(text) < REPLY_MAX:  # a list has started, and the reply is whole
                task = asyncio.get_running_loop().create_task(self._check(slug, epoch, text))
                self._checks[slug] = task
                task.add_done_callback(lambda _: self._checks.pop(slug, None))
        return row

    async def _check(self, slug: str, epoch: int, text: str) -> None:
        """A reply the conversation doesn't hold a moment later: its file is no longer read right.
        Any recent `say` will do, not only the last: the next turn may have begun by now. A list
        begun again meanwhile is not judged, since it may still be on its way."""
        await asyncio.sleep(self.check_s)
        head = self._transcripts.head(slug)
        if head["epoch"] != epoch or not head["available"]:
            return
        reply = " ".join(text.split())
        says = (" ".join(e["text"].split()) for e in head["entries"] if e["kind"] == "say")
        if not any(say and say in reply for say in says):
            log.warning("operator %s: a reply is missing from its conversation; shown as unavailable", slug)
            self._transcripts.broken(slug)

    async def _buzz(self, slug: str) -> None:
        """Telegram is slow and may fail: never part of the reply itself."""
        try:
            await self._telegram.send(f"Reply from {slug}", slug=slug)
        except NotPaired:
            log.info("reply buzz for %s skipped: telegram is not paired", slug)
        except TelegramError as exc:
            log.warning("reply buzz for %s failed: %s", slug, exc)
        except Exception:
            log.exception("reply buzz for %s failed", slug)

    async def drain(self) -> None:
        """Waits for the buzzes in flight (for tests)."""
        while self._buzzes:
            await asyncio.gather(*self._buzzes, return_exceptions=True)

    def rename(self, old: str, new: str) -> None:
        """A workflow rename: its replies and pending causes follow it."""
        for d in (self._replies, self._causes):
            if old in d:
                d[new] = d.pop(old)

    def pending_causes(self, slug: str) -> set[str]:
        return set(self._causes.get(slug, ()))

    def list(self, slug: str) -> list[dict]:
        return list(self._replies.get(slug, ()))
