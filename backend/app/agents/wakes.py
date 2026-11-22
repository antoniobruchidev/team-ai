"""Box wakes: something happening inside a box with an agent (a node failing, its service logging
an error, a connection from outside reaching its service) wakes the workflow's Operator on the
`box` port, telling it to hand the wake to that box's subagent.

Only the nearest enclosing box with an agent is woken, and only while the slug's Operator runs
with the Claude Code agent (box agents exist only then). Failures always wake. Errors and
connections wake at once the first time, then at most once per gap per box: what arrives within
the gap is counted (connections keep a few sample peers) and summed up by the next event after
the gap, or by `flush()`.

A waiting agent step wakes the Operator on the `agent_step` port (`step`), whether or not it runs:
the wake stays queued until an Operator replays it. Both kinds are held while the agent's file
settles, and name the agent when sent."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import partial

from app.agents.definitions import _line, agent_name
from app.engine.boxes import SEP, box_agents
from app.engine.graph import BoxAgent, Workflow
from app.nodes.builtin.operator import AGENT_STEP, BOX

log = logging.getLogger(__name__)

ERROR_RE = re.compile(r"\b(ERROR|CRITICAL|FATAL)\b|^Traceback \(most recent call last\):")
ERROR_GAP_S = 60
CONNECTION_GAP_S = 300
SAMPLES = 5
CACHE_S = 10.0  # a workflow edited on disk, not through a save, takes effect after this
TEXT_MAX = 300
ERROR_LEVELS = frozenset({"error", "critical", "fatal"})


def is_error_record(record) -> bool:
    """A service event that records an error: an object whose `level` is error, critical or fatal."""
    return isinstance(record, dict) and str(record.get("level", "")).lower() in ERROR_LEVELS


def _cut(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= TEXT_MAX else text[:TEXT_MAX - 1] + "…"


@dataclass
class _Limit:
    """The rate limit of one (slug, box, kind)."""
    woke_at: float
    pending: int = 0
    samples: list[str] = field(default_factory=list)
    run_id: str = ""
    node_id: str = ""


class BoxWakes:
    def __init__(self, wake, load: Callable[[str], Workflow], running: Callable[[str], bool],
                 clock: Callable[[], float] = time.monotonic,
                 name: Callable[[str, str], str] = agent_name,
                 settle_in: Callable[[str, str], float] = lambda slug, box: 0.0,
                 step_name: Callable[[str, str], str] = partial(agent_name, kind="step"),
                 live: Callable[[str], bool] = lambda run_id: True):
        self.wake = wake  # WakeService
        self.name = name  # (slug, box) -> the agent type of the box's current definition
        self.step_name = step_name  # (slug, step path) -> the agent type of the step's current definition
        # run id -> whether the run is live; with drop_run's record, no step wake outlives its run
        self.live = live
        self._ended: set[str] = set()  # runs passed to drop_run, kept while `live` still says so
        # (slug, box) -> seconds until the session can start that type: Claude Code sees a new agent
        # file "within a few seconds", and a wake before then names a type it does not list yet.
        self.settle_in = settle_in
        # (due, slug, path, the run of a step wake (None: a box wake), the send): sent by flush
        self._held: list[tuple[float, str, str, str | None, Callable[[], Awaitable[None]]]] = []
        self.load = load  # slug -> its saved Workflow
        self.running = running  # slug -> whether its Operator runs with the Claude Code agent
        self.clock = clock
        self._agents: dict[str, tuple[float, dict[str, BoxAgent]]] = {}
        self._limits: dict[tuple[str, str, str], _Limit] = {}

    def forget(self, slug: str) -> None:
        """The workflow changed: its boxes are read again at the next event."""
        self._agents.pop(slug, None)

    async def _box(self, slug: str, node_id: str) -> str | None:
        """The nearest box enclosing node_id that has an agent, while box agents exist."""
        if not self.running(slug):
            return None
        now = self.clock()
        cached = self._agents.get(slug)
        if cached is None or now - cached[0] >= CACHE_S:
            try:
                agents = box_agents(await asyncio.to_thread(self.load, slug))
            except (OSError, ValueError, KeyError):
                agents = {}
            cached = self._agents[slug] = (now, agents)
        parts = node_id.split(SEP)
        for n in range(len(parts) - 1, 0, -1):
            box = SEP.join(parts[:n])
            if box in cached[1]:
                return box
        return None

    async def _enqueue(self, slug: str, box: str, reason: str, run_id: str, node_id: str, **extra) -> None:
        await self._hold_or_send(slug, box, None, partial(self._send, slug, box, reason, run_id, node_id, **extra))

    async def _hold_or_send(self, slug: str, path: str, step_run: str | None,
                            send: Callable[[], Awaitable[None]]) -> None:
        wait = self.settle_in(slug, path)
        if wait > 0:  # flush sends it once the definition at path has settled
            self._held.append((self.clock() + wait, slug, path, step_run, send))
            return
        await send()

    async def _send(self, slug: str, box: str, reason: str, run_id: str, node_id: str, **extra) -> None:
        """The agent is named now, at sending: a held wake names the type current then."""
        value = {"box": box, "agent": self.name(slug, box), "reason": reason, "run_id": run_id,
                 "node_id": node_id, **extra}
        await self.wake.enqueue(slug, run_id, BOX, None, value, await self.wake.mode(slug))

    def _run_live(self, run_id: str) -> bool:
        return run_id not in self._ended and self.live(run_id)

    async def _send_step(self, slug: str, run_id: str, path: str, title: str) -> None:
        """Never for a run that has ended; a wake written as its run ends is closed again, since
        nothing else would close it (the run's close_run may already have passed)."""
        if not self._run_live(run_id):
            return
        value = {"step": path, "title": _line(title) or path, "agent": self.step_name(slug, path)}
        await self.wake.enqueue(slug, run_id, AGENT_STEP, None, value, await self.wake.mode(slug))
        if not self._run_live(run_id):
            try:
                await self.wake.close_step(run_id, path, "run_finished")
            except Exception:  # noqa: BLE001 - logged as flush logs a failing send; boot closes it
                log.exception("step wake for %s of %s, whose run ended, not closed", path, slug)

    # --- events ----------------------------------------------------------------

    async def step(self, slug: str, run_id: str, node_id: str, title: str) -> None:
        """An agent step waits. Sent whether or not an Operator runs (the queue keeps it, and an
        Operator started later replays it), but held, as a box wake is, while its file settles."""
        await self._hold_or_send(slug, node_id, run_id, partial(self._send_step, slug, run_id, node_id, title))

    def drop_run(self, run_id: str) -> None:
        """The run is ending: its held step wakes are never sent. Call it before the run's wakes are
        closed, as nothing would close one sent after (delivery and re-sends leave step wakes open).
        One being sent now (taken out by flush, or sent at once) sees the run ended and closes itself."""
        self._held = [h for h in self._held if h[3] != run_id]
        self._ended.add(run_id)

    async def node_failed(self, slug: str, run_id: str, node_id: str, error) -> None:
        box = await self._box(slug, node_id)
        if box is not None:
            await self._enqueue(slug, box, f"node {node_id} failed: {_cut(error or 'unknown error')}", run_id, node_id)

    async def line(self, slug: str, run_id: str, node_id: str, text: str) -> None:
        """A plain line of a service's output; only an error line can wake."""
        if ERROR_RE.search(text):
            await self._error(slug, run_id, node_id, text)

    async def error_event(self, slug: str, run_id: str, node_id: str, record) -> None:
        """A service event; only an error record (`is_error_record`) can wake."""
        if is_error_record(record):
            await self._error(slug, run_id, node_id, record.get("message") or record)

    async def connection(self, slug: str, run_id: str, node_id: str, peer: str) -> None:
        box = await self._box(slug, node_id)
        if box is not None:
            await self._limited(slug, box, "connection", run_id, node_id, peer,
                                f"a connection from outside reached service {node_id} ({peer})")

    async def _error(self, slug: str, run_id: str, node_id: str, what) -> None:
        box = await self._box(slug, node_id)
        if box is not None:
            await self._limited(slug, box, "error", run_id, node_id, None,
                                f"service {node_id} logged an error: {_cut(what)}")

    # --- the rate limit ----------------------------------------------------------

    @staticmethod
    def _gap(kind: str) -> float:
        return ERROR_GAP_S if kind == "error" else CONNECTION_GAP_S

    async def _limited(self, slug: str, box: str, kind: str, run_id: str, node_id: str,
                       sample: str | None, reason: str) -> None:
        key = (slug, box, kind)
        now = self.clock()
        limit = self._limits.get(key)
        within = limit is not None and now - limit.woke_at < self._gap(kind)
        if within or (limit is not None and limit.pending):
            limit.pending += 1
            limit.run_id, limit.node_id = run_id, node_id
            if sample is not None and len(limit.samples) < SAMPLES:
                limit.samples.append(sample)
            if not within:  # the gap is over: this event closes its summary
                await self._summary(key, limit, now)
            return
        self._limits[key] = _Limit(woke_at=now)
        await self._enqueue(slug, box, reason, run_id, node_id)

    async def _summary(self, key: tuple[str, str, str], limit: _Limit, now: float) -> None:
        slug, box, kind = key
        if not self.running(slug):  # no Operator to hand it to: the summary is dropped
            self._limits.pop(key, None)
            return
        count = limit.pending
        if kind == "error":
            reason, extra = f"{count} errors logged in the box since the last wake", {}
        else:
            reason = f"{count} connections from outside reached the box's services since the last wake"
            extra = {"samples": list(limit.samples)}
        self._limits[key] = _Limit(woke_at=now)
        await self._enqueue(slug, box, reason, limit.run_id, limit.node_id, count=count, **extra)

    async def flush(self, now: float | None = None) -> None:
        """Sends each held wake whose box has settled (dropped if the Operator stopped meanwhile)
        and each held step wake whose file has settled (never dropped), then each pending summary
        whose gap has elapsed, so a quiet tail is not lost."""
        now = self.clock() if now is None else now
        self._ended = {r for r in self._ended if self.live(r)}  # a run gone from `live` needs no record
        due, self._held = [h for h in self._held if h[0] <= now], [h for h in self._held if h[0] > now]
        for _, slug, path, step_run, send in due:
            if step_run is None and not self.running(slug):
                continue
            try:
                await send()  # names the agent now
            except Exception:  # noqa: BLE001 - one failing wake must not hold up the others
                log.exception("held wake for %s of %s failed", path, slug)
        for key, limit in list(self._limits.items()):
            if now - limit.woke_at >= self._gap(key[2]):
                if not limit.pending:
                    self._limits.pop(key, None)  # nothing pending: the next event wakes at once
                    continue
                try:
                    await self._summary(key, limit, now)
                except Exception:  # noqa: BLE001 - one failing summary must not hold up the others
                    log.exception("box wake summary for %s of %s failed", key[1], key[0])

    async def run_flush_loop(self, every_s: float = 5.0) -> None:
        while True:
            await asyncio.sleep(every_s)
            try:
                await self.flush()
            except Exception:  # noqa: BLE001 - one bad pass must not end the flushes
                log.exception("box wake flush failed")
