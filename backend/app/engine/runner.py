"""RunManager: drives scheduler runs in the background, persists their events, fans them out."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from app.deployer.folders import read_state, snapshot_dir
from app.engine.boxes import GROUP_TYPE, SEP, InnerGraph, Unpacked, unpack
from app.engine.codegate import CodeGate
from app.engine.events import EventType, RunEvent
from app.engine.graph import Node, Workflow, _is_back_edge, slugify
from app.engine.scheduler import Scheduler
from app.engine.wiring import MIN_FREE_BYTES, StorageWire, refuse_containers_storage, storage_wiring, texts_for_node, wire_mount  # noqa: F401 - MIN_FREE_BYTES: app.api.storage imports it here
from app.nodes.base import network_text, NodeError, NodeType, Port, Quote, StorageMount, ToolRefused, cut_text, tool_error
from app.posting import Poster, make_post_id
from app.nodes.registry import Registry
from app.nolinks import PathChanged, StoragePath, one_lookup
from app.sandbox.paths import managed_storage
from app.operator.escalation import clip, visible
from app.providers.base import ToolSpec, Usage
from app.providers.catalog import Catalog
from app.services.catalog import ServiceCatalog
from app.providers.registry import get_provider
from app.store.runs import RunRecord, RunStore, deref

if TYPE_CHECKING:
    from app.pods.manager import PodManager
    from app.serving.manager import ServiceManager
    from app.store.volumes import VolumeRecord
    from app.config import Settings
    from app.deployer.folders import ServerFolders
    from app.providers.keys import KeySource

log = logging.getLogger(__name__)

CODE_WAITS = "code waits for the owner's approval"
TOOL_EVENT_ERROR_MAX = 2000
MAX_TOOL_DEPTH = 4  # tools calling tools (an LLM node wired as a tool), at most this deep
# JSON Schema for each port type, offered to an LLM as a tool argument's type.
_ARG_SCHEMA = {
    "text": {"type": "string"}, "number": {"type": "number"}, "boolean": {"type": "boolean"},
    "list": {"type": "array"}, "documents": {"type": "array"}, "messages": {"type": "array"},
}


def _arg_schema(free: list[Port], descriptions: dict[str, str], optional: tuple[str, ...] = ()) -> dict:
    props = {
        p.name: {**_ARG_SCHEMA.get(p.type, {}),
                 **({"description": descriptions[p.name]} if descriptions.get(p.name) else {})}
        for p in free
    }
    return {"type": "object", "properties": props, "required": [p.name for p in free if p.required and p.name not in optional]}


SPEND_BAD_QUANTITY = "spend refused: quantity must be a finite number ≥ 0"


def _spend_quantity(quantity: Any) -> float | None:
    """The quantity as a float, or None when it is not a finite, non-bool number 0 or more."""
    if isinstance(quantity, bool) or not isinstance(quantity, (int, float)):
        return None
    try:
        q = float(quantity)
    except OverflowError:
        return None
    return q if math.isfinite(q) and q >= 0 else None


def _usage_acc(live: _LiveRun, node_id: str, iteration: int) -> dict:
    return live.usage.setdefault((node_id, iteration), {"tokens_in": 0, "tokens_out": 0, "cost": 0.0})


def _add_service_line(acc: dict, service: str, quantity: float, cost: float) -> None:
    """Add a service's quantity and cost to a node's usage: its line under `services` and its total."""
    acc["cost"] += cost
    entry = acc.setdefault("services", {}).setdefault(service, {"quantity": 0, "cost": 0.0})
    entry["quantity"] += quantity
    entry["cost"] += cost


async def _record_service(
    manager: RunManager, live: _LiveRun, node_id: str, iteration: int, service: str, quantity: float,
    cost: float,
) -> None:
    """Store a service line's cost on the run and tell subscribers, as a usage event."""
    await manager.run_store.add_usage(live.run_id, 0, 0, cost)
    payload = {"tokens_in": 0, "tokens_out": 0, "model": None, "service": service,
               "quantity": quantity, "cost": cost}
    await manager._emit(live, "usage", payload, node_id, iteration)


def _boxes(unpacked: Unpacked) -> dict[str, dict]:
    """What a run keeps of its unpacked boxes, for RunRecord.boxes."""
    return {box: {"inputs": {k: [list(t) for t in v] for k, v in unpacked.inputs[box].items()},
                  "outputs": {k: list(v) for k, v in unpacked.outputs.get(box, {}).items()}}
            for box in unpacked.inputs}


def _types_in(nodes: list[Node]) -> set[str]:
    """The types of these nodes and, through group configs, of the nodes inside them."""
    out: set[str] = set()
    for n in nodes:
        out.add(n.type)
        if n.type == GROUP_TYPE:
            try:
                out |= _types_in(InnerGraph.model_validate(n.config).nodes)
            except ValueError:  # a config that does not parse never ran
                pass
    return out


def _inner_ids(wf: Workflow, box: str) -> set[str]:
    """The unpacked ids of a box's inner nodes, nested boxes' included."""
    return {n.id for n in wf.nodes if n.id.startswith(box + SEP)}


def _entry_nodes(wf: Workflow, inner: set[str]) -> list[str]:
    """A box's entry nodes: the inner nodes no other inner node feeds (those its inputs feed, and
    its inner sources), less those only offered as tools."""
    nodes = {n.id: n for n in wf.nodes}
    fed = {e.target for e in wf.edges if e.kind == "data" and e.source in inner
           and not _is_back_edge(e, nodes)}
    feeds_data = {e.source for e in wf.edges if e.kind == "data"}
    tool_only = {e.source for e in wf.edges if e.kind == "tool"} - feeds_data
    return [n.id for n in wf.nodes if n.id in inner and n.id not in fed and n.id not in tool_only]


class RunNotLive(Exception):
    """The run is unknown or already finished."""


class _Overlay(Registry):
    """The registry with a run's own types on top: one run sees them, nothing else does."""

    def __init__(self, base: Registry, types: dict[str, NodeType]) -> None:
        super().__init__()
        self._base = base
        self._types = dict(types)

    def get(self, name: str) -> NodeType:
        return self._types[name] if name in self._types else self._base.get(name)

    def all(self) -> list[NodeType]:
        return [*self._base.all(), *self._types.values()]


