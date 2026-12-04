"""Node tests: run one node on its own, with the Operator's inputs, and match what it answers.

A test is a one-node run through the RunManager (kind "test"), so budget and ceiling, the write gate,
pod cleanup and run history apply as to any run. A test that would hand the node a key or call a
paid service waits for the owner's decision first. The Operator is told every end with one wake.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Sequence

from pydantic import ValidationError

from app.engine.boxes import (
    GROUP_TYPE, LIBRARY_PREFIX, SEP, InnerGraph, Target, UnpackError, tested_box_refusal, unpack, without_agents,
)
from app.engine.graph import Node, Workflow
from app.engine.paid import Unpriced, refusal_text, unpriced_services
from app.library.node import DraftNodeType, LibraryNodeType, MasterNodeType, merge_reached
from app.library.node_tests import TestRequest, check_reached, evaluate, spec_hash
from app.library.proposals import PAGE_RESERVE, TITLE_MAX, _flat, _money
from app.library.spec import DRAFT_PREFIX, LibrarySpec, LibraryVersion, MasterSpec
from app.nodes.builtin.agent_step import ANSWER, AgentStep, AgentStepConfig, check_answer
from app.nodes.builtin.operator import TEST_END
from app.operator.escalation import MAX_TEXT, clip
from app.services.local import test_problem, where
from app.services.names import SERVICE_ID
from app.store.runs import deref

if TYPE_CHECKING:
    from app.library.test_storage import StorageRead

log = logging.getLogger(__name__)

MAX_OPEN = 3  # tests of one workflow running or waiting for the owner at once
RERUN_SCAN = 1000  # the newest test records rerun_passed looks through; a passed test older than those is not rerun
MAX_INPUT_BYTES = 256 * 1024  # a test's inputs, as JSON
MAX_STORED_BYTES = 256 * 1024  # what is kept of the actual outputs (and of the checks), as JSON
LOG_LINES = 200  # the tail of the node's log a test keeps
KEEP_S = 30 * 24 * 3600  # a test record is kept this long, longer while a pending proposal names it
NODE_ID = "test"
BOX_TYPE_PREFIX = "box-test:"  # a master node under test, not in the library: one test run's own type
SERVICES_MAX = 1500
TOO_MUCH = "too many keys or ports to show on one page"
UNREVIEWED = "Unreviewed code. Its outputs and log go back to the Operator."
RESTARTED = "TeamAI restarted before the test ended"
SCRATCH_DIR = "test-scratch"  # under data_dir: each test's scratch Storage folders, thrown away at its end
WHERE = {"managed": "managed folder", "folder": "a folder you chose",
         "server": "a server folder"}


def _asks_local(spec: LibrarySpec) -> bool:
    """Whether the spec asks for the home network or ports of this machine."""
    return spec.lan or bool(spec.host_ports)


def _storage_ports(spec: LibrarySpec) -> list[str]:
    return [p.name for p in spec.inputs if p.type == "storage"]


def _has_storage(spec: LibrarySpec) -> bool:
    return bool(_storage_ports(spec))


def _remove_scratch(path: Path) -> None:
    from app.library.test_storage import remove_scratch  # it imports TestError from here

    remove_scratch(path)


class TestError(ValueError):
    """A test refused: the message is shown to the Operator."""

    __test__ = False


class UnpricedRefused(TestError):
    """A test refused because its workflow has a budget and a service it uses has no price."""


@dataclass(frozen=True)
class _Inner:
    """A node inside a tested box that runs code: a library node or one of the box's drafts."""

    path: str  # its id under the box, the ids of the boxes around it first: `g1.render`
    type: str  # its type key
    spec: LibrarySpec
    draft: bool
    label: str  # its registry name, or a draft's title


class _GivenAnswers(AgentStep):
    """The `agent_step` of a test run: it outputs the answer the test gave and never waits."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers

    async def run(self, ctx, inputs, config):
        return {ANSWER: self.answers[ctx.node_id]}


def _box_workflow(spec: MasterSpec) -> Workflow:
    """The box's graph as one `group` node NODE_ID: it unpacks as the box would."""
    return Workflow(name="box", slug="box", edges=[], nodes=[
        Node(id=NODE_ID, type=GROUP_TYPE, title=spec.title, config=spec.graph.model_dump(mode="json"))])


def _clipped(value: Any, room: int) -> Any:
    """The value, or when its JSON is over `room` characters, the start of that JSON in at most `room`."""
    text = json.dumps(value)
    if len(text) <= room:
        return value
    n = max(0, room - 64)
    while True:  # the cut text is escaped again inside the JSON: shrink until it fits
        out = {"clipped": text[:n], "size": len(text)}
        over = len(json.dumps(out)) - room
        if over <= 0 or n == 0:
            return out
        n = max(0, n - over)


def _fit(values: dict[str, Any]) -> dict[str, Any]:
    """At most MAX_STORED_BYTES as JSON: each value over its share is kept as the start of its JSON."""
    if len(json.dumps(values)) <= MAX_STORED_BYTES:
        return values
    share = MAX_STORED_BYTES // len(values) - 4  # each value's share, less its key's quotes and separators
    return {k: _clipped(v, share - len(json.dumps(k))) for k, v in values.items()}


