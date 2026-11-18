"""The pod lifecycle loop: running estimates, stop retries and the page, billing each pod once, the
startup sweep of pods named for this install, and stopping a run's pods when it ends. RunPod is faked
with httpx.MockTransport; the clock is fake."""

import asyncio
import json
from datetime import datetime, timezone

import httpx
import pytest
from pydantic import BaseModel

from sandbox_fake import _keys
from app.engine.graph import Edge, Node, Workflow
from app.engine.limits import RunLimits
from app.engine.runner import RunManager
from app.nodes.base import NodeType, Port
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.operator.escalation import EscalationService
from app.pods.manager import PodError, PodManager, pod_name
from app.providers.catalog import Catalog
from app.services.catalog import ServiceCatalog
from app.store.runs import RunStore
from app.store.secrets import SecretStore
from app.store.workflows import WorkflowStore

KEY = "rpa_TESTKEY000"
MODELS = "providers:\n  p: {kind: fake}\nmodels:\n  - {id: m, provider: p, input_per_m: 0.1}\n"
SERVICES = """
providers:
  runpod: {title: RunPod, kind: runpod, key: RUNPOD_API_KEY}
services:
  runpod-gpu: {charge: hour, price: 0.69, provider: runpod, gpu: {type: NVIDIA A40}}
"""
SPEC = {"image": "img:1"}
HOUR = 3600.0


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeTg:
    def __init__(self):
        self.sent = []

    async def send(self, text, *, slug=None, escalation_id=None, run_id=None, buttons=None):
        self.sent.append({"text": text, "buttons": buttons})
        return len(self.sent)


class FakeRunPod:
    """Pods by id (each GET walks a new pod to RUNNING), the pod list, and bills by pod id."""

    def __init__(self):
        self.requests: list[tuple[str, str]] = []
        self.pods: dict[str, dict] = {}
        self.cost = 0.50
        # pod id -> totalAmount, or a list read in turn (the last one stays): a bill that grows
        # between reads. No entry = no billing record yet.
        self.bills: dict[str, float | list[float]] = {}
        self.bill_fails = False  # billing reads answer 500
        self.delete_fails = False
        self.limited: set[str] = set()  # pod ids whose calls answer 429
        self.lose_create = False  # make the pod, but answer 500
        self.create_no_id = False  # make the pod, but answer 201 without its id
        self._n = 0

    def add(self, name, status="RUNNING", created="2026-11-18T10:00:00Z", pid=None):
        self._n += 1
        pid = pid or f"pod-test-{self._n}"
        pod = {"id": pid, "status": status, "cost": self.cost, "createdAt": created}
        if name is not None:
            pod["name"] = name
        self.pods[pid] = pod
        return pid

    async def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append((req.method, req.url.path))
        path = req.url.path.removeprefix("/v2")
        if path == "/billing/pods":
            pid = req.url.params["podId"]
            if pid in self.limited:
                return httpx.Response(429, json={"title": "Too Many Requests"})
            if self.bill_fails:
                return httpx.Response(500, json={"title": "Internal"})
            bill = self.bills.get(pid)
            if isinstance(bill, list):
                bill = bill.pop(0) if len(bill) > 1 else bill[0]
            records = [{"podId": pid, "totalAmount": bill}] if bill is not None else []
            return httpx.Response(200, json={"records": records})
        if req.method == "POST" and path == "/pods":
            body = json.loads(req.content)
            pid = self.add(body["name"], status="RUNNING")
            if self.lose_create:
                return httpx.Response(500, json={"title": "Internal"})
            if self.create_no_id:
                return httpx.Response(201, json={k: v for k, v in self.pods[pid].items() if k != "id"})
            return httpx.Response(201, json=self.pods[pid])
        if req.method == "GET" and path == "/pods":
            return httpx.Response(200, json={"pods": list(self.pods.values())})
        if path.startswith("/pods/"):
            pid = path.removeprefix("/pods/")
            if pid in self.limited:
                return httpx.Response(429, json={"title": "Too Many Requests"})
            pod = self.pods.get(pid)
            if req.method == "GET":
                return httpx.Response(404) if pod is None else httpx.Response(200, json=pod)
            if req.method == "DELETE":
                if self.delete_fails:
                    return httpx.Response(500, json={"title": "Internal"})
                self.pods.pop(pid, None)
                return httpx.Response(204)
        return httpx.Response(400, json={"title": "unexpected"})

    def bill_reads(self):
        return [p for m, p in self.requests if p == "/v2/billing/pods"]

    def deletes(self, pid=None):
        return [p for m, p in self.requests if m == "DELETE" and (pid is None or p.endswith(f"/{pid}"))]


