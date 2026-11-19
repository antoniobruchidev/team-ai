"""PodManager: records a pod before creating it, starts it on RunPod, refuses what the service forbids,
and counts a stop only once RunPod confirms it. RunPod is faked with httpx.MockTransport."""

import asyncio
import json
import os
import stat

import httpx
import pytest

from app.pods.manager import PodError, PodManager, install_id, parse_pod_name, pod_name
from app.services.catalog import ServiceCatalog
from app.store.runs import RunStore
from app.store.secrets import SecretStore

KEY = "rpa_TESTKEY000"
SERVICES = """
providers:
  runpod: {title: RunPod, kind: runpod, key: RUNPOD_API_KEY}
services:
  runpod-4090: {charge: hour, price: 0.69, provider: runpod, gpu: {type: NVIDIA GeForce RTX 4090, count: 2}}
  runpod-free: {charge: hour, provider: runpod, gpu: {type: NVIDIA A40}}
  plain: {charge: unit, unit: call, price: 0.1}
"""
SPEC = {"image": "img:1", "ports": ["8888/http", "22/tcp"], "disk_gb": 40, "env": {"A": "b"}}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class FakeRunPod:
    """Pods by id; each GET walks the pod through `statuses`; DELETE removes it unless `stuck`."""

    def __init__(self):
        self.requests: list[tuple[str, str, dict | None]] = []
        self.pods: dict[str, dict] = {}
        self.statuses = ["STARTING", "RUNNING"]
        self.cost = 0.69
        self.stuck = False  # DELETE answers 204 but the pod stays
        self.delete_fails = False
        self.on_create = None
        self.on_get = None
        self.templates_status = 200
        self.templates = [
            {"id": "tpl-comfy", "name": "ComfyUI", "image": "runpod/comfy:1", "ports": ["8188/http"],
             "disk": 50, "category": "NVIDIA", "serverless": False, "readme": "long text",
             "env": {"HF_TOKEN": "hf_SECRETVALUE"}},
            {"id": "tpl-serverless", "name": "Worker", "image": "runpod/worker:1", "serverless": True},
            {"id": "tpl-noimage", "name": "Empty", "serverless": False},
        ]
        self.templates_page = 2  # items per page
        self.catalog_status = 200
        self.catalog = [  # RunPod's official catalog: no cursor, at most 100 items
            {"id": "cw3nka7d08", "name": "ComfyUI - CUDA 12.8", "image": "runpod/comfyui:1.3.3",
             "ports": ["8188/http", "22/tcp"], "disk": 150, "category": "NVIDIA", "serverless": False,
             "public": True, "env": {}},
            {"id": "tpl-comfy", "name": "Catalog copy", "image": "runpod/other:1", "serverless": False},
        ]
        self._n = 0

    async def __call__(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else None
        self.requests.append((req.method, req.url.path, body))
        path = req.url.path.removeprefix("/v2")
        if req.method == "GET" and path == "/templates":
            if self.templates_status != 200:
                return httpx.Response(self.templates_status, json={"title": "Forbidden", "detail": "no scope"})
            # The documented v2 shape: items under `templates`, one cursor page at a time.
            start = int(req.url.params.get("cursor") or 0)
            end = start + self.templates_page
            more = end < len(self.templates)
            return httpx.Response(200, json={
                "templates": self.templates[start:end],
                "pagination": {"hasNextPage": more, "nextCursor": str(end) if more else None},
            })
        if req.method == "GET" and path == "/catalog/templates":
            if self.catalog_status != 200:
                return httpx.Response(self.catalog_status, json={"title": "Forbidden", "detail": "no scope"})
            return httpx.Response(200, json={"templates": self.catalog,
                                             "pagination": {"hasNextPage": False, "nextCursor": None}})
        if req.method == "POST" and path == "/pods":
            if self.on_create is not None:
                await self.on_create(body)
            self._n += 1
            pid = f"pod-test-{self._n}"
            self.pods[pid] = {"id": pid, "name": body["name"], "status": "PROVISIONING", "cost": self.cost,
                              "_walk": list(self.statuses)}
            return httpx.Response(201, json=self._public(self.pods[pid]))
        if path.startswith("/pods/"):
            pid = path.removeprefix("/pods/")
            pod = self.pods.get(pid)
            if req.method == "GET":
                if self.on_get is not None:
                    self.on_get()
                if pod is None:
                    return httpx.Response(404, json={"title": "Not Found"})
                if pod["_walk"]:
                    pod["status"] = pod["_walk"].pop(0)
                return httpx.Response(200, json=self._public(pod))
            if req.method == "DELETE":
                if self.delete_fails:
                    return httpx.Response(500, json={"title": "Internal"})
                if pod is not None and not self.stuck:
                    del self.pods[pid]
                return httpx.Response(204)
        return httpx.Response(400, json={"title": "unexpected"})

    @staticmethod
    def _public(pod: dict) -> dict:
        out = {k: v for k, v in pod.items() if not k.startswith("_")}
        if out["status"] == "RUNNING":
            out["runtime"] = {"ports": [{"private": 22, "public": 40022, "type": "tcp", "ip": "192.0.2.1"}]}
        return out

    def calls(self, method: str) -> list[tuple[str, str, dict | None]]:
        return [r for r in self.requests if r[0] == method]


@pytest.fixture
async def env(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    await store.open()
    (tmp_path / "s.yaml").write_text(SERVICES)
    services = ServiceCatalog(tmp_path / "s.yaml", tmp_path / "none.yaml")
    secrets = SecretStore(tmp_path / "secrets.json")
    secrets.set("RUNPOD_API_KEY", KEY)
    fake = FakeRunPod()
    clock = Clock()
    pods = PodManager(store, services, secrets, tmp_path / "data", clock=clock,
                      transport=httpx.MockTransport(fake), poll_s=0, start_timeout_s=600)
    yield pods, store, fake, clock, secrets
    await store.close()


async def start(pods, run_id="run1", node_id="gpu", service="runpod-4090", spec=SPEC):
    return await pods.start(run_id, "flow", node_id, 0, service, dict(spec))


async def test_start_records_before_create(env):
    pods, store, fake, _, _ = env
    seen = []

    async def on_create(body):
        seen.extend(await store.pods_where(run_id="run1"))

    fake.on_create = on_create
    out = await start(pods)
    assert len(seen) == 1 and seen[0]["status"] == "starting" and seen[0]["pod_id"] is None
    assert seen[0]["service"] == "runpod-4090" and seen[0]["provider"] == "runpod" and seen[0]["node_id"] == "gpu"
    assert out["pod_id"] == "pod-test-1"
    assert out["proxy_url"] == "https://pod-test-1-8888.proxy.runpod.net"
    assert out["ports"] == [{"private": 22, "public": 40022, "type": "tcp", "ip": "192.0.2.1"}]
    [rec] = await store.pods_where(run_id="run1")
    assert rec["status"] == "running" and rec["pod_id"] == "pod-test-1" and rec["rate"] == 0.69
    assert rec["started_at"] == 1000.0


async def test_start_name_and_gpu_from_service(env):
    pods, _, fake, _, _ = env
    await start(pods)
    [(_, _, body)] = fake.calls("POST")
    assert body == {
        "name": pod_name(pods.install_id, "run1"),
        "image": "img:1", "ports": ["8888/http", "22/tcp"], "disk": 40, "env": {"A": "b"},
        "gpu": {"id": "NVIDIA GeForce RTX 4090", "count": 2},
    }
    assert "tags" not in body
    assert body["name"] == f"teamai-{pods.install_id}-run1"


def test_pod_name_round_trip():
    assert parse_pod_name("abcd", pod_name("abcd", "run-x1")) == "run-x1"
    assert parse_pod_name("abcd", "teamai-other-run-x1") is None
    assert parse_pod_name("abcd", "teamai-abcd-") is None
    assert parse_pod_name("abcd", "my own pod") is None


async def test_second_pod_same_provider_refused(env):
    pods, store, fake, _, _ = env
    await start(pods, node_id="first")
    with pytest.raises(PodError) as ei:
        await start(pods, node_id="second", service="runpod-4090")
    assert str(ei.value) == "this run already has a RunPod pod running: runpod-4090, started by first"
    assert len(fake.calls("POST")) == 1
    assert len(await store.pods_where(run_id="run1")) == 1
    await start(pods, run_id="run2", node_id="second")  # another run may
    [rec] = await store.pods_where(run_id="run1")
    assert await pods.stop(rec["id"])
    await start(pods, node_id="second")  # once stopped, a new one may start


async def test_rate_above_price_refused_and_terminated(env):
    pods, store, fake, _, _ = env
    fake.cost = 0.79
    with pytest.raises(PodError) as ei:
        await start(pods)
    assert str(ei.value) == "runpod-4090: RunPod charges $0.79/h, above the $0.69/h set in Settings → Services"
    assert ("DELETE", "/v2/pods/pod-test-1", None) in fake.requests
    [rec] = await store.pods_where(run_id="run1")
    assert rec["status"] == "failed" and rec["rate"] == 0.79
    assert pods.running_for_run("run1") == []


async def test_unpriced_service_cannot_start(env):
    pods, store, fake, _, _ = env
    with pytest.raises(PodError) as ei:
        await start(pods, service="runpod-free")
    assert str(ei.value) == "runpod-free: no price, cannot start pods"
    for service in ("plain", "nope"):
        with pytest.raises(PodError):
            await start(pods, service=service)
    assert fake.requests == [] and await store.pods_where() == []


async def test_missing_key_message(env):
    pods, store, fake, _, secrets = env
    secrets.delete("RUNPOD_API_KEY")
    with pytest.raises(PodError) as ei:
        await start(pods)
    assert str(ei.value) == "add a key for runpod in Settings → Services"
    assert fake.requests == [] and await store.pods_where() == []


@pytest.mark.parametrize("spec, message", [
    ({"ports": []}, "image is required"),
    ({"image": "i", "gpu": "H100"}, "unknown pod setting gpu"),
    ({"image": "i", "disk_gb": 0}, "disk_gb must be a whole number from 1 to 2000"),
    ({"image": "i", "disk_gb": True}, "disk_gb must be a whole number from 1 to 2000"),
    ({"image": "i", "ports": "80/http"}, "ports must be a list of strings"),
    ({"image": "i", "env": {"A": 1}}, "env must map names to strings"),
])
async def test_bad_spec_refused(env, spec, message):
    pods, store, fake, _, _ = env
    with pytest.raises(PodError) as ei:
        await start(pods, spec=spec)
    assert message in str(ei.value)
    assert fake.requests == [] and await store.pods_where() == []


async def test_start_error_status_terminates(env):
    pods, store, fake, _, _ = env
    fake.statuses = ["STARTING", "ERROR"]
    with pytest.raises(PodError) as ei:
        await start(pods)
    assert "ERROR" in str(ei.value)
    assert fake.calls("DELETE") and fake.pods == {}
    [rec] = await store.pods_where(run_id="run1")
    assert rec["status"] == "failed" and rec["stopped_at"] is not None
    assert pods.running_for_run("run1") == []


async def test_start_timeout_terminates(env):
    pods, store, fake, clock, _ = env
    fake.statuses = []  # never leaves PROVISIONING

    def tick():
        clock.t += 120
    fake.on_get = tick
    with pytest.raises(PodError) as ei:
        await start(pods)
    assert "did not start within 10 min" in str(ei.value)
    assert fake.calls("DELETE") and fake.pods == {}
    [rec] = await store.pods_where(run_id="run1")
    assert rec["status"] == "failed"


async def test_failed_start_whose_terminate_fails_stays_stopping(env):
    pods, store, fake, _, _ = env
    fake.statuses = ["ERROR"]
    fake.delete_fails = True
    with pytest.raises(PodError):
        await start(pods)
    [rec] = await store.pods_where(run_id="run1")
    assert rec["status"] == "stopping" and rec["stop_failing_since"] == 1000.0 and rec["last_error"]
    assert [p["pod_id"] for p in pods.running_for_run("run1")] == ["pod-test-1"]


async def test_stop_marks_stopped_only_on_confirm(env):
    pods, store, fake, clock, _ = env
    await start(pods)
    [rec] = await store.pods_where(run_id="run1")
    fake.stuck = True  # 204, yet the pod is still there
    clock.t = 1100.0
    assert await pods.stop(rec["id"]) is False
    rec = await store.pod_get(rec["id"])
    assert rec["status"] == "stopping" and rec["stopped_at"] is None
    assert rec["stop_failing_since"] == 1100.0 and rec["last_error"]
    fake.stuck, clock.t = False, 1200.0
    assert await pods.stop(rec["id"]) is True
    rec = await store.pod_get(rec["id"])
    assert rec["status"] == "stopped" and rec["stopped_at"] == 1200.0 and rec["stop_failing_since"] is None
    assert pods.running_for_run("run1") == []
    assert await pods.stop(rec["id"]) is True  # already stopped: nothing more to do
    assert len(fake.calls("DELETE")) == 2


async def test_stop_without_key_is_not_confirmed(env):
    pods, store, fake, _, secrets = env
    await start(pods)
    [rec] = await store.pods_where(run_id="run1")
    secrets.delete("RUNPOD_API_KEY")
    assert await pods.stop(rec["id"]) is False
    rec = await store.pod_get(rec["id"])
    assert rec["status"] == "stopping" and "add a key for runpod" in rec["last_error"]
    assert KEY not in (rec["last_error"] or "")


async def test_stop_node_and_stop_run(env):
    pods, store, fake, _, _ = env
    await start(pods, run_id="r1", node_id="a")
    await start(pods, run_id="r2", node_id="b")
    await pods.stop_node("r1", "other", 0)
    await pods.stop_node("r1", "a", 1)
    assert len(pods.running_for_run("r1")) == 1
    await pods.stop_node("r1", "a", 0)
    assert pods.running_for_run("r1") == []
    assert len(pods.running_for_run("r2")) == 1
    await pods.stop_run("r2")
    assert pods.running_for_run("r2") == []
    assert {r["status"] for r in await store.pods_where()} == {"stopped"}


async def test_running_for_run(env):
    pods, _, _, _, _ = env
    await start(pods)
    assert pods.running_for_run("run1") == [
        {"service": "runpod-4090", "started_at": 1000.0, "rate": 0.69, "node_id": "gpu", "pod_id": "pod-test-1"}]
    assert pods.running_for_run("other") == []


async def test_key_never_in_records(env):
    pods, store, fake, _, _ = env
    fake.statuses = ["ERROR"]
    with pytest.raises(PodError) as ei:
        await start(pods)
    assert KEY not in str(ei.value)
    assert KEY not in json.dumps(await store.pods_where())


def test_install_id_stable_and_private(tmp_path):
    data = tmp_path / "data"
    first = install_id(data)
    assert len(first) == 16 and all(c in "0123456789abcdef" for c in first)
    assert install_id(data) == first
    path = data / "install-id"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert install_id(tmp_path / "other") != first


async def _starting(pods, store, fake):
    """A start stuck in PROVISIONING, polled until the test acts on it."""

    fake.statuses = []
    pods._sleep = lambda s: asyncio.sleep(0.005)  # poll at a pace the test can act between
    task = asyncio.create_task(start(pods))
    async with asyncio.timeout(5):
        while not fake.calls("GET"):
            await asyncio.sleep(0)
    [rec] = await store.pods_where(run_id="run1")
    return task, rec


async def test_cancelled_start_terminates(env):

    pods, store, fake, _, _ = env
    task, rec = await _starting(pods, store, fake)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fake.pods == {}
    assert (await store.pod_get(rec["id"]))["status"] == "failed"


async def test_stop_while_starting(env):
    pods, store, fake, _, _ = env
    task, rec = await _starting(pods, store, fake)
    assert await pods.stop(rec["id"]) is True
    with pytest.raises(PodError) as ei:
        await task
    assert "stopped before it was ready" in str(ei.value)
    assert fake.pods == {}
    assert (await store.pod_get(rec["id"]))["status"] == "stopped"


@pytest.mark.parametrize("failure", ["500", "timeout"])
async def test_ambiguous_create_failure_stays_live(env, failure):
    pods, store, fake, _, _ = env
    real = fake.__call__

    class Ambiguous:
        """RunPod makes the pod, but the answer is lost."""
        async def __call__(self, req):
            resp = await real(req)
            if req.method == "POST":
                if failure == "timeout":
                    raise httpx.ReadTimeout("lost answer")
                return httpx.Response(500, json={"title": "Internal"})
            return resp

    pods._transport = httpx.MockTransport(Ambiguous())
    with pytest.raises(PodError):
        await start(pods, node_id="first")
    assert len(fake.pods) == 1  # it exists on RunPod, unknown to the record
    [rec] = await store.pods_where(run_id="run1")
    assert rec["status"] == "stopping" and rec["pod_id"] is None
    assert rec["stop_failing_since"] == 1000.0 and rec["last_error"]
    with pytest.raises(PodError) as ei:
        await start(pods, node_id="second")
    assert str(ei.value) == "this run already has a RunPod pod running: runpod-4090, started by first"


async def test_definitive_create_refusal_is_failed(env):
    pods, store, fake, _, _ = env
    pods._transport = httpx.MockTransport(lambda req: httpx.Response(400, json={"title": "Bad Request"}))
    with pytest.raises(PodError):
        await start(pods)
    [rec] = await store.pods_where(run_id="run1")
    assert rec["status"] == "failed"
    assert pods.running_for_run("run1") == []


async def test_stop_racing_the_running_write_wins(env):
    pods, store, fake, _, _ = env
    real_update = store.pod_update
    stopped = []

    async def update(rec_id, **fields):
        if fields.get("status") == "running" and not stopped:
            stopped.append(await pods.stop(rec_id))  # the stop lands while start writes RUNNING
        return await real_update(rec_id, **fields)

    store.pod_update = update
    with pytest.raises(PodError) as ei:
        await start(pods)
    assert "stopped before it was ready" in str(ei.value)
    assert stopped == [True] and fake.pods == {}
    [rec] = await store.pods_where(run_id="run1")
    assert rec["status"] == "stopped"
    assert pods.running_for_run("run1") == []


async def test_stop_after_the_running_write_still_wins(env):
    """The other order: start's RUNNING write lands first, a stop changes memory before start resumes."""
    pods, store, fake, _, _ = env
    real_update = store.pod_update
    stops = []

    async def update(rec_id, **fields):
        result = await real_update(rec_id, **fields)
        if fields.get("status") == "running" and not stops:
            stops.append(asyncio.create_task(pods.stop(rec_id)))
            await asyncio.sleep(0)  # the stop marks the record stopping in memory
        return result

    store.pod_update = update
    with pytest.raises(PodError) as ei:
        await start(pods)
    assert "stopped before it was ready" in str(ei.value)
    await asyncio.gather(*stops)
    assert fake.pods == {}
    [rec] = await store.pods_where(run_id="run1")
    assert rec["status"] == "stopped"
    assert pods.running_for_run("run1") == []


async def test_create_408_is_ambiguous(env):
    pods, store, fake, _, _ = env
    pods._transport = httpx.MockTransport(lambda req: httpx.Response(408, json={"title": "Request Timeout"}))
    with pytest.raises(PodError):
        await start(pods)
    [rec] = await store.pods_where(run_id="run1")
    assert rec["status"] == "stopping" and rec["pod_id"] is None


async def test_create_429_is_definitive(env):
    pods, store, fake, _, _ = env
    pods._transport = httpx.MockTransport(lambda req: httpx.Response(429, json={"title": "Too Many Requests"}))
    with pytest.raises(PodError):
        await start(pods)
    [rec] = await store.pods_where(run_id="run1")
    assert rec["status"] == "failed"


async def test_stop_pod_only_the_nodes_own(env):
    pods, store, fake, _, _ = env
    out = await start(pods)  # run1, node gpu, iteration 0
    for who in (("run2", "gpu", 0), ("run1", "other", 0), ("run1", "gpu", 1)):
        with pytest.raises(PodError, match="^not a pod this node started$"):
            await pods.stop_pod(*who, out["pod_id"])
    with pytest.raises(PodError, match="^not a pod this node started$"):
        await pods.stop_pod("run1", "gpu", 0, "pod-test-9")
    assert not fake.calls("DELETE")
    assert await pods.stop_pod("run1", "gpu", 0, out["pod_id"]) is True
    [rec] = await store.pods_where(run_id="run1")
    assert rec["status"] == "stopped"


# --- templates ---------------------------------------------------------------


async def test_list_templates_sanitized(env):
    pods, _, fake, _, _ = env
    out = await pods.list_templates("runpod-4090")
    comfy = next(t for t in out if t["id"] == "tpl-comfy")
    assert comfy == {"id": "tpl-comfy", "name": "ComfyUI", "image": "runpod/comfy:1", "ports": ["8188/http"],
                     "disk_gb": 50, "category": "NVIDIA", "serverless": False, "env_names": ["HF_TOKEN"]}
    assert "hf_SECRETVALUE" not in json.dumps(out) and KEY not in json.dumps(out)
    assert fake.calls("POST") == []


async def test_list_templates_follows_pagination(env):
    pods, _, fake, _, _ = env
    out = await pods.list_templates("runpod-4090")
    assert {"tpl-comfy", "tpl-noimage", "tpl-serverless"} <= {t["id"] for t in out}
    assert len([r for r in fake.calls("GET") if r[1] == "/v2/templates"]) == 2


async def test_list_templates_includes_official_catalog(env):
    pods, _, fake, _, _ = env
    out = await pods.list_templates("runpod-4090")
    comfy = next(t for t in out if t["id"] == "cw3nka7d08")
    assert comfy["name"] == "ComfyUI - CUDA 12.8" and comfy["ports"] == ["8188/http", "22/tcp"]
    # Our own template wins over a catalog entry with the same id, and each id is listed once.
    assert [t["name"] for t in out if t["id"] == "tpl-comfy"] == ["ComfyUI"]
    catalog = [r for r in fake.requests if r[1] == "/v2/catalog/templates"]
    assert len(catalog) == 1


async def test_list_templates_sends_no_undocumented_params(env):
    pods, _, fake, _, _ = env
    seen: list[httpx.URL] = []
    inner = fake.__call__

    async def spy(req):
        seen.append(req.url)
        return await inner(req)

    pods._transport = httpx.MockTransport(spy)
    await pods.list_templates("runpod-4090")
    own = [u for u in seen if u.path == "/v2/templates"]
    assert own and all("includePublicTemplates" not in u.params for u in own)
    assert [u.params.get("source") for u in seen if u.path == "/v2/catalog/templates"] == ["official"]


async def test_start_by_catalog_template(env):
    pods, _, fake, _, _ = env
    await start(pods, spec={"template_id": "cw3nka7d08"})
    assert fake.calls("POST")[0][2]["templateId"] == "cw3nka7d08"


async def test_list_templates_missing_catalog_scope(env):
    pods, store, fake, _, _ = env
    fake.catalog_status = 403
    with pytest.raises(PodError, match="catalog read-only"):
        await pods.list_templates("runpod-4090")


async def test_start_by_template_found_on_second_page(env):
    pods, _, fake, _, _ = env
    fake.templates_page = 1
    await start(pods, spec={"template_id": "tpl-comfy"})
    assert len(fake.calls("POST")) == 1


async def test_list_templates_missing_scope(env):
    pods, store, fake, _, _ = env
    fake.templates_status = 403
    with pytest.raises(PodError, match="templates read-only"):
        await pods.list_templates("runpod-4090")
    with pytest.raises(PodError, match="templates read-only"):
        await start(pods, spec={"template_id": "tpl-comfy"})
    assert await store.pods_where(run_id="run1") == [] and fake.calls("POST") == []


async def test_list_templates_non_runpod_service_refused(env):
    pods, *_ = env
    with pytest.raises(PodError, match="not a RunPod service"):
        await pods.list_templates("plain")


async def test_start_by_template(env):
    pods, _, fake, _, _ = env
    out = await start(pods, spec={"template_id": "tpl-comfy"})
    [(_, _, body)] = fake.calls("POST")
    assert body == {"name": pod_name(pods.install_id, "run1"), "templateId": "tpl-comfy",
                    "gpu": {"id": "NVIDIA GeForce RTX 4090", "count": 2}}
    assert out["proxy_url"] == "https://pod-test-1-8188.proxy.runpod.net"


@pytest.mark.parametrize("spec,match", [
    ({"template_id": "tpl-serverless"}, "serverless"),
    ({"template_id": "tpl-noimage"}, "names no image"),
    ({"template_id": "tpl-missing"}, "not available"),
    ({"template_id": "../x"}, "template_id must be"),
    ({"template_id": "tpl-comfy", "image": "img"}, "not both"),
])
async def test_incompatible_template_refused_without_record(env, spec, match):
    pods, store, fake, _, _ = env
    with pytest.raises(PodError, match=match):
        await start(pods, spec=spec)
    assert await store.pods_where(run_id="run1") == [] and fake.calls("POST") == []


async def test_template_launch_rate_above_price_is_terminated(env):
    pods, store, fake, _, _ = env
    fake.cost = 5.0
    with pytest.raises(PodError, match="above"):
        await start(pods, spec={"template_id": "tpl-comfy"})
    [rec] = await store.pods_where(run_id="run1")
    assert rec["status"] == "failed" and fake.pods == {}


async def test_template_launch_cancelled_is_terminated(env):
    pods, store, fake, _, _ = env
    fake.statuses = ["STARTING"] * 1000
    task = asyncio.create_task(start(pods, spec={"template_id": "tpl-comfy"}))
    async with asyncio.timeout(5):
        while not [r for r in fake.calls("GET") if r[1].startswith("/v2/pods/")]:
            await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    [rec] = await store.pods_where(run_id="run1")
    assert rec["status"] == "failed" and rec["pod_id"] == "pod-test-1" and fake.pods == {}
