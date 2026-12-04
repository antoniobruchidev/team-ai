"""Dogs out: while the owner's switch is on, approval requests from workflows in edit mode are held
back from the owner and queued for a review; whatever is not decided goes back to the owner.

The switch lives in memory only (off at every start) and is on only while the super-operator runs.
Which requests it takes is decided here, from a few store reads; any lookup that fails or reads
ambiguously means the request is not taken and the owner is paged as usual."""

from __future__ import annotations

import asyncio
import logging
import math
import shutil
import time
from collections.abc import Callable

from app.engine.paid import _paid

log = logging.getLogger(__name__)

REVIEW_WAIT_S = 600
NEVER = frozenset({"limits"})  # plus every key of ProposalService.extra_kinds (the deploy kinds)

NO_SUPER = "Start the super-operator first."
NO_CLAUDE = "The claude command was not found: the reviewer cannot run."
BACK_IN = "dogs are back in"
SUPER_STOPPED = "the super-operator stopped"
OVERDUE = "nobody reviewed it within 10 minutes"
RESTARTED = "TeamAI restarted"
NOT_HELD = "it could not be held for review"
UNDECIDED = ("waiting", "reviewing")

ON_LINE = "Dogs out: approvals in edit workflows go to the reviewer."
NOTICE = ('Review request #{id}: a {kind} approval for workflow "{slug}" is waiting.\n'
          "Call review_request({id}). You cannot approve or reject it yourself.")


class Reviews:
    def __init__(self, run_store, superop, escalations, proposals, manager, tester, workflows, settings, *,
                 clock: Callable[[], float] = time.time):
        self.run_store = run_store
        self.superop = superop  # SuperService
        self.escalations = escalations  # EscalationService
        self.proposals = proposals  # ProposalService
        self.manager = manager  # RunManager
        self.tester = tester
        self.workflows = workflows
        self.settings = settings
        self.clock = clock
        self._flag = False

    # -- the switch ------------------------------------------------------------

    @property
    def on(self) -> bool:
        return self._flag and self.superop.is_running()

    def _claude_found(self) -> bool:
        if self.settings.super_claude is not None:
            return True
        return shutil.which("claude") is not None

    def can_turn_on(self) -> str | None:
        if not self.superop.is_running():
            return NO_SUPER
        if not self._claude_found():
            return NO_CLAUDE
        return None

    async def turn_on(self) -> None:
        reason = self.can_turn_on()
        if reason is not None:
            raise ValueError(reason)
        if self._flag:
            return
        self._flag = True
        await self.escalations.say("TeamAI", ON_LINE)

    async def turn_off(self, why: str) -> int:
        """Every undecided review goes back to the owner, its page sent with `why`; how many."""
        if not self._flag:
            return 0
        self._flag = False
        n = 0
        for review in await self.run_store.reviews_open():
            n += await self._return(review, why)
        try:
            await self.escalations.release_all()  # nothing stays held while it is off
        except Exception:  # noqa: BLE001
            log.exception("dogs out: releasing held pages failed")
        await self.escalations.say("TeamAI", f"Dogs are back in ({why}). {n} requests returned to you.")
        return n

    async def _return(self, review: dict, why: str) -> int:
        try:
            await self.run_store.review_set(review["id"], state="returned", note=why, decided=self.clock())
            await self.escalations.release(review["kind"], review["ref"], why)
        except Exception:  # noqa: BLE001 - one bad row must not keep the others from the owner
            log.exception("review %s: returning it failed", review["id"])
            return 0
        return 1

    # -- which requests it takes -----------------------------------------------

    async def take(self, kind: str, ref: int, slug: str, text: str) -> bool:
        """EscalationService.take: True holds the page back for a review."""
        if not self.on:
            return False
        try:
            if not await self._eligible(kind, ref, slug):
                return False
        except Exception:  # noqa: BLE001 - a lookup that fails means the owner decides
            log.exception("dogs out: could not tell whether %s %s may be reviewed", kind, ref)
            return False
        existing = await self.run_store.review_for(kind, ref)
        if existing is not None and existing["state"] in UNDECIDED:
            return True  # a new page for the same request: the review already waiting covers it
        review = await self.run_store.review_add(kind, ref, slug)
        try:
            if not self.on:  # turned off while this was being stored
                await self._drop(review)
                return False
            await self.superop.notify("review", NOTICE.format(id=review["id"], kind=kind, slug=slug), slug)
        except BaseException:
            await asyncio.shield(self._drop(review))
            raise
        return True

    async def _drop(self, review: dict) -> None:
        """The page goes to the owner after all: its review must not stay waiting."""
        try:
            await self.run_store.review_set(review["id"], state="returned", note=NOT_HELD, decided=self.clock())
        except Exception:  # noqa: BLE001
            log.exception("review %s: could not be closed", review["id"])

    async def _eligible(self, kind: str, ref: int, slug: str) -> bool:
        settings = await self.run_store.get_workflow_settings(slug)
        if settings["operator_mode"] != "edit":
            return False
        if kind == "proposal":
            return await self._proposal_ok(ref, slug)
        if kind == "write":
            return await self._write_ok(ref, slug, settings["budget_usd"])
        return kind == "test"

    async def _proposal_ok(self, ref: int, slug: str) -> bool:
        row = await self.run_store.proposal_get(ref)
        if row is None or row["workflow_slug"] != slug:
            return False
        return row["kind"] not in NEVER and row["kind"] not in self.proposals.extra_kinds

    async def _write_ok(self, ref: int, slug: str, budget: float | None) -> bool:
        approval = await self.run_store.write_approval_get(ref)
        if approval is None or approval["workflow_slug"] != slug:
            return False
        live = self.manager.live_run(approval["run_id"])
        if live is None or live.slug != slug:
            return False
        nodes = [n for n in live.workflow.nodes if n.id == approval["node_id"]]
        if len(nodes) != 1:
            return False
        if not _paid(nodes[0], live.registry, self.manager.catalog, self.manager.services):
            return True
        if budget is None:
            return False
        requested = [e for e in await self.run_store.events(approval["run_id"])
                     if e.type == "write_approval_requested" and e.payload.get("approval_id") == ref]
        if len(requested) != 1:
            return False
        price = (requested[0].payload.get("quote") or {}).get("cost_usd")
        cost = live.cost
        if not _amount(price) or not _amount(cost) or not _amount(budget):
            return False
        return cost + price <= budget

    # -- the timer and a restart -----------------------------------------------

    async def tick(self) -> None:
        if self._flag and not self.superop.is_running():
            await self.turn_off(SUPER_STOPPED)
            return
        now = self.clock()
        for review in await self.run_store.reviews_open():
            if review["state"] == "waiting" and now - review["created"] > REVIEW_WAIT_S:
                await self._return(review, OVERDUE)

    async def run_loop(self, every_s: float = 30.0) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 - the timer must outlive any one failure
                log.exception("reviews tick failed")
            await asyncio.sleep(every_s)

    async def startup(self) -> None:
        """After a restart nothing is under review: every undecided review and held page goes to the owner."""
        for review in await self.run_store.reviews_open():
            await self._return(review, RESTARTED)
        await self.escalations.release_all()


def _amount(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x >= 0
