import asyncio
import sys
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from sandbox_fake import _keys
from app.config import Settings
from app.engine.codegate import CodeGate
from app.engine.graph import Edge, Node, Workflow
from app.engine.runner import NodeContext, RunManager
from app.library.node import LibraryNodeType
from app.library.spec import LibraryVersion
from app.nodes.base import NodeError
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.services.catalog import ServiceCatalog
from app.store.runs import RunStore
from app.store.secrets import SecretStore
from test_spec import make

SERVICES = """services:
  render-farm: {charge: unit, unit: frame, per: 100, price: 2.0, key: RENDER_KEY}
  free-api: {charge: unit, unit: call, price: 0.5}
"""
QTY = "spend refused: quantity must be a finite number ≥ 0"


class FakeEnvs:
    def __init__(self):
        self.asked = []

    async def ensure(self, packages):
        self.asked.append(packages)
        return sys.executable


def catalog(tmp_path) -> ServiceCatalog:
    path = tmp_path / "services.yaml"
    path.write_text(SERVICES)
    return ServiceCatalog(path, tmp_path / "none.yaml")


def lib(tmp_path, code, services=("render-farm",), secrets=(), envs=None):
    spec = make(code=code, services=list(services), secrets=list(secrets), inputs=[])
    v = LibraryVersion(spec=spec, version=1, proposed_by="o", proposed_at=1.0, approved_by="o", approved_at=1.0)
    store = SecretStore(tmp_path / "s.json")
    t = LibraryNodeType(v, envs or FakeEnvs(), store, services=catalog(tmp_path))
    return t, store


def real_ctx(tmp_path):
    """A real NodeContext over a fake manager: records what the run store and events receive."""
    recorded, events = [], []

    class Store:
        async def add_usage(self, run_id, tin, tout, cost):
            recorded.append((tin, tout, cost))

    async def emit(live, type_, payload, node_id, iteration):
        events.append((type_, payload))

    mgr = SimpleNamespace(catalog=None, services=catalog(tmp_path), run_store=Store(), _emit=emit)
    live = SimpleNamespace(run_id="r", goal=None, usage={}, pending=set(), stopped=False)
    return NodeContext(mgr, live, "n", 0), live, recorded, events


async def _run(t, ctx, live):
    out = await t.run(ctx, {}, t.Config())
    await asyncio.gather(*live.pending)
    return out


def test_spec_services_validated():
    assert make(services=["render-farm", "gpu2"]).services == ["render-farm", "gpu2"]
    assert make().services == []
    for bad in ("Render", "-x", "a_b", "", "a b"):
        with pytest.raises(ValidationError):
            make(services=[bad])
    with pytest.raises(ValidationError, match="unique"):
        make(services=["a", "a"])


async def test_spend_line_priced(tmp_path):
    t, _ = lib(tmp_path, "spend('free-api', 4)\nout = 1", services=["free-api"])
    ctx, live, recorded, events = real_ctx(tmp_path)
    assert await _run(t, ctx, live) == {"out": 1}
    acc = live.usage[("n", 0)]
    assert acc["services"] == {"free-api": {"quantity": 4, "cost": pytest.approx(2.0)}}
    assert acc["cost"] == pytest.approx(2.0)
    assert recorded == [(0, 0, pytest.approx(2.0))]
    assert "warnings" not in acc


async def test_spend_undeclared_refused_node_succeeds(tmp_path):
    t, _ = lib(tmp_path, "spend('free-api', 3)\nout = 1", services=[])
    ctx, live, recorded, events = real_ctx(tmp_path)
    assert await _run(t, ctx, live) == {"out": 1}
    msg = "spend refused: free-api is not declared by this node"
    acc = live.usage[("n", 0)]
    assert acc["warnings"] == [msg] and acc["cost"] == 0.0 and "services" not in acc
    assert recorded == []
    assert ("log", {"level": "warn", "message": msg}) in events


async def test_spend_rejects_bool_string_nan(tmp_path):
    code = ("for q in (True, '5', float('nan'), float('inf'), -1, None, 10 ** 400, [1]):\n"
            "    spend('free-api', q)\nout = 1")
    t, _ = lib(tmp_path, code, services=["free-api"])
    ctx, live, recorded, events = real_ctx(tmp_path)
    assert await _run(t, ctx, live) == {"out": 1}
    acc = live.usage[("n", 0)]
    assert acc["warnings"] == [QTY]  # once, however often it was refused
    assert acc["cost"] == 0.0 and "services" not in acc
    assert recorded == []
    assert [p for ty, p in events if ty == "log"] == [{"level": "warn", "message": QTY}]


