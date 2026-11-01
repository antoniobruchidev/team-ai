import asyncio

import pytest
from pydantic import BaseModel

from app.config import Settings
from app.engine.codegate import CodeGate
from app.engine.graph import Edge, Node, Workflow
from app.engine.runner import RunManager
from app.nodes.base import NodeError, NodeType, Port, Quote
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.store.runs import RunStore
from tests.engine.test_tool_edges import (
    FakeEscalations, _call, _done, _finished, _requested, provider,  # noqa: F401
)


class _Cfg(BaseModel):
    pass


class _Base(NodeType):
    family = "test"
    title = "Quoted"
    inputs = [Port("input", "text")]
    outputs = [Port("result", "text")]
    Config = _Cfg

    async def run(self, ctx, inputs, config):
        return {"result": inputs["input"] + "!"}


class QuotedWrite(_Base):
    name = "quoted_write"

    def effect(self, config):
        return "write"

    async def quote(self, ctx, inputs, config):
        return Quote(1.245, ("resumes nothing",))


class BadQuoteWrite(QuotedWrite):
    name = "bad_quote_write"

    async def quote(self, ctx, inputs, config):
        raise NodeError("bad spec")


class BadQuoteRead(_Base):
    name = "bad_quote_read"

    async def quote(self, ctx, inputs, config):
        raise NodeError("must never be called")


@pytest.fixture
async def run_store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


@pytest.fixture
async def manager(run_store):
    registry = Registry()
    register_builtin(registry)
    for t in (QuotedWrite(), BadQuoteWrite(), BadQuoteRead()):
        registry.register(t)
    m = RunManager(registry, run_store, Catalog(Settings().models_yaml), {})
    gate = CodeGate()
    await gate.load(run_store)
    m.code_gate = gate
    m.escalations = FakeEscalations()
    yield m
    await m.shutdown()


def _wf(node_type):
    return Workflow(
        name="Flow", slug="flow",
        nodes=[
            Node(id="goal", type="goal", config={"objective": "o"}),
            Node(id="src", type="text", config={"text": "hi"}),
            Node(id="q", type=node_type, title="Render"),
        ],
        edges=[
            Edge(id="e1", source="src", source_port="text", target="q", target_port="input"),
            Edge(id="e2", source="q", source_port="result", target="goal", target_port="result"),
        ],
    )


async def test_quote_rides_on_the_card_and_page(manager):
    record = await manager.start(_wf("quoted_write"))
    req = await _requested(manager, record.id)
    assert req.payload["quote"] == {"cost_usd": 1.245, "lines": ["resumes nothing"]}
    [page] = manager.escalations.opened
    assert "Flow: Render wants to run. Price: $1.25 (estimate). resumes nothing. " in page["text"]
    await manager.stop(record.id)
    await _finished(manager, record.id)


async def test_quote_error_fails_before_any_card(manager):
    record = await manager.start(_wf("bad_quote_write"))
    run, events = await _finished(manager, record.id)
    [failed] = [e for e in events if e.type == "node_failed" and e.node_id == "q"]
    assert failed.payload == {"error": "bad spec"}
    assert run.status != "completed"
    assert not any(e.type == "write_approval_requested" for e in events)
    assert manager.escalations.opened == []


async def test_tool_call_gets_the_same_quote(manager, provider):  # noqa: F811
    provider(_done("", [_call("c1", "render", input="one")]), _done("never"))
    wf = _wf("quoted_write")
    wf = Workflow(
        name="Flow", slug="flow",
        nodes=[
            Node(id="goal", type="goal", config={"objective": "o"}),
            Node(id="src", type="text", config={"text": "hi"}),
            Node(id="llm", type="llm_call", config={"provider": "fake", "include_goal": False}),
            Node(id="q", type="quoted_write", title="Render"),
        ],
        edges=[
            Edge(id="e1", source="src", source_port="text", target="llm", target_port="input"),
            Edge(id="e2", source="llm", source_port="text", target="goal", target_port="result"),
            Edge(id="t", kind="tool", source="q", source_port="tool", target="llm", target_port="tools"),
        ],
    )
    record = await manager.start(wf)
    req = await _requested(manager, record.id)
    assert req.payload["quote"] == {"cost_usd": 1.245, "lines": ["resumes nothing"]}
    assert "Price: $1.25 (estimate). resumes nothing. " in manager.escalations.opened[0]["text"]
    await manager.stop(record.id)
    await _finished(manager, record.id)


async def test_read_node_quote_is_never_called(manager):
    record = await manager.start(_wf("bad_quote_read"))
    run, events = await _finished(manager, record.id)
    assert run.status == "completed"
    assert not any(e.type.startswith("write_approval") for e in events)


def test_export_carries_spends_money_and_secrets():
    registry = Registry()
    register_builtin(registry)
    entries = registry.export()
    assert entries
    for e in entries:
        assert e["spends_money"] is False and e["secrets"] == []
