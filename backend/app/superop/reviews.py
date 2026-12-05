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
from app.engine.runner import RunNotLive
from app.library.node_tests import TestRequest
from app.operator.escalation import MAX_NOTE, clip
from app.library.proposals import ProposalDecided, ProposalNotFound
from app.superop.packet import PacketError, build_packet
from app.superop.reviewer import review

log = logging.getLogger(__name__)

REVIEW_WAIT_S = 600
REVIEWING_MAX_S = 900
NEVER = frozenset({"limits"})  # plus every key of ProposalService.extra_kinds (the deploy kinds)
# The proposal kinds a review may take: every kind ProposalService.submit knows except `limits` (the
# deploy kinds are ProposalService.extra_kinds, never listed here). A kind not listed is the owner's.
KINDS = frozenset({"code", "node", "master", "registry", "sites", "group", "service_stop", "box_agent", "profile"})
MAX_UNAPPROVED = 3  # reviews of one workflow ending rejected or passed since the switch went on

NO_SUPER = "Start the super-operator first."
NO_CLAUDE = "The claude command was not found: the reviewer cannot run."
BACK_IN = "dogs are back in"
SUPER_STOPPED = "the super-operator stopped"
OVERDUE = "nobody reviewed it within 10 minutes"
TOO_LONG = "the review took too long"
RESTARTED = "TeamAI restarted"
NOT_HELD = "it could not be held for review"
UNDECIDED = ("waiting", "reviewing")

NOT_WAITING = "This request is not waiting for a review."
OWNER_FIRST = "the owner decided first"
NOT_ELIGIBLE = "it no longer qualifies for a review (its workflow, mode or budget changed)"
CHANGED = "the request changed while it was reviewed"
TOO_MANY = "three requests of this workflow were already rejected or passed; this one is yours"
UNREADABLE = "the request could not be read: "
NOT_APPLIED = "approved by the reviewer but not applied: "
NOT_REJECTED = "rejected by the reviewer but not applied: "
FAILED = "the review failed: {error}"
REJECTED_BY = "Rejected by the reviewer: "
REASON_MAX = 500  # a reject's reason, as the requester reads it
PASS_MAX = 600  # a pass's note on the row (the page clips it again)
UNREADABLE_MAX = 200
BUSY = "Another review is running. Try this one again when it ends."
ENDED = "the request ended before it was decided"
NO_LONGER = ("proposal {ref}: approved by the reviewer, but it can no longer be applied: {why}. "
             "It is rejected.")
