"""Event-driven dataflow scheduler (spec section 6).

Every input port holds its last received value. A node fires when all of its
required connected inputs hold a value and at least one connected input is
dirty (received a value since the node last fired). Ports fed only by
back-edges are optional until they receive a value, which lets loops re-fire
upstream nodes.
"""

from __future__ import annotations

import asyncio
from collections import deque
from typing import Any, Awaitable, Callable

from app.engine.events import EventType
from app.engine.graph import Workflow, back_edge_ports
from app.nodes.base import RunContext
from app.nodes.registry import Registry
from app.store.runs import RunStatus

Emit = Callable[[EventType, dict, "str | None", "int | None"], Awaitable[None]]
StoreValue = Callable[[str, int, str, Any], Awaitable[Any]]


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
    ) -> None:
        self._make_ctx = make_ctx
        self._emit = emit
        self._max_iter = max_iterations_per_node
        self._store_value = store_value
        self._sem = asyncio.Semaphore(concurrency)

        self._order = [n.id for n in workflow.nodes]
        self._types = {n.id: registry.get(n.type) for n in workflow.nodes}
        self._configs = {n.id: registry.parse_config(n.type, n.config) for n in workflow.nodes}
        self._inputs: dict[str, list[str]] = {}
        required: dict[str, set[str]] = {}
        for n in workflow.nodes:
            ins, _ = self._types[n.id].ports(self._configs[n.id])
            self._inputs[n.id] = [p.name for p in ins]
            required[n.id] = {p.name for p in ins if p.required}
        self._goal = next((n.id for n in workflow.nodes if n.type == "goal"), None)
        # The operator node is never a run-start source (Task 5 makes it engine-driven).
        self._operators = {n.id for n in workflow.nodes if n.type == "operator"}

        data_edges = [e for e in workflow.edges if e.kind == "data"]
        self._downstream: dict[tuple[str, str], list[tuple[str, str]]] = {}
        connected: dict[str, set[str]] = {nid: set() for nid in self._order}
        for e in data_edges:
            self._downstream.setdefault((e.source, e.source_port), []).append((e.target, e.target_port))
            connected[e.target].add(e.target_port)
        back = back_edge_ports(workflow, registry)
        self._connected = connected
        self._required = {
            nid: {p for p in connected[nid] & required[nid] if (nid, p) not in back}
            for nid in self._order
        }

        self._values: dict[tuple[str, str], Any] = {}
        self._dirty: dict[str, set[str]] = {nid: set() for nid in self._order}
        self._iterations: dict[str, int] = {nid: 0 for nid in self._order}
        self._running: set[str] = set()
        self._tasks: set[asyncio.Task] = set()
        self._failing: set[asyncio.Task] = set()
        self._goal_values: dict[str, Any] = {}
        self._failed = False
        self._stopped = False
        self._step_mode = False
        self._paused = False
        self._resume = asyncio.Event()  # step credit; also set by stop/failure to wake
        self._waiting: dict[str, asyncio.Future] = {}
        self._final: RunStatus | None = None
        self.goal_result: Any = None
        self._only_node: str | None = None

    # --- control -----------------------------------------------------------

    @property
    def status(self) -> RunStatus:
        if self._final is not None:
            return self._final
        if self._waiting:
            return "waiting"
        return "paused" if self._paused else "running"

    def stop(self) -> None:
        if self._stopped:
            return  # idempotent: a second cancel would abort run_python's kill path
        self._stopped = True
        for t in self._tasks:
            t.cancel()
        for fut in self._waiting.values():
            fut.cancel()
        self._resume.set()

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
        try:
            await self._emit("node_waiting_input", {"prompt": prompt, "schema": schema}, node_id, iteration)
            value = await fut
        finally:
            if self._waiting.get(node_id) is fut:
                del self._waiting[node_id]
        await self._emit("node_input_received", {"value": value}, node_id, iteration)
        return value

    def provide_input(self, node_id: str, value: Any) -> None:
        fut = self._waiting[node_id]  # KeyError if nothing is waiting on node_id
        if not fut.done():
            fut.set_result(value)

    # --- run loop ----------------------------------------------------------

    async def run(
        self,
        seed: dict[str, dict[str, Any]] | None = None,
        start_node: str | None = None,
        *,
        only_node: bool = False,
    ) -> RunStatus:
        """Run to completion. With start_node, seeded values are held but not dirty, so
        only start_node fires first; only_node stops the run once it finishes."""
        self._only_node = start_node if only_node else None
        await self._emit("run_started", {}, None, None)
        for nid, ports in (seed or {}).items():
            for port, value in ports.items():
                self._values[(nid, port)] = value
                if start_node is None:
                    self._dirty[nid].add(port)

        if start_node is not None:
            phases = deque([[start_node]])
        else:
            sources = [
                nid
                for nid in self._order
                if nid != self._goal and nid not in self._operators and not self._connected[nid]
            ]
            phases = deque([[self._goal]] if self._goal else [])
            if sources:
                phases.append(sources)

        try:
            while not self._halted():
                if (not self._tasks and phases) or self._ready():
                    if self._step_mode:
                        await self._await_step()
                        if self._halted():
                            break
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
                    break
                await asyncio.wait(self._tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            await self._cancel_all()

        status: RunStatus = "stopped" if self._stopped else "failed" if self._failed else "completed"
        self._final = status
        await self._emit("run_finished", {"status": status}, None, None)
        return status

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
            and nid not in self._running
            and self._dirty[nid] & self._connected[nid]
            and all((nid, p) in self._values for p in self._required[nid])
        ]

    async def _launch(self, nid: str) -> None:
        iteration = self._iterations[nid] + 1
        if iteration > self._max_iter:
            await self._emit(
                "node_failed", {"error": f"max iterations ({self._max_iter}) exceeded"}, nid, iteration
            )
            self._failed = True
            return
        self._iterations[nid] = iteration
        inputs = {p: self._values.get((nid, p)) for p in self._inputs[nid]}
        self._dirty[nid].clear()
        self._running.add(nid)
        task = asyncio.create_task(self._fire(nid, iteration, inputs))
        self._tasks.add(task)

        def _done(t: asyncio.Task) -> None:
            self._tasks.discard(t)
            self._running.discard(nid)
            self._failing.discard(t)
            if not t.cancelled() and t.exception() is not None:
                self._failed = True  # e.g. emit raised while reporting node_failed
                self._resume.set()

        task.add_done_callback(_done)

    async def _fire(self, nid: str, iteration: int, inputs: dict[str, Any]) -> None:
        async with self._sem:
            try:
                # Events carry store_value'd (possibly blob-ref'd) values; nodes get real ones.
                stored_in = await self._store(nid, iteration, inputs, prefix="in:")
                await self._emit("node_started", {"inputs": stored_in}, nid, iteration)
                ctx = self._make_ctx(nid, iteration)
                outputs = dict(await self._types[nid].run(ctx, inputs, self._configs[nid]) or {})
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
            if nid != self._only_node:
                self._propagate(nid, outputs)

    async def _store(
        self, nid: str, iteration: int, values: dict[str, Any], prefix: str = ""
    ) -> dict[str, Any]:
        if self._store_value is None:
            return dict(values)
        return {
            port: await self._store_value(nid, iteration, prefix + port, value)
            for port, value in values.items()
        }

    def _propagate(self, nid: str, outputs: dict[str, Any]) -> None:
        for port, value in outputs.items():
            for target, target_port in self._downstream.get((nid, port), []):
                if target == self._goal:
                    self._goal_values[target_port] = value
                    self._update_goal_result()
                else:
                    self._values[(target, target_port)] = value
                    self._dirty[target].add(target_port)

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