class _Cfg(BaseModel):
    pass


class Blocker(NodeType):
    """Waits until the run is stopped: a node holding a pod."""
    name = "blocker"
    family = "test"
    title = "Blocker"
    outputs = [Port("result", "text")]
    Config = _Cfg

    async def run(self, ctx, inputs, config):
        await asyncio.Event().wait()


class Relay(NodeType):
    """Takes a value and then waits until the run is stopped: keeps the run live after its input node ends."""
    name = "relay"
    family = "test"
    title = "Relay"
    inputs = [Port("value", "any")]
    outputs = [Port("result", "text")]
    Config = _Cfg

    async def run(self, ctx, inputs, config):
        await asyncio.Event().wait()


class Finisher(NodeType):
    """Holds a pod until `release` is set, then finishes."""
    name = "finisher"
    family = "test"
    title = "Finisher"
    outputs = [Port("result", "text")]
    Config = _Cfg
    release: asyncio.Event | None = None

    async def run(self, ctx, inputs, config):
        await Finisher.release.wait()
        return {"result": "done"}


WF2 = Workflow(
    name="Flow", slug="flow",
    nodes=[Node(id="goal", type="goal", config={"objective": "o"}), Node(id="n", type="finisher"),
           Node(id="r", type="relay")],
    edges=[Edge(id="e1", source="n", source_port="result", target="r", target_port="value"),
           Edge(id="e2", source="r", source_port="result", target="goal", target_port="result")],
)

WF = Workflow(
    name="Flow", slug="flow",
    nodes=[Node(id="goal", type="goal", config={"objective": "o"}), Node(id="n", type="blocker")],
    edges=[Edge(id="e", source="n", source_port="result", target="goal", target_port="result")],
)


