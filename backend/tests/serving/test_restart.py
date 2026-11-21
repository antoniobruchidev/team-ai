"""ServiceManager.restart: a new service behind the same proxies, the run's hold kept."""

import asyncio

import pytest
from pydantic import BaseModel

from sandbox_fake import _keys
from app.engine.graph import Node, Workflow
from app.engine.runner import RunManager
from app.nodes.base import NodeType, Port
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.serving.manager import ServiceManager
from app.serving.proxy import Exposure
from app.store.runs import RunStore
from tests.serving.test_manager import INSTALL, FakeService, _connects, _events, _finished, _free_port, _serving


class _Cfg(BaseModel):
    pass


class Relaunching(NodeType):
    """Starts services[0]; each relaunch hands out the next one. `fixed` serves without a relaunch."""
    name = "relaunching"
    title = "Relaunching"
    family = "test"
    outputs = [Port("address", "text")]
    Config = _Cfg

    def __init__(self, services: list, exposed: list, fixed: bool = False):
        self.services, self.exposed, self.fixed = services, exposed, fixed
        self.relaunches = 0

    async def run(self, ctx, inputs, config):
        async def relaunch():
            self.relaunches += 1
            return self.services[self.relaunches]

        addresses = await ctx.services.start(ctx, self.services[0], exposed=self.exposed,
                                             relaunch=None if self.fixed else relaunch)
        return {"address": addresses["address"]}


