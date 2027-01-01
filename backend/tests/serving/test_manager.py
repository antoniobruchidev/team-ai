"""The ServiceManager owns a run's services: their events, their crashes, their end with the run."""

import asyncio
import socket

import pytest
from pydantic import BaseModel

from sandbox_fake import _keys
from app.engine.graph import Edge, Node, Workflow
from app.engine.runner import RunManager
from app.nodes.base import NodeType, Port
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.serving import manager as manager_mod
from app.serving.manager import ServiceManager
from app.serving.proxy import Exposure
from app.store.runs import RunStore

INSTALL = "0123456789abcdef"


class FakeService:
    """Lines come from a queue (None ends them); the exit is a future a test (or stop) resolves."""

    def __init__(self):
        self.addresses = {"address": "http://127.0.0.1:9"}
        self.queue: asyncio.Queue = asyncio.Queue()
        self.exit: asyncio.Future = asyncio.get_running_loop().create_future()
        self.stops = 0

    async def wait_exit(self) -> int:
        return await asyncio.shield(self.exit)

    async def stop(self) -> None:
        self.stops += 1
        if not self.exit.done():
            self.exit.set_result(-15)

    async def lines(self):
        while (line := await self.queue.get()) is not None:
            if isinstance(line, Exception):
                raise line  # the stream itself broke
            yield line


class _Cfg(BaseModel):
    pass


class Serve(NodeType):
    """Starts the next prepared FakeService through ctx.services."""
    name = "serve"
    title = "Serve"
    family = "test"
    outputs = [Port("address", "text"), Port("events", "any")]
    Config = _Cfg

    def __init__(self, prepared: dict, exposed: dict):
        self.prepared, self.exposed = prepared, exposed

    async def run(self, ctx, inputs, config):
        if ctx.node_id == "late":
            ctx.stop_run("stopped by you")
        addresses = await ctx.services.start(ctx, self.prepared[ctx.node_id], exposed=self.exposed.get(ctx.node_id, []))
        return {"address": addresses["address"]}


class Sink(NodeType):
    name = "sink"
    title = "Sink"
    family = "test"
    inputs = [Port("events", "any")]
    Config = _Cfg

    def __init__(self, seen: list):
        self.seen = seen

    async def run(self, ctx, inputs, config):
        if inputs.get("events") is not None:
            self.seen.append(inputs["events"])
        return {}