class Tester:
    __test__ = False

    def __init__(self, run_store, manager, registry, library_store, envs, secrets, services, escalations, wake,
                 clock: Callable[[], float] = time.time, workflows=None) -> None:
        self.run_store = run_store
        self.manager = manager
        self.registry = registry
        self.library = library_store
        self.envs = envs
        self.secrets = secrets
        self.services = services
        self.escalations = escalations
        self.wake = wake
        self.clock = clock
        self.workflows = workflows  # the workflow store: a named Storage node is read from the test's workflow
        self._lock = asyncio.Lock()  # an open count and its insert, and one decision, at a time
        self._watchers: set[asyncio.Task] = set()

    # --- what a test is ----------------------------------------------------

    def _target(self, request: TestRequest) -> tuple[LibrarySpec | MasterSpec, str | None]:
        """The spec under test (a master node's: a box test), and the registered type key of a
        library version (None for a draft)."""
        target = request.target
        if target.spec is not None:
            return target.spec, None
        if target.master is not None:
            return target.master, None
        ref = target.library
        try:
            version = self.library.get(ref.name, ref.version)
        except (KeyError, ValueError):
            raise TestError(f"library node {ref.name} has no version {ref.version}") from None
        try:
            self.registry.get(version.type_key)
        except KeyError:
            raise TestError(f"{version.type_key} is not loaded in this TeamAI") from None
        return version.spec, version.type_key

    def _check(self, request: TestRequest, title: str, inputs: set[str], outputs: set[str],
               drafts: Sequence[LibrarySpec]) -> None:
        if unknown := sorted(set(request.inputs) - inputs):
            raise TestError(f"{title} has no input {unknown[0]}")
        try:
            size = len(json.dumps(request.inputs))
        except (TypeError, ValueError) as exc:
            raise TestError(f"inputs are not JSON: {exc}") from None
        if size > MAX_INPUT_BYTES:
            raise TestError(f"test inputs are at most {MAX_INPUT_BYTES // 1024} KB as JSON")
        if unknown := sorted(set(request.expected) - outputs):
            raise TestError(f"{title} has no output {unknown[0]}")
        if any(_asks_local(d) for d in drafts) and request.sites is not None:
            raise TestError("a draft given the home network or this machine's ports reaches the internet "
                            "as an approved node does, not through the sites proxy: its sites cannot be "
                            "checked, leave sites out")

    def _check_node(self, request: TestRequest, spec: LibrarySpec) -> None:
        self._check(request, spec.title, {p.name for p in spec.inputs}, {p.name for p in spec.outputs},
                    [spec] if request.target.spec is not None else [])

    # --- a box -------------------------------------------------------------

    def _inside(self, spec: MasterSpec) -> list[_Inner]:
        """Every node inside the box that runs code, at any depth. TestError when the box holds a
        type a tested box may not hold, a draft it does not carry, or a type not loaded."""
        found: list[_Inner] = []

        def walk(graph: InnerGraph, prefix: str) -> None:
            for node in graph.nodes:
                path = f"{prefix}{node.id}"
                if node.type == GROUP_TYPE:
                    try:
                        inner = InnerGraph.model_validate(node.config)
                    except ValidationError:
                        raise TestError(f"{path}: its group graph is not valid") from None
                    walk(inner, path + SEP)
                    continue
                if node.type.startswith(DRAFT_PREFIX):
                    key = node.type[len(DRAFT_PREFIX):]
                    if key not in spec.drafts:
                        raise TestError(f"{path}: no draft {key}")
                    draft = spec.drafts[key]
                    found.append(_Inner(path, node.type, draft, True, draft.title))
                    continue
                if (refusal := tested_box_refusal(node.type)) is not None:
                    raise TestError(refusal)
                if not node.type.startswith(LIBRARY_PREFIX):
                    continue  # text, condition, guard: nothing to grant
                try:
                    node_type = self.registry.get(node.type)
                except KeyError:
                    raise TestError(f"{node.type} is not loaded in this TeamAI") from None
                if isinstance(node_type, MasterNodeType):
                    walk(node_type.graph, path + SEP)
                    continue
                if not isinstance(node_type, LibraryNodeType):
                    raise TestError(f"{node.type} is not a library node or master node")
                found.append(_Inner(path, node.type, node_type.version.spec, False,
                                    node_type.library()["registry_name"]))

        walk(spec.graph, "")
        return found

    def agent_steps(self, spec: MasterSpec) -> dict[str, Node]:
        """Path inside the box -> node of every agent step in it, through groups and boxes."""
        found: dict[str, Node] = {}

        def walk(graph: InnerGraph, prefix: str) -> None:
            for node in graph.nodes:
                path = f"{prefix}{node.id}"
                if node.type == "agent_step":
                    found[path] = node
                elif node.type == GROUP_TYPE:
                    walk(InnerGraph.model_validate(node.config), path + SEP)
                elif node.type.startswith(LIBRARY_PREFIX):
                    with contextlib.suppress(KeyError):  # _inside refuses a type that is not loaded
                        if (box := getattr(self.registry.get(node.type), "graph", None)) is not None:
                            walk(box, path + SEP)

        walk(spec.graph, "")
        return found

    def _check_agent_answers(self, request: TestRequest, spec: MasterSpec) -> None:
        """A box test names each agent step's answer, and each one fits what the step outputs."""
        steps = {p: AgentStepConfig.model_validate(n.config) for p, n in self.agent_steps(spec).items()}
        for path in request.agent_answers:
            if path not in steps:
                raise TestError(f"{path} is not an agent step of this box")
        for path, config in steps.items():
            if path not in request.agent_answers:
                raise TestError(f"agent step {path} needs an answer in agent_answers")
            if (problem := check_answer(config, request.agent_answers[path])) is not None:
                raise TestError(f"agent step {path}: {problem}")

    def box_storage(self, spec: MasterSpec) -> dict[str, list[Target]]:
        """Each Storage input of the box: the (`test.<path>`, port) of every inner Storage port it feeds."""
        return self._box_storage(spec, self._inside(spec))

    def inside(self, spec: MasterSpec) -> list[_Inner]:
        """Every node inside the box that runs code, at any depth (TestError as `_inside`)."""
        return self._inside(spec)

    def _box_storage(self, spec: MasterSpec, inside: list[_Inner]) -> dict[str, list[Target]]:
        """Each Storage input of the box: the (unpacked id, port) of every inner Storage port it feeds."""
        wired = {(NODE_ID, i.name) for i in spec.graph.inputs}  # every input: nothing is skipped
        try:
            targets = unpack(_box_workflow(spec), self.registry, wired=wired).inputs[NODE_ID]
        except UnpackError as exc:
            raise TestError(str(exc)) from None
        ports = {f"{NODE_ID}{SEP}{i.path}": set(_storage_ports(i.spec)) for i in inside}
        out: dict[str, list[Target]] = {}
        for name, fed in targets.items():
            if hits := [(nid, port) for nid, port in fed if port in ports.get(nid, ())]:
                out[name] = hits
        return out

    def _check_box(self, request: TestRequest, spec: MasterSpec, inside: list[_Inner],
                   storage: dict[str, list[Target]]) -> None:
        self._check(request, spec.title, {i.name for i in spec.graph.inputs},
                    {o.name for o in spec.graph.outputs}, [i.spec for i in inside if i.draft])
        if request.config:
            raise TestError(f"{spec.title} is a box: it takes no config")
        # As the run unpacks it: an input left out skips what needs it, and an output it skips is refused.
        wired = {(NODE_ID, name) for name in [*request.inputs, *storage]}
        try:
            unpack(_box_workflow(spec), self.registry, wired=wired)
        except UnpackError as exc:
            raise TestError(str(exc)) from None

    def _resolve_box_storage(self, slug: str, spec: MasterSpec, request: TestRequest,
                             storage: dict[str, list[Target]], scratch_root: Path | None):
        """The box's mounts by its Storage inputs, the real folders it reads, and each inner node's
        mounts by its unpacked id (a box input's folder at every inner port it feeds)."""
        mounts, reads = self._resolve_storage(slug, list(storage), spec.title, request, scratch_root)
        by_node: dict[str, list] = {}
        for mount in mounts:
            for nid, port in storage[mount.port]:
                by_node.setdefault(nid, []).append(replace(mount, port=port, inside=f"/storage/{port}"))
        return mounts, reads, by_node

    def _check_box_storage(self, slug: str, spec: MasterSpec, request: TestRequest) -> list:
        """The real folders a box test reads; TestError when its Storage cannot be given."""
        storage = self._box_storage(spec, self._inside(spec))
        if not storage and not request.storage:
            return []
        root = self._scratch_base() / f"check-{uuid.uuid4().hex}"
        try:
            return self._resolve_box_storage(slug, spec, request, storage, root)[1]
        finally:
            _remove_scratch(root)

    def approval_needed_box(self, spec: MasterSpec, *, reads: Sequence[StorageRead] = (),
                            new: dict | None = None) -> dict | None:
        """What makes the owner decide first on a box test: what each node inside, at any depth,
        would need tested on its own (by its path), and the real Storage folders the box reads.
        None for a free test."""
        nodes = {}
        for inner in self._inside(spec):
            if (need := self.approval_needed(inner.spec, draft=inner.draft,
                                             new=new if inner.draft else None)) is not None:
                nodes[inner.path] = need
        if not nodes and not reads:
            return None
        return {"nodes": nodes, "storage": [asdict(r) for r in reads]}

    def _box_approval_text(self, slug: str, spec: MasterSpec, need: dict) -> str:
        """The owner's page for a box: one line per node inside with a need, naming it. Nothing on it
        is clipped: TestError when it does not fit."""
        lines = self.inside_text(spec, need)
        text = (f"wants to test box {_flat(spec.title, TITLE_MAX)} on its own. {UNREVIEWED} "
                f"{self._reads_text(need['storage'])}{lines}Budget and ceiling of {slug} apply.")
        if len(f"[{slug}] {text}") + PAGE_RESERVE > MAX_TEXT:
            raise TestError(f"{TOO_MUCH}: the nodes inside ask for too much to approve at once; test fewer "
                            "of them together")
        return text

    def inside_text(self, spec: MasterSpec, need: dict) -> str:
        """One `Inside: <path> (<label>): ...` line per node inside with a need, whole: the box
        test's page and the master proposal's page both show them."""
        inside = {i.path: i for i in self._inside(spec)}
        lines = ""
        for path, inner_need in need["nodes"].items():
            inner = inside[path]
            lines += f"Inside: {path} ({_flat(inner.label, TITLE_MAX)}): " + self._need_text(inner.spec, inner_need)
        return lines

    def _need_text(self, spec: LibrarySpec, need: dict) -> str:
        """What one node inside a box asks for, whole: its asks of this machine, keys and services."""
        services = "; ".join(self._service_text(s, need.get("new")) for s in need["services"])
        return (self._asks_text(spec, need) + f"Keys: {', '.join(need['keys']) or 'none'}. "
                + (f"Services: {services}. " if services else ""))

    def _local_problem(self, spec: LibrarySpec) -> str | None:
        """Why the first local service of the spec cannot be tested with yet, or None."""
        if self.services is None:
            return None
        names = self.secrets.names()
        for info in self.services.local_of(spec.services):
            if (problem := test_problem(info, names)) is not None:
                return problem
        return None

    def _scratch_base(self) -> Path:
        settings = self.manager.settings
        if settings is None:
            raise TestError("storage is not configured")
        return settings.data_dir / SCRATCH_DIR

    def _resolve_storage(self, slug: str, ports: list[str], title: str, request: TestRequest,
                         scratch_root: Path | None):
        """The test's mounts of these Storage ports and the real folders it reads, checked as the
        runner checks them (the workflow as it is now: it may have changed since the test was asked for)."""
        from app.library.test_storage import resolve_storage  # it imports TestError from here

        workflow = Workflow(name=slug, slug=slug, nodes=[], edges=[])  # scratch only: no node is read
        if request.storage:
            try:
                workflow = self.workflows.load(slug)
            except FileNotFoundError:
                pass  # no such workflow: none of its Storage nodes can be named
            except Exception:  # noqa: BLE001 - a corrupt workflow, or no store: refused as unreadable
                log.exception("test of %s: could not read the workflow", slug)
                raise TestError("the workflow could not be read") from None
        return resolve_storage(ports=ports, named=request.storage, workflow=workflow, registry=self.registry,
                               settings=self.manager.settings, code_gate=self.manager.code_gate,
                               scratch_root=scratch_root, title=title,
                               volumes=getattr(self.manager, "volumes", None))

    def _check_storage(self, slug: str, spec: LibrarySpec, request: TestRequest) -> list:
        """The real folders the test reads; TestError when its Storage cannot be given. The scratch
        folders made to check it are removed."""
        if not _has_storage(spec) and not request.storage:
            return []
        root = self._scratch_base() / f"check-{uuid.uuid4().hex}"
        try:
            return self._resolve_storage(slug, _storage_ports(spec), spec.title, request, root)[1]
        finally:
            _remove_scratch(root)

    def _overlaps(self, spec: LibrarySpec, need: dict) -> list[str]:
        """Where this test reaches a local service directly, without its test settings, or names its key."""
        if self.services is None:
            return []
        out = []
        for info in self.services.local.values():
            name = info.title or info.id
            is_local = where(info.host) == "this machine"
            if is_local and info.port in need.get("host_ports", ()):
                out.append(f"port {info.port} is {name}; this test reaches it directly, without its test settings.")
            if need.get("lan") and not is_local:
                out.append(f"the home network includes {name}; this test reaches it directly, without its test settings.")
            if info.key is not None and info.key in spec.secrets:
                out.append(f"{info.key} is the key of {name}, not its test key.")
        return out

    def overlaps(self, body: dict) -> list[str]:
        """The local-service lines of a stored test's approval page, for the canvas card; [] when its
        node can no longer be read."""
        try:
            spec, type_key = self._target(TestRequest.model_validate(body))
            if isinstance(spec, MasterSpec):
                inside = {i.path: i for i in self._inside(spec)}
                need = self.approval_needed_box(spec) or {"nodes": {}}
                lines = [line for path, n in need["nodes"].items() for line in self._overlaps(inside[path].spec, n)]
                return list(dict.fromkeys(lines))
        except (TestError, ValidationError):
            return []
        return self._overlaps(spec, self.approval_needed(spec, draft=type_key is None) or {})

    def storage_reads(self, slug: str, body: dict) -> list[dict]:
        """The real folders a stored test reads, for the canvas card. When they can no longer be given
        (the Storage node is gone or changed), one entry per named port still says so in `problem`."""
        try:
            request = TestRequest.model_validate(body)
        except ValidationError:
            return []
        if not request.storage:
            return []
        try:
            spec, _ = self._target(request)
            # No scratch root: polling the waiting list never makes or removes a folder.
            if isinstance(spec, MasterSpec):
                storage = self._box_storage(spec, self._inside(spec))
                reads = self._resolve_box_storage(slug, spec, request, storage, None)[1]
            else:
                reads = self._resolve_storage(slug, _storage_ports(spec), spec.title, request, None)[1]
            return [asdict(r) for r in reads]
        except Exception as exc:  # noqa: BLE001 - one test must never break the owner's whole list
            problem = str(exc) if isinstance(exc, TestError) else f"it could not be checked: {exc}"
        nodes = {}
        try:
            nodes = {n.id: n for n in self.workflows.load(slug).nodes}
        except Exception:  # noqa: BLE001 - no workflow to name them from: the ids stand in
            pass
        out = []
        for port, sid in sorted(request.storage.items()):
            node = nodes.get(sid)
            kind = node.config.get("kind", "") if node is not None and isinstance(node.config, dict) else ""
            out.append({"port": port, "storage_id": sid, "title": (node.title if node else None) or sid,
                        "kind": kind if kind in ("managed", "folder") else "", "problem": problem})
        return out

    def approval_needed(self, spec: LibrarySpec, *, draft: bool = False, reads: Sequence[StorageRead] = (),
                        new: dict | None = None) -> dict | None:
        """What makes the owner decide first: keys the node would be handed, a service with a key,
        a price above 0 or a RunPod provider, a real Storage folder it reads (`reads`), and for a
        draft the home network or this machine's ports (a library version was approved with its
        own) and the sites of a service its test brings (`new`: id to ServiceFields). None for a
        free test."""
        cat = self.services
        keys = list(spec.secrets)
        needs = bool(spec.secrets)
        local = draft and _asks_local(spec)
        brought = {sid: {"title": f.title, "sites": list(f.sites)}
                   for sid, f in (new or {}).items() if draft and sid in spec.services}
        for sid in spec.services:
            info = cat.find(sid) if cat is not None else None
            if info is None:
                continue
            provider = cat.provider_of(sid)
            if provider is not None and provider.kind == "runpod":
                needs = True  # TeamAI holds its key and starts the pods: the node never gets it
                continue
            key = cat.key_of(sid)
            if key:
                needs = True
                keys.append(key)
            if info.price is not None and info.price > 0:
                needs = True
        if not needs and not local and not reads and not brought:
            return None
        need: dict = {"keys": list(dict.fromkeys(keys)), "services": list(spec.services)}
        if brought:
            need["new"] = brought
        if local:
            need.update(lan=spec.lan, host_ports=sorted(spec.host_ports))
        if reads:
            need["storage"] = [asdict(r) for r in reads]
        return need

    def _service_text(self, sid: str, new: dict | None = None) -> str:
        if new and sid in new:
            sites = ", ".join(new[sid]["sites"]) or "none"
            return (f"{_flat(new[sid]['title'] or sid, TITLE_MAX)}, new: not in the catalog, sites: {sites}, "
                    "reached in this test only, no key")
        cat = self.services
        local = cat.find_local(sid) if cat is not None else None
        if local is not None:
            return (f"{_flat(local.title or sid, TITLE_MAX)}, local service on {where(local.host)}, "
                    "tests use its test settings")
        info = cat.find(sid) if cat is not None else None
        if info is None:
            return f"{_flat(sid, TITLE_MAX)}, not in the catalog, no price, no sites"
        provider = cat.provider_of(sid)
        if provider is not None and provider.kind == "runpod":
            price = ("no price, cannot start pods" if info.price is None
                     else f"{_money(info.price)}/h on RunPod, pods started and stopped by TeamAI")
        elif info.price is None:
            price = "no price"
        elif info.charge == "hour":
            price = f"{_money(info.price)} per hour"
        else:
            per = f"{info.per} " if info.per != 1 else ""
            price = f"{_money(info.price)} per {per}{_flat(info.unit or '')}"
        sites = ", ".join(info.sites) or "none"
        return f"{_flat(info.title or sid, TITLE_MAX)}, {price}, sites: {sites}"

    def _asks_text(self, spec: LibrarySpec, need: dict) -> str:
        """What the node asks of this machine and the local services it reaches directly, whole."""
        asks = ("Home network. " if need.get("lan") else "") + (
            f"This machine's ports: {', '.join(str(p) for p in need['host_ports'])}. " if need.get("host_ports") else "")
        if asks:
            asks += "Open internet, not only its sites. "
        return asks + "".join(line + " " for line in self._overlaps(spec, need))

    @staticmethod
    def _reads_text(reads: Sequence[dict]) -> str:
        return "".join(f"Reads your files: {r['port']} ← {_flat(r['title'], TITLE_MAX)} ({WHERE[r['kind']]}), "
                       "read-only. " for r in reads)

    def _approval_text(self, slug: str, spec: LibrarySpec, need: dict) -> str:
        """The owner's page. The warning, what the draft asks of this machine and every key name are
        shown whole; the services are cut to whole entries (the rest counted). TestError when those
        alone overflow the page."""
        asks = self._asks_text(spec, need) + self._reads_text(need.get("storage", ()))
        head = f"wants to test node {_flat(spec.title, TITLE_MAX)} on its own. {UNREVIEWED} {asks}"
        keys = f"Keys: {', '.join(need['keys']) or 'none'}. "
        tail = f"Budget and ceiling of {slug} apply."
        free = MAX_TEXT - PAGE_RESERVE - len(f"[{slug}] ") - len(head) - len(keys) - len(tail)
        if free < 0:
            raise TestError(f"{TOO_MUCH}: declare fewer or shorter secret names, or fewer host_ports")
        room = min(SERVICES_MAX, free - len("Services: . "))
        parts = [self._service_text(s, need.get("new")) for s in need["services"]]
        services = ""
        for kept in range(len(parts), -1, -1):  # whole entries only; the rest are counted
            services = "; ".join(parts[:kept])
            if kept < len(parts):
                services += f"{'; ' if kept else ''}+{len(parts) - kept} more"
            if len(services) <= room:
                break
        if len(services) > room:  # not even the count fits
            services = ""
        return head + keys + (f"Services: {services}. " if services else "") + tail

    # --- submit and decide -------------------------------------------------

    def _asked(self, slug: str, request: TestRequest) -> tuple[LibrarySpec | MasterSpec, dict | None, str]:
        """The spec under test, what it needs approved (None: nothing), and the owner's page for it.
        TestError, before anything is stored, when it cannot be tested as asked."""
        spec, type_key = self._target(request)
        self._check_new_services(request, spec, type_key)
        new = request.new_services
        if isinstance(spec, MasterSpec):
            inside = self._inside(spec)
            self._check_box(request, spec, inside, self._box_storage(spec, inside))
            self._check_agent_answers(request, spec)
            for inner in inside:
                if (problem := self._local_problem(inner.spec)) is not None:
                    raise TestError(problem)
            need = self.approval_needed_box(spec, reads=self._check_box_storage(slug, spec, request), new=new)
            return spec, need, self._box_approval_text(slug, spec, need) if need else ""
        self._check_node(request, spec)
        if (problem := self._local_problem(spec)) is not None:
            raise TestError(problem)
        reads = self._check_storage(slug, spec, request)
        need = self.approval_needed(spec, draft=type_key is None, reads=reads, new=new)
        return spec, need, self._approval_text(slug, spec, need) if need else ""

    def _check_new_services(self, request: TestRequest, spec: LibrarySpec | MasterSpec, type_key: str | None) -> None:
        """A test's new services are for draft code, each one a service the catalog lacks that the
        draft (a box: a draft inside it) lists."""
        if not request.new_services:
            return
        if type_key is not None:
            raise TestError("a library version's services are in the catalog: new_services is for draft code")
        listed = ({s for i in self._inside(spec) if i.draft for s in i.spec.services}
                  if isinstance(spec, MasterSpec) else set(spec.services))
        cat = self.services
        for sid in request.new_services:
            if not SERVICE_ID.match(sid):
                raise TestError(f"service ids are lower-case letters, digits and hyphens: {sid!r}")
            if cat is not None and (cat.find(sid) is not None or cat.find_local(sid) is not None):
                raise TestError(f"{sid} is in the catalog already: leave it out of new_services")
            if sid not in listed:
                raise TestError(f"new service {sid} is not listed in the spec's services")

    def _new_sites(self, request: TestRequest, spec: LibrarySpec, keys: bool) -> list[str]:
        """The sites a draft reaches through the services its test brought: none before the owner
        approved the test (such a test always waits for that)."""
        if not keys:
            return []
        return sorted({site for sid, f in request.new_services.items() if sid in spec.services for site in f.sites})

    async def _ensure_server_folders(self, slug: str, request: TestRequest) -> None:
        """The server folders the test's named Storage nodes read, brought up to date as a run does."""
        if not request.storage or self.workflows is None:
            return
        from app.library.test_storage import ensure_server_folders

        try:
            workflow = self.workflows.load(slug)
        except Exception:  # noqa: BLE001 - _resolve_storage says why it cannot be read
            return
        await ensure_server_folders(request.storage, workflow, self.registry, self.manager.code_gate,
                                    getattr(self.manager, "server_folders", None))

    async def submit(self, slug: str, request: TestRequest) -> dict:
        await self._ensure_server_folders(slug, request)
        spec, need, text = self._asked(slug, request)  # refused before anything is stored
        body = request.model_dump(mode="json", by_alias=True, exclude_unset=True)
        async with self._lock:
            if await self.run_store.test_open_count(slug) >= MAX_OPEN:
                raise TestError(f"{MAX_OPEN} tests of {slug} are running or waiting already: wait for one to end")
            id = await self.run_store.test_add(slug, body, spec_hash(spec), "waiting" if need else "running")
        if need:
            await self.escalations.open(slug, text, kind="test", ref=id)
            return {"id": id, "status": "waiting"}
        return {"id": id, "status": await self._start(id, slug, request, keys=False)}

    async def rerun_passed(self, slug: str, name: str, version: int) -> list[dict]:
        """Submit again each distinct test of library `name` v`version` on this workflow whose latest
        run passed: one submission per body (same spec, inputs, expectations), a body whose latest run
        did not pass left out. A draft test of exactly the published spec (the test a new version's
        proposal carried) counts as a test of the version, and runs again on it. Only the newest
        RERUN_SCAN test records are read: a passed test older than those is not run again. Each
        submission's result, or its refusal as {"error": ...}."""
        ref = {"name": name, "version": version}
        try:
            published = spec_hash(self.library.get(name, version).spec)
        except (KeyError, ValueError, OSError):
            published = None
        latest: dict[str, tuple[dict, dict]] = {}
        for row in await self.run_store.test_list(slug, limit=RERUN_SCAN):  # newest first
            body = row["body"]
            if not isinstance(body, dict):
                continue
            target = body.get("target") or {}
            if target.get("library") != ref:
                if published is None or self._draft_hash(body) != published:
                    continue
                # Published, its services are in the catalog: the ones the draft's test brought are not.
                body = {k: v for k, v in body.items() if k != "new_services"} | {"target": {"library": ref}}
            latest.setdefault(json.dumps(body, sort_keys=True), (row, body))
        passed = [body for row, body in sorted(latest.values(), key=lambda rb: rb[0]["id"])
                  if row["status"] == "passed"]
        if not passed:
            raise TestError(f"no passed tests of {name} v{version} to run again")
        results = []
        for body in passed:
            try:
                results.append(await self.submit(slug, TestRequest.model_validate(body)))
            except ValueError as exc:  # a TestError (MAX_OPEN reached, say), or a body that no longer reads
                results.append({"error": str(exc)})
        return results

    @staticmethod
    def _draft_hash(body: dict) -> str | None:
        """The hash a draft test's spec has once published (a master's agents are stripped then);
        None for a body that is no draft test or no longer reads."""
        try:
            target = TestRequest.model_validate(body).target
        except ValidationError:
            return None
        if target.master is not None:
            return spec_hash(target.master.model_copy(update={"graph": without_agents(target.master.graph)}))
        return spec_hash(target.spec) if target.spec is not None else None

    async def decide(self, id: int, approved: bool, via: str, reason: str | None = None) -> bool:
        """The owner's decision on a waiting test; False when it is not waiting (already decided).
        `reason` (a reviewer's rejection) is stored as the test's error and reaches the Operator."""
        async with self._lock:
            row = await self.run_store.test_get(id)
            if row is None or row["status"] != "waiting":
                return False
            now = self.clock()
            if approved:
                await self.run_store.test_update(id, status="running", decided_at=now, via=via)
            else:
                extra = {"error": reason} if reason else {}
                await self.run_store.test_update(id, status="rejected", decided_at=now, via=via, finished_at=now,
                                                 **extra)
        try:
            await self.escalations.close_ref("test", id, via)
        except Exception:  # noqa: BLE001 - the decision stands: the test must still start or end
            log.exception("test %s: could not stop paging for it", id)
        slug = row["workflow_slug"]
        if not approved:
            await self._wake(slug, "", id, "rejected", reason)
            return True
        try:
            request = TestRequest.model_validate(row["body"])
        except ValueError as exc:
            await self._end(id, slug, "", "error", error=f"the test could not be read: {exc}")
            return True
        await self._start(id, slug, request, keys=True)
        return True

    async def get(self, id: int) -> dict:
        row = await self.run_store.test_get(id)
        if row is None:
            raise TestError(f"no test {id}")
        return row

    async def recover(self) -> int:
        """At startup: a test left running by a crash or kill has no run any more. It ends as an
        error and the Operator is told, once per test. How many ended. No test runs yet: every
        scratch folder left over goes."""
        if self.manager.settings is not None:
            _remove_scratch(self.manager.settings.data_dir / SCRATCH_DIR)
        ended = await self.run_store.test_end_running(RESTARTED)
        for row in ended:
            await self._wake(row["workflow_slug"], row["run_id"] or "", row["id"], "error")
        return len(ended)

    async def prune(self) -> int:
        """Delete tests older than KEEP_S, except those a pending node proposal names."""
        keep: set[int] = set()
        for row in await self.run_store.proposal_list(status="pending"):
            body = row.get("body")
            test_id = body.get("test_id") if isinstance(body, dict) else None
            if row.get("kind") == "node" and isinstance(test_id, int):
                keep.add(test_id)
        return await self.run_store.test_prune(self.clock() - KEEP_S, keep)

    async def settle(self) -> None:
        """Wait until every running test has recorded its end (its run must end first)."""
        while todo := [t for t in self._watchers if not t.done()]:
            await asyncio.gather(*todo, return_exceptions=True)

    async def close(self) -> None:
        tasks = list(self._watchers)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # --- the run -----------------------------------------------------------

    async def _start(self, id: int, slug: str, request: TestRequest, *, keys: bool) -> str:
        """Start the test's run and watch it to its end; "running", or "error" when it could not start."""
        drafts: list[DraftNodeType] = []
        mounts: list | None = None  # None: the node has no Storage
        scratch: Path | None = None
        try:
            await self._ensure_server_folders(slug, request)  # the copy may have changed since it was asked for
            spec, type_key = self._target(request)
            inputs = request.inputs
            if isinstance(spec, MasterSpec):
                type_key, types, inputs, mounts, scratch = self._box_run(id, slug, request, spec, type_key,
                                                                         keys, drafts)
            else:
                if _has_storage(spec) or request.storage:
                    scratch = self._scratch_base() / str(id)
                    mounts = self._resolve_storage(slug, _storage_ports(spec), spec.title, request, scratch)[0]
                types = None
                local = self.services is not None and self.services.local_of(spec.services)
                if type_key is not None and (local or mounts is not None):
                    ref = request.target.library
                    overlay = LibraryNodeType(self.library.get(ref.name, ref.version), self.envs,
                                              self.secrets, self.services, test=True)
                    overlay.storage_override = mounts
                    types = {type_key: overlay}
                if type_key is None:
                    # keys=True only after the owner's approval, which also granted what the draft asked of
                    # this machine (a draft asking for it always waits for that approval).
                    draft = DraftNodeType(spec, id, self.envs, self.secrets, self.services, keys=keys, grants=keys,
                                          new_sites=self._new_sites(request, spec, keys))
                    draft.storage_override = mounts
                    drafts.append(draft)
                    type_key, types = draft.name, {draft.name: draft}
            granted = {d.name: {"lan": d.version.spec.lan, "host_ports": sorted(d.version.spec.host_ports)}
                       for d in drafts if d.granted}
            if granted:
                # A single draft's grant as it was; a box's by the type of each draft granted.
                await self.run_store.test_update(
                    id, granted=granted if isinstance(spec, MasterSpec) else next(iter(granted.values())))
            await self._refuse_unpriced(slug, types.values() if types else [self.registry.get(type_key)])
            wf = Workflow(name=f"{slug} test {id}", slug=slug, edges=[], nodes=[
                Node(id=NODE_ID, type=type_key, title=spec.title, config=request.config)])
            record = await self.manager.start(wf, inputs={NODE_ID: inputs}, types=types, kind="test")
        except Exception as exc:  # noqa: BLE001 - the test ends, the Operator is told why
            if isinstance(exc, UnpricedRefused):  # an expected refusal, not a fault
                log.info("test %s refused: %s", id, exc)
            else:
                log.exception("test %s could not start", id)
            written = self._written(mounts, scratch)
            await self._end(id, slug, "", "error", error=clip(f"the test could not start: {exc}", 2000), **written)
            return "error"
        queue = self.manager.subscribe(record.id)  # before any await: the run has not started yet
        task = asyncio.create_task(self._watch(id, slug, record.id, queue, request, drafts, mounts, scratch))
        self._watchers.add(task)
        task.add_done_callback(self._watchers.discard)
        await self.run_store.test_update(id, run_id=record.id)
        return "running"

    async def _refuse_unpriced(self, slug: str, node_types) -> None:
        """A test runs under its workflow's budget: with one set, a service the tested node (or a node
        inside the tested box) uses that has no price is refused, as launch_run refuses a run."""
        if (await self.run_store.get_workflow_settings(slug))["budget_usd"] is None:
            return
        catalog = self.services if self.services is not None else self.manager.services
        ids = [sid for t in node_types for sid in getattr(t, "services", ())]
        items = [Unpriced(NODE_ID, "service", sid) for sid in unpriced_services(ids, catalog)]
        if items:
            raise UnpricedRefused(refusal_text(items))

    def _box_run(self, id: int, slug: str, request: TestRequest, spec: MasterSpec, type_key: str | None,
                 keys: bool, drafts: list[DraftNodeType]):
        """A box test's type key, the run's own types, its seeded inputs, its mounts (by the box's
        Storage inputs; None without any) and scratch folder. Every node inside runs on its test side:
        a library node as a `test=True` overlay of its version, a draft as a DraftNodeType (keys and
        grants only after the owner's approval). The drafts made are added to `drafts`."""
        inside = self._inside(spec)
        storage = self._box_storage(spec, inside)
        mounts, scratch, by_node = None, None, {}
        if storage or request.storage:
            scratch = self._scratch_base() / str(id)
            try:
                mounts, _, by_node = self._resolve_box_storage(slug, spec, request, storage, scratch)
            except Exception:
                _remove_scratch(scratch)  # the caller never learns of it
                raise
        types: dict = {}
        for inner in inside:
            if inner.type in types:
                continue
            if inner.draft:
                node_type = DraftNodeType(inner.spec, id, self.envs, self.secrets, self.services,
                                          keys=keys, grants=keys, new_sites=self._new_sites(request, inner.spec, keys))
                node_type.name = inner.type
                drafts.append(node_type)
            else:
                node_type = LibraryNodeType(self.registry.get(inner.type).version, self.envs, self.secrets,
                                            self.services, test=True)
            node_type.storage_by_node = by_node
            types[inner.type] = node_type
        if type_key is None:
            type_key = f"{BOX_TYPE_PREFIX}{id}"
            # Not validated as a published version: a box under test may hold groups and drafts. Built
            # on the base registry (its ports and spend read the registered inner types), it never
            # runs: the run unpacks it, over this test's own types, before anything is scheduled.
            version = LibraryVersion.model_construct(spec=spec, version=0, proposal=None, proposed_by="operator",
                                                     proposed_at=0.0, approved_by="", approved_at=0.0)
            box = MasterNodeType(version, self.registry, self.services)
            box.name = type_key
            types[type_key] = box
        if request.agent_answers:
            types["agent_step"] = _GivenAnswers({f"{NODE_ID}{SEP}{p}": a for p, a in request.agent_answers.items()})
        # Its Storage inputs are fed by their mounts: seeded, so the run counts them as wired.
        inputs = {**{name: None for name in storage}, **request.inputs}
        return type_key, types, inputs, mounts, scratch

    async def _watch(self, id: int, slug: str, run_id: str, queue: asyncio.Queue, request: TestRequest,
                     drafts: list[DraftNodeType], mounts: list | None, scratch: Path | None) -> None:
        try:
            try:
                while await queue.get() is not None:
                    pass
            finally:
                self.manager.unsubscribe(run_id, queue)
            fields: dict[str, Any] = {}
            try:
                status, fields = await self._result(run_id, request, drafts)
            except Exception:  # noqa: BLE001 - the test still ends, and the Operator still hears of it
                log.exception("test %s: could not read its run %s", id, run_id)
                status, fields = "error", {"error": "TeamAI could not read the test's result"}
            await self._end(id, slug, run_id, status, **fields, **self._written(mounts, scratch))
        finally:  # however it ends, a cancel included
            if scratch is not None:
                _remove_scratch(scratch)

    @staticmethod
    def _written(mounts: list | None, scratch: Path | None) -> dict[str, Any]:
        """The `written` field of a test's end (none when its node has no Storage); its scratch
        folders are removed once listed."""
        try:
            if mounts is None:
                return {}
            from app.library.test_storage import scratch_listing

            return {"written": scratch_listing(mounts)}
        finally:
            if scratch is not None:
                _remove_scratch(scratch)

    async def _result(self, run_id: str, request: TestRequest, drafts: list[DraftNodeType]) -> tuple[str, dict]:
        """The test's end from its run's events. A box's outputs are those of the inner nodes its
        outputs name; its log lines and a node's error say which inner node, by its path."""
        events = await self.run_store.events(run_id)
        record = await self.run_store.get_run(run_id)
        box = NODE_ID in record.boxes  # a master node under test, unpacked
        finished: dict[str, dict] = {}
        node_error = run_error = None
        lines: list[str] = []
        for e in events:
            if e.type == "run_finished":
                run_error = e.payload.get("error") or e.payload.get("reason")
                continue
            if e.node_id != NODE_ID and not (box and (e.node_id or "").startswith(NODE_ID + SEP)):
                continue
            where = f"{e.node_id[len(NODE_ID + SEP):]}: " if box else ""
            if e.type == "node_finished":
                finished[e.node_id] = e.payload.get("outputs") or {}
            elif e.type == "node_failed":
                node_error = where + str(e.payload.get("error"))
            elif e.type == "log":
                level = e.payload.get("level", "info")
                prefix = where + ("" if level == "info" else f"{level}: ")
                lines += [prefix + line for line in (str(e.payload.get("message", "")).splitlines() or [""])]
        if box:
            sources = record.boxes.get(NODE_ID, {}).get("outputs", {})
            raw = None if any(nid not in finished for nid, _ in sources.values()) else {
                name: finished[nid][port] for name, (nid, port) in sources.items() if port in finished[nid]}
        else:
            raw = finished.get(NODE_ID)
        outputs = None if raw is None else {
            port: await self.run_store.get_blob(run_id, v["$blob"]) if deref(v) else v for port, v in raw.items()}
        # None: not recorded (a library node's approved network, or a draft granted this machine's).
        watched = [d for d in drafts if not d.granted]
        reached = merge_reached(d.reached or [] for d in watched) if watched else None
        fields: dict[str, Any] = {"log": "\n".join(lines[-LOG_LINES:]), "reached": reached, "cost": record.cost}
        if outputs is None:
            fields["error"] = node_error or run_error or f"the run ended {record.status} before the node finished"
            return "error", fields
        checks = await evaluate(request.expected, outputs)
        if reached is not None and (sites := check_reached(request.sites, reached)) is not None:
            checks.append(sites)
        dumped = [c.model_dump(mode="json", by_alias=True, exclude_unset=True) for c in checks]
        if len(json.dumps(dumped)) > MAX_STORED_BYTES:  # matched on the full values; the record keeps less
            share = MAX_STORED_BYTES // len(dumped) - 2  # each check's share, less the list's commas
            dumped = [{**c, "actual": _clipped(c.get("actual"), share - len(json.dumps({**c, "actual": None})))}
                      for c in dumped]
        fields.update(outputs=_fit(outputs), checks=dumped)
        return ("passed" if all(c.ok for c in checks) else "failed"), fields

    async def _end(self, id: int, slug: str, run_id: str, status: str, **fields: Any) -> None:
        """Record a test's end and wake the Operator, exactly once per test."""
        try:
            await self.run_store.test_update(id, status=status, finished_at=self.clock(), **fields)
        finally:
            await self._wake(slug, run_id, id, status)

    async def _wake(self, slug: str, run_id: str, id: int, status: str, reason: str | None = None) -> None:
        try:
            mode = (await self.run_store.get_workflow_settings(slug))["operator_mode"]
            value = {"test_id": id, "status": status}
            if reason:
                value["reason"] = reason
            await self.wake.enqueue(slug, run_id, TEST_END, None, value, mode)
        except Exception:  # noqa: BLE001 - the record holds the result; get_test still reads it
            log.exception("test %s: could not wake the Operator", id)
