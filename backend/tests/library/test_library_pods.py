"""Library nodes call start_pod / stop_pod: requests reach TeamAI's PodManager over the child's
stdin/stdout, and every pod a node started is stopped however the node ends."""

import asyncio
import sys
from types import SimpleNamespace

import pytest

from app.engine.runner import NodeContext
from app.library.node import LibraryNodeType
from app.library.spec import LibraryVersion
from app.nodes.base import NodeError
from app.nodes.subprocess_runner import run_python
from app.pods.manager import PodError
from app.services.catalog import ServiceCatalog
from app.store.secrets import SecretStore
from test_spec import make

SERVICES = """providers:
  runpod: {title: RunPod, kind: runpod, key: RUNPOD_API_KEY}
  other-runpod: {title: Second RunPod, kind: runpod, key: OTHER_RUNPOD_KEY}
services:
  runpod-4090: {charge: hour, price: 0.69, provider: runpod, gpu: {type: NVIDIA GeForce RTX 4090}}
  free-api: {charge: unit, unit: call, price: 0.5, key: FREE_KEY}
"""
SPEC = {"image": "img:1", "ports": ["8888/http"]}
POD = {"pod_id": "pod-test-1", "ports": [], "proxy_url": "https://pod-test-1-8888.proxy.runpod.net"}


class FakeEnvs:
    async def ensure(self, packages):
        return sys.executable