@pytest.fixture
async def setup(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    await store.open()
    (tmp_path / "m.yaml").write_text("providers: {}\nmodels: []\n")
    prepared, exposed, seen = {}, {}, []
    registry = Registry()
    registry.register(Serve(prepared, exposed))
    registry.register(Sink(seen))
    m = RunManager(registry, store, Catalog(tmp_path / "m.yaml"), _keys())
    services = ServiceManager(m, INSTALL)
    m.service_manager = services
    m.on_run_finished = services.on_run_finished
    yield m, services, prepared, exposed, seen
    await m.shutdown()
    await services.close()
    await store.close()


def _wf(*serve_ids, sink=True):
    nodes = [Node(id=i, type="serve") for i in serve_ids]
    edges = []
    if sink:
        nodes.append(Node(id="sink", type="sink"))
        edges.append(Edge(id="e", source=serve_ids[0], source_port="events", target="sink", target_port="events"))
    return Workflow(name="S", slug="s", nodes=nodes, edges=edges)


async def _until(pred, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not await pred():
            await asyncio.sleep(0.01)


async def _serving(m, run_id):
    async def ok():
        live = m._live.get(run_id)
        return live is not None and live.scheduler.status == "serving"
    await _until(ok)


async def _finished(m, run_id):
    async def done():
        return not m.is_live(run_id)
    await _until(done)
    return await m.run_store.get_run(run_id)


async def _events(m, run_id, type_, node_id=None):
    return [e for e in await m.run_store.events(run_id) if e.type == type_ and (node_id is None or e.node_id == node_id)]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _connects(port: int) -> bool:
    try:
        _, w = await asyncio.open_connection("127.0.0.1", port)
    except OSError:
        return False
    w.close()
    return True


async def test_an_event_line_reaches_the_scheduler_as_a_service_event(setup):
    m, services, prepared, exposed, seen = setup
    svc = prepared["svc"] = FakeService()
    port = _free_port()
    exposed["svc"] = [Exposure(port=port, reach="machine", target=_free_port())]
    record = await m.start(_wf("svc"))
    await _serving(m, record.id)
    assert [e.payload for e in await _events(m, record.id, "service_started", "svc")] == [
        {"addresses": svc.addresses, "exposed": [{"port": port, "reach": "machine"}]}]

    await svc.queue.put("just a log line")
    await svc.queue.put('TEAMAI-EVENT {"a": 1}')

    async def got():
        return seen == [{"a": 1}]
    await _until(got)
    assert [e.payload["value"] for e in await _events(m, record.id, "service_event", "svc")] == [{"a": 1}]

    assert await _connects(port)
    async def counted():
        return services.requests(record.id, "svc") == 1
    await _until(counted)

    await services.stop(record.id, "svc", "stopped by you")
    run = await _finished(m, record.id)
    assert run.status == "completed"
    assert svc.stops >= 1
    assert [e.payload for e in await _events(m, record.id, "service_stopped", "svc")] == [{"reason": "stopped by you"}]


async def test_a_bad_event_line_is_skipped_and_the_watch_goes_on(setup):
    m, services, prepared, _, seen = setup
    svc = prepared["svc"] = FakeService()
    record = await m.start(_wf("svc"))
    await _serving(m, record.id)
    await svc.queue.put("TEAMAI-EVENT nope")
    await svc.queue.put("TEAMAI-EVENT " + "[" * 100_000 + "]" * 100_000)  # too deep to parse
    await svc.queue.put('TEAMAI-EVENT {"ok": true}')

    async def got():
        return seen == [{"ok": True}]
    await _until(got)
    await _serving(m, record.id)  # the sink's round ends; the service still serves
    assert svc.stops == 0
    await services.stop(record.id, "svc", "stopped by you")
    assert (await _finished(m, record.id)).status == "completed"


async def test_a_broken_output_stream_fails_the_node(setup):
    m, services, prepared, exposed, _ = setup
    svc = prepared["svc"] = FakeService()
    port = _free_port()
    exposed["svc"] = [Exposure(port=port, reach="machine", target=_free_port())]
    record = await m.start(_wf("svc", sink=False))
    await _serving(m, record.id)
    await svc.queue.put(ValueError("Separator is found, but chunk is longer than limit"))
    run = await _finished(m, record.id)
    assert run.status == "failed"
    [failed] = await _events(m, record.id, "node_failed", "svc")
    assert failed.payload["error"] == (
        "reading the service's output failed: Separator is found, but chunk is longer than limit")
    assert svc.stops >= 1
    assert not await _connects(port)
    assert services._services == {}


async def test_a_crash_after_start_fails_the_node_and_leaves_nothing_running(setup):
    m, services, prepared, exposed, _ = setup
    svc = prepared["svc"] = FakeService()
    port = _free_port()
    exposed["svc"] = [Exposure(port=port, reach="machine", target=_free_port())]
    record = await m.start(_wf("svc", sink=False))
    await _serving(m, record.id)
    assert await _connects(port)

    svc.exit.set_result(3)
    run = await _finished(m, record.id)
    assert run.status == "failed"
    failed = await _events(m, record.id, "node_failed", "svc")
    assert [e.payload["error"] for e in failed] == ["the service exited with code 3"]
    assert svc.stops >= 1  # stop() was awaited: whatever the service left behind is cleaned up
    assert not await _connects(port)  # its proxy is closed
    assert services.requests(record.id, "svc") == 0
    await services.stop(record.id, "svc", "late")  # unknown now: a no-op


async def test_a_signal_teamai_did_not_send_stops_the_run_instead_of_failing_it(setup):
    """Restarting the backend sends SIGTERM to its process group, the sandbox's client too: the service
    ends with -15 before TeamAI's own shutdown stops it. That is a stop, not a crash."""
    m, services, prepared, exposed, _ = setup
    svc = prepared["svc"] = FakeService()
    record = await m.start(_wf("svc", sink=False))
    await _serving(m, record.id)

    svc.exit.set_result(-15)
    run = await _finished(m, record.id)
    assert run.status == "stopped"
    assert run.stop_reason == "the service was stopped from outside TeamAI (signal SIGTERM)"
    assert not await _events(m, record.id, "node_failed")
    assert [e.payload["reason"] for e in await _events(m, record.id, "service_stopped", "svc")] == [
        "the service was stopped from outside TeamAI (signal SIGTERM)"]
    assert not services.has_services(record.id)


async def test_the_run_ending_stops_its_services(setup):
    m, services, prepared, exposed, _ = setup
    svc = prepared["svc"] = FakeService()
    port = _free_port()
    exposed["svc"] = [Exposure(port=port, reach="machine", target=_free_port())]
    record = await m.start(_wf("svc"))
    await _serving(m, record.id)

    await m.stop(record.id, "stopped by you")
    run = await _finished(m, record.id)
    assert run.status == "stopped"
    assert svc.stops >= 1
    assert not await _connects(port)
    assert len(await _events(m, record.id, "service_stopped", "svc")) == 1
    assert not await _events(m, record.id, "node_failed")  # its exit after the stop is not a crash


async def test_stop_of_one_service_keeps_the_run_live_while_another_serves(setup):
    m, services, prepared, _, _ = setup
    one = prepared["one"] = FakeService()
    two = prepared["two"] = FakeService()
    record = await m.start(_wf("one", "two", sink=False))

    async def both():
        return len(await _events(m, record.id, "service_started")) == 2
    await _until(both)
    await _serving(m, record.id)

    await services.stop(record.id, "one", "stopped by you")
    await services.stop(record.id, "one", "stopped by you")  # twice is safe
    for _ in range(20):
        await asyncio.sleep(0)
    assert one.stops >= 1 and two.stops == 0
    assert m.is_live(record.id)
    assert m._live[record.id].scheduler.status == "serving"

    await services.stop(record.id, "two", "stopped by you")
    run = await _finished(m, record.id)
    assert run.status == "completed"
    assert two.stops >= 1
    assert not await _events(m, record.id, "node_failed")


async def test_a_port_that_will_not_open_stops_everything_already_started(setup):
    m, services, prepared, exposed, _ = setup
    svc = prepared["svc"] = FakeService()
    first = _free_port()
    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))
    taken.listen()
    try:
        exposed["svc"] = [Exposure(port=first, reach="machine", target=_free_port()),
                          Exposure(port=taken.getsockname()[1], reach="machine", target=_free_port())]
        record = await m.start(_wf("svc", sink=False))
        run = await _finished(m, record.id)
    finally:
        taken.close()
    assert run.status == "failed"
    [failed] = await _events(m, record.id, "node_failed", "svc")
    assert "already in use" in failed.payload["error"]
    assert svc.stops >= 1
    assert not await _connects(first)
    assert not await _events(m, record.id, "service_started")