LATER_STEP = "applied; a later step failed: {error}"
RESTART_UNAPPLIED = "the backend restarted before the decision was applied"
OWNER_VIAS = frozenset({"canvas", "telegram", "owner"})  # a decision the owner made (not system, not super)
HELD_GRACE_S = 60  # a held page younger than this may still be on its way into a review (take: 5 s)
SWEEP_MAX = 200  # rows one tick or startup looks at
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
        self._on_since: float | None = None  # when the switch last went on (memory only, like the switch)
        self._background: set[asyncio.Task] = set()
        # One review at a time; only `run` takes this lock, so take, tick, turn_off and startup never
        # wait behind a reviewer (which may run for minutes).
        self._run_lock = asyncio.Lock()
        self._reviewer: asyncio.Task | None = None  # the reviewer of the review now running
        self._reviewing_id: int | None = None
        self._runs: set[asyncio.Task] = set()  # runs started for a caller that may go away
        self._claimed: int | None = None
        self._current: int | None = None  # the review run() is on, holding the lock  # the review a started run is for, until it ends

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
        self._on_since = self.clock()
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
        """At shutdown: a running reviewer is cancelled (its review passes to the owner), a bot line
        still going gets `grace_s`, then it is dropped."""
        self._cancel_reviewer()
        runs = list(self._runs)
        if runs:
            await asyncio.wait(runs, timeout=grace_s)
            for t in runs:  # still going after the grace: cancelled (each passes its review first)
                t.cancel()
            await asyncio.gather(*runs, return_exceptions=True)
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
        """Its page un-held first (the timer sends it), then the review marked returned, only if it
        is still in the state it was read in (a review that ended meanwhile keeps its ending). A
        reviewer running for it is cancelled."""
        try:
            await self.escalations.release(review["kind"], review["ref"], why, send=False)
            moved = await self.run_store.review_move(review["id"], review["state"], "returned", note=why,
                                                     decided=self.clock())
        except Exception:  # noqa: BLE001 - one bad row must not keep the others from the owner
            log.exception("review %s: returning it failed", review["id"])
            return 0
        if moved and review["id"] == self._reviewing_id:
            self._cancel_reviewer()
        return int(moved)

    def _cancel_reviewer(self) -> None:
        task = self._reviewer
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()

    # -- which requests it takes -----------------------------------------------

    async def take(self, kind: str, ref: int, slug: str, text: str) -> bool:
        """EscalationService.take: True holds the page back for a review."""
        if not self.on:
            return False
        try:
            if not await self._eligible(kind, ref, slug):
                return False
            if await self._too_many(slug):
                return False
        except Exception:  # noqa: BLE001 - a lookup that fails means the owner decides
            log.exception("dogs out: could not tell whether %s %s may be reviewed", kind, ref)
            return False
        existing = await self.run_store.review_for(kind, ref)
        if existing is not None and existing["state"] not in UNDECIDED:
            # One review per request, ever: a page re-opened after its review ended (or while the
            # review applies its verdict) is the owner's.
            return False
        if existing is not None:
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

    async def endings(self, slug: str) -> dict[str, int]:
        """How many reviews of this workflow ended rejected and passed since the switch last went on."""
        if self._on_since is None:
            return {"rejected": 0, "passed": 0}
        return await self.run_store.review_endings(slug, self._on_since)

    async def _too_many(self, slug: str) -> bool:
        """MAX_UNAPPROVED reviews of this workflow ended rejected, or passed on the reviewer's own pass,
        since the switch went on: resubmitting until a verdict lands is not a way around the owner.
        Checked when a request is taken and again before each review goes on (a burst taken at 0)."""
        n = await self.endings(slug)
        return n["rejected"] + n["passed"] >= MAX_UNAPPROVED

    async def _eligible(self, kind: str, ref: int, slug: str) -> bool:
        try:
            self.workflows.load(slug)
        except (FileNotFoundError, ValueError):
            return False
        settings = await self.run_store.get_workflow_settings(slug)
        if settings["operator_mode"] != "edit":
            return False
        if kind == "proposal":
            return await self._proposal_ok(ref, slug, settings["budget_usd"])
        if kind == "write":
            return await self._write_ok(ref, slug, settings["budget_usd"])
        if kind == "test":
            return await self._test_ok(ref, slug, settings["budget_usd"])
        return False

    async def _proposal_ok(self, ref: int, slug: str, budget: float | None) -> bool:
        row = await self.run_store.proposal_get(ref)
        if row is None or row["workflow_slug"] != slug:
            return False
        kind = row["kind"]
        if kind not in KINDS or kind in NEVER or kind in self.proposals.extra_kinds:
            return False
        if kind == "sites":
            # New sites for a keyed or paid service: what reaches it may spend, as for a test of it.
            return self._money_ok(self._sites_need(row), budget)
        if kind not in ("node", "master"):
            return True
        # New code that would be handed a paid service's keys: the money rule, as for a test of it.
        return self._money_ok(self._proposal_need(row), budget)

    def _sites_need(self, row: dict) -> dict | None:
        """What a `sites` proposal's service asks, as Tester.approval_needed would put it: its key, and
        it is in `services` when it is paid (a price above 0 or a RunPod provider) or keyed. Raises
        when the service cannot be read (the caller then pages the owner)."""
        sid = (row["body"] or {})["service"]
        cat = self.proposals.services
        if not isinstance(sid, str) or cat is None:
            raise LookupError("the service of a sites proposal cannot be read")
        if cat.find_local(sid) is not None:
            return None
        info = cat.find(sid)
        if info is None:
            raise LookupError(f"no service {sid}")
        provider = cat.provider_of(sid)
        key = cat.key_of(sid)
        paid = (info.price is not None and info.price > 0) or (provider is not None and provider.kind == "runpod")
        if not key and not paid:
            return None
        return {"keys": [key] if key else [], "services": [sid]}

    def _proposal_need(self, row: dict) -> dict | None:
        """What a test of exactly this proposal's spec would need approved (Tester.approval_needed);
        raises when it cannot be told (the caller then pages the owner)."""
        from app.library.proposals import MasterProposal, _StoredNodeProposal

        if row["kind"] == "node":
            proposal = _StoredNodeProposal.model_validate(row["body"])
            return self.tester.approval_needed(proposal.spec, draft=True, new=proposal.new_services)
        proposal = MasterProposal.model_validate(row["body"])
        return self.tester.approval_needed_box(proposal.spec)

    async def _test_ok(self, ref: int, slug: str, budget: float | None) -> bool:
        row = await self.run_store.test_get(ref)
        if row is None or row["workflow_slug"] != slug:
            return False
        request = TestRequest.model_validate(row["body"])
        _spec, need, _text = self.tester._asked(slug, request)
        return self._money_ok(need, budget)

    def _money_ok(self, need: dict | None, budget: float | None) -> bool:
        """With a budget above 0 set, taken: a test's run is watched against the workflow's budget and
        ceiling like any run (RunManager.add_cost -> RunLimits.on_cost, by the run's slug, which the
        tester sets to the workflow's). Without one, not when approving it would hand the code real
        keys or reach a service that is not local (paid, keyed, a pod, or new); asking only for the
        home network, this machine's ports or to read Storage is taken. `need`: what
        Tester.approval_needed or approval_needed_box answers."""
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
        request = await self.run_store.write_request_event(approval["run_id"], ref)
        if request is None:
            return False
        if await self.run_store.applied_since_launch(approval["run_id"], approval["node_id"],
                                                     approval["iteration"], request.seq):
            # A live apply since the asking node was launched: the node now in the run may not be the
            # one that asks (a paid one could have been swapped for a free one).
            return False
        # A card with a price is paid whatever the live node's type says now.
        if "quote" not in request.payload and not self._is_paid(live, node):
            return True
        if budget is None:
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

    # -- review_request: the review, and its verdict applied ---------------------

    def start(self, id: int) -> asyncio.Task:
        """`run` as a task of its own: a caller that goes away (a dropped HTTP connection) cannot
        cancel it. Await it under asyncio.shield. ValueError at once, never a wait, while a review
        runs: BUSY for another one, NOT_WAITING for this one."""
        running = self._claimed if self._claimed is not None else self._current
        if running is not None or self._run_lock.locked():
            raise ValueError(NOT_WAITING if running == id else BUSY)
        task = asyncio.get_running_loop().create_task(self.run(id))
        self._claimed = id
        self._runs.add(task)
        task.add_done_callback(self._ran)
        return task

    def _ran(self, task: asyncio.Task) -> None:
        self._runs.discard(task)
        self._claimed = None
        if task.cancelled():
            return
        exc = task.exception()  # read, so a caller that left never leaves it unretrieved
        if exc is not None and not isinstance(exc, (LookupError, ValueError)):
            log.error("review run failed", exc_info=exc)

    async def run(self, id: int) -> dict:
        """Have the reviewer judge review `id` and apply its verdict; the review as it ends.
        LookupError for an unknown id; ValueError(NOT_WAITING) when it is not waiting. Nothing else
        leaves here as an exception: whatever goes wrong once it is `reviewing` passes the request
        to the owner (a cancellation still passes it, then is raised)."""
        async with self._run_lock:
            self._current = id
            try:
                return await self._run(id)
            finally:
                self._current = None

    async def _run(self, id: int) -> dict:
        rev = await self.run_store.review_get(id)
        if rev is None:
            raise LookupError(id)
        if rev["state"] != "waiting" or not await self.run_store.review_move(id, "waiting", "reviewing"):
            raise ValueError(NOT_WAITING)
        owned = ["reviewing"]  # the state this run holds the review in; None once it has ended
        try:
            return await self._judge(rev, owned)
        except BaseException as exc:
            await asyncio.shield(self._failed(rev, owned[0], exc))
            if not isinstance(exc, Exception):
                raise
            log.exception("review %s failed", id)
            return await self.run_store.review_get(id)

    async def _failed(self, rev: dict, state: str | None, exc: BaseException) -> None:
        """The request must not stay held: passed, its page released."""
        if state is None:
            return
        name = "CancelledError" if isinstance(exc, (asyncio.CancelledError, _ReviewerStopped)) else type(exc).__name__
        note = FAILED.format(error=name)
        try:
            if await self.run_store.review_move(rev["id"], state, "passed", note=note, decided=self.clock()):
                await self.escalations.release(rev["kind"], rev["ref"], note, send=False)
        except Exception:  # noqa: BLE001 - the timer's off path and startup release what is left
            log.exception("review %s: could not pass it to the owner", rev["id"])

    async def _judge(self, rev: dict, owned: list) -> dict:
        id = rev["id"]
        stop = await self._still(rev)
        if stop is not None:
            return await self._finish(rev, owned, *stop)
        try:
            packet = await self._packet(rev)
        except PacketError as exc:
            return await self._finish(rev, owned, "passed", _unreadable(exc))

        verdict = await self._reviewed(rev, packet)
        if verdict is None:  # its reviewer was cancelled
            row = await self.run_store.review_get(id)
            if row is None or row["state"] != "reviewing":
                return row  # returned meanwhile (switch off, too long): nothing to apply
            raise _ReviewerStopped()
        # Kept for the record whatever happens next, without touching the state.
        row = await self.run_store.review_set(id, verdict=verdict.verdict, reasons=verdict.reasons,
                                              flags=packet.flags, model=verdict.model, cost=verdict.cost)
        if row["state"] != "reviewing":
            return row

        try:
            again = await self._packet(rev)
        except PacketError as exc:
            return await self._finish(rev, owned, "passed", _unreadable(exc))
        if again.digest != verdict.digest:
            return await self._finish(rev, owned, "passed", CHANGED)
        # Last, right before the claim: the switch, still pending, the money rule with the cost now.
        stop = await self._still(rev)
        if stop is not None:
            return await self._finish(rev, owned, *stop)

        if verdict.verdict not in ("approve", "reject"):
            said = [verdict.note] if verdict.note and verdict.note not in verdict.reasons else []
            if not verdict.note:  # the reviewer's own pass (TeamAI's reasons leave a note): it counts
                await self.run_store.review_set(id, own_pass=1)
            return await self._finish(rev, owned, "passed", ("left to you. " + "; ".join(said + verdict.reasons))[:PASS_MAX])
        return await self._apply(rev, owned, verdict, packet)

    async def _packet(self, rev: dict):
        return await build_packet(rev, proposals=self.proposals, run_store=self.run_store, manager=self.manager,
                                  tester=self.tester, workflows=self.workflows, escalations=self.escalations,
                                  earlier=await self.endings(rev["slug"]))

    async def _reviewed(self, rev: dict, packet):
        """The reviewer's verdict, or None when it was cancelled (by turn_off, tick or close). Run
        as a task of its own so those can cancel it; its process group dies with it."""
        task = asyncio.get_running_loop().create_task(review(packet, settings=self.settings))
        self._reviewer, self._reviewing_id = task, rev["id"]
        try:
            await asyncio.wait({task})
        finally:
            self._reviewer = self._reviewing_id = None
            if not task.done():  # this run itself was cancelled
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if task.cancelled():
            return None
        return task.result()  # an exception here passes the request to the owner

    async def _still(self, rev: dict) -> tuple[str, str] | None:
        """None while the review may go on; else how it ends: (state, note)."""
        if not self.on:
            return "returned", BACK_IN
        if not await self._pending(rev["kind"], rev["ref"]):
            return await self._ended(rev["kind"], rev["ref"])
        if not await self._eligible(rev["kind"], rev["ref"], rev["slug"]):
            return "returned", NOT_ELIGIBLE
        if await self._too_many(rev["slug"]):
            return "returned", TOO_MANY
        return None

    async def _pending(self, kind: str, ref: int) -> bool:
        if kind == "proposal":
            row = await self.run_store.proposal_get(ref)
            return row is not None and row["status"] in ("pending", "failed")
        if kind == "write":
            row = await self.run_store.write_approval_get(ref)
            return row is not None and row["status"] == "pending"
        if kind == "test":
            row = await self.run_store.test_get(ref)
            return row is not None and row["status"] == "waiting"
        return False

    async def _ended(self, kind: str, ref: int) -> tuple[str, str]:
        """A request no longer pending: `owner` when the owner decided it, else `returned` (the run
        stopped, the system ended it)."""
        if kind == "proposal":
            row = await self.run_store.proposal_get(ref)
        elif kind == "write":
            row = await self.run_store.write_approval_get(ref)
        else:
            row = await self.run_store.test_get(ref)
        if row is not None and row.get("via") in OWNER_VIAS:
            return "owner", OWNER_FIRST
        return "returned", ENDED

    async def _finish(self, rev: dict, owned: list, state: str, note: str | None, *, release: bool = True) -> dict:
        """End the review in `state` (only from the state this run holds it in); its page released
        to the owner with `note` unless the request is decided."""
        moved = await self.run_store.review_move(rev["id"], owned[0], state, note=note, decided=self.clock())
        owned[0] = None
        if moved and release and state != "owner":
            try:
                await self.escalations.release(rev["kind"], rev["ref"], note)
            except Exception:  # noqa: BLE001
                log.exception("review %s: its page could not be released", rev["id"])
        return await self.run_store.review_get(rev["id"])

    async def _apply(self, rev: dict, owned: list, verdict, packet) -> dict:
        approved = verdict.verdict == "approve"
        state = "approved" if approved else "rejected"
        reason = None if approved else (REJECTED_BY + "; ".join(verdict.reasons))[:REASON_MAX]
        # Claimed before the decision: from here on tick and turn_off leave this review alone.
        if not await self.run_store.review_move(rev["id"], "reviewing", state, decided=self.clock()):
            return await self.run_store.review_get(rev["id"])
        owned[0] = state
        if not self.on:  # turned off since the last check: turn_off sets the flag before any await
            return await self._finish(rev, owned, "returned", BACK_IN)
        try:
            not_applied = await self._decide(rev, approved, reason, packet)
        except _OwnerFirst:
            return await self._finish(rev, owned, *await self._ended(rev["kind"], rev["ref"]))
        except _BackIn:
            return await self._finish(rev, owned, "returned", BACK_IN)
        except _Final as final:
            return await self._finish(rev, owned, "passed", final.note)
        except Exception as exc:  # noqa: BLE001 - not applied: the owner decides
            log.exception("review %s: the %s could not be applied", rev["id"], verdict.verdict)
            try:
                still = await self._pending(rev["kind"], rev["ref"])
            except Exception:  # noqa: BLE001 - cannot tell: treated as not applied
                still = True
            if not still:  # the decision was stored, a step after it failed: it stands
                owned[0] = None  # decided: nothing below may pass it or release its pages
                try:
                    await self.run_store.review_set(rev["id"], note=LATER_STEP.format(error=type(exc).__name__))
                except Exception:  # noqa: BLE001
                    log.exception("review %s: its note could not be stored", rev["id"])
                return await self.run_store.review_get(rev["id"])
            not_applied = " ".join((str(exc) or type(exc).__name__).split())
        if not_applied is not None:
            head = NOT_APPLIED if approved else NOT_REJECTED
            return await self._finish(rev, owned, "passed", (head + not_applied)[:PASS_MAX])
        owned[0] = None
        return await self.run_store.review_get(rev["id"])

    async def _decide(self, rev: dict, approved: bool, reason: str | None, packet) -> str | None:
        """The decision through the owner's own decide functions, via "super". None when it took
        effect; why not, when it did not. _OwnerFirst when the request was decided already."""
        kind, ref = rev["kind"], rev["ref"]
        if kind == "proposal":
            try:
                out = await self.proposals.decide(ref, approved, reason, "super", versions=packet.versions)
            except (ProposalDecided, ProposalNotFound):
                raise _OwnerFirst() from None
            if out.get("not_applied"):  # undone, still pending
                return str(out["not_applied"])
            if approved and out.get("status") == "rejected":  # it can never be applied: rejected for good
                why = " ".join(str(out.get("reason") or "it was refused").split())
                note = clip(NO_LONGER.format(ref=ref, why=why), MAX_NOTE)
                await self.escalations.say(rev["slug"], note)
                raise _Final(note)
            if out.get("status") != ("approved" if approved else "rejected"):  # failed
                return str(out.get("error") or out.get("reason") or f"it is {out.get('status')}")
            return None
        if kind == "write":
            row = await self.run_store.write_approval_get(ref)
            if row is None:
                raise _OwnerFirst()
            if not self.on:  # turned off during that read: no await from here to the decision
                raise _BackIn()
            try:
                await self.manager.decide_write(row["run_id"], ref, approved, reason, "super")
            except (RunNotLive, KeyError):
                raise _OwnerFirst() from None
            # The gate closes the page when it resumes; closed here already, so nothing re-sends it.
            try:
                await self.escalations.close_ref("write", ref, "super")
            except Exception:  # noqa: BLE001 - the decision stands; the gate closes it too
                log.exception("write approval %s: its page could not be closed", ref)
            return None
        if kind == "test":
            if not await self.tester.decide(ref, approved, "super", reason):
                raise _OwnerFirst()
            return None
        raise ValueError(f"no decision for a {kind} request")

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
            if review["state"] == "waiting" and await self._owner_decided(review):
                continue
            if review["state"] == "waiting" and age > REVIEW_WAIT_S:
                await self._return(review, OVERDUE)
            elif review["state"] == "reviewing" and age > REVIEWING_MAX_S:
                await self._return(review, TOO_LONG)
        await self._release_unreviewed(now)

    async def _owner_decided(self, review: dict) -> bool:
        """A waiting review whose request the owner has decided ends `owner` at once."""
        try:
            if await self._pending(review["kind"], review["ref"]):
                return False
            state, note = await self._ended(review["kind"], review["ref"])
            if state != "owner":
                return False
            await self.run_store.review_move(review["id"], "waiting", "owner", note=note, decided=self.clock())
            return True
        except Exception:  # noqa: BLE001 - the next tick, or the 10 minutes, end it
            log.exception("review %s: could not be checked", review["id"])
            return False

    async def _release_unreviewed(self, now: float) -> None:
        """No page stays held without a review open for it (a release that failed, a take cut off)."""
        try:
            rows = await self.run_store.esc_held_unreviewed(now - HELD_GRACE_S, SWEEP_MAX)
        except Exception:  # noqa: BLE001
            log.exception("dogs out: held pages could not be listed")
            return
        for kind, ref in dict.fromkeys((r["kind"], r["ref"]) for r in rows):
            try:
                await self.escalations.release(kind, ref, NOT_HELD, send=False)
            except Exception:  # noqa: BLE001 - the next tick tries again
                log.exception("dogs out: %s %s could not be released", kind, ref)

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
        await self._unapplied()
        await self._release_all()

    async def _unapplied(self) -> None:
        """A review claimed approved or rejected whose request is still pending: the decision never
        landed (the backend stopped in between). It passes to the owner."""
        for rev in await self.run_store.reviews_in(("approved", "rejected"), SWEEP_MAX):
            try:
                if not await self._pending(rev["kind"], rev["ref"]):
                    continue
                if await self.run_store.review_move(rev["id"], rev["state"], "passed", note=RESTART_UNAPPLIED,
                                                    decided=self.clock()):
                    await self.escalations.release(rev["kind"], rev["ref"], RESTART_UNAPPLIED, send=False)
            except Exception:  # noqa: BLE001 - one bad row must not keep the others
                log.exception("review %s: could not be passed after the restart", rev["id"])


class _Final(Exception):
    """The decision was stored, but not as the reviewer gave it (an approve that can never apply)."""

    def __init__(self, note: str) -> None:
        super().__init__(note)
        self.note = note


class _BackIn(Exception):
    """The switch went off before the decision was made: nothing is decided."""


class _OwnerFirst(Exception):
    """The decide function found the request decided already: the owner got there first."""


class _ReviewerStopped(Exception):
    """The reviewer was cancelled while its review was still `reviewing` (a shutdown)."""


def _unreadable(exc: PacketError) -> str:
    text = " ".join(str(exc).split()) or type(exc).__name__
    if not text.startswith(UNREADABLE):
        text = UNREADABLE + text
    return text[:UNREADABLE_MAX]


def _amount(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x >= 0


def _price(event) -> float | None:
    quote = event.payload.get("quote")
    price = quote.get("cost_usd") if isinstance(quote, dict) else None
    return price if _amount(price) else None