class FakePods:
    """Records every call; start answers POD (or raises `fail`), and may wait on `hold` first."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.fail: str | None = None
        self.started = asyncio.Event()
        self.stopped_node = asyncio.Event()

    async def start(self, run_id, slug, node_id, iteration, service, spec):
        self.calls.append(("start", run_id, slug, node_id, iteration, service, spec))
        self.started.set()
        if self.fail:
            raise PodError(self.fail)
        return dict(POD)

    async def stop_pod(self, run_id, node_id, iteration, pod_id):
        self.calls.append(("stop_pod", run_id, node_id, iteration, pod_id))
        return True

    async def stop_node(self, run_id, node_id, iteration):
        await asyncio.sleep(0.05)  # a stop that takes a moment must still finish under cancel
        self.calls.append(("stop_node", run_id, node_id, iteration))
        self.stopped_node.set()


def catalog(tmp_path) -> ServiceCatalog:
    path = tmp_path / "services.yaml"
    path.write_text(SERVICES)
    return ServiceCatalog(path, tmp_path / "none.yaml")


def lib(tmp_path, code, services=("runpod-4090",), secrets=()):
    spec = make(code=code, services=list(services), secrets=list(secrets), inputs=[])
    v = LibraryVersion(spec=spec, version=1, proposed_by="o", proposed_at=1.0, approved_by="o", approved_at=1.0)
    store = SecretStore(tmp_path / "s.json")
    store.set("RUNPOD_API_KEY", "rpa_TESTKEY000")
    store.set("OTHER_RUNPOD_KEY", "rpa_OTHERKEY00")
    store.set("FREE_KEY", "free-key-value")
    return LibraryNodeType(v, FakeEnvs(), store, services=catalog(tmp_path))


def ctx_for(tmp_path, pods):
    events = []

    class Store:
        async def add_usage(self, *a):
            pass

    async def emit(live, type_, payload, node_id, iteration):
        events.append((type_, payload))

    mgr = SimpleNamespace(catalog=None, services=catalog(tmp_path), run_store=Store(), _emit=emit,
                          add_cost=lambda live, cost: None, pods=pods)
    live = SimpleNamespace(run_id="r1", slug="wf", goal=None, usage={}, pending=set(), stopped=False)
    return NodeContext(mgr, live, "n", 2), live, events


async def _run(t, ctx, live):
    try:
        return await t.run(ctx, {}, t.Config())
    finally:
        await asyncio.gather(*live.pending)


async def test_start_pod_roundtrip(tmp_path):
    pods = FakePods()
    t = lib(tmp_path, "out = start_pod('runpod-4090', {'image': 'img:1', 'ports': ['8888/http']})")
    ctx, live, _ = ctx_for(tmp_path, pods)
    assert await _run(t, ctx, live) == {"out": POD}
    assert pods.calls[0] == ("start", "r1", "wf", "n", 2, "runpod-4090", SPEC)
    assert pods.calls[-1] == ("stop_node", "r1", "n", 2)


async def test_two_starts_answered_in_order(tmp_path):
    pods = FakePods()
    code = "a = start_pod('runpod-4090', {'image': 'a'})\nb = start_pod('runpod-4090', {'image': 'b'})\nout = [a['pod_id'], b['pod_id']]"
    t = lib(tmp_path, code)
    ctx, live, _ = ctx_for(tmp_path, pods)
    assert await _run(t, ctx, live) == {"out": ["pod-test-1", "pod-test-1"]}
    assert [c[6]["image"] for c in pods.calls if c[0] == "start"] == ["a", "b"]


async def test_start_pod_error_raises_in_child(tmp_path):
    pods = FakePods()
    pods.fail = "runpod-4090: the pod failed to start (RunPod status EXITED)"
    code = ("try:\n    start_pod('runpod-4090', {'image': 'x'})\n    out = 'no error'\n"
            "except RuntimeError as e:\n    out = str(e)")
    t = lib(tmp_path, code)
    ctx, live, _ = ctx_for(tmp_path, pods)
    assert await _run(t, ctx, live) == {"out": pods.fail}


async def test_start_pod_undeclared_service_refused(tmp_path):
    pods = FakePods()
    code = ("try:\n    start_pod('free-api', {'image': 'x'})\nexcept RuntimeError as e:\n    out = str(e)")
    t = lib(tmp_path, code, services=["runpod-4090", "free-api"])
    ctx, live, _ = ctx_for(tmp_path, pods)
    out = await _run(t, ctx, live)
    assert out == {"out": "free-api is not a RunPod service this node declares"}
    assert not [c for c in pods.calls if c[0] == "start"]


async def test_node_end_stops_its_pods(tmp_path):
    pods = FakePods()
    t = lib(tmp_path, "out = 1")
    ctx, live, _ = ctx_for(tmp_path, pods)
    assert await _run(t, ctx, live) == {"out": 1}
    assert pods.calls == [("stop_node", "r1", "n", 2)]


async def test_node_raise_stops_its_pods(tmp_path):
    pods = FakePods()
    t = lib(tmp_path, "start_pod('runpod-4090', {'image': 'x'})\nraise ValueError('boom')")
    ctx, live, _ = ctx_for(tmp_path, pods)
    with pytest.raises(NodeError, match="boom"):
        await _run(t, ctx, live)
    assert pods.calls[-1] == ("stop_node", "r1", "n", 2)


async def test_node_timeout_stops_its_pods(tmp_path, monkeypatch):
    monkeypatch.setattr("app.library.node.MINUTE_S", 1)  # timeout_minutes 1 = one second
    pods = FakePods()
    t = lib(tmp_path, "import time\nstart_pod('runpod-4090', {'image': 'x'})\ntime.sleep(30)\nout = 1")
    t.version.spec.timeout_minutes = 1
    ctx, live, _ = ctx_for(tmp_path, pods)
    with pytest.raises(NodeError, match="timed out"):
        await _run(t, ctx, live)
    assert pods.calls[-1] == ("stop_node", "r1", "n", 2)


async def test_node_cancel_stops_its_pods(tmp_path):
    pods = FakePods()
    t = lib(tmp_path, "import time\nstart_pod('runpod-4090', {'image': 'x'})\ntime.sleep(30)\nout = 1")
    ctx, live, _ = ctx_for(tmp_path, pods)
    task = asyncio.create_task(t.run(ctx, {}, t.Config()))
    await asyncio.wait_for(pods.started.wait(), 10)
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # Awaited inside the cancelled task, not left running behind it.
    assert pods.calls[-1] == ("stop_node", "r1", "n", 2)


async def test_node_double_cancel_still_stops_its_pods(tmp_path):
    pods = FakePods()
    t = lib(tmp_path, "import time\nstart_pod('runpod-4090', {'image': 'x'})\ntime.sleep(30)\nout = 1")
    ctx, live, _ = ctx_for(tmp_path, pods)
    task = asyncio.create_task(t.run(ctx, {}, t.Config()))
    await asyncio.wait_for(pods.started.wait(), 10)
    await asyncio.sleep(0.2)
    task.cancel()
    for _ in range(5):
        await asyncio.sleep(0.01)
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ("stop_node", "r1", "n", 2) in pods.calls


async def test_runpod_key_not_given_to_child(tmp_path):
    pods = FakePods()
    t = lib(tmp_path, "out = sorted(secrets)", services=["runpod-4090", "free-api"])
    ctx, live, _ = ctx_for(tmp_path, pods)
    out = await _run(t, ctx, live)
    assert out == {"out": ["FREE_KEY"]}


async def test_runpod_key_declared_as_secret_fails_the_node(tmp_path):
    for key in ("RUNPOD_API_KEY", "OTHER_RUNPOD_KEY"):  # any RunPod provider's key, declared or not
        t = lib(tmp_path, "out = 1", services=[], secrets=[key])
        ctx, live, _ = ctx_for(tmp_path, FakePods())
        with pytest.raises(NodeError) as err:
            await _run(t, ctx, live)
        assert str(err.value) == f"{key} is held by TeamAI for RunPod pods; a node can't receive it"


async def test_spend_on_runpod_service_refused(tmp_path):
    pods = FakePods()
    t = lib(tmp_path, "spend('runpod-4090', 3)\nout = 1")
    ctx, live, events = ctx_for(tmp_path, pods)
    assert await _run(t, ctx, live) == {"out": 1}
    msg = "runpod-4090: pod time is counted by TeamAI"
    acc = live.usage[("n", 2)]
    assert acc["warnings"] == [msg] and acc["cost"] == 0.0 and "services" not in acc
    assert ("log", {"level": "warn", "message": msg}) in events


async def test_stop_own_pod(tmp_path):
    pods = FakePods()
    t = lib(tmp_path, "p = start_pod('runpod-4090', {'image': 'x'})\nout = stop_pod(p['pod_id'])")
    ctx, live, _ = ctx_for(tmp_path, pods)
    assert await _run(t, ctx, live) == {"out": True}
    assert ("stop_pod", "r1", "n", 2, "pod-test-1") in pods.calls


async def test_stop_foreign_pod_refused(tmp_path):
    pods = FakePods()
    code = ("try:\n    stop_pod('pod-test-9')\n    out = 'stopped'\n"
            "except RuntimeError as e:\n    out = str(e)")
    t = lib(tmp_path, code)
    ctx, live, _ = ctx_for(tmp_path, pods)
    assert await _run(t, ctx, live) == {"out": "not a pod this node started"}
    assert not [c for c in pods.calls if c[0] == "stop_pod"]


async def test_no_pods_without_a_runpod_service(tmp_path):
    pods = FakePods()
    t = lib(tmp_path, "out = 'start_pod' in globals() or 'stop_pod' in globals()", services=["free-api"])
    ctx, live, _ = ctx_for(tmp_path, pods)
    assert await _run(t, ctx, live) == {"out": False}
    assert pods.calls == []


async def test_no_pod_manager_refuses_start(tmp_path):
    code = ("try:\n    start_pod('runpod-4090', {'image': 'x'})\nexcept RuntimeError as e:\n    out = str(e)")
    t = lib(tmp_path, code)
    ctx, live, _ = ctx_for(tmp_path, None)
    assert await _run(t, ctx, live) == {"out": "RunPod pods are not available in this TeamAI"}


# --- run_python's side of the protocol ------------------------------------------


async def test_pod_line_without_listener_refused_with_warning():
    logs, warns = [], []
    code = ("import sys\nsys.__stdout__.write('POD {\"op\": \"start\", \"n\": 1}\\n')\nsys.__stdout__.flush()\n"
            "out = 'start_pod' in globals()")
    out = await run_python(code, {}, ["out"], 10, on_log=logs.append, cancelled=lambda: False,
                           on_warn=warns.append)
    assert out == {"out": False}
    assert warns == ["pod refused: this node starts no pods"]


async def test_malformed_pod_line_warned():
    warns, seen = [], []

    async def on_pod(req):
        seen.append(req)
        return {}

    code = ("import sys\nfor l in ('POD nope', 'POD [1]', 'POD {\"n\": \"x\"}'):\n"
            "    sys.__stdout__.write(l + '\\n')\nsys.__stdout__.flush()\nout = 1")
    out = await run_python(code, {}, ["out"], 10, on_log=lambda m: None, cancelled=lambda: False,
                           on_warn=warns.append, on_pod=on_pod)
    assert out == {"out": 1}
    assert seen == [] and warns == ["pod refused: malformed POD line"] * 3


async def test_child_exit_while_a_request_is_pending():
    """The child exits with its request unanswered: the run ends, and the request is cancelled."""
    gate = asyncio.Event()
    cancelled = []

    async def on_pod(req):
        try:
            await gate.wait()
        except asyncio.CancelledError:
            cancelled.append(req["op"])
            raise
        return {}

    code = ("import sys, json, os\nsys.__stdout__.write('POD ' + json.dumps({'op': 'start', 'n': 1}) + '\\n')\n"
            "sys.__stdout__.flush()\nout = 1")
    out = await asyncio.wait_for(run_python(code, {}, ["out"], 10, on_log=lambda m: None,
                                            cancelled=lambda: False, on_pod=on_pod), 10)
    assert out == {"out": 1}
    assert cancelled == ["start"]


async def test_child_cannot_read_replies_from_stdin():
    async def on_pod(req):
        return {}

    out = await run_python("import sys\nout = sys.stdin.read()", {}, ["out"], 10, on_log=lambda m: None,
                           cancelled=lambda: False, on_pod=on_pod)
    assert out == {"out": ""}
