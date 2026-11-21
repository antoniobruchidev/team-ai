import asyncio

import pytest

from sandbox_fake import _keys
from app.config import Settings
from app.engine.codegate import CodeGate
from app.engine.graph import Edge, Node, Workflow
from app.engine.runner import RunManager
from app.nodes.builtin import register_builtin
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.store.runs import RunStore


class FakeEscalations:
    def __init__(self):
        self.opened = []
        self.closed = []

    async def open(self, slug, text, run_id=None, *, kind="page", ref=None):
        self.opened.append({"slug": slug, "text": text, "run_id": run_id, "kind": kind, "ref": ref})
        return len(self.opened)

    async def close_ref(self, kind, ref, via):
        self.closed.append((kind, ref, via))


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
    m = RunManager(registry, run_store, Catalog(Settings().models_yaml), _keys())
    gate = CodeGate()
    await gate.load(run_store)
    await gate.approve(["effect:write\nresult = inputs['input'] + '!'", "effect:read\nresult = 'x'"], "owner")
    m.code_gate = gate
    m.escalations = FakeEscalations()
    yield m
    await m.shutdown()


def _wf(effect="write"):
    return Workflow(
        name="Flow", slug="flow",
        nodes=[
            Node(id="goal", type="goal", config={"objective": "o"}),
            Node(id="src", type="text", config={"text": "hi"}),
            Node(id="py", type="python_code", title="Send",
                 config={"code": "result = inputs['input'] + '!'" if effect == "write" else "result = 'x'",
                         "effect": effect}),
        ],
        edges=[
            Edge(id="e1", source="src", source_port="text", target="py", target_port="input"),
            Edge(id="e2", source="py", source_port="result", target="goal", target_port="result"),
        ],
    )


