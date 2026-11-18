import asyncio
from types import SimpleNamespace

import pytest

from app.engine.runner import NodeContext
from app.providers.base import Usage
from app.providers.catalog import Catalog
from app.services.catalog import ServiceCatalog

SERVICES = """services:
  render-farm: {charge: unit, unit: frame, per: 100, price: 2.0}
  free-tier: {charge: unit, unit: call}
"""
MODELS = "providers:\n  p: {kind: fake}\nmodels:\n  - {id: m, provider: p, input_per_m: 2}\n"


def _ctx(tmp_path):
    s, m = tmp_path / "s.yaml", tmp_path / "m.yaml"
    s.write_text(SERVICES)
    m.write_text(MODELS)
    recorded, events = [], []

    class Store:
        async def add_usage(self, run_id, tin, tout, cost):
            recorded.append((tin, tout, cost))

    async def emit(live, type_, payload, node_id, iteration):
        events.append((type_, payload))

    mgr = SimpleNamespace(catalog=Catalog(m), services=ServiceCatalog(s, tmp_path / "none.yaml"),
                          run_store=Store(), _emit=emit, add_cost=lambda live, cost: None)
    live = SimpleNamespace(run_id="r", goal="g", usage={}, pending=set())
    return NodeContext(mgr, live, "n", 0), live, recorded, events


async def test_spend_adds_to_node_and_run_cost(tmp_path):
    ctx, live, recorded, _ = _ctx(tmp_path)
    ctx.spend("render-farm", 50)
    await asyncio.gather(*live.pending)
    assert recorded == [(0, 0, pytest.approx(1.0))]
    assert live.usage[("n", 0)]["cost"] == pytest.approx(1.0)


async def test_spend_repeated_sums_quantities(tmp_path):
    ctx, live, recorded, _ = _ctx(tmp_path)
    ctx.spend("render-farm", 50)
    ctx.spend("render-farm", 150)
    await asyncio.gather(*live.pending)
    acc = live.usage[("n", 0)]
    assert acc["services"]["render-farm"] == {"quantity": 200, "cost": pytest.approx(4.0)}
    assert acc["cost"] == pytest.approx(4.0)
    assert len(recorded) == 2


async def test_spend_emits_usage_event_with_service(tmp_path):
    ctx, live, _, events = _ctx(tmp_path)
    ctx.spend("render-farm", 100)
    await asyncio.gather(*live.pending)
    usage = [p for t, p in events if t == "usage"]
    assert usage == [{"tokens_in": 0, "tokens_out": 0, "model": None, "service": "render-farm",
                      "quantity": 100, "cost": pytest.approx(2.0)}]


@pytest.mark.parametrize("service", ["ghost", "free-tier"])
async def test_spend_unknown_service_records_zero_with_warning(tmp_path, service):
    ctx, live, recorded, events = _ctx(tmp_path)
    ctx.spend(service, 7)
    await asyncio.gather(*live.pending)
    acc = live.usage[("n", 0)]
    msg = f"{service}: no price; counted as $0"
    assert acc["cost"] == 0.0
    assert acc["services"][service] == {"quantity": 7, "cost": 0.0}
    assert acc["warnings"] == [msg]
    assert recorded == [(0, 0, 0.0)]
    assert ("log", {"level": "warn", "message": msg}) in events


async def test_spend_and_llm_usage_add_up(tmp_path):
    ctx, live, recorded, _ = _ctx(tmp_path)
    ctx.usage(Usage(input_tokens=1_000_000), "m", "p")
    ctx.spend("render-farm", 100)
    await asyncio.gather(*live.pending)
    acc = live.usage[("n", 0)]
    assert acc["cost"] == pytest.approx(4.0)
    assert acc["tokens_in"] == 1_000_000
    assert sum(c for *_, c in recorded) == pytest.approx(4.0)


QTY = "spend refused: quantity must be a finite number ≥ 0"


@pytest.mark.parametrize("quantity", [True, False, "5", None, float("nan"), float("inf"), -1, -0.5, 10 ** 400, [1]])
async def test_spend_refuses_a_bad_quantity(tmp_path, quantity):
    ctx, live, recorded, events = _ctx(tmp_path)
    ctx.spend("render-farm", quantity)
    await asyncio.gather(*live.pending)
    acc = live.usage[("n", 0)]
    assert acc["warnings"] == [QTY]
    assert acc["cost"] == 0.0 and "services" not in acc
    assert recorded == []
    assert [p for t, p in events] == [{"level": "warn", "message": QTY}]


async def test_spend_takes_zero(tmp_path):
    ctx, live, recorded, _ = _ctx(tmp_path)
    ctx.spend("render-farm", 0)
    await asyncio.gather(*live.pending)
    assert live.usage[("n", 0)]["services"]["render-farm"] == {"quantity": 0, "cost": 0.0}
    assert "warnings" not in live.usage[("n", 0)]


async def test_warn_keeps_and_logs_a_message_once(tmp_path):
    ctx, live, _, events = _ctx(tmp_path)
    ctx.warn("a")
    ctx.warn("b")
    ctx.warn("a")
    await asyncio.gather(*live.pending)
    assert live.usage[("n", 0)]["warnings"] == ["a", "b"]
    assert [p["message"] for t, p in events if t == "log"] == ["a", "b"]