@pytest.fixture
async def world(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    await store.open()
    (tmp_path / "m.yaml").write_text("providers: {}\nmodels: []\n")
    m = RunManager(Registry(), store, Catalog(tmp_path / "m.yaml"), _keys())
    services = ServiceManager(m, INSTALL)
    m.service_manager = services
    m.on_run_finished = services.on_run_finished
    yield m, services
    await m.shutdown()
    await services.close()
    await store.close()


def _wf():
    return Workflow(name="S", slug="s", nodes=[Node(id="svc", type="relaunching")], edges=[])


async def test_restart_keeps_the_proxy_port_and_the_hold(world):
    m, services = world
    old, new = FakeService(), FakeService()
    new.addresses = {"address": "http://127.0.0.1:10"}
    port = _free_port()
    node = Relaunching([old, new], [Exposure(port=port, reach="machine", target=_free_port())])
    m.registry.register(node)
    record = await m.start(_wf())
    await _serving(m, record.id)

    assert await services.restart(record.id, "svc") == {"address": "http://127.0.0.1:10"}

    assert old.stops >= 1 and new.stops == 0
    assert services.has_services(record.id)
    assert await _connects(port)
    await _serving(m, record.id)
    assert [e.payload for e in await _events(m, record.id, "service_started", "svc")] == [
        {"addresses": {"address": "http://127.0.0.1:9"}, "exposed": [{"port": port, "reach": "machine"}]},
        {"addresses": {"address": "http://127.0.0.1:10"}, "exposed": [{"port": port, "reach": "machine"}]}]
    assert not await _events(m, record.id, "node_failed")
    assert services.services(record.id)[0]["addresses"] == {"address": "http://127.0.0.1:10"}

    new.exit.set_result(3)  # the new service is watched: its crash fails the node
    run = await _finished(m, record.id)
    assert run.status == "failed"
    assert [e.payload["error"] for e in await _events(m, record.id, "node_failed", "svc")] == [
        "the service exited with code 3"]
    assert not await _connects(port)


async def test_a_stop_after_a_restart_ends_the_run(world):
    m, services = world
    old, new = FakeService(), FakeService()
    m.registry.register(Relaunching([old, new], []))
    record = await m.start(_wf())
    await _serving(m, record.id)
    await services.restart(record.id, "svc")
    await services.stop(record.id, "svc", "stopped by you")
    assert (await _finished(m, record.id)).status == "completed"
    assert new.stops >= 1


async def test_restart_without_relaunch_or_service_is_refused(world):
    m, services = world
    svc = FakeService()
    m.registry.register(Relaunching([svc], [], fixed=True))
    record = await m.start(_wf())
    await _serving(m, record.id)
    with pytest.raises(RuntimeError, match="this service cannot restart"):
        await services.restart(record.id, "svc")
    with pytest.raises(KeyError):
        await services.restart(record.id, "nope")
    assert svc.stops == 0 and services.has_services(record.id)


async def test_a_relaunch_that_fails_fails_the_node(world):
    m, services = world
    old = FakeService()
    port = _free_port()
    m.registry.register(Relaunching([old], [Exposure(port=port, reach="machine", target=_free_port())]))
    record = await m.start(_wf())
    await _serving(m, record.id)
    with pytest.raises(IndexError):  # no next service to hand out
        await services.restart(record.id, "svc")
    run = await _finished(m, record.id)
    assert run.status == "failed"
    [failed] = await _events(m, record.id, "node_failed", "svc")
    assert failed.payload["error"].startswith("the service could not restart:")
    assert not services.has_services(record.id)
    assert not await _connects(port)


class SlowRelaunching(Relaunching):
    """Its relaunch waits for `go`, then hands out services[1] or, with `fail`, raises."""
    name = "slow_relaunching"

    def __init__(self, services: list, exposed: list):
        super().__init__(services, exposed)
        self.go, self.waiting, self.fail = asyncio.Event(), asyncio.Event(), False

    async def run(self, ctx, inputs, config):
        async def relaunch():
            self.waiting.set()
            await self.go.wait()
            if self.fail:
                raise RuntimeError("relaunch broke")
            return self.services[1]

        addresses = await ctx.services.start(ctx, self.services[0], exposed=self.exposed, relaunch=relaunch)
        return {"address": addresses["address"]}


@pytest.mark.parametrize("fail", [False, True])
async def test_a_node_run_again_during_a_restart_keeps_its_new_service_and_nothing_else(world, fail):
    from app.engine.runner import NodeContext

    m, services = world
    old, relaunched, again = FakeService(), FakeService(), FakeService()
    again.addresses = {"address": "http://127.0.0.1:11"}
    port = _free_port()
    node = SlowRelaunching([old, relaunched], [Exposure(port=port, reach="machine", target=_free_port())])
    node.fail = fail
    m.registry.register(node)
    wf = Workflow(name="S", slug="s", nodes=[Node(id="svc", type="slow_relaunching")], edges=[])
    record = await m.start(wf)
    await _serving(m, record.id)

    restart = asyncio.create_task(services.restart(record.id, "svc"))
    await node.waiting.wait()
    # The node runs again while the relaunch is pending: its new service replaces the entry.
    ctx = NodeContext(m, m._live[record.id], "svc", 2)
    await services.start(ctx, again, exposed=[Exposure(port=_free_port(), reach="machine", target=_free_port())])
    node.go.set()
    with pytest.raises(RuntimeError):
        await restart

    assert relaunched.stops == (0 if fail else 1)  # relaunched for nobody: stopped
    assert services._services[(record.id, "svc")].service is again
    assert not await _connects(port)  # the old entry's proxy is closed
    assert not await _events(m, record.id, "node_failed")
    await _serving(m, record.id)
    started = [e.payload["addresses"] for e in await _events(m, record.id, "service_started", "svc")]
    assert started == [{"address": "http://127.0.0.1:9"}, {"address": "http://127.0.0.1:11"}]
    await services.stop(record.id, "svc", "stopped by you")
    assert (await _finished(m, record.id)).status == "completed"
    assert again.stops >= 1


async def test_a_failed_service_started_record_does_not_undo_the_restart(world, monkeypatch):
    m, services = world
    old, new = FakeService(), FakeService()
    m.registry.register(Relaunching([old, new], []))
    record = await m.start(_wf())
    await _serving(m, record.id)
    emit = m._emit

    async def failing(live, type_, *a):
        if type_ == "service_started":
            raise OSError("disk full")
        return await emit(live, type_, *a)

    monkeypatch.setattr(m, "_emit", failing)
    assert await services.restart(record.id, "svc") == new.addresses
    assert services._services[(record.id, "svc")].service is new and new.stops == 0
