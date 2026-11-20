"""RunLimits: the 80% heads-up, the budget ping and its answers, the ceiling stop."""

import asyncio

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
from app.providers.catalog import Catalog
from app.services.catalog import ServiceCatalog
from app.store.runs import RunStore
from app.store.workflows import WorkflowStore

MODELS = "providers:\n  p: {kind: fake}\nmodels:\n  - {id: m, provider: p, input_per_m: 0.1}\n"
SERVICES = "services:\n  dollar: {charge: unit, unit: dollar, price: 1.0}\n"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeTg:
    def __init__(self):
        self.sent = []

    async def send(self, text, *, slug=None, escalation_id=None, run_id=None, buttons=None):
        self.sent.append({"text": text, "buttons": buttons, "escalation_id": escalation_id})
        return len(self.sent)


class _Cfg(BaseModel):
    pass


class Spender(NodeType):
    """Spends whatever the test puts on its queue, until the run is stopped."""
    name = "spender"
    family = "test"
    title = "Spender"
    outputs = [Port("result", "text")]
    Config = _Cfg
    queue: asyncio.Queue | None = None

    async def run(self, ctx, inputs, config):
        while True:
            ctx.spend("dollar", await Spender.queue.get())


WF = Workflow(
    name="Flow", slug="flow",
    nodes=[Node(id="goal", type="goal", config={"objective": "o"}), Node(id="n", type="spender")],
    edges=[Edge(id="e", source="n", source_port="result", target="goal", target_port="result")],
)


