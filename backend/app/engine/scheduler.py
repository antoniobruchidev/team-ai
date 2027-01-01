"""Event-driven dataflow scheduler (spec section 6).

Every input port holds its last received value. A node fires when all of its
required connected inputs hold a value and at least one connected input is
dirty (received a value since the node last fired). Ports fed only by
back-edges are optional until they receive a value, which lets loops re-fire
upstream nodes.

The node of type `operator` is never fired. A value arriving at one of its inputs
wakes it instead (`operator_woken`); while a wake is open the run stays alive and
reports `waiting`. The operator answers with emit_output (values on its outputs,
which closes the wake) or operator_done (closes the wake with no output).

apply() hands a live run a new graph; the loop rebuilds its structure at the next
launch cycle, keeping the state of nodes still present.

A node may hold the run (hold(), a started service): once nothing else runs, the run stays
alive and reports `serving` until release(). service_event() delivers a held node's later
outputs downstream, one record per round (it returns once the targets launched with it);
nodes downstream of a hold skip max_iterations_per_node.

Tool edges carry no values: they offer their source node to an LLM node, which runs
it out of band (RunManager's NodeContext.call_tool). The scheduler ignores them, and a
node whose outputs feed only tool edges never fires on its own.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any, Awaitable, Callable

from app.engine.events import EventType
from app.engine.graph import Node, Workflow, back_edge_ports
from app.nodes.base import NodeType, Port, RunContext
from app.nodes.registry import Registry
from app.store.runs import RunStatus

Emit = Callable[[EventType, dict, "str | None", "int | None"], Awaitable[None]]
StoreValue = Callable[[str, int, str, Any], Awaitable[Any]]
# (node id, iteration, type, config, inputs) -> None to run it. Raises NodeError to fail the
# node; a reason (a rejected write) fails the node with it, propagates nothing and leaves the
# run's outcome to the gate (it stops the run).
Gate = Callable[[str, int, NodeType, Any, dict], Awaitable["str | None"]]

log = logging.getLogger(__name__)


class Scheduler:
    def __init__(
        self,
        workflow: Workflow,
        registry: Registry,
        make_ctx: Callable[[str, int], RunContext],
        emit: Emit,
        *,
        concurrency: int = 4,
        max_iterations_per_node: int = 20,
        store_value: StoreValue | None = None,
        gate: Gate | None = None,
    ) -> None:
        self._gate = gate
        self._make_ctx = make_ctx
        self._emit = emit
        self._max_iter = max_iterations_per_node
        self._store_value = store_value
        self._sem = asyncio.Semaphore(concurrency)

        self._registry = registry
        self._open_wakes: set[int] = set()  # iterations of wakes the operator has not answered
        self._ending = False  # loop exited; no emit or apply is accepted any more
        self._operator_event = asyncio.Event()  # set on emit, done, stop, apply, release and service events
        self._side_emits: set[asyncio.Task] = set()  # events emitted from sync calls
        # Nodes holding the run live (a running service); _operator_event wakes the loop on release.
        self._holds: set[str] = set()
        self._draining: set[str] = set()  # released holds whose rounds still run uncapped until idle
        self._held_reach: set[str] | None = None  # nodes downstream of a hold (cached; None = stale)
        # (target, port) -> resolved once a launch of target consumes that port's service value
        self._consumed: dict[tuple[str, str], asyncio.Future] = {}
        self._service_locks: dict[str, asyncio.Lock] = {}  # one record in flight per held node
        self._pending_apply: Workflow | None = None
        self._build(workflow)

        self._values: dict[tuple[str, str], Any] = {}
        self._dirty: dict[str, set[str]] = {nid: set() for nid in self._order}
        self._iterations: dict[str, int] = {nid: 0 for nid in self._order}
        self._running: set[str] = set()
        self._tasks: set[asyncio.Task] = set()
        self._failing: set[asyncio.Task] = set()  # finishing their own report: _cancel_all skips them
        self._goal_values: dict[str, Any] = {}
        self._failed = False
        self._stopped = False
        self._stop_reason: str | None = None
        self._step_mode = False
        self._paused = False
        self._resume = asyncio.Event()  # step credit; also set by stop/failure to wake
        self._waiting: dict[str, asyncio.Future] = {}
        self._agent_waits: dict[str, tuple[dict, asyncio.Future]] = {}  # node id -> (request, future) of an agent wait
        self._schemas: dict[str, dict | None] = {}  # node id -> the schema its open wait asked for
        self._wait_info: dict[str, tuple[str, int | None, float]] = {}  # node id -> prompt, iteration, opened at
        self._answered_by: dict[str, dict] = {}  # node id -> by / message_id of its pending answer
        self._approvals: dict[int, asyncio.Future] = {}  # approval id -> its pending write decision
        self._final: RunStatus | None = None
        self.goal_result: Any = None
        self._only_node: str | None = None
        self._within: set[str] | None = None  # when set, values propagate only to these nodes

    def _build(self, workflow: Workflow) -> None:
        """(Re)build the graph structure; run state (values, iterations) is kept apart."""
        registry = self._registry
        self._order = [n.id for n in workflow.nodes]
        self._nodes: dict[str, Node] = {n.id: n for n in workflow.nodes}
        self._types = {n.id: registry.get(n.type) for n in workflow.nodes}
        self._configs = {n.id: registry.parse_config(n.type, n.config) for n in workflow.nodes}
        self._inputs: dict[str, list[str]] = {}
        self._in_ports: dict[str, list[Port]] = {}
        required: dict[str, set[str]] = {}
        for n in workflow.nodes:
            ins, _ = self._types[n.id].ports(self._configs[n.id])
            self._in_ports[n.id] = ins
            self._inputs[n.id] = [p.name for p in ins]
            required[n.id] = {p.name for p in ins if p.required}
        self._goal = next((n.id for n in workflow.nodes if n.type == "goal"), None)
        # The operator node is engine-driven: never a source, never fired.
        self._operator = next((n.id for n in workflow.nodes if n.type == "operator"), None)
        self._operator_outputs: set[str] = set()
        if self._operator is not None:
            _, outs = self._types[self._operator].ports(self._configs[self._operator])
            self._operator_outputs = {p.name for p in outs}

        data_edges = [e for e in workflow.edges if e.kind == "data"]
        self._downstream: dict[tuple[str, str], list[tuple[str, str]]] = {}
        connected: dict[str, set[str]] = {nid: set() for nid in self._order}
        for e in data_edges:
            self._downstream.setdefault((e.source, e.source_port), []).append((e.target, e.target_port))
            connected[e.target].add(e.target_port)
        back = back_edge_ports(workflow, registry)
        self._connected = connected
        self._tool_sources: dict[str, list[str]] = {}
        for e in workflow.edges:
            if e.kind == "tool":
                self._tool_sources.setdefault(e.target, []).append(e.source)
        feeds_data = {e.source for e in data_edges}
        self._tool_only = {
            src for srcs in self._tool_sources.values() for src in srcs if src not in feeds_data
        }
        self._required = {
            nid: {p for p in connected[nid] & required[nid] if (nid, p) not in back}
            for nid in self._order
        }

    def _sources(self, ids: list[str]) -> list[str]:
        return [
            nid for nid in ids
            if nid != self._goal and nid != self._operator and nid not in self._tool_only
            and not self._connected[nid]
        ]

    def _rebuild(self, phases: deque[list[str]]) -> None:
        """Adopt the pending workflow: state is kept for ids still present, new ids start
        at zero, removed ids are dropped (a running removed node finishes, its outputs go
        nowhere), and new sources are queued to fire once."""
        workflow, self._pending_apply = self._pending_apply, None
        old = set(self._order)
        self._build(workflow)
        self._held_reach = None
        ids = set(self._order)
        fed = {tp for targets in self._downstream.values() for tp in targets}
        self._release_consumers(keep=fed)
        self._values = {k: v for k, v in self._values.items() if k[0] in ids}
        self._dirty = {nid: self._dirty.get(nid, set()) for nid in self._order}
        self._iterations = {nid: self._iterations.get(nid, 0) for nid in self._order}
        kept = [[nid for nid in phase if nid in ids] for phase in phases]
        phases.clear()
        phases.extend(phase for phase in kept if phase)
        if new_sources := self._sources([nid for nid in self._order if nid not in old]):
            phases.append(new_sources)

    # --- control -----------------------------------------------------------

    def apply(self, workflow: Workflow) -> None:
        """Adopt workflow at the next launch cycle. The caller validates it first."""
        if self._final is not None:
            raise RuntimeError("run finished")
        if self._ending:
            raise RuntimeError("run finished")
        self._pending_apply = workflow
        # Release a loop paused in step mode so it rebuilds (and pauses again). Only while
        # paused: set at any other time, it would be a step credit nobody asked for.
        if self._paused:
            self._resume.set()
        self._operator_event.set()  # wake a loop waiting on tasks or on the operator

    @property
    def status(self) -> RunStatus:
        if self._final is not None:
            return self._final
        if self._waiting or self._approvals or self._open_wakes:
            return "waiting"
        if self._paused:
            return "paused"
        return "serving" if self._holds and not self._tasks else "running"

    def stop(self, reason: str | None = None) -> None:
        if self._stopped:
            return  # idempotent: a second cancel would abort run_python's kill path
        self._stopped = True
        self._stop_reason = reason  # the first reason wins; it rides on run_finished
        me = asyncio.current_task()
        for t in self._tasks:
            if t is me:  # a node stopping its own run (a Guard) still reports its node_finished
                self._failing.add(t)
            else:
                t.cancel()
        for fut in (*self._waiting.values(), *self._approvals.values(), *(f for _, f in self._agent_waits.values())):
            fut.cancel()
        self._open_wakes.clear()
        self._holds.clear()
        self._draining.clear()
        self._held_reach = None
        self._release_consumers()
        self._operator_event.set()
        self._resume.set()

    def hold(self, node_id: str) -> bool:
        """Keep the run live (serving) after node_id finishes, until release(node_id).
        False (and no hold) once the run is stopped, ending or finished."""
        if self._stopped or self._final is not None or self._ending:
            return False
        self._holds.add(node_id)
        self._held_reach = None
        return True

    def release(self, node_id: str, *, failed: bool = False, error: str | None = None) -> None:
        """End node_id's hold. failed: report node_failed with error and fail the run."""
        if node_id not in self._holds:
            return
        self._holds.discard(node_id)
        self._draining.add(node_id)  # its rounds in flight stay uncapped until the loop is idle
        self._held_reach = None
        if failed and not self._ending:
            self._failed = True
            self._resume.set()
            self._side_emit(self._emit("node_failed", {"error": error}, node_id, self._iterations.get(node_id)))
        self._operator_event.set()

    async def service_event(self, node_id: str, port: str, value: Any) -> None:
        """A held node's service puts a value on one of its outputs, after the node finished.
        Returns once every direct target has launched with this value (back-pressure: each
        record gets its own round). If a direct target never becomes ready (another required
        input is missing), the call waits until the run ends. Rounds downstream of a hold skip
        the iteration cap. Returns quietly, delivering nothing, once the run is stopped, ending
        or finished, and for a node unknown to (or removed from) the graph. In an only_node run
        the value is stored and recorded but goes nowhere, and the call does not wait."""
        if self._gone(node_id):
            return
        async with self._service_locks.setdefault(node_id, asyncio.Lock()):
            if self._gone(node_id) or self._failed:
                return
            iteration = self._iterations[node_id]
            stored = await self._store(node_id, iteration, {port: value})
            await self._emit("service_event", {"port": port, "value": stored[port]}, node_id, iteration)
            # A stop (and the loop's final release of waiters) may have landed during those awaits:
            # a future made now would never be resolved. Nothing below awaits until the waits.
            if self._gone(node_id) or self._failed:
                return
            if self._only_node is not None:
                return  # "run only this node": the value is recorded, nothing downstream runs
            loop = asyncio.get_running_loop()
            waits = []
            for target, target_port in self._downstream.get((node_id, port), []):
                if target in self._dirty and target not in (self._operator, self._goal) and (
                    self._within is None or target in self._within
                ):
                    key = (target, target_port)
                    fut = self._consumed.get(key)
                    if fut is None or fut.done():
                        fut = self._consumed[key] = loop.create_future()
                    waits.append(fut)
            await self._propagate(node_id, {port: value})
            self._operator_event.set()
            # Shielded: a cancelled caller must not cancel a future another caller shares.
            for fut in waits:
                await asyncio.shield(fut)

    def _gone(self, node_id: str) -> bool:
        return (self._final is not None or self._ending or self._stopped
                or node_id not in self._iterations)

    def _release_consumers(self, keep: set[tuple[str, str]] | None = None) -> None:
        """Resolve pending back-pressure waits (all, or those whose (target, port) is not in keep)."""
        for key in [k for k in self._consumed if keep is None or k not in keep]:
            fut = self._consumed.pop(key)
            if not fut.done():
                fut.set_result(None)

    def _reach(self) -> set[str]:
        """Nodes downstream of a hold, or of a released one still draining, over data edges (as
        _propagate delivers): their rounds skip the iteration cap."""
        if not self._holds and not self._draining:
            return set()
        if self._held_reach is None:
            succ: dict[str, set[str]] = {}
            for (src, _), targets in self._downstream.items():
                succ.setdefault(src, set()).update(t for t, _ in targets)
            seen: set[str] = set()
            todo = [*self._holds, *self._draining]
            while todo:
                for target in succ.get(todo.pop(), ()):
                    if target not in seen:
                        seen.add(target)
                        todo.append(target)
            self._held_reach = seen
        return self._held_reach

    def set_step_mode(self, on: bool) -> None:
        self._step_mode = on
        if on:
            self._resume.clear()
        else:
            self._resume.set()  # release a paused loop

    def step(self) -> None:
        """Release one launch cycle while in step mode."""
        self._resume.set()

    async def wait_input(self, node_id: str, prompt: str, schema: dict | None) -> Any:
        """Block a node until provide_input(node_id, value); called from node contexts."""
        iteration = self._iterations.get(node_id)
        fut = asyncio.get_running_loop().create_future()
        self._waiting[node_id] = fut
        self._schemas[node_id] = schema
        self._wait_info[node_id] = (prompt, iteration, time.time())
        try:
            await self._emit("node_waiting_input", {"prompt": prompt, "schema": schema}, node_id, iteration)
            value = await fut
        finally:
            if self._waiting.get(node_id) is fut:
                del self._waiting[node_id]
                del self._schemas[node_id]
                del self._wait_info[node_id]
        await self._emit("node_input_received", {"value": value, **self._answered_by.pop(node_id, {"by": "owner"})},
                         node_id, iteration)
        return value

    async def wait_agent(self, node_id: str, request: dict) -> Any:
        """Block a node until answer_agent(node_id, value). Not a human input: it emits
        agent_step_waiting / agent_step_answered, never node_waiting_input."""
        iteration = self._iterations.get(node_id)
        fut = asyncio.get_running_loop().create_future()
        self._agent_waits[node_id] = (request, fut)
        try:
            await self._emit("agent_step_waiting", {"profile": request["profile"]}, node_id, iteration)
            value = await fut
        finally:
            if self._agent_waits.get(node_id, (None, None))[1] is fut:
                del self._agent_waits[node_id]
        await self._emit("agent_step_answered", {"by": "agent"}, node_id, iteration)
        return value

    def agent_request(self, node_id: str) -> dict:
        """The request node_id's open agent wait carries; KeyError if nothing waits on it."""
        return self._agent_waits[node_id][0]

    def answer_agent(self, node_id: str, value: Any) -> None:
        """KeyError when nothing waits on node_id, or the wait was already answered."""
        _, fut = self._agent_waits[node_id]
        if fut.done():
            raise KeyError(node_id)
        fut.set_result(value)

    def waiting_schema(self, node_id: str) -> dict | None:
        """The schema node_id's open wait asked for; KeyError if nothing is waiting on it."""
        if node_id not in self._waiting:
            raise KeyError(node_id)
        return self._schemas[node_id]

    def waiting_since(self, node_id: str) -> float:
        """When the open wait of node_id began. KeyError when nothing is waiting on it."""
        return self._wait_info[node_id][2]

    def open_waits(self) -> list[dict]:
        """The open wait_input waits (not agent waits, approvals or wakes), oldest first."""
        waits = [
            {"node_id": n, "prompt": prompt, "schema": self._schemas[n], "iteration": iteration, "since": since}
            for n, (prompt, iteration, since) in self._wait_info.items()
            if n in self._waiting and not self._waiting[n].done()
        ]
        return sorted(waits, key=lambda w: w["since"])

    def tool_nodes(self, node_id: str) -> list[Node]:
        """The nodes wired into node_id by tool edges, in edge order."""
        return [self._nodes[src] for src in self._tool_sources.get(node_id, []) if src in self._nodes]

    def tool_parts(
        self, node_id: str
    ) -> tuple[NodeType, Any, list[Port], set[str], dict[str, Any], set[str], int]:
        """What a tool call on node_id needs: its type, config, input ports, its data-wired
        ports, the values those hold now (a port with no value yet is absent), the wired
        ports it waits on (as readiness does: required, not fed only by back-edges), and its
        current iteration."""
        wired = set(self._connected[node_id])
        held = {p: self._values[(node_id, p)] for p in wired if (node_id, p) in self._values}
        return (self._types[node_id], self._configs[node_id], self._in_ports[node_id], wired, held,
                set(self._required[node_id]), self._iterations[node_id])

    def provide_input(
        self, node_id: str, value: Any, by: str = "owner", message_id: int | None = None,
        iteration: int | None = None,
    ) -> None:
        """`by` and `message_id` are recorded on the node_input_received event. A given `iteration`
        must be the open wait's: an answer meant for an earlier wait is refused (KeyError)."""
        fut = self._waiting[node_id]  # KeyError if nothing is waiting on node_id
        if iteration is not None and self._wait_info[node_id][1] != iteration:
            raise KeyError(node_id)
        if fut.done():  # answered, and the node has not woken up yet: this answer would be lost
            raise KeyError(node_id)
        self._answered_by[node_id] = {"by": by, **({"message_id": message_id} if message_id is not None else {})}
        fut.set_result(value)

    async def wait_approval(
        self, node_id: str, approval_id: int, announce: Callable[[], Awaitable[None]] | None = None
    ) -> tuple[bool, str | None]:
        """Block node_id until decide(approval_id, ...); returns (approved, reason). The wait
        is open before `announce` runs, so a decision arriving while it announces is kept."""
        fut = asyncio.get_running_loop().create_future()
        if self._stopped:
            fut.cancel()
        self._approvals[approval_id] = fut
        try:
            if announce is not None and not fut.cancelled():
                await announce()
            return await fut
        finally:
            if self._approvals.get(approval_id) is fut:
                del self._approvals[approval_id]

    def decide(self, approval_id: int, approved: bool, reason: str | None) -> None:
        """KeyError when approval_id is not pending."""
        fut = self._approvals[approval_id]
        if fut.done():
            raise KeyError(approval_id)
        fut.set_result((approved, reason))

    def _answered(self, iteration: int | None) -> int | None:
        """Close the named open wake, or the oldest one; returns the iteration closed (None
        when nothing was open, e.g. a spontaneous emit)."""
        if iteration is None:
            iteration = min(self._open_wakes, default=None)
        if iteration is None:
            return None
        self._open_wakes.discard(iteration)
        return iteration

    async def emit_output(self, port: str, value: Any, iteration: int | None = None) -> None:
        """The operator puts a value on one of its outputs. It answers the wake named by
        `iteration` (the one in the wake message), else the oldest open wake; other open
        wakes stay open, so the run keeps waiting until each is answered."""
        if port not in self._operator_outputs:
            raise KeyError(port)
        if self._final is not None or self._ending:
            raise RuntimeError("run finished")
        op = self._operator
        answered = self._answered(iteration)
        tag = answered if answered is not None else self._iterations[op]
        stored = await self._store(op, tag, {port: value})
        await self._emit("operator_emitted", {"port": port, "value": stored[port]}, op, tag)
        await self._propagate(op, {port: value})
        self._operator_event.set()

    def operator_done(self, iteration: int | None = None) -> None:
        """The operator answers a wake (named, else the oldest) without emitting anything."""
        if self._final is not None or self._ending or self._operator is None:
            return
        op = self._operator
        answered = self._answered(iteration)
        tag = answered if answered is not None else self._iterations[op]
        self._side_emit(self._emit("operator_done", {}, op, tag))
        self._operator_event.set()

    def _side_emit(self, coro: Awaitable[None]) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._side_emits.add(task)
        task.add_done_callback(self._side_emit_done)

    def _side_emit_done(self, task: asyncio.Task) -> None:
        self._side_emits.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("side event failed", exc_info=task.exception())

    # --- run loop ----------------------------------------------------------

    async def run(
        self,
        seed: dict[str, dict[str, Any]] | None = None,
        start_node: str | list[str] | None = None,
        *,
        only_node: bool = False,
        within: set[str] | None = None,
    ) -> RunStatus:
        """Run to completion. With start_node (one id, or several that fire together), seeded
        values are held but not dirty, so only start_node fires first; only_node stops the run
        once it finishes. within: values propagate only to these nodes (a box's inner nodes), so
        the run stops once nothing inside is left to run."""
        starts = [start_node] if isinstance(start_node, str) else list(start_node or [])
        self._only_node = start_node if only_node and isinstance(start_node, str) else None
        self._within = within
        await self._emit("run_started", {}, None, None)
        for nid, ports in (seed or {}).items():
            for port, value in ports.items():
                self._values[(nid, port)] = value
                if not starts:
                    self._dirty[nid].add(port)

        if starts:
            phases = deque([starts])
        else:
            sources = self._sources(self._order)
            phases = deque([[self._goal]] if self._goal else [])
            if sources:
                phases.append(sources)

        try:
            while not self._halted():
                # Cleared before looking at state, so an emit/done/stop after this point
                # leaves it set and the wait below returns at once.
                self._operator_event.clear()
                if self._pending_apply is not None:
                    self._rebuild(phases)
                if (not self._tasks and phases) or self._ready():
                    if self._step_mode:
                        await self._await_step()
                        if self._halted():
                            break
                        if self._pending_apply is not None:
                            continue  # rebuild first, then wait for a real step
                    if not self._tasks and phases:
                        for nid in phases.popleft():
                            await self._launch(nid)
                    for nid in self._ready():
                        if self._halted():
                            break
                        await self._launch(nid)
                    if self._halted():
                        break
                if not self._tasks:
                    if phases:
                        continue
                    if self._draining:  # idle: released services' rounds have drained
                        self._draining.clear()
                        self._held_reach = None
                    if self._open_wakes or self._holds:
                        await self._operator_event.wait()
                        continue
                    break
                await self._wait_tasks()
        finally:
            self._ending = True
            self._release_consumers()
            await self._cancel_all()
            if self._side_emits:
                await asyncio.gather(*self._side_emits, return_exceptions=True)

        status: RunStatus = "stopped" if self._stopped else "failed" if self._failed else "completed"
        self._final = status
        payload: dict = {"status": status}
        if status == "stopped" and self._stop_reason is not None:
            payload["reason"] = self._stop_reason
        await self._emit("run_finished", payload, None, None)
        return status

    async def _wait_tasks(self) -> None:
        """Wait for a task to finish, for the operator to emit (its downstream must not
        wait for unrelated nodes still running), or for an apply (rebuilt while nodes run)."""
        woken = asyncio.ensure_future(self._operator_event.wait())
        try:
            await asyncio.wait({*self._tasks, woken}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            woken.cancel()

    def _halted(self) -> bool:
        return self._stopped or self._failed

    async def _await_step(self) -> None:
        self._paused = True
        try:
            await self._resume.wait()
        finally:
            self._paused = False
        if self._step_mode:
            self._resume.clear()  # consume the step credit

    def _ready(self) -> list[str]:
        return [
            nid
            for nid in self._order
            if nid != self._goal
            and nid != self._operator
            and nid not in self._tool_only
            and nid not in self._running
            and self._dirty[nid] & self._connected[nid]
            and all((nid, p) in self._values for p in self._required[nid])
        ]

    async def _launch(self, nid: str) -> None:
        iteration = self._iterations[nid] + 1
        if iteration > self._max_iter and nid not in self._reach():
            await self._emit(
                "node_failed", {"error": f"max iterations ({self._max_iter}) exceeded"}, nid, iteration
            )
            self._failed = True
            return
        self._iterations[nid] = iteration
        inputs = {p: self._values.get((nid, p)) for p in self._inputs[nid]}
        for port in self._dirty[nid]:
            if (fut := self._consumed.pop((nid, port), None)) is not None and not fut.done():
                fut.set_result(None)
        self._dirty[nid].clear()
        self._running.add(nid)
        # Type and config are bound now: an apply may rebuild before the task runs.
        task = asyncio.create_task(
            self._fire(nid, iteration, inputs, self._types[nid], self._configs[nid])
        )
        self._tasks.add(task)

        def _done(t: asyncio.Task) -> None:
            self._tasks.discard(t)
            self._running.discard(nid)
            self._failing.discard(t)
            if not t.cancelled() and t.exception() is not None:
                self._failed = True  # e.g. emit raised while reporting node_failed
                self._resume.set()

        task.add_done_callback(_done)

    async def _fire(
        self, nid: str, iteration: int, inputs: dict[str, Any], node_type: NodeType, config: Any
    ) -> None:
        async with self._sem:
            try:
                # Events carry store_value'd (possibly blob-ref'd) values; nodes get real ones.
                stored_in = await self._store(nid, iteration, inputs, prefix="in:")
                await self._emit("node_started", {"inputs": stored_in}, nid, iteration)
                if self._gate is not None and (
                    refused := await self._gate(nid, iteration, node_type, config, inputs)
                ) is not None:
                    await self._emit("node_failed", {"error": refused}, nid, iteration)
                    return
                ctx = self._make_ctx(nid, iteration)
                outputs = dict(await node_type.run(ctx, inputs, config) or {})
                stored = await self._store(nid, iteration, outputs)
                # Finish before delivering, so downstream node_started follows it.
                await self._emit("node_finished", {"outputs": stored}, nid, iteration)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - any node error fails the run
                # Halt new launches, but keep this task out of _cancel_all so
                # its own node_failed event is not cancelled mid-emit.
                self._failed = True
                self._resume.set()  # wake a loop paused in step mode
                self._failing.add(asyncio.current_task())
                await self._emit("node_failed", {"error": str(exc)}, nid, iteration)
                return
            if nid != self._only_node and not self._stopped:
                await self._propagate(nid, outputs)

    async def _store(
        self, nid: str, iteration: int, values: dict[str, Any], prefix: str = ""
    ) -> dict[str, Any]:
        if self._store_value is None:
            return dict(values)
        return {
            port: await self._store_value(nid, iteration, prefix + port, value)
            for port, value in values.items()
        }

    async def _propagate(self, nid: str, outputs: dict[str, Any]) -> None:
        for port, value in outputs.items():
            for target, target_port in self._downstream.get((nid, port), []):
                if target not in self._dirty:
                    continue  # removed by an apply
                if self._within is not None and target not in self._within:
                    continue
                if target == self._operator:
                    await self._wake_operator(target_port, value)
                elif target == self._goal:
                    self._goal_values[target_port] = value
                    self._update_goal_result()
                else:
                    self._values[(target, target_port)] = value
                    self._dirty[target].add(target_port)

    async def _wake_operator(self, port: str, value: Any) -> None:
        op = self._operator
        self._values[(op, port)] = value
        self._iterations[op] += 1
        iteration = self._iterations[op]
        self._open_wakes.add(iteration)
        try:
            stored = await self._store(op, iteration, {port: value}, prefix="in:")
            await self._emit("operator_woken", {"port": port, "value": stored[port]}, op, iteration)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - explain the failure, as _fire does for nodes
            self._failed = True
            self._resume.set()
            self._operator_event.set()
            task = asyncio.current_task()
            if task in self._tasks:
                self._failing.add(task)  # keep _cancel_all off this node_failed emit
            await self._emit("node_failed", {"error": f"waking the operator: {exc}"}, op, iteration)

    def _update_goal_result(self) -> None:
        if len(self._connected[self._goal]) == 1:
            self.goal_result = next(iter(self._goal_values.values()))
        else:
            self.goal_result = dict(self._goal_values)

    async def _cancel_all(self) -> None:
        tasks = list(self._tasks)
        for t in tasks:
            if t not in self._failing and not t.cancelling():
                t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