async def test_a_start_on_a_stopping_run_leaves_nothing_running(setup):
    m, services, prepared, exposed, _ = setup
    svc = prepared["late"] = FakeService()
    port = _free_port()
    exposed["late"] = [Exposure(port=port, reach="machine", target=_free_port())]
    m.on_run_finished = None  # as if the start finished after the run's end was handled
    record = await m.start(_wf("late", sink=False))
    run = await _finished(m, record.id)
    assert run.status == "stopped"
    assert svc.stops >= 1
    assert not await _connects(port)
    assert services._services == {}


async def test_sweep_removes_this_installs_containers_only(tmp_path, monkeypatch):
    wrapper = tmp_path / "wrapper"
    wrapper.write_text("")
    monkeypatch.setattr(manager_mod, "WRAPPER", str(wrapper))
    calls = []

    class Proc:
        returncode = 0

        async def communicate(self):
            return out, b""

    out = f"teamai-{INSTALL}-r1-web-env-0\nteamai-other-r1-web-env-0\nmine\n".encode()

    async def fake_exec(*argv, **kw):
        calls.append(list(argv))
        return Proc()

    monkeypatch.setattr(manager_mod.asyncio, "create_subprocess_exec", fake_exec)
    services = ServiceManager(None, INSTALL)
    await services.sweep()
    assert len(calls) == 3
    argv = calls[0]
    assert argv[:5] == ["sudo", "-n", "-u", "harness-containers", "--"]
    rest = argv[argv.index("rm"):]
    assert rest == ["rm", "-f", "--filter", f"label=teamai.install={INSTALL}"]

    assert [c[6:] for c in calls[1:]] == [["secret", "ls", "--format", "{{.Name}}"],
                                          ["secret", "rm", f"teamai-{INSTALL}-r1-web-env-0"]]

    # A failing rm is logged, never raised; a machine without the wrapper is skipped silently.
    Proc.returncode = 1
    await services.sweep()
    monkeypatch.setattr(manager_mod, "WRAPPER", str(tmp_path / "missing"))
    await services.sweep()
    assert len(calls) == 5