async def _until(pred, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not await pred():
            await asyncio.sleep(0.01)


class H:
    """One live run of the spender, with its limits watcher and pager."""

    def __init__(self, store, manager, esc, limits, tg, clock):
        self.store, self.manager, self.esc, self.limits, self.tg, self.clock = (
            store, manager, esc, limits, tg, clock)
        self.run_id = None
        self.live = None

    async def start(self):
        Spender.queue = asyncio.Queue()
        record = await self.manager.start(WF)
        self.run_id = record.id
        self.live = self.manager._live[record.id]
        self.short = record.id[:4]

        async def started():
            return any(e.type == "node_started" for e in await self.store.events(record.id))
        await _until(started)

    async def spend(self, amount):
        target = self.live.cost + amount - 1e-9
        Spender.queue.put_nowait(amount)

        async def spent():
            return self.live.cost >= target
        await _until(spent)
        await self.limits.settle()

    async def finished(self):
        async def done():
            return not self.manager.is_live(self.run_id)
        await _until(done)
        return await self.store.get_run(self.run_id)

    async def ping_row(self):
        return (await self.store.budget_pings_for_run(self.run_id))[-1]

    def texts(self):
        return [s["text"] for s in self.tg.sent]


@pytest.fixture
async def h(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    await store.open()
    (tmp_path / "m.yaml").write_text(MODELS)
    (tmp_path / "s.yaml").write_text(SERVICES)
    registry = Registry()
    register_builtin(registry)
    registry.register(Spender())
    manager = RunManager(registry, store, Catalog(tmp_path / "m.yaml"), _keys(),
                         ServiceCatalog(tmp_path / "s.yaml", tmp_path / "none.yaml"))
    clock = Clock()
    tg = FakeTg()
    esc = EscalationService(store, tg, WorkflowStore(tmp_path / "wf"), manager.record_event, clock=clock)
    limits = RunLimits(store, manager, esc, clock=clock)
    manager.on_cost = limits.on_cost

    async def finished(live, event):
        await limits.run_finished(live)

    manager.on_run_finished = finished

    async def on_decision(kind, ref, keep, page=None):
        return await limits.answer(ref, keep, "telegram")

    esc.on_decision = on_decision
    helper = H(store, manager, esc, limits, tg, clock)
    yield helper
    await manager.shutdown()
    await limits.close()
    await esc.close()
    await store.close()


async def test_no_limits_no_pings(h):
    await h.start()
    await h.spend(100)
    assert h.tg.sent == []
    assert h.limits.open_ping(h.run_id) is None
    assert h.manager.is_live(h.run_id)


async def test_headsup_at_80_percent_once(h):
    await h.store.set_limits("flow", 10, None, "owner")
    await h.start()
    await h.spend(7)
    assert h.tg.sent == []
    await h.spend(1.10)
    assert h.texts() == [f"[flow] run #{h.short} has spent $8.10 of its $10.00 budget"]
    assert h.tg.sent[0]["buttons"] is None
    await h.spend(0.5)
    assert len(h.tg.sent) == 1


async def test_budget_ping_opens_and_repeats_hourly(h):
    await h.store.set_limits("flow", 10, 20, "owner")
    await h.start()
    await h.spend(10)
    pings = [s for s in h.tg.sent if s["buttons"]]
    assert len(pings) == 1
    row = await h.ping_row()
    assert row["status"] == "open" and row["budget_usd"] == 10
    assert pings[0]["buttons"] == [("Keep running", f"bud:a:{row['id']}"), ("Stop run", f"bud:r:{row['id']}")]
    assert pings[0]["text"].startswith(
        f"[flow] run #{h.short} reached its budget of $10.00 (spent $10.00). Ceiling: $20.00.\n")
    assert h.limits.open_ping(h.run_id) == {"id": row["id"], "budget_usd": 10, "spent": pytest.approx(10)}
    await h.spend(1.5)
    assert len([s for s in h.tg.sent if s["buttons"]]) == 1  # no second ping
    h.clock.t += 3600
    await h.esc.tick()
    last = h.tg.sent[-1]
    assert last["buttons"] and "Reminder 2" in last["text"]
    assert last["text"].startswith(f"[flow] run #{h.short} reached its budget of $10.00 (spent $11.50).")


async def test_no_ceiling_part_when_unset(h):
    await h.store.set_limits("flow", 10, None, "owner")
    await h.start()
    await h.spend(10)
    ping = [s for s in h.tg.sent if s["buttons"]][0]
    assert ping["text"].startswith(f"[flow] run #{h.short} reached its budget of $10.00 (spent $10.00).\n")


async def test_tick_retexts_open_ping(h):
    await h.store.set_limits("flow", 10, None, "owner")
    await h.start()
    await h.spend(10)
    h.live.cost += 2  # a cost the watcher was not told about (a pod's estimate, later)
    await h.limits.tick()
    row = (await h.store.esc_open(kind="budget"))[0]
    assert row["text"] == f"run #{h.short} reached its budget of $10.00 (spent $12.00)."


async def test_keep_running_stops_pings_until_ceiling(h):
    await h.store.set_limits("flow", 10, 20, "owner")
    await h.start()
    await h.spend(10)
    row = await h.ping_row()
    assert await h.limits.answer(row["id"], True, "telegram") is True
    assert (await h.ping_row())["status"] == "kept"
    assert h.limits.open_ping(h.run_id) is None
    n = len(h.tg.sent)
    h.clock.t += 3600
    await h.esc.tick()
    await h.spend(1)
    assert len(h.tg.sent) == n
    await h.spend(9)
    run = await h.finished()
    assert run.status == "stopped"
    assert run.stop_reason == "ceiling of $20.00 reached"
    assert h.texts()[-1] == f"[flow] run #{h.short} stopped: ceiling of $20.00 reached. Final cost: $20.00."


async def test_stop_run_answer_stops(h):
    await h.store.set_limits("flow", 10, None, "owner")
    await h.start()
    await h.spend(10)
    row = await h.ping_row()
    assert await h.limits.answer(row["id"], False, "canvas") is True
    run = await h.finished()
    assert run.status == "stopped" and run.stop_reason == "stopped by you"
    got = await h.ping_row()
    assert got["status"] == "stopped" and got["via"] == "canvas"
    assert await h.store.esc_open(kind="budget") == []


async def test_ceiling_without_budget(h):
    await h.store.set_limits("flow", None, 5, "owner")
    await h.start()
    await h.spend(5)
    run = await h.finished()
    assert run.status == "stopped" and run.stop_reason == "ceiling of $5.00 reached"
    assert await h.store.budget_pings_for_run(h.run_id) == []
    assert all(s["buttons"] is None for s in h.tg.sent)


async def test_budget_raised_withdraws_ping(h):
    await h.store.set_limits("flow", 10, None, "owner")
    await h.start()
    await h.spend(10)
    row = await h.ping_row()
    await h.store.set_limits("flow", 50, None, "owner")
    await h.limits.limits_changed("flow")
    assert (await h.ping_row())["status"] == "withdrawn"
    assert await h.store.esc_open(kind="budget") == []
    assert h.limits.open_ping(h.run_id) is None
    assert await h.limits.answer(row["id"], True, "telegram") is False
    assert h.manager.is_live(h.run_id)


async def test_budget_unset_withdraws_ping(h):
    await h.store.set_limits("flow", 10, None, "owner")
    await h.start()
    await h.spend(10)
    await h.store.set_limits("flow", None, None, "owner")
    await h.limits.limits_changed("flow")
    assert (await h.ping_row())["status"] == "withdrawn"


async def test_budget_change_clears_keep(h):
    await h.store.set_limits("flow", 10, None, "owner")
    await h.start()
    await h.spend(12)
    first = await h.ping_row()
    await h.limits.answer(first["id"], True, "telegram")
    await h.store.set_limits("flow", 11, None, "owner")
    await h.limits.limits_changed("flow")
    second = await h.ping_row()
    assert second["id"] != first["id"] and second["status"] == "open" and second["budget_usd"] == 11
    assert h.limits.open_ping(h.run_id)["id"] == second["id"]


async def test_budget_change_rearms_headsup(h):
    await h.store.set_limits("flow", 10, None, "owner")
    await h.start()
    await h.spend(8.5)
    await h.store.set_limits("flow", 20, None, "owner")
    await h.limits.limits_changed("flow")
    await h.spend(8)
    assert h.texts()[-1] == f"[flow] run #{h.short} has spent $16.50 of its $20.00 budget"


async def test_ceiling_lowered_below_spend_stops(h):
    await h.store.set_limits("flow", None, 50, "owner")
    await h.start()
    await h.spend(12)
    assert h.manager.is_live(h.run_id)
    await h.store.set_limits("flow", None, 10, "owner")
    await h.limits.limits_changed("flow")
    run = await h.finished()
    assert run.status == "stopped" and run.stop_reason == "ceiling of $10.00 reached"


async def test_operator_stop_closes_ping(h):
    await h.store.set_limits("flow", 10, None, "owner")
    await h.start()
    await h.spend(10)
    row = await h.ping_row()
    await h.manager.stop(h.run_id, "stopped by the Operator: looping")
    run = await h.finished()
    assert run.stop_reason.startswith("stopped by the Operator: ")
    assert (await h.ping_row())["status"] == "closed"
    assert await h.store.esc_open(kind="budget") == []
    assert await h.limits.answer(row["id"], True, "telegram") is False


async def test_budget_answer_twice_is_stale(h):
    await h.store.set_limits("flow", 10, None, "owner")
    await h.start()
    await h.spend(10)
    row = await h.ping_row()
    assert await h.esc.on_callback(f"bud:a:{row['id']}") == "Keeping it running"
    assert await h.esc.on_callback(f"bud:a:{row['id']}") == "Already decided"
    await h.store.set_limits("flow", 5, None, "owner")  # a new ping, then the run ends
    await h.limits.limits_changed("flow")
    second = await h.ping_row()
    await h.manager.stop(h.run_id, "stopped by you")
    await h.finished()
    assert await h.esc.on_callback(f"bud:r:{second['id']}") == "Already decided"


async def test_close_stale_closes_pings_left_open(h):
    await h.store.set_limits("flow", 10, None, "owner")
    await h.start()
    await h.spend(10)
    fresh = RunLimits(h.store, h.manager, h.esc, clock=h.clock)  # as after a restart
    await fresh.close_stale()
    assert (await h.ping_row())["status"] == "closed"
    assert await h.store.esc_open(kind="budget") == []


class FakePods:
    def __init__(self, rows):
        self.rows = rows

    def running_for_run(self, run_id):
        return self.rows


async def test_ping_lists_running_pod(h):
    await h.store.set_limits("flow", 20, 40, "owner")
    h.limits.pods = FakePods([{"service": "runpod-gpu", "started_at": h.clock.t - (3 * 3600 + 2 * 60 + 30),
                               "rate": 0.69, "node_id": "n", "pod_id": "pod-test-1"}])
    await h.start()
    await h.spend(20.14)
    ping = [s for s in h.tg.sent if s["buttons"]][0]
    assert ping["text"].startswith(
        f"[flow] run #{h.short} reached its budget of $20.00 (spent $20.14). Running: RunPod pod runpod-gpu,"
        " 3h 02m, $0.69/h. Ceiling: $40.00.\n")
