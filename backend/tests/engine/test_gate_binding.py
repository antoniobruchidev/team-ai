"""The code gate checks the type and config bound at launch: the ones that run, not the
live workflow an apply may already have replaced."""
import asyncio

import pytest

from sandbox_fake import _keys
from app.config import Settings
from app.engine.codegate import CodeGate
from app.engine.graph import Edge, Node, Workflow, RunSettings
from app.engine.runner import CODE_WAITS, RunManager
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.providers.base import Done, ToolCall, Usage
from app.providers.catalog import Catalog
from app.providers.fake import FakeProvider
from app.store.runs import RunStore


@pytest.fixture
async def manager(tmp_path):
    s = RunStore(tmp_path / "r.sqlite")
    await s.open()
    r = Registry()
    register_builtin(r)
    m = RunManager(r, s, Catalog(Settings().models_yaml), _keys())
    g = CodeGate()
    await g.load(s)
    m.code_gate = g
    yield m
    await m.shutdown()
    await s.close()


async def _until(pred, timeout=20.0):
    async with asyncio.timeout(timeout):
        while not pred():
            await asyncio.sleep(0.01)


def _text(code, effect="read"):
    return f"effect:{effect}\n{code}"


async def test_queued_task_is_gated_on_its_bound_config_not_an_apply(manager, tmp_path):
    release, marker = tmp_path / "release", tmp_path / "marker"
    slow = (f"import os, time\nwhile not os.path.exists({str(release)!r}):\n    time.sleep(0.02)\n"
            "result = 1")
    bad = f"open({str(marker)!r}, 'w').write('ran')\nresult = 1"
    good = "result = 2"

    def wf(p_code):
        return Workflow(
            name="T", slug="t", settings=RunSettings(concurrency=1),
            nodes=[Node(id="goal", type="goal", config={"objective": "o"}),
                   Node(id="slow", type="python_code", config={"code": slow, "inputs": []}),
                   Node(id="p", type="python_code", config={"code": p_code, "inputs": []})],
            edges=[Edge(id="e1", source="slow", source_port="result", target="goal", target_port="result")],
        )

    await manager.code_gate.approve([_text(slow), _text(good)], "owner")
    rec = await manager.start(wf(bad))

    async def started():
        return {e.node_id for e in await manager.run_store.events(rec.id) if e.type == "node_started"}

    seen: set = set()

    async def poll():
        seen.update(await started())
        return "slow" in seen

    async with asyncio.timeout(20):
        while not await poll():
            await asyncio.sleep(0.01)
    assert "p" not in seen  # p is launched with the bad code and waits on the slot
    await manager.apply(rec.id, wf(good), "operator")
    release.write_text("go")
    await _until(lambda: not manager.is_live(rec.id))
    events = await manager.run_store.events(rec.id)
    fails = [e.payload["error"] for e in events if e.type == "node_failed" and e.node_id == "p"]
    assert not marker.exists()
    assert fails and fails[0] == CODE_WAITS


class SwapThenCall(FakeProvider):
    """Replaces the live workflow (as an apply does, before the scheduler rebuilds) and
    then calls the tool."""

    def __init__(self, manager, swapped):
        super().__init__(script=[
            Done(text="", usage=Usage(input_tokens=1, output_tokens=1), model="m",
                 tool_calls=[ToolCall(id="c1", name="t", arguments={})]),
            Done(text="ok", usage=Usage(input_tokens=1, output_tokens=1), model="m"),
        ])
        self.manager, self.swapped = manager, swapped

    async def stream(self, req):
        for live in self.manager._live.values():
            live.workflow = self.swapped
        async for e in super().stream(req):
            yield e


async def test_tool_call_is_gated_on_the_scheduler_config_not_the_live_workflow(manager, tmp_path, monkeypatch):
    marker = tmp_path / "marker"
    bad = f"open({str(marker)!r}, 'w').write('ran')\nresult = 1"
    good = "result = 2"

    def wf(t_code):
        return Workflow(
            name="F", slug="f",
            nodes=[Node(id="goal", type="goal", config={"objective": "o"}),
                   Node(id="src", type="text", config={"text": "hi"}),
                   Node(id="llm", type="llm_call", config={"provider": "fake", "include_goal": False}),
                   Node(id="t", type="python_code", title="t", config={"code": t_code, "inputs": []})],
            edges=[Edge(id="e1", source="src", source_port="text", target="llm", target_port="input"),
                   Edge(id="e2", source="llm", source_port="text", target="goal", target_port="result"),
                   Edge(id="t1", kind="tool", source="t", source_port="tool", target="llm",
                        target_port="tools")],
        )

    await manager.code_gate.approve([_text(good)], "owner")
    provider = SwapThenCall(manager, wf(good))
    monkeypatch.setattr("app.engine.runner.get_provider", lambda name, catalog, env: provider)
    rec = await manager.start(wf(bad))
    await _until(lambda: not manager.is_live(rec.id))
    events = await manager.run_store.events(rec.id)
    results = [e.payload for e in events if e.type == "tool_result"]
    assert not marker.exists()
    assert results and CODE_WAITS in results[0].get("error", "")
