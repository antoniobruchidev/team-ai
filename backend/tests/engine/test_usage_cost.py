import asyncio
from types import SimpleNamespace

import pytest

from app.engine.runner import NodeContext
from app.providers.base import Usage
from app.providers.catalog import Catalog


def _catalog(tmp_path, body):
    p = tmp_path / "m.yaml"
    p.write_text(body)
    return Catalog(p)


def _ctx(catalog):
    recorded, events = [], []

    class Store:
        async def add_usage(self, run_id, tin, tout, cost):
            recorded.append((tin, tout, cost))

    async def emit(live, type_, payload, node_id, iteration):
        events.append((type_, payload))

    m = SimpleNamespace(catalog=catalog, run_store=Store(), _emit=emit, add_cost=lambda live, cost: None)
    live = SimpleNamespace(run_id="r", goal="g", usage={}, pending=set())
    return NodeContext(m, live, "n", 0), live, recorded, events


async def test_run_cost_uses_cache_price(tmp_path):
    c = _catalog(tmp_path, "providers:\n  p: {kind: fake}\nmodels:\n"
                 "  - {id: m, provider: p, input_per_m: 2, output_per_m: 10, cache_read_per_m: 0.2}\n")
    ctx, live, recorded, events = _ctx(c)
    ctx.usage(Usage(input_tokens=0, cache_read_tokens=1_000_000), "m", "p")
    await asyncio.gather(*live.pending)
    assert recorded == [(1_000_000, 0, pytest.approx(0.2))]
    assert events[0][1]["tokens_in"] == 1_000_000
    assert events[0][1]["cost"] == pytest.approx(0.2)
    assert live.usage[("n", 0)]["tokens_in"] == 1_000_000


async def test_run_cost_matches_provider(tmp_path):
    c = _catalog(tmp_path, "providers:\n  a: {kind: fake}\n  b: {kind: fake}\nmodels:\n"
                 "  - {id: m, provider: a, input_per_m: 1}\n  - {id: m, provider: b, input_per_m: 5}\n")
    ctx, live, recorded, _ = _ctx(c)
    ctx.usage(Usage(input_tokens=1_000_000), "m", "b")
    await asyncio.gather(*live.pending)
    assert recorded[0][2] == pytest.approx(5.0)