async def test_service_key_handed_and_masked(tmp_path):
    t, store = lib(tmp_path, "print('key', secrets['RENDER_KEY'])\nout = [sorted(secrets), secrets['RENDER_KEY']]")
    store.set("RENDER_KEY", "rk-secret-123456")
    ctx, live, _, events = real_ctx(tmp_path)
    assert await _run(t, ctx, live) == {"out": [["RENDER_KEY"], "***"]}
    assert ("log", {"level": "info", "message": "key ***"}) in events
    # A node that does not declare the service never sees its key.
    other, _ = lib(tmp_path, "out = sorted(secrets)", services=["free-api"])
    ctx2, live2, _, _ = real_ctx(tmp_path)
    assert await _run(other, ctx2, live2) == {"out": []}


async def test_missing_service_key_fails_with_message(tmp_path):
    envs = FakeEnvs()
    t, _ = lib(tmp_path, "print('started')\nout = 1", envs=envs)
    ctx, live, _, events = real_ctx(tmp_path)
    with pytest.raises(NodeError) as err:
        await _run(t, ctx, live)
    assert str(err.value) == "add a key for render-farm in Settings → Services"
    assert envs.asked == [] and events == []  # the code never started


async def test_unknown_or_keyless_service_adds_no_key(tmp_path):
    t, _ = lib(tmp_path, "out = sorted(secrets)", services=["free-api", "ghost"])
    ctx, live, _, _ = real_ctx(tmp_path)
    assert await _run(t, ctx, live) == {"out": []}


async def test_service_key_and_declared_secret_same_name(tmp_path):
    t, store = lib(tmp_path, "out = [sorted(secrets), secrets['RENDER_KEY']]", secrets=["RENDER_KEY"])
    ctx, live, _, _ = real_ctx(tmp_path)
    with pytest.raises(NodeError):
        await _run(t, ctx, live)
    store.set("RENDER_KEY", "rk-secret-123456")
    assert await _run(t, ctx, live) == {"out": [["RENDER_KEY"], "***"]}


def test_registry_exports_services_and_spends_money(tmp_path):
    r = Registry()
    register_builtin(r)
    paid, _ = lib(tmp_path, "out = 1")
    r.register_library(paid)
    free = LibraryNodeType(
        LibraryVersion(spec=make(name="free"), version=1, proposed_by="o", proposed_at=1.0, approved_by="o",
                       approved_at=1.0),
        FakeEnvs(), SecretStore(tmp_path / "s.json"))
    r.register_library(free)
    rows = {row["name"]: row for row in r.export()}
    assert rows[paid.name]["services"] == ["render-farm"] and rows[paid.name]["spends_money"] is True
    assert rows[free.name]["services"] == [] and rows[free.name]["spends_money"] is False
    assert rows["image_edit"]["services"] == [] and rows["image_edit"]["spends_money"] is True
    assert rows["text"]["services"] == [] and rows["text"]["spends_money"] is False


class FakeEscalations:
    async def open(self, slug, text, run_id=None, *, kind="page", ref=None):
        return 1

    async def close_ref(self, kind, ref, via):
        pass


async def test_spend_before_crash_still_counted(tmp_path):
    """End to end: a real run, run store and subprocess; the cost of a spend survives the crash after it."""
    store = RunStore(tmp_path / "runs.sqlite")
    await store.open()
    try:
        registry = Registry()
        register_builtin(registry)
        manager = RunManager(registry, store, Catalog(Settings().models_yaml), _keys(), catalog(tmp_path))
        gate = CodeGate()
        await gate.load(store)
        manager.code_gate = gate
        manager.escalations = FakeEscalations()
        t, _ = lib(tmp_path, "spend('free-api', 6)\nraise RuntimeError('boom')", services=["free-api"])
        registry.register_library(t)
        wf = Workflow(name="T", slug="t", nodes=[
            Node(id="lib", type=t.name), Node(id="goal", type="goal", config={"objective": "o"})],
            edges=[Edge(id="e", source="lib", source_port="out", target="goal", target_port="result")])
        record = await manager.start(wf)
        async with asyncio.timeout(20):
            while manager.is_live(record.id):
                await asyncio.sleep(0.01)
        run = await store.get_run(record.id)
        assert run.status == "failed"
        assert run.cost == pytest.approx(3.0)
        [step] = await store.node_history("t", "lib")
        assert step["status"] == "failed" and "boom" in step["error"]
        assert step["usage"]["services"] == {"free-api": {"quantity": 6, "cost": pytest.approx(3.0)}}
    finally:
        await store.close()


async def test_malformed_spend_line_is_a_recorded_warning(tmp_path):
    code = ("import sys\n"
            "for line in ('SPEND not json', 'SPEND {\"quantity\": 1}'):\n"
            "    sys.__stdout__.write(line + '\\n')\n"
            "sys.__stdout__.flush()\nout = 1")
    t, _ = lib(tmp_path, code, services=["free-api"])
    ctx, live, recorded, events = real_ctx(tmp_path)
    assert await _run(t, ctx, live) == {"out": 1}
    msg = "spend refused: malformed SPEND line"
    assert live.usage[("n", 0)]["warnings"] == [msg]
    assert [p for ty, p in events if ty == "log"] == [{"level": "warn", "message": msg}]
    assert recorded == []