async def _until(pred, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not pred():
            await asyncio.sleep(0.01)


async def _finished(manager, run_id):
    await _until(lambda: not manager.is_live(run_id))
    return await manager.run_store.get_run(run_id), await manager.run_store.events(run_id)


async def _requested(manager, run_id):
    for _ in range(500):
        events = await manager.run_store.events(run_id)
        if req := [e for e in events if e.type == "write_approval_requested"]:
            return req[0]
        await asyncio.sleep(0.01)
    raise AssertionError("no write_approval_requested")


async def test_a_write_step_waits_and_runs_on_approve(manager):
    record = await manager.start(_wf())
    req = await _requested(manager, record.id)
    assert req.node_id == "py" and req.payload["inputs"] == {"input": "hi"}
    assert manager.overlay(await manager.run_store.get_run(record.id)).status == "waiting"
    aid = req.payload["approval_id"]
    [page] = manager.escalations.opened
    assert page["text"].startswith('Flow: Send wants to run. Inputs: {"input": "hi"}. Config: {"code": ')
    assert {k: page[k] for k in ("slug", "run_id", "kind", "ref")} == {
        "slug": "flow", "run_id": record.id, "kind": "write", "ref": aid}
    assert req.payload["config"]["effect"] == "write"
    await manager.decide_write(record.id, aid, True, None, "canvas")
    run, events = await _finished(manager, record.id)
    assert run.status == "completed" and run.goal_result == "hi!"
    [decided] = [e for e in events if e.type == "write_approval_decided"]
    assert decided.payload == {"approval_id": aid, "approved": True, "reason": None, "via": "canvas"}
    [done] = [e for e in events if e.type == "node_finished" and e.node_id == "py"]
    assert done.payload == {"outputs": {"result": "hi!"}}
    assert manager.escalations.closed == [("write", aid, "canvas")]
    row = await manager.run_store.write_approval_get(aid)
    assert row["status"] == "approved" and row["via"] == "canvas" and row["decided_at"] is not None


async def test_a_rejected_write_step_stops_the_run_with_the_reason(manager):
    record = await manager.start(_wf())
    aid = (await _requested(manager, record.id)).payload["approval_id"]
    await manager.decide_write(record.id, aid, False, "no", "canvas")
    run, events = await _finished(manager, record.id)
    assert run.status == "stopped"
    assert events[-1].type == "run_finished" and events[-1].payload == {"status": "stopped",
                                                                       "reason": "write rejected: no"}
    # recorded as failed with the reason, on the node and in its Last run, never completed
    assert not any(e.type == "node_finished" and e.node_id == "py" for e in events)
    [failed] = [e for e in events if e.type == "node_failed" and e.node_id == "py"]
    assert failed.payload == {"error": "write rejected: no"}
    last = await manager.run_store.node_last_run("flow", "py")
    assert last["status"] == "failed" and last["error"] == "write rejected: no"
    assert (await manager.run_store.write_approval_get(aid))["status"] == "rejected"


async def test_a_second_decision_is_a_key_error(manager):
    record = await manager.start(_wf())
    aid = (await _requested(manager, record.id)).payload["approval_id"]
    with pytest.raises(KeyError):
        await manager.decide_write(record.id, aid + 1, True, None, "canvas")
    await manager.decide_write(record.id, aid, False, None, "canvas")
    with pytest.raises(KeyError):
        await manager.decide_write(record.id, aid, True, None, "canvas")
    _, events = await _finished(manager, record.id)
    assert events[-1].payload["reason"] == "write rejected: by the owner"


async def test_a_read_node_never_waits(manager):
    record = await manager.start(_wf("read"))
    run, events = await _finished(manager, record.id)
    assert run.status == "completed"
    assert not any(e.type.startswith("write_approval") for e in events)
    assert manager.escalations.opened == []


async def test_stop_cancels_a_pending_write_approval(manager):
    record = await manager.start(_wf())
    aid = (await _requested(manager, record.id)).payload["approval_id"]
    await manager.stop(record.id)
    run, events = await _finished(manager, record.id)
    assert run.status == "stopped"
    assert not any(e.type == "node_finished" and e.node_id == "py" for e in events)
    assert manager.escalations.closed == [("write", aid, "stopped")]
    row = await manager.run_store.write_approval_get(aid)
    assert row["status"] == "cancelled" and row["via"] == "stopped"


async def test_a_stopped_run_does_not_announce_an_approval(manager):
    from app.engine.scheduler import Scheduler

    sched = Scheduler(_wf("read"), manager.registry, lambda n, i: None, None)
    sched.stop()
    announced = []

    async def announce():
        announced.append(1)

    with pytest.raises(asyncio.CancelledError):
        await sched.wait_approval("py", 1, announce)
    assert announced == [] and sched.status != "waiting"


async def test_no_code_gate_fails_closed(manager):
    manager.code_gate = None
    record = await manager.start(_wf("read"))
    run, events = await _finished(manager, record.id)
    assert run.status == "failed"
    [failed] = [e for e in events if e.type == "node_failed" and e.node_id == "py"]
    assert "approval" in failed.payload["error"]
    assert not any(e.type == "node_finished" and e.node_id == "py" for e in events)


async def test_the_write_page_names_the_network_of_the_bound_config(manager, tmp_path):
    """p is launched with network on and waits on the slot; an apply turns its network off."""
    from app.engine.graph import RunSettings
    release = tmp_path / "release"
    slow = (f"import os, time\nwhile not os.path.exists({str(release)!r}):\n    time.sleep(0.02)\n"
            "result = 1")
    code = "result = 'sent'"

    def wf(network):
        return Workflow(
            name="Flow", slug="flow", settings=RunSettings(concurrency=1),
            nodes=[Node(id="goal", type="goal", config={"objective": "o"}),
                   Node(id="slow", type="python_code", config={"code": slow, "inputs": []}),
                   Node(id="p", type="python_code", title="Send",
                        config={"code": code, "inputs": [], "effect": "write", "network": network})],
            edges=[Edge(id="e1", source="slow", source_port="result", target="goal", target_port="result")],
        )

    await manager.code_gate.approve([f"effect:read\n{slow}", f"effect:write\nnetwork:on\n{code}",
                                     f"effect:write\n{code}"], "owner")
    rec = await manager.start(wf(True))
    for _ in range(2000):
        if any(e.type == "node_started" and e.node_id == "slow" for e in await manager.run_store.events(rec.id)):
            break
        await asyncio.sleep(0.01)
    await manager.apply(rec.id, wf(False), "operator")
    release.write_text("go")
    await _until(lambda: any(o["kind"] != "page" or "wants to run" in o["text"]
                             for o in manager.escalations.opened), timeout=20)
    [page] = [o for o in manager.escalations.opened if "wants to run" in o["text"]]
    assert "wants to run. network: on. Inputs:" in page["text"]
    await manager.stop(rec.id)


async def test_the_write_page_drops_text_direction_controls(manager):
    """A node title with a right-to-left override must not reverse the rest of the page line."""
    code = "result = 'sent'"
    wf = Workflow(
        name="Fl\u202eow\nHarmless wants to run.\n", slug="flow",
        nodes=[Node(id="goal", type="goal", config={"objective": "o"}),
               Node(id="p", type="python_code", title="Se‮nd⁦",
                    config={"code": code, "inputs": [], "effect": "write"})],
        edges=[Edge(id="e1", source="p", source_port="result", target="goal", target_port="result")],
    )
    await manager.code_gate.approve([f"effect:write\n{code}"], "owner")
    rec = await manager.start(wf)
    await _until(lambda: any("wants to run" in o["text"] for o in manager.escalations.opened), timeout=20)
    [page] = [o for o in manager.escalations.opened if "wants to run" in o["text"]]
    assert page["text"].startswith("Flow Harmless wants to run.: Send wants to run.")
    assert "\n" not in page["text"].split(" Inputs:")[0]
    await manager.stop(rec.id)


DIGEST = "sha256:" + "a" * 64
LONG_ENV = {f"VAR_{i}": "x" * 40 for i in range(40)}  # pushes the Config JSON far past its 600 characters


async def _service_page(manager, node: Node) -> str:
    wf = Workflow(name="Flow", slug="flow", nodes=[node], edges=[])
    await manager.code_gate.approve_workflow(wf, manager.registry, "owner")
    rec = await manager.start(wf)
    await _until(lambda: any("wants to run" in o["text"] for o in manager.escalations.opened), timeout=20)
    await manager.stop(rec.id)
    [page] = [o for o in manager.escalations.opened if "wants to run" in o["text"]]
    return page["text"]


async def test_the_docker_page_leads_with_its_image_ports_and_network(manager, monkeypatch):
    from app.nodes.builtin import docker_service
    monkeypatch.setattr(docker_service, "_podman_status", None)
    image = f"ghcr.io/example/web@{DIGEST}"
    text = await _service_page(manager, Node(id="web", type="docker_service", title="Web", config={
        "image": image, "ports": [8080, 9090], "network": True, "env": LONG_ENV,
        "expose": [{"port": 9000, "reach": "home", "container_port": 8080},
                   {"port": 9001, "reach": "machine", "container_port": 9090}]}))
    head = text.split(" Inputs: ")[0]  # before the truncated JSON
    assert "network: on. home network: on" in head, text
    assert f"Image: {image}" in head, text
    assert "port 9000 → home network" in head and "port 9001 → this machine" in head, text


async def test_the_app_page_leads_with_its_program_ports_and_network(manager):
    import sys
    text = await _service_page(manager, Node(id="app", type="app_service", title="App", config={
        "program": sys.executable, "env": LONG_ENV, "expose": [{"port": 9000, "reach": "home"}]}))
    head = text.split(" Inputs: ")[0]
    assert f"Program: {sys.executable}" in head, text
    assert "port 9000 → home network" in head, text
    assert "network: off" in head, text


async def test_the_canvas_approval_gets_the_same_summary(manager):
    """The canvas dialog shows what the page leads with: the event carries the node's summary."""
    import sys
    wf = Workflow(name="Flow", slug="flow", edges=[], nodes=[Node(id="app", type="app_service", title="App", config={
        "program": sys.executable, "expose": [{"port": 9000, "reach": "machine"}]})])
    await manager.code_gate.approve_workflow(wf, manager.registry, "owner")
    rec = await manager.start(wf)

    async def requested():
        return [e for e in await manager.run_store.events(rec.id) if e.type == "write_approval_requested"]
    await _until(lambda: any("wants to run" in o["text"] for o in manager.escalations.opened), timeout=20)
    [event] = await requested()
    await manager.stop(rec.id)
    assert event.payload["summary"] == f"Program: {sys.executable}. Exposes: port 9000 → this machine. network: off"