class _LiveRun:
    def __init__(self, run_id: str, workflow: Workflow, goal: dict | None, registry: Registry) -> None:
        self.run_id = run_id
        self.registry = registry  # the app's, or an overlay of it with this run's own types
        self.slug = workflow.slug
        self.workflow = workflow  # the graph it runs, boxes unpacked, for node titles in pages
        self.packed = workflow  # the graph as saved, boxes and all
        self.goal = goal
        self.scheduler: Scheduler  # set right after construction
        self.stopped = False
        self.step_mode = False
        self.pending: set[asyncio.Task] = set()  # usage writes scheduled from sync ctx.usage
        self.io: dict[tuple[str, int], dict] = {}  # node_started inputs/time per (node, iteration)
        self.usage: dict[tuple[str, int], dict] = {}
        self.cost = 0.0  # what the run has cost so far, kept as each usage or spend is reported
        self.stop_reason: str | None = None  # from run_finished, stored with the final status
        self.node_state: dict[str, dict] = {}  # per node, for the length of the run
        self.decided_via: dict[int, str] = {}  # approval id -> who decided it, until write_gate reads it


class NodeContext:
    """The real RunContext handed to node types."""

    def __init__(
        self, manager: RunManager, live: _LiveRun, node_id: str, iteration: int,
        chain: tuple[str, ...] = (),
    ) -> None:
        self._m = manager
        self._live = live
        self._chain = chain  # the nodes whose tool calls led here, outermost first
        self.run_id = live.run_id
        self.node_id = node_id
        self.iteration = iteration
        self.goal = live.goal

    def _spawn(self, coro) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._live.pending.add(task)
        task.add_done_callback(self._done)

    def _done(self, task: asyncio.Task) -> None:
        # The only place a task leaves pending, and where its failure is logged exactly once.
        self._live.pending.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("run %s: context event failed", self.run_id, exc_info=task.exception())

    def _emit(self, type_: EventType, payload: dict) -> None:
        self._spawn(self._m._emit(self._live, type_, payload, self.node_id, self.iteration))

    def log(self, msg: str, level: str = "info") -> None:
        self._emit("log", {"level": level, "message": msg})

    def chunk(self, text: str) -> None:
        self._emit("node_chunk", {"text": text})

    def reset_chunks(self) -> None:
        self._emit("node_chunk", {"text": "", "reset": True})

    @property
    def catalog(self) -> Catalog:
        return self._m.catalog

    def usage(self, usage: Usage, model: str, provider: str) -> None:
        cost = self._m.catalog.cost(provider, model, usage)
        tokens_in = usage.input_tokens + usage.cache_write_tokens + usage.cache_read_tokens
        tokens_out = usage.output_tokens
        acc = self._usage_acc()
        acc["tokens_in"] += tokens_in
        acc["tokens_out"] += tokens_out
        acc["cost"] += cost
        self._m.add_cost(self._live, cost)
        self._spawn(self._record_usage(tokens_in, tokens_out, model, cost))

    async def _record_usage(self, tokens_in: int, tokens_out: int, model: str, cost: float) -> None:
        await self._m.run_store.add_usage(self.run_id, tokens_in, tokens_out, cost)
        payload = {"tokens_in": tokens_in, "tokens_out": tokens_out, "model": model, "cost": cost}
        await self._m._emit(self._live, "usage", payload, self.node_id, self.iteration)

    async def post_webhook(self, destination: str, body: Any) -> dict:
        if self._m.poster is None:
            raise NodeError("webhook posts are not set up here")
        post_id = make_post_id(self.run_id, self.node_id, self.iteration or 0)
        return await self._m.poster.post(destination, body, post_id)

    def warn(self, message: str) -> None:
        warnings = self._usage_acc().setdefault("warnings", [])
        if message in warnings:
            return  # kept and logged once per node run
        warnings.append(message)
        self.log(message, "warn")

    def spend(self, service: str, quantity: float) -> None:
        quantity = _spend_quantity(quantity)
        if quantity is None:
            self.warn(SPEND_BAD_QUANTITY)
            return
        cost = self._m.services.cost(service, quantity)
        acc = self._usage_acc()
        entry = acc.get("services", {}).get(service, {"quantity": 0, "cost": 0.0})
        # A huge finite quantity can still price, or add up, to infinity: refuse it, record nothing.
        if not all(math.isfinite(v) for v in (cost, acc["cost"] + cost, entry["quantity"] + quantity,
                                              entry["cost"] + cost)):
            self.warn(SPEND_BAD_QUANTITY)
            return
        _add_service_line(acc, service, quantity, cost)
        self._m.add_cost(self._live, cost)
        info = self._m.services.find(service)
        if info is None or not info.priced:
            self.warn(f"{service}: no price; counted as $0")
        self._spawn(self._record_spend(service, quantity, cost))

    def _usage_acc(self) -> dict:
        return _usage_acc(self._live, self.node_id, self.iteration)

    async def _record_spend(self, service: str, quantity: float, cost: float) -> None:
        await _record_service(self._m, self._live, self.node_id, self.iteration, service, quantity, cost)

    async def provider(self, name: str) -> Any:
        return get_provider(name, self._m.catalog, self._m.keys)

    async def wait_input(self, prompt: str, schema: dict | None) -> Any:
        return await self._live.scheduler.wait_input(self.node_id, prompt, schema)

    async def wait_agent(self, request: dict) -> Any:
        return await self._live.scheduler.wait_agent(self.node_id, request)

    def cancelled(self) -> bool:
        return self._live.stopped

    def hold(self) -> bool:
        return self._live.scheduler.hold(self.node_id)

    @property
    def slug(self) -> str:
        return self._live.slug

    def node_title(self, node_id: str) -> str:
        """The title of a node of the live workflow, or its id when it has none (or has left)."""
        node = next((n for n in self._live.workflow.nodes if n.id == node_id), None)
        return (node.title if node is not None else "") or node_id

    def storage_now(self, node_id: str) -> tuple[str, float] | None:
        """(title, cap_gb) of a Storage node as the live workflow holds it now; None when it is gone or unreadable."""
        node = next((n for n in self._live.workflow.nodes if n.id == node_id), None)
        if node is None:
            return None
        try:
            cap = float(self._live.registry.parse_config(node.type, node.config).cap_gb)
        except Exception:  # noqa: BLE001 - the caller keeps what it had
            return None
        return (node.title or node_id, cap)

    @property
    def pods(self) -> PodManager | None:
        """Starts and stops RunPod pods for nodes; None when TeamAI has no PodManager."""
        return self._m.pods

    @property
    def services(self) -> ServiceManager | None:
        """Owns the long-running services nodes start; None when TeamAI has no ServiceManager."""
        return self._m.service_manager

    async def memory_get(self, key: str) -> Any:
        return await self._m.run_store.memory_get(self._live.slug, key)

    async def memory_set(self, key: str, value: Any) -> None:
        await self._m.run_store.memory_set(self._live.slug, key, value)

    def stop_run(self, reason: str) -> None:
        self._live.stopped = True
        self._live.scheduler.stop(reason)

    def run_state(self) -> dict:
        return self._live.node_state.setdefault(self.node_id, {})

    async def event(self, type_: EventType, payload: dict) -> None:
        await self._m._emit_flushed(self._live, type_, payload, self.node_id, self.iteration)

    # --- storage: Storage folders wired into this node's storage ports --------

    @property
    def volumes(self) -> VolumeRecord | None:
        """Which Podman volume holds which (slug, Storage node)'s data; None when TeamAI has no record."""
        return self._m.volumes

    def managed_folder(self, storage_id: str) -> StoragePath | None:
        """Where this workflow's managed Storage node keeps its files; None when storage is not configured."""
        settings = self._m.settings
        return None if settings is None else managed_storage(settings, self._live.slug, storage_id)

    def approved(self, texts: list[str]) -> bool:
        gate = self._m.code_gate
        return gate is not None and all(gate.is_approved(t) for t in texts)

    def storage_mounts(self, node_type: NodeType, config) -> list[StorageMount]:
        """Resolved from the live workflow at this moment, with the config that runs: its
        texts (code and wires) are checked again, since the workflow may have been replaced
        or a folder turned into a symlink since the gate. Mounts the real path."""
        wires = self.storage_wires(node_type, config)
        if not wires:
            return []
        settings = self._m.settings
        if settings is None:
            raise NodeError("storage is not configured")
        record = self._m.volumes
        for w in wires:  # before wire_mount makes an empty managed folder in the container's place
            refuse_containers_storage(w, record, self._live.slug)
        mounts = [wire_mount(w, settings, self._live.slug) for w in wires]
        for w in wires:
            if w.kind == "server" and settings.package_folders is None:
                warning = read_state(snapshot_dir(settings, w.server, w.folder)).get("warning")
                if isinstance(warning, str) and warning:
                    self.warn(warning)  # kept once per node run
        return mounts

    def storage_wires(self, node_type: NodeType, config) -> list[StorageWire]:
        """The Storage wires into this node's storage ports, from the live workflow with the config
        that runs, after the approval and wiring checks storage_mounts makes, without mounting
        anything. NodeError when one may not be used."""
        with one_lookup():  # the folders of the wires are the very ones that are checked
            return self._storage_wires(node_type, config)

    def _storage_wires(self, node_type: NodeType, config) -> list[StorageWire]:
        m, live = self._m, self._live
        wf = live.workflow
        node = next((n for n in wf.nodes if n.id == self.node_id), None)
        if node is None:
            return []  # no node, no edges: nothing is wired
        try:
            if live.registry.get(node.type) is not node_type:
                raise NodeError(CODE_WAITS)  # the node changed type: what runs is not what is wired
            running = node.model_copy(update={"config": config.model_dump(mode="json")})
            wf = wf.model_copy(update={"nodes": [running if n.id == node.id else n for n in wf.nodes]})
            inputs, _ = live.registry.ports_for(node.type, running.config)
            declared = sorted(p.name for p in inputs if p.type == "storage")
            if not declared:
                return []
            wires = storage_wiring(wf, node.id, live.registry)
            texts = texts_for_node(wf, running, live.registry, wires)
            # The wired Storage nodes' own texts too: an apply may raise a cap while this node
            # runs again without the Storage node running (and passing the gate) again.
            by_id = {n.id: n for n in wf.nodes}
            own = {sid: live.registry.get(by_id[sid].type).code_texts(
                       live.registry.parse_config(by_id[sid].type, by_id[sid].config))
                   for sid in sorted({w.storage_id for w in wires})}
        except NodeError:
            raise
        except PathChanged as exc:
            raise NodeError(f"storage: {exc}") from None
        except Exception:  # noqa: BLE001 - fails closed, as the gate does
            raise NodeError(CODE_WAITS) from None
        if m.code_gate is None or not all(m.code_gate.is_approved(t) for t in texts):
            raise NodeError(CODE_WAITS)
        for sid, storage_texts in own.items():
            if not all(m.code_gate.is_approved(t) for t in storage_texts):
                # Its own proposal approves it (node_id = the Storage node), not this node's.
                raise NodeError(f"{CODE_WAITS}: Storage node {sid} changed; propose it")
        # A storage port whose wire was dropped (say its Storage config cannot be read) never
        # runs with the raw value in its place.
        for port in declared:
            if port not in {w.port for w in wires}:
                raise NodeError(f"storage {port}: not mounted")
        ports = [w.port for w in wires]
        for w in wires:
            if ports.count(w.port) > 1:
                raise NodeError(f"storage {w.port}: more than one Storage node is wired into it")
        return wires

    # --- tools: nodes wired into this one by tool edges ----------------------

    def _tool_names(self) -> list[tuple[str, str]]:
        """(tool name, node id) per tool edge into this node: the slug of the node's title,
        else its id, numbered -2, -3... when names repeat."""
        named: list[tuple[str, str]] = []
        taken: set[str] = set()
        for node in self._live.scheduler.tool_nodes(self.node_id):
            base = slugify(node.title)[:60] or slugify(node.id)[:60] or "tool"
            name, n = base, 1
            while name in taken:
                n += 1
                name = f"{base}-{n}"
            taken.add(name)
            named.append((name, node.id))
        return named

    def tools(self) -> list[ToolSpec]:
        specs = []
        for name, nid in self._tool_names():
            node_type, _, ports, wired, _, _, _ = self._live.scheduler.tool_parts(nid)
            free = [p for p in ports if p.name not in wired]
            said = node_type.input_descriptions()
            lines = [f"- {p.name}: {said[p.name]}" for p in free if said.get(p.name)]
            description = node_type.description + ("\n\nInputs:\n" + "\n".join(lines) if lines else "")
            specs.append(ToolSpec(name=name, description=description, input_schema=_arg_schema(free, said, node_type.tool_optional)))
        return specs

    async def call_tool(self, name: str, arguments: dict) -> dict:
        """Run a wired tool node out of band: through the code gate and the write gate, with
        no node events of its own, no outputs on its edges and no new iteration."""
        live, store = self._live, self._m.run_store
        nid = dict(self._tool_names()).get(name)
        base = {"tool": name, "node_id": nid}
        if nid is None:  # no node to name the ports: no arguments are kept
            raise await self._tool_failed(base, {}, NodeError(f"unknown tool {name}"))
        node_type, config, ports, wired, held, needed, iteration = live.scheduler.tool_parts(nid)
        base["iteration"] = iteration  # the tool node's, for its last run
        names = [p.name for p in ports]
        # Only input ports reach the node, and wired values win over the model's.
        inputs = {p: arguments.get(p) for p in names} | held
        args = {k: await store.put_blob(live.run_id, nid, iteration, f"tool_in:{k}", arguments[k])
                for k in names if k in arguments and k not in wired}
        chain = (*self._chain, self.node_id)
        if nid in chain:
            raise await self._tool_failed(base, args, ToolRefused(f"{name} is already running in this call"))
        if len(chain) > MAX_TOOL_DEPTH:
            raise await self._tool_failed(base, args, ToolRefused(f"tool calls nest deeper than {MAX_TOOL_DEPTH}"))
        if missing := sorted(needed - held.keys()):  # a step would not fire without them either
            raise await self._tool_failed(base, args, ToolRefused(f"input {missing[0]} has no value yet"))
        await self.event("tool_called", {**base, "arguments": args})
        try:
            await self._m._tool_gate(live, nid, iteration, node_type, config, inputs, called_by=self.node_id)
            try:
                outputs = dict(await node_type.run(
                    NodeContext(self._m, live, nid, iteration, chain), inputs, config) or {})
            except NodeError:
                raise
            except Exception as exc:  # noqa: BLE001 - a broken tool is the LLM's error to see
                raise NodeError(str(exc)) from exc
        except (ToolRefused, NodeError) as exc:
            await self._tool_result(base, {"error": tool_error(exc)})
            raise
        if node_type.library() is not None:  # last-ran, as a step run records it
            await store.library_ran(node_type.name, time.time())
        stored = {k: await store.put_blob(live.run_id, nid, iteration, f"tool:{k}", v)
                  for k, v in outputs.items()}
        await self._tool_result(base, {"outputs": stored})
        return outputs

    async def _tool_failed(self, base: dict, args: dict, exc: Exception) -> Exception:
        """Record a call that never reached the tool node; returns exc for the caller to raise."""
        await self.event("tool_called", {**base, "arguments": args})
        await self._tool_result(base, {"error": tool_error(exc)})
        return exc

    async def _tool_result(self, base: dict, result: dict) -> None:
        if "error" in result:  # a traceback can be long: the event keeps its start
            result = {"error": cut_text(result["error"], TOOL_EVENT_ERROR_MAX)}
        await self.event("tool_result", {**base, **result})