async def test_a_service_that_ended_itself_for_a_reason_fails_the_node_with_it(setup):
    m, services, prepared, _, _ = setup
    svc = prepared["svc"] = FakeService()
    record = await m.start(_wf("svc", sink=False))
    await _serving(m, record.id)
    svc.failure = "storage full (limit 10 MB)"
    svc.exit.set_result(-9)
    assert (await _finished(m, record.id)).status == "failed"
    assert [e.payload["error"] for e in await _events(m, record.id, "node_failed", "svc")] == [
        "storage full (limit 10 MB)"]


async def test_a_timed_stop_stops_the_service_when_its_time_is_up(setup):
    m, services, prepared, _, _ = setup
    svc = prepared["svc"] = FakeService()
    record = await m.start(_wf("svc", sink=False))
    await _serving(m, record.id)
    services.stop_at(record.id, "svc", 30)
    services.stop_at(record.id, "svc", 0.05)  # the second replaces the first
    run = await _finished(m, record.id)
    assert run.status == "completed"
    assert [e.payload for e in await _events(m, record.id, "service_stopped", "svc")] == [{"reason": "timed stop"}]
    assert svc.stops == 1


async def test_a_timed_stop_is_cancelled_when_the_service_stops_another_way(setup):
    m, services, prepared, _, _ = setup
    prepared["a"], prepared["b"], prepared["c"] = FakeService(), FakeService(), FakeService()
    record = await m.start(_wf("a", "b", "c", sink=False))
    await _serving(m, record.id)
    assert [s["node_id"] for s in services.services(record.id)] == ["a", "b", "c"]
    for node in ("a", "b", "c"):
        services.stop_at(record.id, node, 30)
    timers = {node: services._services[(record.id, node)].timer for node in ("a", "b", "c")}
    await services.stop(record.id, "a", "stopped by you")  # an owner stop
    await asyncio.sleep(0)  # a cancelled task ends at its next step
    assert timers["a"].cancelled() and not timers["b"].done()
    prepared["b"].exit.set_result(1)  # a crash: it fails the run, and the run's end stops c
    assert (await _finished(m, record.id)).status == "failed"
    await asyncio.sleep(0)
    assert all(t.cancelled() for t in timers.values())
    assert await _events(m, record.id, "service_stopped", "c")  # stopped by the run's end, not the timer

    with pytest.raises(KeyError):  # a timed stop of a service that is gone
        services.stop_at(record.id, "c", 1)


async def test_hooks_are_told_plain_lines_events_and_connections(setup):
    m, services, prepared, exposed, seen = setup
    told = []

    async def hook(kind):
        async def f(slug, run_id, node_id, x):
            told.append((kind, slug, run_id, node_id, x))
        return f

    services.on_line, services.on_event, services.on_connection = (
        await hook("line"), await hook("event"), await hook("connection"))
    svc = prepared["svc"] = FakeService()
    port = _free_port()
    exposed["svc"] = [Exposure(port=port, reach="machine", target=_free_port())]
    record = await m.start(_wf("svc"))
    await _serving(m, record.id)
    await svc.queue.put("ERROR a log line")
    await svc.queue.put('TEAMAI-EVENT {"level": "error"}')
    assert await _connects(port)

    async def all_told():
        return len(told) == 3
    await _until(all_told)
    by_kind = {t[0]: t[1:] for t in told}
    assert by_kind["line"] == ("s", record.id, "svc", "ERROR a log line")
    assert by_kind["event"] == ("s", record.id, "svc", {"level": "error"})
    slug, run_id, node_id, peer = by_kind["connection"]
    assert (slug, run_id, node_id) == ("s", record.id, "svc") and peer.startswith("127.0.0.1:")
    await services.stop(record.id, "svc", "stopped by you")
    await _finished(m, record.id)
