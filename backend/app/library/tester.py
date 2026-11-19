"""Node tests: run one node on its own, with the Operator's inputs, and match what it answers.

A test is a one-node run through the RunManager (kind "test"), so budget and ceiling, the write gate,
pod cleanup and run history apply as to any run. A test that would hand the node a key or call a
paid service waits for the owner's decision first. The Operator is told every end with one wake.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Sequence

from pydantic import ValidationError

from app.engine.graph import Node, Workflow
from app.library.node import DraftNodeType, LibraryNodeType
from app.library.node_tests import TestRequest, check_reached, evaluate, spec_hash
from app.library.proposals import PAGE_RESERVE, TITLE_MAX, _flat, _money
from app.library.spec import LibrarySpec, MasterSpec
from app.nodes.builtin.operator import TEST_END
from app.operator.escalation import MAX_TEXT, clip
from app.services.local import test_problem, where
from app.store.runs import deref

if TYPE_CHECKING:
    from app.library.test_storage import StorageRead

log = logging.getLogger(__name__)

MAX_OPEN = 3  # tests of one workflow running or waiting for the owner at once
MAX_INPUT_BYTES = 256 * 1024  # a test's inputs, as JSON
MAX_STORED_BYTES = 256 * 1024  # what is kept of the actual outputs (and of the checks), as JSON
LOG_LINES = 200  # the tail of the node's log a test keeps
KEEP_S = 30 * 24 * 3600  # a test record is kept this long, longer while a pending proposal names it
NODE_ID = "test"
SERVICES_MAX = 1500
UNREVIEWED = "Unreviewed code. Its outputs and log go back to the Operator."
RESTARTED = "TeamAI restarted before the test ended"
SCRATCH_DIR = "test-scratch"  # under data_dir: each test's scratch Storage folders, thrown away at its end
WHERE = {"managed": "managed folder", "folder": "a folder you chose"}


def _asks_local(spec: LibrarySpec) -> bool:
    """Whether the spec asks for the home network or ports of this machine."""
    return spec.lan or bool(spec.host_ports)


def _has_storage(spec: LibrarySpec) -> bool:
    return any(p.type == "storage" for p in spec.inputs)


def _remove_scratch(path: Path) -> None:
    from app.library.test_storage import remove_scratch  # it imports TestError from here

    remove_scratch(path)


class TestError(ValueError):
    """A test refused: the message is shown to the Operator."""

    __test__ = False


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

    def _target(self, request: TestRequest) -> tuple[LibrarySpec, str | None]:
        """The spec under test, and the registered type key of a library version (None for a draft)."""
        target = request.target
        if target.spec is not None:
            return target.spec, None
        ref = target.library
        try:
            version = self.library.get(ref.name, ref.version)
        except (KeyError, ValueError):
            raise TestError(f"library node {ref.name} has no version {ref.version}") from None
        if isinstance(version.spec, MasterSpec):
            raise TestError(f"{version.type_key} is a master node, not a single node")
        try:
            self.registry.get(version.type_key)
        except KeyError:
            raise TestError(f"{version.type_key} is not loaded in this TeamAI") from None
        return version.spec, version.type_key

    def _check(self, request: TestRequest, spec: LibrarySpec) -> None:
        names = {p.name for p in spec.inputs}
        if unknown := sorted(set(request.inputs) - names):
            raise TestError(f"{spec.title} has no input {unknown[0]}")
        try:
            size = len(json.dumps(request.inputs))
        except (TypeError, ValueError) as exc:
            raise TestError(f"inputs are not JSON: {exc}") from None
        if size > MAX_INPUT_BYTES:
            raise TestError(f"test inputs are at most {MAX_INPUT_BYTES // 1024} KB as JSON")
        outputs = {p.name for p in spec.outputs}
        if unknown := sorted(set(request.expected) - outputs):
            raise TestError(f"{spec.title} has no output {unknown[0]}")
        if request.target.spec is not None and _asks_local(spec) and request.sites is not None:
            raise TestError("a draft given the home network or this machine's ports reaches the internet "
                            "as an approved node does, not through the sites proxy: its sites cannot be "
                            "checked, leave sites out")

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

    def _resolve_storage(self, slug: str, spec: LibrarySpec, request: TestRequest, scratch_root: Path | None):
        """The test's mounts and the real folders it reads, checked as the runner checks them (the
        workflow as it is now: it may have changed since the test was asked for)."""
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
        return resolve_storage(spec=spec, named=request.storage, workflow=workflow, registry=self.registry,
                               settings=self.manager.settings, code_gate=self.manager.code_gate,
                               scratch_root=scratch_root, title=spec.title)

    def _check_storage(self, slug: str, spec: LibrarySpec, request: TestRequest) -> list:
        """The real folders the test reads; TestError when its Storage cannot be given. The scratch
        folders made to check it are removed."""
        if not _has_storage(spec) and not request.storage:
            return []
        root = self._scratch_base() / f"check-{uuid.uuid4().hex}"
        try:
            return self._resolve_storage(slug, spec, request, root)[1]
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
            return [asdict(r) for r in self._resolve_storage(slug, spec, request, None)[1]]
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

    def approval_needed(self, spec: LibrarySpec, *, draft: bool = False, reads: Sequence[StorageRead] = ()) -> dict | None:
        """What makes the owner decide first: keys the node would be handed, a service with a key,
        a price above 0 or a RunPod provider, a real Storage folder it reads (`reads`), and for a
        draft the home network or this machine's ports (a library version was approved with its
        own). None for a free test."""
        cat = self.services
        keys = list(spec.secrets)
        needs = bool(spec.secrets)
        local = draft and _asks_local(spec)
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
        if not needs and not local and not reads:
            return None
        need: dict = {"keys": list(dict.fromkeys(keys)), "services": list(spec.services)}
        if local:
            need.update(lan=spec.lan, host_ports=sorted(spec.host_ports))
        if reads:
            need["storage"] = [asdict(r) for r in reads]
        return need

    def _service_text(self, sid: str) -> str:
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

    def _approval_text(self, slug: str, spec: LibrarySpec, need: dict) -> str:
        """The owner's page. The warning, what the draft asks of this machine and every key name are
        shown whole; the services are cut to whole entries (the rest counted). TestError when those
        alone overflow the page."""
        asks = ("Home network. " if need.get("lan") else "") + (
            f"This machine's ports: {', '.join(str(p) for p in need['host_ports'])}. " if need.get("host_ports") else "")
        if asks:
            asks += "Open internet, not only its sites. "
        asks += "".join(line + " " for line in self._overlaps(spec, need))
        asks += "".join(f"Reads your files: {r['port']} ← {_flat(r['title'], TITLE_MAX)} ({WHERE[r['kind']]}), "
                        "read-only. " for r in need.get("storage", ()))
        head = f"wants to test node {_flat(spec.title, TITLE_MAX)} on its own. {UNREVIEWED} {asks}"
        keys = f"Keys: {', '.join(need['keys']) or 'none'}. "
        tail = f"Budget and ceiling of {slug} apply."
        free = MAX_TEXT - PAGE_RESERVE - len(f"[{slug}] ") - len(head) - len(keys) - len(tail)
        if free < 0:
            raise TestError("too many keys or ports to show on one page: declare fewer or shorter secret "
                            "names, or fewer host_ports")
        room = min(SERVICES_MAX, free - len("Services: . "))
        parts = [self._service_text(s) for s in need["services"]]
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

    async def submit(self, slug: str, request: TestRequest) -> dict:
        spec, type_key = self._target(request)
        self._check(request, spec)
        if (problem := self._local_problem(spec)) is not None:
            raise TestError(problem)
        reads = self._check_storage(slug, spec, request)
        need = self.approval_needed(spec, draft=type_key is None, reads=reads)
        text = self._approval_text(slug, spec, need) if need else ""  # refused before anything is stored
        body = request.model_dump(mode="json", by_alias=True, exclude_unset=True)
        async with self._lock:
            if await self.run_store.test_open_count(slug) >= MAX_OPEN:
                raise TestError(f"{MAX_OPEN} tests of {slug} are running or waiting already: wait for one to end")
            id = await self.run_store.test_add(slug, body, spec_hash(spec), "waiting" if need else "running")
        if need:
            await self.escalations.open(slug, text, kind="test", ref=id)
            return {"id": id, "status": "waiting"}
        return {"id": id, "status": await self._start(id, slug, request, keys=False)}

    async def decide(self, id: int, approved: bool, via: str) -> bool:
        """The owner's decision on a waiting test; False when it is not waiting (already decided)."""
        async with self._lock:
            row = await self.run_store.test_get(id)
            if row is None or row["status"] != "waiting":
                return False
            now = self.clock()
            if approved:
                await self.run_store.test_update(id, status="running", decided_at=now, via=via)
            else:
                await self.run_store.test_update(id, status="rejected", decided_at=now, via=via, finished_at=now)
        try:
            await self.escalations.close_ref("test", id, via)
        except Exception:  # noqa: BLE001 - the decision stands: the test must still start or end
            log.exception("test %s: could not stop paging for it", id)
        slug = row["workflow_slug"]
        if not approved:
            await self._wake(slug, "", id, "rejected")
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
        draft: DraftNodeType | None = None
        mounts: list | None = None  # None: the node has no Storage
        scratch: Path | None = None
        try:
            spec, type_key = self._target(request)
            if _has_storage(spec) or request.storage:
                scratch = self._scratch_base() / str(id)
                mounts = self._resolve_storage(slug, spec, request, scratch)[0]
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
                draft = DraftNodeType(spec, id, self.envs, self.secrets, self.services, keys=keys, grants=keys)
                draft.storage_override = mounts
                type_key, types = draft.name, {draft.name: draft}
                if draft.granted:
                    await self.run_store.test_update(
                        id, granted={"lan": spec.lan, "host_ports": sorted(spec.host_ports)})
            wf = Workflow(name=f"{slug} test {id}", slug=slug, edges=[], nodes=[
                Node(id=NODE_ID, type=type_key, title=spec.title, config=request.config)])
            record = await self.manager.start(wf, inputs={NODE_ID: request.inputs}, types=types, kind="test")
        except Exception as exc:  # noqa: BLE001 - the test ends, the Operator is told why
            log.exception("test %s could not start", id)
            written = self._written(mounts, scratch)
            await self._end(id, slug, "", "error", error=clip(f"the test could not start: {exc}", 2000), **written)
            return "error"
        queue = self.manager.subscribe(record.id)  # before any await: the run has not started yet
        task = asyncio.create_task(self._watch(id, slug, record.id, queue, request, draft, mounts, scratch))
        self._watchers.add(task)
        task.add_done_callback(self._watchers.discard)
        await self.run_store.test_update(id, run_id=record.id)
        return "running"

    async def _watch(self, id: int, slug: str, run_id: str, queue: asyncio.Queue, request: TestRequest,
                     draft: DraftNodeType | None, mounts: list | None, scratch: Path | None) -> None:
        try:
            try:
                while await queue.get() is not None:
                    pass
            finally:
                self.manager.unsubscribe(run_id, queue)
            fields: dict[str, Any] = {}
            try:
                status, fields = await self._result(run_id, request, draft)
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

    async def _result(self, run_id: str, request: TestRequest, draft: DraftNodeType | None) -> tuple[str, dict]:
        events = await self.run_store.events(run_id)
        record = await self.run_store.get_run(run_id)
        outputs: dict | None = None
        node_error = run_error = None
        lines: list[str] = []
        for e in events:
            if e.node_id == NODE_ID and e.type == "node_finished":
                outputs = {port: await self.run_store.get_blob(run_id, v["$blob"]) if deref(v) else v
                           for port, v in (e.payload.get("outputs") or {}).items()}
            elif e.node_id == NODE_ID and e.type == "node_failed":
                node_error = e.payload.get("error")
            elif e.node_id == NODE_ID and e.type == "log":
                level = e.payload.get("level", "info")
                prefix = "" if level == "info" else f"{level}: "
                lines += [prefix + line for line in (str(e.payload.get("message", "")).splitlines() or [""])]
            elif e.type == "run_finished":
                run_error = e.payload.get("error") or e.payload.get("reason")
        # None: not recorded (a library node's approved network, or a draft granted this machine's).
        reached = None if draft is None or draft.granted else (draft.reached or [])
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

    async def _wake(self, slug: str, run_id: str, id: int, status: str) -> None:
        try:
            mode = (await self.run_store.get_workflow_settings(slug))["operator_mode"]
            await self.wake.enqueue(slug, run_id, TEST_END, None, {"test_id": id, "status": status}, mode)
        except Exception:  # noqa: BLE001 - the record holds the result; get_test still reads it
            log.exception("test %s: could not wake the Operator", id)