Hook = Callable[[_LiveRun, RunEvent], Awaitable[None]]


class RunManager:
    SHUTDOWN_REASON = "TeamAI shut down"  # why shutdown() stops the live runs

    def __init__(
        self, registry: Registry, run_store: RunStore, catalog: Catalog, keys: KeySource,
        services: ServiceCatalog | None = None,
    ) -> None:
        self.registry = registry
        self.run_store = run_store
        self.catalog = catalog
        self.keys = keys
        self.services = services or ServiceCatalog(Path(os.devnull) / "none", Path(os.devnull) / "none")
        self.code_gate: CodeGate | None = None
        self.settings: Settings | None = None  # set by the app; Storage needs it to mount folders
        self.escalations: Any = None  # EscalationService: pages the owner for write approvals
        self.pods: PodManager | None = None  # starts and stops RunPod pods for nodes; set by the app
        # Owns service nodes' services; set by the app. (`services` is the service price catalog.)
        self.service_manager: ServiceManager | None = None
        self.volumes: VolumeRecord | None = None  # which Podman volume is whose; set by the app
        self.poster: Poster | None = None  # sends Webhook posts; set by the app (a package sets an outbox)
        self.server_folders: ServerFolders | None = None  # snapshots of server folders; set by the app
        self._live: dict[str, _LiveRun] = {}
        self._subs: dict[str, set[asyncio.Queue]] = {}
        self._drivers: set[asyncio.Task] = set()
        # Awaited from _emit for these event types; a failing hook is logged, never raised.
        self.on_operator_woken: Hook | None = None
        self.on_operator_answered: Hook | None = None  # operator_emitted and operator_done
        self.on_run_finished: Hook | None = None
        self.on_guard_tripped: Hook | None = None
        self.on_waiting_input: Hook | None = None
        self.on_node_failed: Hook | None = None
        self.on_agent_step_waiting: Hook | None = None
        # Called, synchronously, each time a live run's cost grows; a failing one is logged.
        self.on_cost: Callable[[_LiveRun], None] | None = None

    # Every run of a node passes the code gate and, for a write, the owner's decision,
    # however it is reached: as a step (_gate) or called as a tool (_tool_gate).

    def _code_approved(self, live: _LiveRun, nid, node_type, config) -> bool:
        """The texts of what runs: the type and config bound at launch (an apply may have
        replaced the live workflow since), with the live workflow's wires."""
        wf = live.workflow
        node = next((n for n in wf.nodes if n.id == nid), None)
        if node is None:  # fails closed: a node outside the live workflow has no wires to check
            return False
        try:
            if live.registry.get(node.type) is not node_type:
                return False  # fails closed: the node changed type, what runs is not what is wired
            running = node.model_copy(update={"config": config.model_dump(mode="json")})
            wf = wf.model_copy(update={"nodes": [running if n.id == nid else n for n in wf.nodes]})
            texts = texts_for_node(wf, running, live.registry)
        except Exception:  # noqa: BLE001 - fails closed: texts that cannot be built are not approved
            return False
        if texts and self.code_gate is None:  # fails closed: no gate approves nothing
            return False
        return all(self.code_gate.is_approved(t) for t in texts)

    async def _write_decision(self, live: _LiveRun, nid, iteration, node_type, config, inputs,
                              called_by: str | None = None):
        if node_type.effect(config) != "write":
            return True, None
        quote = await node_type.quote(NodeContext(self, live, nid, iteration), inputs, config)
        return await self.write_gate(
            live, nid, iteration, inputs, called_by=called_by, config=config.model_dump(mode="json"),
            network=node_type.network(config),  # what runs: an apply may have changed the live node
            quote=quote, summary=node_type.approval_summary(config),
        )

    async def _gate(self, live: _LiveRun, nid, iteration, node_type, config, inputs) -> str | None:
        """None: the node runs. A reason: the write was rejected; the node fails with it."""
        if not self._code_approved(live, nid, node_type, config):
            raise NodeError(CODE_WAITS)
        approved, reason = await self._write_decision(live, nid, iteration, node_type, config, inputs)
        if not approved:  # a rejected step stops the run, as a tripped Guard does
            why = f"write rejected: {reason or 'by the owner'}"
            live.stopped = True
            live.scheduler.stop(why)
            return why
        return None

    async def _tool_gate(
        self, live: _LiveRun, nid, iteration, node_type, config, inputs, *, called_by: str
    ) -> None:
        """Raises ToolRefused: the reason goes back to the LLM and the run goes on."""
        if not self._code_approved(live, nid, node_type, config):
            raise ToolRefused(CODE_WAITS)
        try:
            approved, reason = await self._write_decision(
                live, nid, iteration, node_type, config, inputs, called_by
            )
        except NodeError as exc:  # a quote that refuses: the LLM reads why
            raise ToolRefused(str(exc)) from exc
        if not approved:
            raise ToolRefused(reason or "rejected by the owner")

    def _network_text(self, live: _LiveRun, node_id: str) -> str:
        node = next((n for n in live.workflow.nodes if n.id == node_id), None)
        try:
            node_type = live.registry.get(node.type)
            return network_text(*node_type.network(live.registry.parse_config(node.type, node.config)))
        except Exception:  # noqa: BLE001 - a node that does not parse has nothing to say
            return ""

    async def write_gate(
        self, live: _LiveRun, node_id: str, iteration: int | None, inputs: dict,
        *, called_by: str | None = None, config: dict | None = None,
        network: tuple[bool, bool] | None = None, quote: Quote | None = None, summary: str = "",
    ) -> tuple[bool, str | None]:
        """Ask the owner, on the canvas and the bot, whether node_id may write with these
        inputs and its saved config (where it writes to: a recipient, a repo); returns
        (approved, reason) once decided. called_by: the LLM node calling it as a tool. summary: what
        matters most about the node (its image, its exposed ports), shown ahead of the truncated config."""
        config = config or {}
        aid = await self.run_store.write_approval_add(live.run_id, live.slug, node_id, iteration, inputs)

        def title(nid: str) -> str:
            node = next((n for n in live.workflow.nodes if n.id == nid), None)
            return clip(" ".join(visible((node.title if node is not None else "") or nid).split()), 80)

        caller = f" (called by {title(called_by)} as a tool)" if called_by is not None else ""
        net = network_text(*network) if network is not None else self._network_text(live, node_id)
        summary = clip(" ".join(visible(summary).split()), 600)
        price = ""
        if quote is not None:
            price = f"Price: ${quote.cost_usd:.2f} (estimate). " + "".join(
                f"{clip(' '.join(visible(line).split()), 200)}. " for line in quote.lines)
        text = (f"{clip(' '.join(visible(live.workflow.name).split()), 80)}: {title(node_id)} wants to run{caller}. "
                f"{price}"
                f"{net + '. ' if net else ''}"
                f"{summary + '. ' if summary else ''}"
                f"Inputs: {json.dumps(inputs, default=str)[:600]}. "
                f"Config: {json.dumps(config, default=str)[:600]}")

        async def announce() -> None:
            stored = {
                port: await self.run_store.put_blob(live.run_id, node_id, iteration or 0, f"write:{port}", v)
                for port, v in inputs.items()
            }
            payload = {"approval_id": aid, "inputs": stored, "config": config}
            if summary:
                payload["summary"] = summary  # what the page leads with, for the canvas dialog too
            if quote is not None:
                payload["quote"] = {"cost_usd": quote.cost_usd, "lines": list(quote.lines)}
            await self._emit_flushed(live, "write_approval_requested", payload, node_id, iteration)
            if self.escalations is not None:
                await self.escalations.open(live.slug, text, live.run_id, kind="write", ref=aid)

        try:
            approved, reason = await live.scheduler.wait_approval(node_id, aid, announce)
        except asyncio.CancelledError:  # the run stopped: nobody needs paging for it any more
            await self.run_store.write_approval_cancel(aid, "stopped")
            if self.escalations is not None:
                await self.escalations.close_ref("write", aid, "stopped")
            raise
        via = live.decided_via.pop(aid, "owner")
        await self.run_store.write_approval_decide(aid, approved, reason, via)
        await self._emit_flushed(
            live, "write_approval_decided",
            {"approval_id": aid, "approved": approved, "reason": reason, "via": via}, node_id, iteration,
        )
        if self.escalations is not None:
            await self.escalations.close_ref("write", aid, via)
        return approved, reason

    # --- lifecycle ---------------------------------------------------------

    async def start(
        self,
        workflow: Workflow,
        *,
        step: bool = False,
        from_node: str | None = None,
        continue_downstream: bool = True,
        parent_run_id: str | None = None,
        inputs: dict[str, dict] | None = None,
        types: dict[str, NodeType] | None = None,
        kind: str = "run",
    ) -> RunRecord:
        """Raises ValueError when from_node has no recorded inputs in parent_run_id, or when a box
        cannot be unpacked. inputs: {node id: {port: value}} for one node, which then runs on those
        values alone and nothing after it (a node test). types: node types this run alone sees,
        over the registry's. The run's graph is the workflow with its boxes unpacked: a box named
        by from_node or inputs stands for its entry nodes, and inputs keyed by a box feed the
        inner nodes its inputs lead to."""
        registry = _Overlay(self.registry, types) if types else self.registry
        if inputs is not None and (from_node is not None or len(inputs) != 1):
            raise ValueError("inputs seed exactly one node, and not with from_node")
        seeded = next(iter(inputs or {}), None)
        # A box's inputs seeded here count as wired: the run feeds them itself.
        unpacked = unpack(workflow, registry, wired={(seeded, port) for port in (inputs or {}).get(seeded, {})})
        packed, workflow = workflow, unpacked.workflow
        await self._ensure_server_folders(workflow, registry)
        goal = self._goal(workflow)
        seed = None
        start: str | list[str] | None = from_node
        within = None
        only_node = from_node is not None and not continue_downstream
        if inputs is not None:
            start, only_node = seeded, True
            if seeded in unpacked.inputs:
                seed = {}
                for port, value in inputs[seeded].items():
                    if port not in unpacked.inputs[seeded]:
                        raise ValueError(f"box {seeded} has no input {port}")
                    for nid, target_port in unpacked.inputs[seeded][port]:
                        seed.setdefault(nid, {})[target_port] = value
            else:
                seed = {seeded: dict(inputs[seeded])}
        elif from_node is not None:
            seed = await self._seed(workflow, from_node, parent_run_id, goal, unpacked)
        if start is not None and start in unpacked.inputs:
            inner = _inner_ids(workflow, start)
            if not (entry := _entry_nodes(workflow, inner)):
                raise ValueError(f"box {start} has nothing to run")
            start, within = entry, inner if only_node else None
        record = await self.run_store.create_run(workflow, parent_run_id, kind=kind, boxes=_boxes(unpacked))
        snapshot = Workflow.model_validate(record.workflow_snapshot)
        live = _LiveRun(record.id, snapshot, goal, registry)
        live.packed = packed
        live.scheduler = Scheduler(
            snapshot,
            registry,
            lambda node_id, iteration: NodeContext(self, live, node_id, iteration),
            lambda t, p, n, i: self._emit_flushed(live, t, p, n, i),
            concurrency=snapshot.settings.concurrency,
            max_iterations_per_node=snapshot.settings.max_iterations_per_node,
            store_value=lambda n, i, port, v: self.run_store.put_blob(live.run_id, n, i, port, v),
            gate=lambda *a: self._gate(live, *a),
        )
        if step:
            live.step_mode = True
            live.scheduler.set_step_mode(True)
            live.scheduler.step()  # "Step" means: run until the next node finishes
        self._live[record.id] = live
        task = asyncio.create_task(
            self._drive(live, seed, start, only_node=only_node, within=within)
        )
        self._drivers.add(task)
        task.add_done_callback(self._drivers.discard)
        return record

    async def _ensure_server_folders(self, workflow: Workflow, registry: Registry) -> None:
        """Each server folder an approved Storage node names brought up to date, once per
        (server, folder), with the largest cap among its approved nodes. A Storage the owner has
        not approved is never fetched (its mount is refused by the gate anyway). What could not be
        is in its state; wire_mount says."""
        if self.server_folders is None:
            return
        caps: dict[tuple[str, str], int] = {}
        for n in workflow.nodes:
            if n.type != "storage":
                continue
            try:
                cfg = registry.parse_config("storage", n.config)
                texts = registry.get(n.type).code_texts(cfg)
            except Exception:  # noqa: BLE001 - a bad config fails at the node, as before
                continue
            if self.code_gate is None or not all(self.code_gate.is_approved(t) for t in texts):
                continue  # fails closed: nothing is copied before the owner approves it
            if cfg.kind == "server":
                key = (cfg.server, cfg.folder)
                caps[key] = max(caps.get(key, 0), int(cfg.cap_gb * 1024 ** 3))
        for (server, folder), cap in caps.items():
            try:
                await self.server_folders.ensure(server, folder, cap)
            except Exception:  # noqa: BLE001 - the run starts; the node that mounts it fails with its state
                log.exception("server folder %s/%s could not be brought up to date", server, folder)

    # --- cost --------------------------------------------------------------

    def add_cost(self, live: _LiveRun, cost: float) -> None:
        """Add to the live run's cost, then tell on_cost. Never awaits."""
        live.cost += cost
        if self.on_cost is not None:
            try:
                self.on_cost(live)
            except Exception:  # noqa: BLE001 - a hook must not break the node reporting its cost
                log.exception("run %s: on_cost hook failed", live.run_id)

    async def add_node_cost(
        self, run_id: str, node_id: str, iteration: int, service: str, quantity: float, cost: float,
    ) -> bool:
        """Add a service line to a live run's node, as a spend does: the node's usage, the run's
        cost and a usage event. False, and nothing recorded, when the run is not live."""
        live = self._live.get(run_id)
        if live is None:
            return False
        _add_service_line(_usage_acc(live, node_id, iteration), service, quantity, cost)
        self.add_cost(live, cost)
        # Tracked in pending like a node's own spend, so the run's end waits for it to be stored.
        task = asyncio.get_running_loop().create_task(
            _record_service(self, live, node_id, iteration, service, quantity, cost))
        live.pending.add(task)
        task.add_done_callback(live.pending.discard)
        await asyncio.shield(task)  # a cancelled caller leaves the write to finish
        return True

    def node_running(self, run_id: str, node_id: str, iteration: int) -> bool:
        """The node has started in the live run and not finished: its step is not stored yet."""
        live = self._live.get(run_id)
        return live is not None and (node_id, iteration) in live.io

    def add_live_cost(self, run_id: str, cost: float) -> bool:
        """Follow, in the live run's total, a cost the caller already stored (e.g. through adjust_cost).
        False when the run is not live."""
        live = self._live.get(run_id)
        if live is None:
            return False
        self.add_cost(live, cost)
        return True

    async def shutdown(self) -> None:
        """Stop every live run and wait for its driver to persist the final status."""
        for run_id in list(self._live):
            await self.stop(run_id, self.SHUTDOWN_REASON)
        if self._drivers:
            await asyncio.gather(*self._drivers, return_exceptions=True)

    async def _drive(self, live: _LiveRun, seed, start_node, *, only_node: bool,
                     within: set[str] | None = None) -> None:
        status = "failed"
        try:
            status = await live.scheduler.run(seed, start_node, only_node=only_node, within=within)
        except Exception as exc:  # noqa: BLE001 - a broken run must still be finalized
            log.exception("run %s crashed", live.run_id)
            try:  # give WS clients and history a terminal event
                await self._emit_flushed(
                    live, "run_finished", {"status": "failed", "error": str(exc)}, None, None
                )
            except Exception:  # noqa: BLE001
                log.exception("run %s: could not record run_finished", live.run_id)
        finally:
            await self._flush(live)
            await self._record_cancelled(live)
            try:
                await self.run_store.set_status(live.run_id, status, goal_result=live.scheduler.goal_result,
                                                stop_reason=live.stop_reason)
            except Exception:  # noqa: BLE001
                log.exception("run %s: could not persist final status %s", live.run_id, status)
            finally:
                self._live.pop(live.run_id, None)
                for q in self._subs.get(live.run_id, ()):
                    q.put_nowait(None)

    async def _record_cancelled(self, live: _LiveRun) -> None:
        """A node still open at the run's end was cancelled: store its step with what it cost."""
        now = time.time()
        for (node_id, iteration), io in list(live.io.items()):
            live.io.pop((node_id, iteration), None)
            try:
                await self.run_store.record_node_io(
                    live.run_id, node_id, iteration, io.get("inputs", {}), None, "cancelled", None,
                    io.get("started_at"), now, live.usage.get((node_id, iteration)),
                )
            except Exception:  # noqa: BLE001 - the run must still be finalized
                log.exception("run %s: could not record cancelled node %s", live.run_id, node_id)

    async def _flush(self, live: _LiveRun) -> None:
        """Wait until every ctx task (chunks, logs, usage) scheduled so far is done.

        Never removes tasks from pending (a concurrent flusher would then skip them), and
        gathers only not-done tasks so each pass yields; tasks added meanwhile are caught by
        the next pass. Failures are logged by the tasks' done-callback.
        """
        while todo := [t for t in live.pending if not t.done()]:
            await asyncio.gather(*todo, return_exceptions=True)

    def _goal(self, workflow: Workflow) -> dict | None:
        node = next((n for n in workflow.nodes if n.type == "goal"), None)
        if node is None or not node.config:
            return None
        cfg = self.registry.parse_config("goal", node.config)
        return {"objective": cfg.objective, "criteria": list(cfg.criteria), "context": cfg.context}

    async def _seed(
        self, workflow: Workflow, from_node: str, parent_run_id: str | None, goal: dict | None,
        unpacked: Unpacked,
    ) -> dict[str, dict[str, Any]]:
        """workflow: the unpacked one. A box as from_node needs recorded inputs for each inner
        node its inputs lead to."""
        if parent_run_id is None:
            raise ValueError("from_node requires parent_run_id")
        seed: dict[str, dict[str, Any]] = {}
        for node in workflow.nodes:
            inputs = await self.run_store.last_inputs(parent_run_id, node.id)
            if inputs is not None:
                seed[node.id] = {
                    port: await self.run_store.get_blob(parent_run_id, v["$blob"]) if deref(v) else v
                    for port, v in inputs.items()
                }
        needed = ({nid for targets in unpacked.inputs[from_node].values() for nid, _ in targets}
                  if from_node in unpacked.inputs else {from_node})
        if not needed <= set(seed):
            raise ValueError(f"node {from_node} has no recorded inputs in run {parent_run_id}")
        goal_id = next((n.id for n in workflow.nodes if n.type == "goal"), None)
        for e in workflow.edges:
            if e.kind == "data" and e.source == goal_id and e.source_port == "goal":
                seed.setdefault(e.target, {})[e.target_port] = goal
        return seed

    # --- events ------------------------------------------------------------

    async def _emit_flushed(
        self, live: _LiveRun, type_: EventType, payload: dict, node_id: str | None, iteration: int | None
    ) -> None:
        """Scheduler events land after the chunks/logs/usage a node already produced."""
        await self._flush(live)
        await self._emit(live, type_, payload, node_id, iteration)

    async def _emit(
        self, live: _LiveRun, type_: EventType, payload: dict, node_id: str | None, iteration: int | None
    ) -> None:
        event = RunEvent(seq=0, run_id=live.run_id, ts=time.time(), type=type_,
                         node_id=node_id, iteration=iteration, payload=payload)
        await self.run_store.append(event)
        # Fan out right after append, with no await in between, so subscribers see seqs in
        # order (the WS handler drops any seq not above the last one it sent).
        for q in self._subs.get(live.run_id, ()):
            q.put_nowait(event)
        hook = {
            "operator_woken": self.on_operator_woken,
            "operator_emitted": self.on_operator_answered,
            "operator_done": self.on_operator_answered,
            "run_finished": self.on_run_finished,
            "guard_tripped": self.on_guard_tripped,
            "node_waiting_input": self.on_waiting_input,
            "node_failed": self.on_node_failed,
            "agent_step_waiting": self.on_agent_step_waiting,
        }.get(type_)
        if type_ != "node_failed":  # that hook runs once the step is stored (below)
            await self._hook(live, hook, event)
        key = (node_id, iteration)
        if type_ == "run_finished":
            live.stop_reason = payload.get("reason")
        if type_ == "node_started":
            live.io[key] = {"inputs": payload.get("inputs", {}), "started_at": event.ts}
        elif type_ in ("node_finished", "node_failed"):
            if type_ == "node_finished":
                node = next((n for n in live.workflow.nodes if n.id == node_id), None)
                if node is not None and node.type.startswith("lib:"):
                    await self.run_store.library_ran(node.type, event.ts)
            io = live.io.pop(key, {})
            await self.run_store.record_node_io(
                live.run_id, node_id, iteration, io.get("inputs", {}), payload.get("outputs"),
                "completed" if type_ == "node_finished" else "failed", payload.get("error"),
                io.get("started_at"), event.ts, live.usage.get(key),
            )
        if type_ == "node_failed":  # its step is stored: a hook can read the node's inputs
            await self._hook(live, hook, event)

    async def _hook(self, live: _LiveRun, hook, event: RunEvent) -> None:
        if hook is not None:
            try:
                await hook(live, event)
            except Exception:  # noqa: BLE001 - a hook must not break the run
                log.exception("run %s: %s hook failed", live.run_id, event.type)

    def subscribe(self, run_id: str) -> asyncio.Queue[RunEvent | None]:
        q: asyncio.Queue[RunEvent | None] = asyncio.Queue()
        self._subs.setdefault(run_id, set()).add(q)
        return q

    def unsubscribe(self, run_id: str, q: asyncio.Queue) -> None:
        subs = self._subs.get(run_id)
        if subs is not None:
            subs.discard(q)
            if not subs:
                del self._subs[run_id]

    # --- control -----------------------------------------------------------

    def is_live(self, run_id: str) -> bool:
        return run_id in self._live

    def live_run(self, run_id: str) -> _LiveRun | None:
        """The live run with this id (its scheduler included), or None once it has ended."""
        return self._live.get(run_id)

    def live_using_type(self, type_name: str) -> list[str]:
        """Ids of live runs whose graph has a node of this type: a box's type, or one inside it."""
        return sorted(
            live.run_id for live in self._live.values()
            if live.scheduler.status in ("running", "waiting", "paused", "serving")
            and type_name in _types_in(live.packed.nodes) | {n.type for n in live.workflow.nodes}
        )

    def live_runs(self, slug: str) -> list[_LiveRun]:
        """The live runs of one workflow."""
        return [live for live in self._live.values() if live.slug == slug]

    def owner_waits(self, slug: str) -> list[dict]:
        """The nodes of `slug`'s live runs that wait for the owner (wait_input only), oldest first."""
        out: list[dict] = []
        for live in self.live_runs(slug):
            nodes = {n.id: n for n in live.workflow.nodes}
            for w in live.scheduler.open_waits():
                node = nodes.get(w["node_id"])
                kind = node.type if node is not None else ""
                try:
                    type_title = live.registry.get(kind).title
                except KeyError:
                    type_title = kind
                display = None
                if kind == "display":
                    seen = live.io.get((w["node_id"], w["iteration"]), {}).get("inputs", {})
                    display = {"clip": seen.get("clip"), "html": seen.get("html")}
                out.append({
                    "run_id": live.run_id, **w,
                    "name": (node.title if node is not None and node.title else type_title) or w["node_id"],
                    "type": kind, "display": display,
                })
        return sorted(out, key=lambda w: w["since"])

    def slugs_waiting_for_owner(self) -> set[str]:
        return {live.slug for live in self._live.values() if live.scheduler.open_waits()}

    def live_by_slug(self) -> dict[str, str]:
        """The scheduler status (running, waiting, paused, serving) of each workflow's live run."""
        return {
            live.slug: live.scheduler.status
            for live in self._live.values()
            if live.scheduler.status in ("running", "waiting", "paused", "serving")
        }

    def _get(self, run_id: str) -> _LiveRun:
        try:
            return self._live[run_id]
        except KeyError:
            raise RunNotLive(run_id) from None

    def overlay(self, record: RunRecord) -> RunRecord:
        """Overlay the scheduler's live status (waiting, paused, serving) on a stored record.
        A terminal status is only reported once persisted, together with finished_at."""
        live = self._live.get(record.id)
        if live is not None and live.scheduler.status in ("running", "waiting", "paused", "serving"):
            record.status = live.scheduler.status
        return record

    async def stop(self, run_id: str, reason: str | None = None) -> None:
        live = self._get(run_id)
        live.stopped = True
        live.scheduler.stop(reason)

    async def record_event(self, run_id: str, type_: EventType, payload: dict) -> None:
        """Emit through the live run when there is one (subscribers and hooks see it),
        otherwise append to the stored run."""
        live = self._live.get(run_id)
        if live is not None:
            await self._emit_flushed(live, type_, payload, None, None)
            return
        await self.run_store.append(
            RunEvent(seq=0, run_id=run_id, ts=time.time(), type=type_, payload=payload)
        )

    async def step(self, run_id: str) -> None:
        live = self._get(run_id)
        if not live.step_mode:
            live.step_mode = True
            live.scheduler.set_step_mode(True)
        live.scheduler.step()

    async def provide_input(
        self, run_id: str, node_id: str, value: Any, *, by: str = "owner", message_id: int | None = None,
        iteration: int | None = None,
    ) -> None:
        """Raises RunNotLive, or KeyError when nothing is waiting on node_id (or, given `iteration`,
        when the open wait is another iteration's)."""
        self._get(run_id).scheduler.provide_input(node_id, value, by, message_id, iteration)

    async def decide_write(
        self, run_id: str, approval_id: int, approved: bool, reason: str | None, via: str
    ) -> None:
        """Raises RunNotLive, or KeyError when approval_id is not pending in this run."""
        live = self._get(run_id)
        live.scheduler.decide(approval_id, approved, reason)
        live.decided_via[approval_id] = via  # read when the gate resumes, after this returns

    def agent_request(self, run_id: str, node_id: str) -> dict:
        """Raises RunNotLive, or KeyError when no agent wait is open on node_id."""
        return self._get(run_id).scheduler.agent_request(node_id)

    async def answer_agent(self, run_id: str, node_id: str, value: Any) -> None:
        """Raises RunNotLive, or KeyError when no open agent wait is on node_id."""
        self._get(run_id).scheduler.answer_agent(node_id, value)

    def waiting_schema(self, run_id: str, node_id: str) -> dict | None:
        """Raises RunNotLive, or KeyError when nothing is waiting on node_id."""
        return self._get(run_id).scheduler.waiting_schema(node_id)

    def waiting_since(self, run_id: str, node_id: str) -> float:
        """Raises RunNotLive, or KeyError when nothing is waiting on node_id."""
        return self._get(run_id).scheduler.waiting_since(node_id)

    async def emit(self, run_id: str, port: str, value: Any, iteration: int | None = None) -> None:
        """The operator emits on one of its outputs, answering the wake `iteration` (else the
        oldest). Raises RunNotLive, or KeyError for a port that is not one of its outputs."""
        try:
            await self._get(run_id).scheduler.emit_output(port, value, iteration)
        except RuntimeError:  # finished between the lookup and the emit
            raise RunNotLive(run_id) from None

    async def done(self, run_id: str, iteration: int | None = None) -> None:
        """The operator answers the wake `iteration` (else the oldest) with nothing. Raises RunNotLive."""
        self._get(run_id).scheduler.operator_done(iteration)

    async def apply(self, run_id: str, workflow: Workflow, by: str) -> None:
        """The live run adopts workflow (already validated) at its next launch cycle.
        Raises RunNotLive."""
        live = self._get(run_id)
        unpacked = unpack(workflow, live.registry)
        packed, workflow = workflow, unpacked.workflow
        await self._ensure_server_folders(workflow, live.registry)  # before the edit takes effect, as start does
        # Recorded before anything is swapped, with no await between the event and the swap: no write
        # request can be asked by a node changed here without the event preceding it (a review then
        # leaves it to the owner). An event for an apply that then finds the run ended is harmless.
        await self._emit_flushed(
            live, "workflow_applied", {"revision": workflow.revision, "by": by}, None, None
        )
        try:
            live.scheduler.apply(workflow)
        except RuntimeError:  # finished between the lookup and the apply
            raise RunNotLive(run_id) from None
        live.goal = self._goal(workflow)
        live.workflow, live.packed = workflow, packed
        await self.run_store.update_snapshot(run_id, workflow, _boxes(unpacked))
