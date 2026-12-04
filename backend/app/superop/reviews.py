"""Dogs out: while the owner's switch is on, approval requests from workflows in edit mode are held
back from the owner and queued for a review; whatever is not decided goes back to the owner.

The switch lives in memory only (off at every start) and is on only while the super-operator runs.
Which requests it takes is decided here, from a few store reads; any lookup that fails or reads
ambiguously means the request is not taken and the owner is paged as usual.

Returning requests never sends anything inline: their pages are un-held and due now, and the
escalation timer pages them at its next tick. The one bot line about the switch goes out in the
background, so a stalled Telegram cannot hold up the super-operator's Stop or a shutdown."""

from __future__ import annotations

import asyncio
import logging
import math
import shutil
import time
from collections.abc import Callable

from app.engine.paid import _paid
from app.library.node_tests import TestRequest

log = logging.getLogger(__name__)

REVIEW_WAIT_S = 600
REVIEWING_MAX_S = 900
NEVER = frozenset({"limits"})  # plus every key of ProposalService.extra_kinds (the deploy kinds)

NO_SUPER = "Start the super-operator first."
NO_CLAUDE = "The claude command was not found: the reviewer cannot run."
BACK_IN = "dogs are back in"
SUPER_STOPPED = "the super-operator stopped"
OVERDUE = "nobody reviewed it within 10 minutes"
TOO_LONG = "the review took too long"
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
        self.tester = tester  # Tester
        self.workflows = workflows  # WorkflowStore
        self.settings = settings
        self.clock = clock
        self._flag = False
        self._background: set[asyncio.Task] = set()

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
        self._say(ON_LINE)

    async def turn_off(self, why: str) -> int:
        """Every undecided review goes back to the owner, its page un-held with `why`; how many."""
        if not self._flag:
            return 0
        self._flag = False
        n = await self._return_open(why)
        if not self._flag:  # the owner may have turned it on again meanwhile
            await self._release_all()
        self._say(f"Dogs are back in ({why}). {n} requests returned to you.")
        return n

    def _say(self, text: str) -> None:
        task = asyncio.get_running_loop().create_task(self._say_logged(text))
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def _say_logged(self, text: str) -> None:
        try:
            await self.escalations.say("TeamAI", text)
        except Exception:  # noqa: BLE001
            log.exception("dogs out: the bot line was not sent")

    async def settle(self) -> None:
        """Wait for the bot lines already started."""
        if self._background:
            await asyncio.gather(*list(self._background), return_exceptions=True)

    async def close(self, grace_s: float = 2.0) -> None:
        """At shutdown: a bot line still going gets `grace_s`, then it is dropped."""
        tasks = list(self._background)
        if tasks:
            await asyncio.wait(tasks, timeout=grace_s)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _release_all(self) -> None:
        try:
            await self.escalations.release_all(send=False)
        except Exception:  # noqa: BLE001
            log.exception("dogs out: releasing held pages failed")

    async def _return_open(self, why: str, states: tuple[str, ...] = UNDECIDED) -> int:
        n = 0
        for review in await self.run_store.reviews_open():
            if review["state"] in states:
                n += await self._return(review, why)
        return n

    async def _return(self, review: dict, why: str) -> int:
        """Its page un-held first (the timer sends it), then the review marked returned."""
        try:
            await self.escalations.release(review["kind"], review["ref"], why, send=False)
            await self.run_store.review_set(review["id"], state="returned", note=why, decided=self.clock())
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
            # A new page for the same request: the review already open covers it.
            if existing["state"] == "waiting":
                await self._notice(existing, kind, slug)
            return True
        review = None
        try:
            review = await self.run_store.review_add(kind, ref, slug, created=self.clock())
            if not self.on:  # turned off while this was being stored
                await self._drop(review)
                return False
            await self._notice(review, kind, slug)
        except BaseException:
            await asyncio.shield(self._undo(kind, ref, review, existing))
            raise
        return True

    async def _undo(self, kind: str, ref: int, review: dict | None, before: dict | None) -> None:
        """A take that failed or was cancelled: the review it stored ends returned, even one whose
        store call was cut off before it answered (any newer undecided review of this request)."""
        if review is None:
            try:
                found = await self.run_store.review_for(kind, ref)
            except Exception:  # noqa: BLE001
                log.exception("review of %s %s: could not be looked up", kind, ref)
                return
            if found is None or found["state"] not in UNDECIDED or (before is not None and found["id"] <= before["id"]):
                return
            # Maybe another take's review, with a page held behind it: none may stay held now.
            await self._drop(found)
            try:
                await self.escalations.release(kind, ref, NOT_HELD, send=False)
            except Exception:  # noqa: BLE001
                log.exception("review of %s %s: its pages could not be released", kind, ref)
            return
        await self._drop(review)

    async def _notice(self, review: dict, kind: str, slug: str) -> None:
        await self.superop.notify("review", NOTICE.format(id=review["id"], kind=kind, slug=slug), slug)

    async def _drop(self, review: dict) -> None:
        """The page goes to the owner after all: its review must not stay waiting."""
        try:
            await self.run_store.review_set(review["id"], state="returned", note=NOT_HELD, decided=self.clock())
        except Exception:  # noqa: BLE001
            log.exception("review %s: could not be closed", review["id"])

    async def _eligible(self, kind: str, ref: int, slug: str) -> bool:
        try:
            self.workflows.load(slug)
        except (FileNotFoundError, ValueError):
            return False
        settings = await self.run_store.get_workflow_settings(slug)
        if settings["operator_mode"] != "edit":
            return False
        if kind == "proposal":
            return await self._proposal_ok(ref, slug)
        if kind == "write":
            return await self._write_ok(ref, slug, settings["budget_usd"])
        if kind == "test":
            return await self._test_ok(ref, slug, settings["budget_usd"])
        return False

    async def _proposal_ok(self, ref: int, slug: str) -> bool:
        row = await self.run_store.proposal_get(ref)
        if row is None or row["workflow_slug"] != slug:
            return False
        return row["kind"] not in NEVER and row["kind"] not in self.proposals.extra_kinds

    async def _test_ok(self, ref: int, slug: str, budget: float | None) -> bool:
        """With a budget above 0 set, taken: a test's run is watched against the workflow's budget and
        ceiling like any run (RunManager.add_cost -> RunLimits.on_cost, by the run's slug, which the
        tester sets to the workflow's). Without one, not when approving it would hand the draft real
        keys or reach a service that is not local (paid, keyed, a pod, or new); a test asking only
        for the home network, this machine's ports or to read Storage is taken."""
        row = await self.run_store.test_get(ref)
        if row is None or row["workflow_slug"] != slug:
            return False
        request = TestRequest.model_validate(row["body"])
        _spec, need, _text = self.tester._asked(slug, request)
        if need is None or (_amount(budget) and budget > 0):  # a budget of 0: nothing may be spent
            return True
        needs = list(need["nodes"].values()) if "nodes" in need and "keys" not in need else [need]
        catalog = self.tester.services
        for n in needs:
            if n.get("keys") or n.get("new"):
                return False
            for sid in n.get("services") or ():
                if catalog is None or catalog.find_local(sid) is None:
                    return False
        return True

    async def _write_ok(self, ref: int, slug: str, budget: float | None) -> bool:
        approval = await self.run_store.write_approval_get(ref)
        if approval is None or approval["workflow_slug"] != slug:
            return False
        live = self.manager.live_run(approval["run_id"])
        if live is None or live.slug != slug:
            return False
        node = self._node(live, approval["node_id"])
        if node is None:
            return False
        if not self._is_paid(live, node):
            return True
        if budget is None:
            return False
        request = await self.run_store.write_request_event(approval["run_id"], ref)
        if request is None:
            return False
        cost = live.cost
        if not _amount(cost) or not _amount(budget):
            return False
        pending = await self._uncharged(live, approval["run_id"], ref)
        if pending is None:
            return False
        if "quote" not in request.payload:
            # No price on the card: counted as 0, the run must still be strictly within its budget
            # (the run's limits stop it at the ceiling whatever it then costs).
            return cost + pending < budget
        price = _price(request)
        return price is not None and cost + price + pending <= budget

    @staticmethod
    def _node(live, node_id: str):
        nodes = [n for n in live.workflow.nodes if n.id == node_id]
        if len(nodes) != 1:
            return None
        try:
            live.registry.get(nodes[0].type)  # a type it cannot read is not taken
        except KeyError:
            return None
        return nodes[0]

    def _is_paid(self, live, node) -> bool:
        return _paid(node, live.registry, self.manager.catalog, self.manager.services)

    async def _uncharged(self, live, run_id: str, ref: int) -> float | None:
        """What this run's other paid writes will still cost: every other write approval of the
        run pending or approved (by the owner or a review alike) whose node spends money and has not
        ended since it asked. A card with no price counts 0. None when it cannot be told."""
        total = 0.0
        for other in await self.run_store.write_approvals_open_of_run(run_id):
            if other["id"] == ref:
                continue
            node = self._node(live, other["node_id"])
            if node is None:
                return None
            if not self._is_paid(live, node):
                continue
            asked = await self.run_store.write_request_event(run_id, other["id"])
            if asked is None:
                return None
            if await self.run_store.node_ended_since(run_id, other["node_id"], other["iteration"], asked.seq):
                continue
            if "quote" not in asked.payload:
                continue  # no price on its card: counted as 0
            price = _price(asked)
            if price is None:
                return None
            total += price
        return total

    # -- the timer and a restart -----------------------------------------------

    async def tick(self) -> None:
        if not self.on:
            if self._flag:
                await self.turn_off(SUPER_STOPPED)
                return
            # Off: nothing may stay under review or held.
            await self._return_open(BACK_IN)
            if not self._flag:  # the owner may have turned it on again meanwhile
                await self._release_all()
            return
        now = self.clock()
        for review in await self.run_store.reviews_open():
            age = now - review["created"]
            if review["state"] == "waiting" and age > REVIEW_WAIT_S:
                await self._return(review, OVERDUE)
            elif review["state"] == "reviewing" and age > REVIEWING_MAX_S:
                await self._return(review, TOO_LONG)

    async def run_loop(self, every_s: float = 30.0) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 - the timer must outlive any one failure
                log.exception("reviews tick failed")
            await asyncio.sleep(every_s)

    async def startup(self) -> None:
        """After a restart nothing is under review: every undecided review and held page goes to the owner."""
        await self._return_open(RESTARTED)
        await self._release_all()


def _amount(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x >= 0


def _price(event) -> float | None:
    quote = event.payload.get("quote")
    price = quote.get("cost_usd") if isinstance(quote, dict) else None
    return price if _amount(price) else None
