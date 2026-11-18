"""RunLimits: watches each live run's cost against its workflow's budget and ceiling.

At 80% of the budget the owner gets one heads-up; at the budget, a ping with Keep running and Stop
run that repeats hourly until answered; at the ceiling the run is stopped, whatever the answer.
Limits are read from the store on every check (one row), so a change mid-run applies at once.
"""

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from app.engine.runner import RunNotLive

log = logging.getLogger(__name__)

HEADSUP_SHARE = 0.8
PING_INTERVAL_S = 3600
TICK_S = 60
_LIVE = ("running", "waiting", "paused")


def short(run_id: str) -> str:
    return run_id[:4]


@dataclass
class _RunState:
    headsup_sent: bool = False
    kept: bool = False
    ping_id: int | None = None
    ping_budget: float | None = None
    ceiling_hit: bool = False
    budget: float | None = None  # the budget the flags above were measured against
    task: asyncio.Task | None = None
    again: bool = False  # cost grew while a check ran: check once more


class RunLimits:
    def __init__(self, run_store, manager, escalations, clock: Callable[[], float] = time.time):
        self.run_store = run_store
        self.manager = manager
        self.escalations = escalations
        self.clock = clock
        self.pods = None  # PodManager, attached when pods exist (their lines join the ping)
        self._state: dict[str, _RunState] = {}
        self._lives: dict[str, object] = {}
        self._background: set[asyncio.Task] = set()

    # --- scheduling --------------------------------------------------------

    def on_cost(self, live) -> None:
        """The run's cost grew. Never awaits: the check runs in a task, one at a time per run."""
        if live.scheduler.status not in _LIVE:
            return
        self._schedule(live)

    def _schedule(self, live) -> asyncio.Task:
        st = self._state.setdefault(live.run_id, _RunState())
        self._lives[live.run_id] = live
        if st.task is not None and not st.task.done():
            st.again = True
            return st.task
        st.task = asyncio.get_running_loop().create_task(self._checks(live, st))
        self._background.add(st.task)
        st.task.add_done_callback(self._background.discard)
        return st.task

    async def _checks(self, live, st: _RunState) -> None:
        while True:
            st.again = False
            try:
                await self._check(live, st)
            except Exception:  # noqa: BLE001 - a failed check must not stop later ones
                log.exception("run %s: limits check failed", live.run_id)
            if not st.again:
                return

    async def settle(self) -> None:
        """Wait until every scheduled check is done."""
        while todo := [t for t in self._background if not t.done()]:
            await asyncio.gather(*todo, return_exceptions=True)

    async def close(self) -> None:
        tasks = list(self._background)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # --- the check ---------------------------------------------------------

    def _spent(self, live) -> float:
        return live.cost

    async def _check(self, live, st: _RunState) -> None:
        if st.ceiling_hit or live.scheduler.status not in _LIVE:
            return
        settings = await self.run_store.get_workflow_settings(live.slug)
        budget, ceiling = settings["budget_usd"], settings["ceiling_usd"]
        spent = self._spent(live)
        if ceiling is not None and spent >= ceiling:
            await self._ceiling(live, st, ceiling, spent)
            return
        if budget != st.budget:  # any change re-arms the heads-up and clears Keep running
            st.budget, st.headsup_sent, st.kept = budget, False, False
        if st.ping_id is not None and (budget is None or spent < budget):
            await self._withdraw(st)
        if budget is None:
            return
        if spent >= budget:
            st.headsup_sent = True  # past the budget, the ping says it all
            if st.ping_id is None and not st.kept:
                await self._open_ping(live, st, budget, ceiling, spent)
            elif st.ping_id is not None:
                st.ping_budget = budget
                await self.escalations.retext("budget", st.ping_id, self._ping_text(live, budget, ceiling, spent))
        elif spent >= HEADSUP_SHARE * budget and not st.headsup_sent:
            st.headsup_sent = True
            await self.escalations.say(
                live.slug, f"run #{short(live.run_id)} has spent ${spent:.2f} of its ${budget:.2f} budget")

    async def _ceiling(self, live, st: _RunState, ceiling: float, spent: float) -> None:
        st.ceiling_hit = True
        reason = f"ceiling of ${ceiling:.2f} reached"
        try:
            await self.manager.stop(live.run_id, reason)
        except RunNotLive:
            return
        await self.escalations.say(
            live.slug, f"run #{short(live.run_id)} stopped: {reason}. Final cost: ${self._spent(live):.2f}.")

    def _ping_text(self, live, budget: float, ceiling: float | None, spent: float) -> str:
        text = f"run #{short(live.run_id)} reached its budget of ${budget:.2f} (spent ${spent:.2f})."
        for pod in self.pods.running_for_run(live.run_id) if self.pods is not None else []:
            text += " " + self._pod_line(pod)
        if ceiling is not None:
            text += f" Ceiling: ${ceiling:.2f}."
        return text

    def _pod_line(self, pod: dict) -> str:
        minutes = int(max(0.0, self.clock() - (pod["started_at"] or self.clock())) // 60)
        line = f"Running: RunPod pod {pod['service']}, {minutes // 60}h {minutes % 60:02d}m"
        if pod.get("rate") is not None:  # the rate is known once RunPod has created the pod
            line += f", ${pod['rate']:.2f}/h"
        return line + "."

    async def _open_ping(self, live, st: _RunState, budget: float, ceiling: float | None, spent: float) -> None:
        st.ping_id = await self.run_store.budget_ping_add(live.run_id, live.slug, budget, self.clock())
        st.ping_budget = budget
        await self.escalations.open(live.slug, self._ping_text(live, budget, ceiling, spent), live.run_id,
                                    kind="budget", ref=st.ping_id, interval_s=PING_INTERVAL_S)

    async def _withdraw(self, st: _RunState) -> None:
        """The budget moved above the spend (or went away): the unanswered ping is no longer open."""
        ping_id, st.ping_id = st.ping_id, None
        await self.run_store.budget_ping_settle(ping_id, "withdrawn", "limits changed", self.clock())
        await self.escalations.close_ref("budget", ping_id, "limits changed")

    # --- answers and changes -----------------------------------------------

    async def answer(self, ping_id: int, keep: bool, via: str) -> bool:
        """Keep running or Stop run, from Telegram or the dashboard; False when the ping isn't open."""
        row = await self.run_store.budget_ping_get(ping_id)
        if row is None or row["status"] != "open":
            return False
        if not await self.run_store.budget_ping_settle(ping_id, "kept" if keep else "stopped", via, self.clock()):
            return False
        await self.escalations.close_ref("budget", ping_id, via)
        st = self._state.get(row["run_id"])
        if st is not None and st.ping_id == ping_id:
            st.ping_id = None
            st.kept = keep
        if not keep:
            try:
                await self.manager.stop(row["run_id"], "stopped by you")
            except RunNotLive:
                pass
        return True

    async def limits_changed(self, slug: str) -> None:
        """A limit of this workflow changed: check its live runs now."""
        tasks = [self._schedule(live) for live in self.manager.live_runs(slug)]
        await asyncio.gather(*tasks, return_exceptions=True)

    async def run_finished(self, live) -> None:
        """The run ended, for any reason: its open ping is closed."""
        st = self._state.pop(live.run_id, None)
        self._lives.pop(live.run_id, None)
        if st is not None and st.task is not None and not st.task.done():
            await asyncio.gather(st.task, return_exceptions=True)
        for row in await self.run_store.budget_pings_for_run(live.run_id):
            if row["status"] == "open":
                await self.run_store.budget_ping_settle(row["id"], "closed", "run ended", self.clock())
                await self.escalations.close_ref("budget", row["id"], "run ended")

    async def close_stale(self) -> None:
        """At startup: no run is live, so a ping still open belongs to a run that died with the app."""
        for row in await self.run_store.budget_pings_open():
            await self.run_store.budget_ping_settle(row["id"], "closed", "restart", self.clock())
            await self.escalations.close_ref("budget", row["id"], "restart")

    async def tick(self) -> None:
        """Refresh the numbers of every open ping, so its next repeat carries them."""
        for run_id, st in list(self._state.items()):
            live = self._lives.get(run_id)
            if live is None or st.ping_id is None or st.ping_budget is None:
                continue
            try:
                settings = await self.run_store.get_workflow_settings(live.slug)
                await self.escalations.retext("budget", st.ping_id, self._ping_text(
                    live, st.ping_budget, settings["ceiling_usd"], self._spent(live)))
            except Exception:  # noqa: BLE001 - one bad run must not starve the others
                log.exception("run %s: ping refresh failed", run_id)

    async def run_loop(self, tick_s: float = TICK_S) -> None:
        while True:
            await asyncio.sleep(tick_s)
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 - the timer must outlive any one failure
                log.exception("limits tick failed")

    def open_ping(self, run_id: str) -> dict | None:
        st = self._state.get(run_id)
        live = self._lives.get(run_id)
        if st is None or live is None or st.ping_id is None:
            return None
        return {"id": st.ping_id, "budget_usd": st.ping_budget, "spent": self._spent(live)}