async def _until(pred, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not await pred():
            await asyncio.sleep(0.01)


class H:
    def __init__(self, tmp_path, store, manager, esc, limits, tg, clock, fake, services, secrets):
        self.tmp_path, self.store, self.manager, self.esc, self.limits, self.tg, self.clock, self.fake = (
            tmp_path, store, manager, esc, limits, tg, clock, fake)
        self.services, self.secrets = services, secrets
        self.pods = self.pod_manager()

    def pod_manager(self):
        """A PodManager wired as main wires it; a second one is TeamAI after a restart."""
        pods = PodManager(self.store, self.services, self.secrets, self.tmp_path / "data", clock=self.clock,
                          transport=httpx.MockTransport(self.fake), poll_s=0, start_timeout_s=600)
        pods.manager, pods.escalations, pods.limits = self.manager, self.esc, self.limits
        self.manager.pods = pods
        self.limits.pods = pods
        return pods

    async def live_run(self, wf=WF):
        record = await self.manager.start(wf)

        async def started():
            return any(e.type == "node_started" and e.node_id == "n" for e in await self.store.events(record.id))
        await _until(started)
        return record.id

    async def ended_run(self):
        return (await self.store.create_run(WF)).id

    async def pod(self, run_id):
        out = await self.pods.start(run_id, "flow", "n", 1, "runpod-gpu", dict(SPEC))
        return out["pod_id"], (await self.store.pod_by_pod_id(out["pod_id"]))["id"]

    async def finished(self, run_id):
        async def done():
            return not self.manager.is_live(run_id)
        await _until(done)
        return await self.store.get_run(run_id)

    async def later(self, seconds):
        self.clock.t += seconds
        await self.pods.tick()
        await self.limits.settle()


@pytest.fixture
async def h(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    await store.open()
    (tmp_path / "m.yaml").write_text(MODELS)
    (tmp_path / "s.yaml").write_text(SERVICES)
    services = ServiceCatalog(tmp_path / "s.yaml", tmp_path / "none.yaml")
    secrets = SecretStore(tmp_path / "secrets.json")
    secrets.set("RUNPOD_API_KEY", KEY)
    registry = Registry()
    register_builtin(registry)
    registry.register(Blocker())
    registry.register(Relay())
    registry.register(Finisher())
    manager = RunManager(registry, store, Catalog(tmp_path / "m.yaml"), _keys(), services)
    clock = Clock()
    tg = FakeTg()
    esc = EscalationService(store, tg, WorkflowStore(tmp_path / "wf"), manager.record_event, clock=clock)
    limits = RunLimits(store, manager, esc, clock=clock)
    manager.on_cost = limits.on_cost
    helper = H(tmp_path, store, manager, esc, limits, tg, clock, FakeRunPod(), services, secrets)

    async def finished(live, event):  # as main wires it
        try:
            await helper.pods.on_run_finished(live, event)
        finally:
            await limits.run_finished(live)

    manager.on_run_finished = finished
    yield helper
    await manager.shutdown()
    await limits.close()
    await esc.close()
    await store.close()


def _line(usage):
    return usage["services"]["runpod-gpu"]


async def test_estimate_counts_toward_live_run(h):
    run_id = await h.live_run()
    await h.pod(run_id)
    live = h.manager._live[run_id]
    await h.later(HOUR)
    assert live.cost == pytest.approx(0.50)
    await h.later(HOUR)
    assert live.cost == pytest.approx(1.00)
    assert (await h.store.get_run(run_id)).cost == pytest.approx(1.00)
    assert _line(live.usage[("n", 1)]) == {"quantity": pytest.approx(2.0), "cost": pytest.approx(1.00)}
    await h.pods.tick()  # nothing new: nothing counted twice
    assert live.cost == pytest.approx(1.00)
    await h.manager.stop(run_id, "stopped by you")
    await h.finished(run_id)
    [step] = await h.store.node_history("flow", "n")
    assert _line(step["usage"]) == {"quantity": pytest.approx(2.0), "cost": pytest.approx(1.00)}


async def test_node_finishing_during_the_charge_gets_the_cost_on_its_step(h):
    Finisher.release = asyncio.Event()
    run_id = await h.live_run(WF2)
    await h.pod(run_id)
    real = h.store.pod_charge

    async def charge(*a, **kw):
        Finisher.release.set()  # the node ends while the charge is written

        async def stored():
            return bool(await h.store.node_history("flow", "n"))
        await _until(stored)
        return await real(*a, **kw)

    h.store.pod_charge = charge
    h.clock.t += HOUR
    await h.pods.tick()
    h.store.pod_charge = real
    assert h.manager.is_live(run_id)
    assert h.manager._live[run_id].cost == pytest.approx(0.50)
    assert (await h.store.get_run(run_id)).cost == pytest.approx(0.50)
    [step] = await h.store.node_history("flow", "n")
    assert _line(step["usage"]) == {"quantity": pytest.approx(1.0), "cost": pytest.approx(0.50)}


async def test_estimate_reaches_ceiling(h):
    await h.store.set_limits("flow", None, 0.75, "owner")
    run_id = await h.live_run()
    pod_id, rec_id = await h.pod(run_id)
    await h.later(HOUR)
    assert h.manager.is_live(run_id)
    await h.later(HOUR)
    run = await h.finished(run_id)
    assert run.status == "stopped" and run.stop_reason == "ceiling of $0.75 reached"
    assert pod_id not in h.fake.pods  # the run's end stopped its pod
    assert (await h.store.pod_get(rec_id))["status"] == "stopped"


async def test_failed_stop_retries_then_pages_once(h):
    run_id = await h.ended_run()
    pod_id, rec_id = await h.pod(run_id)
    h.fake.delete_fails = True
    assert await h.pods.stop(rec_id) is False
    rec = await h.store.pod_get(rec_id)
    assert rec["status"] == "stopping" and rec["stop_failing_since"] == 1000.0
    await h.later(299)
    assert len(h.fake.deletes(pod_id)) == 2  # retried
    assert h.tg.sent == []
    await h.later(1)
    assert len(h.fake.deletes(pod_id)) == 3
    [page] = h.tg.sent
    assert page["text"].split("\n")[0] == (
        f"[flow] TeamAI could not stop RunPod pod {pod_id} for flow run #{run_id[:4]}: "
        "stop it in the RunPod console.")
    assert page["buttons"] == [("Acknowledge", "ack:1")]
    assert (await h.store.pod_get(rec_id))["paged"] == 1
    await h.later(600)
    assert len(h.tg.sent) == 1  # paged once; the page's own reminders are the pager's
    assert len(h.fake.deletes(pod_id)) == 4  # still retried while the pod exists
    h.fake.delete_fails = False
    await h.later(60)
    rec = await h.store.pod_get(rec_id)
    assert rec["status"] == "stopped" and rec["stop_failing_since"] is None
    assert pod_id not in h.fake.pods


async def test_rate_limit_skips_only_that_pod(h):
    run_a, run_b = await h.ended_run(), await h.ended_run()
    pod_a, rec_a = await h.pod(run_a)
    pod_b, rec_b = await h.pod(run_b)
    h.fake.delete_fails = True
    await h.pods.stop(rec_a)
    await h.pods.stop(rec_b)
    h.fake.delete_fails = False
    h.fake.limited = {pod_a}
    await h.later(60)
    assert (await h.store.pod_get(rec_a))["status"] == "stopping"
    assert (await h.store.pod_get(rec_b))["status"] == "stopped"


async def test_settle_replaces_estimate_once(h):
    run_id = await h.live_run()
    pod_id, rec_id = await h.pod(run_id)
    live = h.manager._live[run_id]
    await h.later(HOUR)
    await h.later(HOUR)
    assert live.cost == pytest.approx(1.00)
    assert await h.pods.stop(rec_id)  # the node ends its pod early and keeps running
    await h.later(60)  # no bill yet: the estimate stands, the run's cost is pending
    assert live.cost == pytest.approx(1.00)
    assert not (await h.store.pod_get(rec_id))["settled"]
    h.fake.bills[pod_id] = 0.93
    await h.later(HOUR)  # the first read: a bill may still be growing, so it is read again
    assert live.cost == pytest.approx(1.00)
    await h.later(HOUR)  # an hour later it agrees: settled
    assert live.cost == pytest.approx(0.93)
    assert (await h.store.get_run(run_id)).cost == pytest.approx(0.93)
    rec = await h.store.pod_get(rec_id)
    assert rec["settled"] == 1 and rec["billed"] == pytest.approx(0.93) and rec["counted"] == pytest.approx(0.93)
    await h.later(60)
    assert live.cost == pytest.approx(0.93)
    assert (await h.store.get_run(run_id)).cost == pytest.approx(0.93)
    await h.manager.stop(run_id, "stopped by you")
    await h.finished(run_id)
    assert (await h.store.get_run(run_id)).cost == pytest.approx(0.93)
    [step] = await h.store.node_history("flow", "n")
    assert _line(step["usage"]) == {"quantity": pytest.approx(2.0), "cost": pytest.approx(0.93)}


async def test_settle_after_the_run_ended(h):
    run_id = await h.live_run()
    pod_id, rec_id = await h.pod(run_id)
    await h.later(HOUR)
    await h.manager.stop(run_id, "stopped by you")  # the run's end stops the pod
    await h.finished(run_id)
    await h.later(HOUR)  # the tail since the last tick is counted, up to the stop
    assert (await h.store.get_run(run_id)).cost == pytest.approx(0.50)
    h.fake.bills[pod_id] = 0.47
    await h.later(HOUR)
    await h.later(HOUR)
    assert (await h.store.get_run(run_id)).cost == pytest.approx(0.47)
    [step] = await h.store.node_history("flow", "n")
    assert _line(step["usage"]) == {"quantity": pytest.approx(1.0), "cost": pytest.approx(0.47)}


async def test_no_bill_after_24h_estimate_stands_with_warning(h):
    run_id = await h.live_run()
    pod_id, rec_id = await h.pod(run_id)
    await h.later(HOUR)
    await h.manager.stop(run_id, "stopped by you")
    await h.finished(run_id)
    stopped_at = (await h.store.pod_get(rec_id))["stopped_at"]
    h.clock.t = stopped_at + 24 * HOUR - 1
    await h.pods.tick()
    assert not (await h.store.pod_get(rec_id))["settled"]
    h.clock.t = stopped_at + 24 * HOUR
    await h.pods.tick()
    rec = await h.store.pod_get(rec_id)
    assert rec["settled"] == 1 and rec["billed"] is None
    assert (await h.store.get_run(run_id)).cost == pytest.approx(0.50)
    [step] = await h.store.node_history("flow", "n")
    assert step["usage"]["warnings"] == [f"RunPod sent no bill for pod {pod_id}; the estimate stands"]
    h.fake.bills[pod_id] = 0.40  # too late: a settled pod is never read again
    await h.later(60)
    assert (await h.store.get_run(run_id)).cost == pytest.approx(0.50)


async def _ended_pod(h, hours=2):
    """A pod that ran `hours` at $0.50/h for a run that has ended; returns (run, pod id, record, stop time)."""
    run_id = await h.live_run()
    pod_id, rec_id = await h.pod(run_id)
    await h.later(hours * HOUR)
    await h.manager.stop(run_id, "stopped by you")
    await h.finished(run_id)
    await h.pods.tick()
    return run_id, pod_id, rec_id, (await h.store.pod_get(rec_id))["stopped_at"]


async def test_partial_bill_waits_for_two_reads_that_agree(h):
    run_id, pod_id, rec_id, stopped = await _ended_pod(h)
    assert (await h.store.get_run(run_id)).cost == pytest.approx(1.00)  # the estimate
    h.fake.bills[pod_id] = [0.69, 1.38, 1.38]  # the first read is a bill still being written
    h.clock.t = stopped + HOUR - 1
    await h.pods.tick()
    assert h.fake.bill_reads() == []  # not read until an hour after the stop
    h.clock.t = stopped + HOUR
    await h.pods.tick()
    rec = await h.store.pod_get(rec_id)
    assert len(h.fake.bill_reads()) == 1 and not rec["settled"]
    assert rec["bill_amount"] == pytest.approx(0.69) and rec["bill_read_at"] == stopped + HOUR
    assert (await h.store.get_run(run_id)).cost == pytest.approx(1.00)  # the estimate stands meanwhile
    await h.later(60)
    assert len(h.fake.bill_reads()) == 1  # one read an hour
    h.clock.t = stopped + 2 * HOUR
    await h.pods.tick()
    assert not (await h.store.pod_get(rec_id))["settled"]  # 1.38 is not 0.69: read again
    h.pods = h.pod_manager()  # a restart keeps the last read
    h.clock.t = stopped + 3 * HOUR
    await h.pods.tick()
    rec = await h.store.pod_get(rec_id)
    assert rec["settled"] == 1 and rec["billed"] == pytest.approx(1.38) and rec["counted"] == pytest.approx(1.38)
    assert (await h.store.get_run(run_id)).cost == pytest.approx(1.38)
    [step] = await h.store.node_history("flow", "n")
    assert _line(step["usage"]) == {"quantity": pytest.approx(2.0), "cost": pytest.approx(1.38)}
    await h.later(2 * HOUR)
    assert len(h.fake.bill_reads()) == 3
    assert (await h.store.get_run(run_id)).cost == pytest.approx(1.38)


async def test_bill_that_keeps_changing_settles_at_the_last_read_after_24h(h):
    run_id, pod_id, rec_id, stopped = await _ended_pod(h)
    h.fake.bills[pod_id] = [round(0.90 + 0.01 * i, 2) for i in range(30)]
    for hour in range(1, 24):
        h.clock.t = stopped + hour * HOUR
        await h.pods.tick()
    assert not (await h.store.pod_get(rec_id))["settled"]
    h.clock.t = stopped + 24 * HOUR
    await h.pods.tick()
    rec = await h.store.pod_get(rec_id)
    assert rec["settled"] == 1 and rec["billed"] == pytest.approx(1.13)  # the 24th read
    assert (await h.store.get_run(run_id)).cost == pytest.approx(1.13)
    [step] = await h.store.node_history("flow", "n")
    assert "warnings" not in step["usage"] or step["usage"]["warnings"] == []


@pytest.mark.parametrize("why", ["error", "no key", "no provider"])
async def test_unreadable_bill_still_settles_at_24h(h, why):
    run_id, pod_id, rec_id, stopped = await _ended_pod(h, hours=1)
    if why == "error":
        h.fake.bill_fails = True
    elif why == "no key":
        h.secrets.delete("RUNPOD_API_KEY")
    else:
        del h.services.providers["runpod"]
    for k in range(1, 19):  # three hours of ticks, ten minutes apart
        h.clock.t = stopped + k * 600
        await h.pods.tick()
    assert len(h.fake.bill_reads()) == (3 if why == "error" else 0)  # tried once an hour, no more
    h.clock.t = stopped + 24 * HOUR
    await h.pods.tick()
    rec = await h.store.pod_get(rec_id)
    assert rec["settled"] == 1 and rec["billed"] is None
    assert (await h.store.get_run(run_id)).cost == pytest.approx(0.50)
    [step] = await h.store.node_history("flow", "n")
    assert step["usage"]["warnings"] == [f"RunPod sent no bill for pod {pod_id}; the estimate stands"]


async def test_sweep_adopts_named_pod_with_no_record(h):
    run_id = await h.ended_run()
    pid = h.fake.add(pod_name(h.pods.install_id, run_id), created="2026-11-18T10:00:00Z")
    created = datetime(2026, 11, 18, 10, tzinfo=timezone.utc).timestamp()
    h.fake.bills[pid] = 0.25
    await h.pod_manager().sweep()
    assert pid not in h.fake.pods
    [rec] = await h.store.pods_where(run_id=run_id)
    assert rec["pod_id"] == pid and rec["status"] == "stopped" and rec["started_at"] == created
    await h.later(HOUR)
    await h.later(HOUR)
    assert (await h.store.pod_get(rec["id"]))["settled"] == 1
    assert (await h.store.get_run(run_id)).cost == pytest.approx(0.25)


async def test_sweep_finishes_stops_of_runs_that_died(h):
    run_a, run_b = await h.ended_run(), await h.ended_run()
    pod_a, rec_a = await h.pod(run_a)  # running when TeamAI went down
    h.fake.lose_create = True
    with pytest.raises(PodError):
        await h.pod(run_b)  # made on RunPod, the answer lost: no pod id on the record
    h.fake.lose_create = False
    [amb] = await h.store.pods_where(run_id=run_b)
    assert amb["status"] == "stopping" and amb["pod_id"] is None
    h.fake.delete_fails = True
    pods = h.pod_manager()
    await pods.sweep()
    assert {p["service"] for p in pods.running_for_run(run_a)} == {"runpod-gpu"}  # restored, still stopping
    assert len(pods.running_for_run(run_b)) == 1
    h.fake.delete_fails = False
    await pods.tick()
    assert h.fake.pods == {}
    assert (await h.store.pod_get(rec_a))["status"] == "stopped"
    amb = await h.store.pod_get(amb["id"])
    assert amb["status"] == "stopped" and amb["pod_id"] is not None
    assert pods.running_for_run(run_a) == pods.running_for_run(run_b) == []


async def test_create_answer_with_no_id_is_found_by_name_and_stopped(h):
    run_id = await h.ended_run()
    h.fake.create_no_id = True
    with pytest.raises(PodError, match="no pod id"):
        await h.pod(run_id)
    [rec] = await h.store.pods_where(run_id=run_id)
    assert rec["status"] == "stopping" and rec["pod_id"] is None  # RunPod made it: it holds the slot
    with pytest.raises(PodError, match="already has a RunPod pod running"):
        await h.pod(run_id)
    [pod_id] = h.fake.pods
    await h.later(60)
    rec = await h.store.pod_get(rec["id"])
    assert rec["pod_id"] == pod_id and rec["status"] == "stopped"
    assert h.fake.pods == {}


async def test_ambiguous_create_with_no_pod_settles_unbilled(h):
    run_id = await h.ended_run()
    h.fake.lose_create = True
    with pytest.raises(PodError):
        await h.pod(run_id)
    h.fake.pods.clear()  # RunPod never made it after all
    await h.later(60)
    await h.later(60)  # two scans without it, but only 120 s after the failed create
    [rec] = await h.store.pods_where(run_id=run_id)
    assert rec["status"] == "stopping" and rec["settled"] == 0
    await h.later(60)  # 180 s: absence confirmed
    [rec] = await h.store.pods_where(run_id=run_id)
    assert rec["status"] == "stopped" and rec["settled"] == 1 and rec["billed"] is None
    assert not [r for r in h.fake.requests if r[1].startswith("/v2/billing")]


async def test_two_early_empty_scans_do_not_settle(h):
    run_id = await h.ended_run()
    h.fake.lose_create = True
    with pytest.raises(PodError):
        await h.pod(run_id)
    h.fake.pods.clear()
    await h.pods.tick()
    await h.pods.tick()
    [rec] = await h.store.pods_where(run_id=run_id)
    assert rec["status"] == "stopping" and rec["settled"] == 0
    assert len(h.pods.running_for_run(run_id)) == 1  # still holds the run's pod slot
    with pytest.raises(PodError, match="already has a RunPod pod running"):
        await h.pod(run_id)
    h.clock.t += 600
    await h.pods.tick()  # a third scan without it, past 180 s: absence confirmed
    assert (await h.store.pod_get(rec["id"]))["status"] == "stopped"


async def test_late_listed_pod_is_adopted_and_billed_while_run_live(h):
    run_id = await h.live_run()
    h.fake.lose_create = True
    with pytest.raises(PodError):
        await h.pod(run_id)
    h.fake.lose_create = False
    hidden = dict(h.fake.pods)
    h.fake.pods.clear()  # RunPod's list does not show it yet
    await h.later(60)
    [rec] = await h.store.pods_where(run_id=run_id)
    assert rec["status"] == "stopping" and rec["pod_id"] is None
    h.fake.pods.update(hidden)  # now it does
    [pod_id] = hidden
    await h.later(60)
    rec = await h.store.pod_get(rec["id"])
    assert rec["pod_id"] == pod_id and rec["status"] == "stopped"
    assert pod_id not in h.fake.pods
    live = h.manager._live[run_id]
    await h.later(60)  # no bill yet: estimated from its start to the stop
    assert live.cost == pytest.approx(0.50 * 120 / HOUR)
    h.fake.bills[pod_id] = 0.02
    await h.later(HOUR)
    await h.later(HOUR)
    assert live.cost == pytest.approx(0.02)
    assert (await h.store.pod_get(rec["id"]))["settled"] == 1


async def test_sweep_ignores_foreign_pods(h):
    run_id = await h.ended_run()
    h.fake.add(f"teamai-0123456789abcdef-{run_id}")  # another install's
    h.fake.add("my own pod")
    h.fake.add(None)  # no name at all
    h.fake.add(f"teamai-{h.pods.install_id}-")  # our prefix, no run id
    await h.pod_manager().sweep()
    assert h.fake.deletes() == []
    assert len(h.fake.pods) == 4
    assert await h.store.pods_where() == []


async def test_run_end_stops_pods(h):
    run_id = await h.live_run()
    pod_id, rec_id = await h.pod(run_id)
    await h.manager.stop(run_id, "stopped by you")
    await h.finished(run_id)
    assert pod_id not in h.fake.pods
    assert (await h.store.pod_get(rec_id))["status"] == "stopped"


async def test_run_end_stops_a_named_pod_its_record_lost(h):
    run_id = await h.live_run()
    h.fake.lose_create = True
    with pytest.raises(PodError):
        await h.pod(run_id)
    h.fake.lose_create = False
    assert len(h.fake.pods) == 1
    await h.manager.stop(run_id, "stopped by you")
    await h.finished(run_id)
    assert h.fake.pods == {}
    [rec] = await h.store.pods_where(run_id=run_id)
    assert rec["status"] == "stopped" and rec["pod_id"] is not None


def test_history_cost_pending(client):
    store = client.app.state.run_store
    run_id = client.portal.call(store.create_run, WF).id

    def pending():
        [row] = client.get("/api/runs", params={"workflow": "flow"}).json()
        return row["cost_pending"]

    assert pending() is False
    rec_id = client.portal.call(store.pod_add, run_id, "flow", "n", 1, "runpod-gpu", "runpod", "stopped", 1.0)
    assert pending() is True
    client.portal.call(lambda: store.pod_update(rec_id, settled=1))
    assert pending() is False


async def test_run_loop_ticks_pods_then_limits(h):
    order = []

    async def pod_tick():
        order.append("pods")

    async def limits_tick():
        order.append("limits")
        if len(order) >= 4:
            raise asyncio.CancelledError

    h.pods.tick, h.limits.tick = pod_tick, limits_tick
    with pytest.raises(asyncio.CancelledError):
        await h.pods.run_loop(every_s=0)
    assert order == ["pods", "limits", "pods", "limits"]


async def test_old_pods_table_gets_the_bill_columns(tmp_path):
    import aiosqlite

    path = tmp_path / "old.sqlite"
    async with aiosqlite.connect(path) as db:
        await db.execute(
            "CREATE TABLE pods (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,"
            " workflow_slug TEXT NOT NULL, node_id TEXT NOT NULL, iteration INTEGER, service TEXT NOT NULL,"
            " provider TEXT NOT NULL, pod_id TEXT, status TEXT NOT NULL, rate REAL, started_at REAL,"
            " stopped_at REAL, counted REAL NOT NULL DEFAULT 0, billed REAL, settled INTEGER NOT NULL DEFAULT 0,"
            " stop_failing_since REAL, paged INTEGER NOT NULL DEFAULT 0, last_error TEXT)")
        await db.execute("INSERT INTO pods (run_id, workflow_slug, node_id, service, provider, status)"
                         " VALUES ('r', 'flow', 'n', 'runpod-gpu', 'runpod', 'stopped')")
        await db.commit()
    store = RunStore(path)
    await store.open()
    try:
        assert await store.pod_update(1, bill_amount=0.69, bill_read_at=5.0)
        rec = await store.pod_get(1)
        assert rec["bill_amount"] == pytest.approx(0.69) and rec["bill_read_at"] == 5.0
    finally:
        await store.close()
