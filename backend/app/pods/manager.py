"""PodManager: TeamAI starts RunPod pods on a node's behalf, and stops them.

A pod is recorded (status `starting`) before RunPod is asked to create it, and named
`teamai-<install id>-<run id>`, so a pod whose id was never written can still be found and tied
to its run. A stop counts only once RunPod confirms the pod is gone; until then the record stays
`stopping` and the background loop retries it, paging the owner once after a few minutes.

The loop also keeps pod costs honest. While a pod runs, its estimate (rate × time) counts toward the
run; once it is stopped, RunPod's billed amount (once two hourly reads of it agree) replaces the
estimate, once: each change moves the record's `counted` amount and the run's cost together,
conditionally, so nothing is counted twice.
At startup, `sweep()` finishes stops left in flight and terminates every pod named for this install
whose run is no longer live, giving a record to any pod that had none. The RunPod key never leaves this module:
it is read from the secret store for each call and never stored, logged or returned.
"""

import asyncio
import logging
import os
import re
import secrets as _random
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path

import httpx

from app.pods.runpod import RunPodClient, RunPodError
from app.services.catalog import ProviderInfo, ServiceCatalog, ServiceInfo
from app.store.secrets import SecretStore

log = logging.getLogger(__name__)

LIVE = ("starting", "running", "stopping")
_GONE = ("TERMINATED",)
_DEAD = ("ERROR", "EXITED", "TERMINATED")
_INSTALL_ID = re.compile(r"^[0-9a-f]{16}$")
_SPEC_KEYS = ("image", "template_id", "ports", "disk_gb", "env")
_TEMPLATE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TEMPLATE_TEXT_MAX = 200  # characters of a template's name or image shown to a node
_ENDED = ("stopped", "failed")
TICK_S = 60.0  # how often estimates are refreshed and stops retried
PAGE_AFTER_S = 300.0  # failed stops for this long page the owner
BILL_WAIT_S = 24 * 3600.0  # how long RunPod's bill is awaited before the estimate stands
BILL_EVERY_S = 3600.0  # the bill is first read this long after the stop, then this often
UNCONFIRMED_S = 180.0  # a pod an unclear create may have made is "not there" only this long after it
UNKNOWN_NODE = "unknown"  # the node of a pod found by name that had no record


class PodError(Exception):
    """A pod could not be started (or was refused); the message is for the node and the owner."""


def install_id(data_dir: Path) -> str:
    """This install's own id, created once: TeamAI only ever touches pods named with it."""
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "install-id"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        value = path.read_text().strip()
        if not _INSTALL_ID.match(value):
            # Never replace it silently: pods named with the old id would be orphaned.
            raise RuntimeError(f"{path} is not a TeamAI install id; restore it or delete it") from None
        os.chmod(path, 0o600)
        return value
    value = _random.token_hex(8)
    with os.fdopen(fd, "w") as f:
        f.write(value + "\n")
    return value


def pod_name(install: str, run_id: str) -> str:
    return f"teamai-{install}-{run_id}"


def parse_pod_name(install: str, name: str) -> str | None:
    """The run id of a pod this install named, or None for anyone else's pod."""
    prefix = f"teamai-{install}-"
    if not isinstance(name, str) or not name.startswith(prefix) or len(name) == len(prefix):
        return None
    return name[len(prefix):]


def _check_spec(spec: dict) -> dict:
    """The create-body fields the node chose; anything about the GPU is the service's."""
    if not isinstance(spec, dict):
        raise PodError("the pod settings must be a mapping")
    for key in spec:
        if key not in _SPEC_KEYS:
            raise PodError(f"unknown pod setting {key}")
    body: dict = {}
    if "template_id" in spec:
        if "image" in spec:
            raise PodError("give an image or a template_id, not both")
        tid = spec["template_id"]
        if not isinstance(tid, str) or not _TEMPLATE_ID.match(tid):
            raise PodError("template_id must be a template id from list_pod_templates")
        body["templateId"] = tid
    else:
        image = spec.get("image")
        if not isinstance(image, str) or not image.strip():
            raise PodError("image is required")
        body["image"] = image
    if "ports" in spec:
        ports = spec["ports"]
        if not isinstance(ports, list) or not all(isinstance(p, str) for p in ports):
            raise PodError("ports must be a list of strings, e.g. 8888/http")
        body["ports"] = ports
    if "disk_gb" in spec:
        disk = spec["disk_gb"]
        if isinstance(disk, bool) or not isinstance(disk, int) or not 1 <= disk <= 2000:
            raise PodError("disk_gb must be a whole number from 1 to 2000")
        body["disk"] = disk
    if "env" in spec:
        env = spec["env"]
        if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
            raise PodError("env must map names to strings")
        body["env"] = env
    return body


def _text(value, limit: int = TEMPLATE_TEXT_MAX) -> str:
    return "".join(c for c in value if c.isprintable())[:limit] if isinstance(value, str) else ""


def _sanitize_template(t: dict) -> dict | None:
    """What a node may see of a template: no env values (they can hold secrets), no readme."""
    tid = t.get("id")
    if not isinstance(tid, str) or not _TEMPLATE_ID.match(tid):
        return None
    ports = t.get("ports")
    # v2 names: image, disk, serverless; the older names are still read.
    disk = t.get("disk", t.get("containerDiskInGb"))
    env = t.get("env")
    serverless = t.get("serverless", t.get("isServerless"))
    return {
        "id": tid, "name": _text(t.get("name")), "image": _text(t.get("image") or t.get("imageName")),
        "ports": [p for p in ports if isinstance(p, str) and len(p) <= 32] if isinstance(ports, list) else [],
        "disk_gb": disk if isinstance(disk, int) and not isinstance(disk, bool) else None,
        "category": _text(t.get("category"), 40), "serverless": serverless is True,
        "env_names": sorted(_text(k, 100) for k in env) if isinstance(env, dict) else [],
    }


def _created_at(pod: dict, fallback: float) -> float:
    """When RunPod created the pod (its `createdAt`), as a timestamp; `fallback` when unreadable."""
    text = pod.get("createdAt")
    if isinstance(text, str):
        for fmt in (None, "%Y-%m-%d %H:%M:%S.%f %z", "%Y-%m-%d %H:%M:%S %z"):
            try:
                when = (datetime.fromisoformat(text) if fmt is None
                        else datetime.strptime(text.removesuffix(" UTC"), fmt))
            except ValueError:
                continue
            return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()
    return fallback


def _proxy_url(pod_id: str, ports: list[str]) -> str | None:
    """RunPod's proxy address for the first HTTP port the node asked for."""
    for p in ports:
        port, _, proto = p.partition("/")
        if proto == "http" and port.isdigit():
            return f"https://{pod_id}-{port}.proxy.runpod.net"
    return None


class PodManager:
    def __init__(
        self, run_store, services: ServiceCatalog, secrets: SecretStore, data_dir: Path, *,
        clock: Callable[[], float] = time.time, transport: httpx.AsyncBaseTransport | None = None,
        poll_s: float = 5.0, start_timeout_s: float = 900.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self.run_store = run_store
        self.services = services
        self.secrets = secrets
        self.install_id = install_id(data_dir)
        self.clock = clock
        self._transport = transport
        self.poll_s = poll_s
        self.start_timeout_s = start_timeout_s
        self._sleep = sleep
        self._active: dict[int, dict] = {}  # live records (starting/running/stopping), for sync readers
        self._admit = asyncio.Lock()  # the one-pod-per-provider check and its insert, together
        self._creating: set[int] = set()  # records whose create call is in flight: their pod has no id yet
        self._misses: dict[int, int] = {}  # record -> scans in a row whose list lacked its pod
        self._scanning = asyncio.Lock()  # one name search at a time, so no pod is given two records
        # Set by main after construction.
        self.manager = None  # RunManager: live runs, and the cost of a pod's node
        self.escalations = None  # EscalationService: the "could not stop" page
        self.limits = None  # RunLimits: ticked after each pod tick

    # --- helpers ------------------------------------------------------------

    def _key(self, provider: ProviderInfo) -> str:
        names = [provider.key] if provider.key else []
        key = self.secrets.get_many(names).get(provider.key or "")
        if not key:
            raise PodError(f"add a key for {provider.id} in Settings → Services")
        return key

    def _client(self, key: str) -> RunPodClient:
        return RunPodClient(key, transport=self._transport)

    async def _set(self, rec_id: int, **fields) -> None:
        # Memory first, with no await before it: a concurrent start or stop reads it at once.
        rec = self._active.get(rec_id)
        if rec is not None:
            rec.update(fields)
            if rec["status"] not in LIVE:
                del self._active[rec_id]
        await self.run_store.pod_update(rec_id, **fields)

    async def _mark_running(self, rec_id: int) -> bool:
        """starting -> running, only if nothing (a stop) moved the record meanwhile."""
        rec = self._active.get(rec_id)
        if rec is None or rec["status"] != "starting":
            return False
        rec["status"] = "running"
        if not await self.run_store.pod_update(rec_id, when_status="starting", status="running"):
            return False
        # A stop may have moved the record while the write was awaited: it wins either way.
        return self._active.get(rec_id, {}).get("status") == "running"

    def _runpod_service(self, service: str) -> tuple[ServiceInfo, ProviderInfo]:
        info = self.services.find(service)
        provider = self.services.provider_of(service)
        if info is None or provider is None or provider.kind != "runpod" or info.gpu is None:
            raise PodError(f"{service}: not a RunPod service, cannot start pods")
        if not info.priced:
            raise PodError(f"{service}: no price, cannot start pods")
        return info, provider

    # --- templates ----------------------------------------------------------

    async def list_templates(self, service: str) -> list[dict]:
        """The pod templates the service's provider key can read, sanitized and sorted by name."""
        _, provider = self._runpod_service(service)
        return await self._templates(provider)

    async def _templates(self, provider: ProviderInfo) -> list[dict]:
        client = self._client(self._key(provider))
        try:
            raw = await client.list_templates()
        except RunPodError as e:
            if e.status in (401, 403):
                need = "catalog read-only" if str(e).startswith("catalog:") else "templates read-only"
                raise PodError(f"{provider.id}: the RunPod key cannot read templates; give it "
                               f"{need} in RunPod") from None
            raise PodError(f"{provider.id}: RunPod could not list templates ({e})") from None
        finally:
            await client.aclose()
        out = [t for t in map(_sanitize_template, raw) if t is not None]
        return sorted(out, key=lambda t: (t["name"].lower(), t["id"]))

    async def _check_template(self, provider: ProviderInfo, template_id: str) -> dict:
        """The template the node picked, refused unless it exists, is a pod template and names an image.
        Checked before any record is made, so a refusal leaves nothing to clean up or bill."""
        found = next((t for t in await self._templates(provider) if t["id"] == template_id), None)
        if found is None:
            raise PodError(f"template {template_id} is not available to this RunPod key")
        if found["serverless"]:
            raise PodError(f"template {template_id} is a serverless template, not a pod template")
        if not found["image"]:
            raise PodError(f"template {template_id} names no image")
        return found

    # --- start --------------------------------------------------------------

    async def start(self, run_id: str, slug: str, node_id: str, iteration: int | None,
                    service: str, spec: dict) -> dict:
        """Start the service's pod for this node and wait until it is RUNNING."""
        body = _check_spec(spec)
        info, provider = self._runpod_service(service)
        proxy_ports = body.get("ports", [])
        if "templateId" in body:
            template = await self._check_template(provider, body["templateId"])
            proxy_ports = proxy_ports or template["ports"]
        async with self._admit:
            for rec in await self.run_store.pods_where(status=LIVE, run_id=run_id):
                if rec["provider"] == provider.id:
                    raise PodError(f"this run already has a RunPod pod running: {rec['service']}, "
                                   f"started by {rec['node_id']}")
            key = self._key(provider)
            started = self.clock()
            rec_id = await self.run_store.pod_add(run_id, slug, node_id, iteration, service, provider.id,
                                                  "starting", started)
            self._active[rec_id] = {
                "id": rec_id, "run_id": run_id, "node_id": node_id, "iteration": iteration, "service": service,
                "provider": provider.id, "pod_id": None, "status": "starting", "rate": None, "started_at": started,
            }
        body = {"name": pod_name(self.install_id, run_id), **body,
                "gpu": {"id": info.gpu.type, "count": info.gpu.count}}
        client = self._client(key)
        try:
            return await self._bring_up(rec_id, client, info, body, proxy_ports)
        except asyncio.CancelledError:
            # The node was killed while waiting: the pod must not outlive it.
            await asyncio.shield(self._abandon(rec_id, client, "start cancelled"))
            raise
        finally:
            await client.aclose()

    async def _bring_up(self, rec_id: int, client: RunPodClient, info: ServiceInfo, body: dict,
                        proxy_ports: list[str]) -> dict:
        service = info.id
        self._creating.add(rec_id)  # until the record has the pod's id, a pod by its name is this one
        try:
            try:
                pod = await client.create_pod(body)
            except RunPodError as e:
                if e.status is not None and 400 <= e.status < 500 and e.status != 408:  # refused: nothing made
                    await self._set(rec_id, status="failed", stopped_at=self.clock(), last_error=str(e))
                else:
                    # Unreachable, 408 or 5xx: RunPod may have made the pod anyway. The record stays live,
                    # blocking a second pod, until the background loop finds it by name.
                    await self._set(rec_id, status="stopping", stop_failing_since=self.clock(), last_error=str(e))
                raise PodError(f"{service}: RunPod could not create the pod ({e})") from None
            pod_id = pod.get("id")
            if not isinstance(pod_id, str) or not pod_id:
                # A yes with no id: the pod may exist. Like an unclear failure, the record waits for it
                # by name.
                await self._set(rec_id, status="stopping", stop_failing_since=self.clock(), last_error="no pod id")
                raise PodError(f"{service}: RunPod returned no pod id")
            await self._set(rec_id, pod_id=pod_id)
        finally:
            self._creating.discard(rec_id)
        deadline = self.clock() + self.start_timeout_s
        rate_checked = False
        while True:
            if self._active.get(rec_id, {}).get("status") != "starting":  # stopped while starting
                await self._stop_record(rec_id, client)
                raise PodError(f"{service}: the pod was stopped before it was ready")
            rate = pod.get("cost")
            if not rate_checked and isinstance(rate, (int, float)):
                rate_checked = True
                await self._set(rec_id, rate=float(rate))
                if rate > info.price:
                    await self._fail(rec_id, client, "rate above price")
                    raise PodError(f"{service}: RunPod charges ${rate:.2f}/h, above the "
                                   f"${info.price:.2f}/h set in Settings → Services")
            status = pod.get("status")
            if status == "RUNNING":
                if not rate_checked:  # the price guard cannot be checked: never run unchecked
                    await self._fail(rec_id, client, "no hourly rate")
                    raise PodError(f"{service}: RunPod reported no hourly rate for the pod")
                if not await self._mark_running(rec_id):  # a stop came in meanwhile: it wins
                    await self._stop_record(rec_id, client)
                    raise PodError(f"{service}: the pod was stopped before it was ready")
                ports = (pod.get("runtime") or {}).get("ports") or []
                return {"pod_id": pod_id, "ports": ports, "proxy_url": _proxy_url(pod_id, proxy_ports)}
            if status in _DEAD:
                await self._fail(rec_id, client, f"pod status {status}")
                raise PodError(f"{service}: the pod failed to start (RunPod status {status})")
            if self.clock() >= deadline:
                await self._fail(rec_id, client, "start timed out")
                raise PodError(f"{service}: the pod did not start within "
                               f"{self.start_timeout_s / 60:g} min")
            await self._sleep(self.poll_s)
            try:
                got = await client.get_pod(pod_id)
            except RunPodError as e:  # transient: keep polling until the deadline
                log.warning("pod record %s: status check failed: %s", rec_id, e)
                continue
            if got is None:
                pod = {"status": "TERMINATED", "cost": pod.get("cost")}
            else:
                pod = got

    async def _fail(self, rec_id: int, client: RunPodClient, why: str) -> None:
        """A start that went wrong: terminate; `failed` once confirmed, else `stopping` for retries."""
        if await self._stop_record(rec_id, client, final="failed"):
            await self._set(rec_id, last_error=why)

    async def _abandon(self, rec_id: int, client: RunPodClient, why: str) -> None:
        try:
            await self._fail(rec_id, client, why)
        except Exception:  # noqa: BLE001 - the background loop retries a record left stopping
            log.exception("pod record %s: stop after cancel failed", rec_id)

    # --- stop ---------------------------------------------------------------

    async def _stop_record(self, rec_id: int, client: RunPodClient | None, final: str = "stopped") -> bool:
        """Terminate the record's pod and confirm it is gone. True once RunPod confirms."""
        rec = self._active.get(rec_id) or await self.run_store.pod_get(rec_id)
        if rec is None:
            return False
        if rec["status"] in ("stopped", "failed"):
            return True
        pod_id = rec["pod_id"]
        if pod_id is None:
            # The create is still in flight (start notices and stops it) or never returned.
            await self._set(rec_id, status="stopping")
            return False
        if rec["status"] != "stopping":
            await self._set(rec_id, status="stopping")
        own = client is None
        try:
            if own:
                provider = self.services.providers.get(rec["provider"])
                if provider is None:
                    raise PodError(f"provider {rec['provider']} is no longer in Settings → Services")
                client = self._client(self._key(provider))
            await client.terminate(pod_id)
            pod = await client.get_pod(pod_id)
            if pod is not None and pod.get("status") not in _GONE:
                raise PodError(f"RunPod still shows the pod ({pod.get('status')})")
        except (PodError, RunPodError) as e:
            fields = {"last_error": str(e)}
            if rec.get("stop_failing_since") is None:
                fields["stop_failing_since"] = self.clock()
            await self._set(rec_id, **fields)
            return False
        finally:
            if own and client is not None:
                await client.aclose()
        await self._set(rec_id, status=final, stopped_at=self.clock(), stop_failing_since=None, last_error=None)
        return True

    async def stop(self, record_id: int) -> bool:
        """Terminate the record's pod; True once RunPod confirms it is gone."""
        return await self._stop_record(record_id, None)

    async def stop_pod(self, run_id: str, node_id: str, iteration: int | None, pod_id: str) -> bool:
        """The node ends one of its own pods early; True once RunPod confirms it is gone."""
        rec = await self.run_store.pod_by_pod_id(pod_id) if isinstance(pod_id, str) else None
        if rec is None or (rec["run_id"], rec["node_id"], rec["iteration"]) != (run_id, node_id, iteration):
            raise PodError("not a pod this node started")
        return await self.stop(rec["id"])

    async def stop_node(self, run_id: str, node_id: str, iteration: int | None) -> None:
        """The node finished, failed or was killed: every pod it started is stopped."""
        recs = await self.run_store.pods_where(status=LIVE, run_id=run_id)
        await self._stop_all([r["id"] for r in recs if r["node_id"] == node_id and r["iteration"] == iteration])

    async def stop_run(self, run_id: str) -> None:
        """The run ended: every pod of it is stopped, including one RunPod made whose id never reached
        its record (found by the run's pod name)."""
        recs = await self.run_store.pods_where(run_id=run_id)
        await self._stop_all([r["id"] for r in recs if r["status"] in LIVE])
        if not any(r["pod_id"] is None and r["id"] not in self._creating for r in recs):
            return
        clients: dict[str, RunPodClient] = {}
        try:
            for provider_id in sorted({r["provider"] for r in recs}):
                await self._guarded(f"run {run_id}: pod search", self._scan(provider_id, clients, run_id=run_id))
        finally:
            await self._close(clients)
        stopping = await self.run_store.pods_where(status="stopping", run_id=run_id)
        await self._stop_all([r["id"] for r in stopping if r["pod_id"] is not None])

    async def on_run_finished(self, live, event) -> None:
        """RunManager's run_finished hook (wired in main): the run's pods go with it."""
        await self.stop_run(live.run_id)

    async def _stop_all(self, ids: list[int]) -> None:
        results = await asyncio.gather(*(self.stop(i) for i in ids), return_exceptions=True)
        for rec_id, result in zip(ids, results):
            if isinstance(result, BaseException):
                log.error("pod record %s: stop failed: %s", rec_id, type(result).__name__)

    # --- reading ------------------------------------------------------------

    def running_for_run(self, run_id: str) -> list[dict]:
        """The run's pods that may be billing now (starting, running or stopping)."""
        return [
            {k: rec.get(k) for k in ("service", "started_at", "rate", "node_id", "pod_id")}
            for rec in self._active.values() if rec["run_id"] == run_id and rec["status"] in LIVE
        ]

    # --- the lifecycle loop -------------------------------------------------

    def _run_live(self, run_id: str) -> bool:
        return self.manager is not None and self.manager.is_live(run_id)

    def _provider_client(self, provider_id: str, clients: dict[str, RunPodClient]) -> RunPodClient:
        """One client per provider for one pass; PodError when the provider is gone or has no key."""
        if provider_id not in clients:
            provider = self.services.providers.get(provider_id)
            if provider is None:
                raise PodError(f"provider {provider_id} is no longer in Settings → Services")
            clients[provider_id] = self._client(self._key(provider))
        return clients[provider_id]

    @staticmethod
    async def _close(clients: dict[str, RunPodClient]) -> None:
        await asyncio.gather(*(c.aclose() for c in clients.values()), return_exceptions=True)

    @staticmethod
    async def _guarded(what: str, step: Awaitable) -> None:
        """One pod's step: a RunPod error (a 429 included) is logged and that pod skipped, this pass."""
        try:
            await step
        except (PodError, RunPodError) as e:
            log.warning("%s: %s", what, e)
        except Exception:  # noqa: BLE001 - one bad record must not starve the others
            log.exception("%s failed", what)

    async def tick(self) -> None:
        """One pass: (a) estimates, (b) stop retries and the page, (c) bills."""
        clients: dict[str, RunPodClient] = {}
        try:
            for rec in await self.run_store.pods_where(status=("running", "stopping", *_ENDED), settled=False):
                await self._guarded(f"pod record {rec['id']}: estimate", self._count(rec))
            await self._stop_pass(clients)
            for rec in await self.run_store.pods_where(status=_ENDED, settled=False):
                await self._guarded(f"pod record {rec['id']}: bill", self._bill(rec, clients))
        finally:
            await self._close(clients)

    async def run_loop(self, every_s: float = TICK_S) -> None:
        while True:
            await asyncio.sleep(every_s)
            try:
                await self.tick()
            except Exception:  # noqa: BLE001 - the timer must outlive any one failure
                log.exception("pod tick failed")
            if self.limits is not None:
                try:
                    await self.limits.tick()
                except Exception:  # noqa: BLE001
                    log.exception("limits tick failed")

    async def sweep(self) -> None:
        """At startup: finish what a crash left. Every record still live whose run isn't becomes
        `stopping`; every pod named for this install is tied to a record (or given one) and stopped
        unless its run is live; then one tick runs."""
        for rec in await self.run_store.pods_where(status=LIVE):
            self._active.setdefault(rec["id"], rec)
            if rec["status"] != "stopping" and not self._run_live(rec["run_id"]):
                await self._set(rec["id"], status="stopping")
        clients: dict[str, RunPodClient] = {}
        try:
            for provider_id, provider in self.services.providers.items():
                if provider.kind != "runpod":
                    continue
                try:
                    self._provider_client(provider_id, clients)
                except PodError:  # no key: nothing of ours can be listed (its records page in time)
                    continue
                await self._guarded(f"provider {provider_id}: pod sweep", self._scan(provider_id, clients))
        finally:
            await self._close(clients)
        await self.tick()

    # (a) estimates

    async def _count(self, rec: dict) -> None:
        """Bring the record's counted amount up to its estimate: rate × time running so far (up to
        the stop, once stopped)."""
        rate, started = rec["rate"], rec["started_at"]
        if rate is None or started is None:
            return
        end = rec["stopped_at"] if rec["status"] in _ENDED and rec["stopped_at"] is not None else self.clock()
        hours = max(0.0, end - started) / 3600
        delta = rate * hours - rec["counted"]
        if delta > 0:
            await self._charge(rec, counted=rate * hours, delta=delta, hours=hours)

    async def _charge(self, rec: dict, *, counted: float, delta: float, hours: float,
                      billed: float | None = None, settle: bool = False, warning: str | None = None) -> bool:
        """Move the record's counted amount to `counted` and the run's cost by `delta`, once.

        The node's service line gets the cost and the pod's `hours` (what it had is the old counted
        amount over the rate). A node still running gets it through add_node_cost, as its own spends
        do; otherwise the store is corrected in the same transaction as the record."""
        run_id, node_id, iteration, service = rec["run_id"], rec["node_id"], rec["iteration"], rec["service"]
        had = rec["counted"] / rec["rate"] if rec["rate"] else 0.0
        if self.manager is not None and self.manager.node_running(run_id, node_id, iteration):
            if not await self.run_store.pod_charge(rec["id"], counted_was=rec["counted"], counted=counted,
                                                   billed=billed, settle=settle):
                return False
            # Checked again: the node may have finished while the charge was written. add_node_cost
            # changes the node's usage before its first await, so nothing can store the step in between.
            if self.manager.node_running(run_id, node_id, iteration) and await self.manager.add_node_cost(
                    run_id, node_id, iteration, service, hours - had, delta):
                return True
            # The node's step is stored (its store write was queued before this one): correct it there.
            await self.run_store.adjust_cost(run_id, node_id, iteration, service, delta, None,
                                             add_quantity=hours - had)
            self.manager.add_live_cost(run_id, delta)  # the run may still be live
            return True
        if not await self.run_store.pod_charge(rec["id"], counted_was=rec["counted"], counted=counted,
                                               billed=billed, settle=settle, warning=warning,
                                               cost=(run_id, node_id, iteration, service, delta, hours - had)):
            return False
        if self.manager is not None:
            self.manager.add_live_cost(run_id, delta)  # a live run whose node has finished
        return True

    # (b) stops

    async def _stop_pass(self, clients: dict[str, RunPodClient]) -> None:
        stopping = await self.run_store.pods_where(status="stopping")
        for provider_id in sorted({r["provider"] for r in stopping
                                   if r["pod_id"] is None and r["id"] not in self._creating}):
            await self._guarded(f"provider {provider_id}: pod search", self._scan(provider_id, clients))
        for rec in await self.run_store.pods_where(status="stopping"):
            if rec["pod_id"] is not None:
                try:
                    client = self._provider_client(rec["provider"], clients)
                except PodError:
                    client = None  # the stop itself records why it cannot be done
                await self._guarded(f"pod record {rec['id']}: stop", self._stop_record(rec["id"], client))
            rec = await self.run_store.pod_get(rec["id"])
            since = rec["stop_failing_since"] if rec["status"] == "stopping" else None
            if since is not None and not rec["paged"] and self.clock() - since >= PAGE_AFTER_S:
                await self._guarded(f"pod record {rec['id']}: page", self._page(rec))

    async def _page(self, rec: dict) -> None:
        if self.escalations is None:
            return
        pod = rec["pod_id"] or pod_name(self.install_id, rec["run_id"])
        slug = rec["workflow_slug"]
        await self.escalations.open(
            slug, f"TeamAI could not stop RunPod pod {pod} for {slug} run #{rec['run_id'][:4]}: "
                  "stop it in the RunPod console.", rec["run_id"], kind="page")
        await self._set(rec["id"], paged=1)

    async def _scan(self, provider_id: str, clients: dict[str, RunPodClient], *, run_id: str | None = None) -> None:
        """List the provider's pods and tie each one named for this install (of `run_id`, when given)
        to a record: a `stopping` record whose create never returned the pod's id gets it, a pod with
        no record gets one (as `stopping`, so it is stopped). A record waiting for its id whose pod
        RunPod does not list was never made: it is stopped with nothing to bill. A pod whose record
        says it is gone is terminated. Pods named for anyone else are never touched."""
        async with self._scanning:
            await self._scan_locked(provider_id, clients, run_id)

    async def _scan_locked(self, provider_id: str, clients: dict[str, RunPodClient], run_id: str | None) -> None:
        client = self._provider_client(provider_id, clients)
        listed = await client.list_pods({})
        ours: dict[str, list[dict]] = {}
        for pod in listed:
            rid = parse_pod_name(self.install_id, pod.get("name"))
            if rid is not None and (run_id is None or rid == run_id) and isinstance(pod.get("id"), str):
                ours.setdefault(rid, []).append(pod)
        waiting_runs = {r["run_id"] for r in await self.run_store.pods_where(status="stopping", run_id=run_id)
                        if r["pod_id"] is None and r["provider"] == provider_id}
        for rid in sorted(set(ours) | waiting_runs):
            recs = await self.run_store.pods_where(run_id=rid)
            if any(r["id"] in self._creating for r in recs):
                continue  # a create in flight: its answer gives the pod's id
            known = {r["pod_id"]: r for r in recs if r["pod_id"] is not None}
            up = [p for p in ours.get(rid, []) if p.get("status") not in _GONE]
            fresh = [p for p in up if p["id"] not in known]
            for rec in recs:
                if rec["status"] != "stopping" or rec["pod_id"] is not None or rec["provider"] != provider_id:
                    continue
                if fresh:
                    self._misses.pop(rec["id"], None)
                    pod = fresh.pop(0)
                    fields: dict = {"pod_id": pod["id"]}
                    if rec["rate"] is None and isinstance(pod.get("cost"), (int, float)):
                        fields["rate"] = float(pod["cost"])
                    await self._set(rec["id"], **fields)
                    continue
                # RunPod's list can lag behind a create: the pod is "not there" only after two lists in
                # a row lack it, the last one UNCONFIRMED_S after the create failed. Until then the
                # record stays stopping, holding the run's pod slot, and every tick looks again.
                misses = self._misses.get(rec["id"], 0) + 1
                self._misses[rec["id"]] = misses
                since = rec["stop_failing_since"] or rec["started_at"] or 0.0
                if misses >= 2 and self.clock() - since >= UNCONFIRMED_S:
                    self._misses.pop(rec["id"], None)
                    await self._set(rec["id"], status="stopped", stopped_at=self.clock(), settled=1,
                                    stop_failing_since=None, last_error=None)
            for pod in fresh:
                await self._adopt(provider_id, rid, pod)
            for pod in up:
                rec = known.get(pod["id"])
                if rec is not None and rec["status"] not in LIVE:
                    log.warning("pod record %s: its pod is still up; terminating it", rec["id"])
                    await client.terminate(pod["id"])

    async def _adopt(self, provider_id: str, run_id: str, pod: dict) -> None:
        """A pod named for this install with no record gets one, `stopping`, so it is stopped and billed."""
        try:
            slug = (await self.run_store.get_run(run_id)).workflow_slug
        except KeyError:
            slug = ""
        gpu = (pod.get("gpu") or {}).get("id") if isinstance(pod.get("gpu"), dict) else None
        service = next((sid for sid, s in self.services.services.items()
                        if s.provider == provider_id and s.gpu is not None and s.gpu.type == gpu), provider_id)
        rec_id = await self.run_store.pod_add(run_id, slug, UNKNOWN_NODE, 0, service, provider_id, "stopping",
                                              _created_at(pod, self.clock()))
        rate = pod.get("cost")
        await self.run_store.pod_update(rec_id, pod_id=pod["id"],
                                        rate=float(rate) if isinstance(rate, (int, float)) else None)
        self._active[rec_id] = await self.run_store.pod_get(rec_id)
        log.warning("pod record %s: adopted a pod of run %s that had no record", rec_id, run_id)

    # (c) bills

    async def _bill(self, rec: dict, clients: dict[str, RunPodClient]) -> None:
        """Replace the estimate with RunPod's bill, once. RunPod writes a pod's bill over time, so it is
        first read BILL_EVERY_S after the stop and then once every BILL_EVERY_S, and it settles only when
        two reads agree to the cent; the estimate stands meanwhile. BILL_WAIT_S after the stop it
        settles at the last bill read, or, with none, the estimate stands, whatever kept the bill away."""
        if rec["pod_id"] is None:  # RunPod never made it: nothing to bill
            await self.run_store.pod_charge(rec["id"], counted_was=rec["counted"], counted=rec["counted"],
                                            settle=True)
            return
        now = self.clock()
        stopped = rec["stopped_at"] if rec["stopped_at"] is not None else now
        hours = max(0.0, stopped - (rec["started_at"] or stopped)) / 3600
        last = rec["bill_amount"]
        tried = rec["bill_read_at"]
        due = now - stopped >= BILL_EVERY_S and (tried is None or now - tried >= BILL_EVERY_S)
        if due:
            billed = None
            try:
                # RunPod snaps the start down to its hour bucket; records are filtered to this pod.
                billed = await self._provider_client(rec["provider"], clients).pod_billed(
                    rec["pod_id"], rec["started_at"] or stopped)
            except (PodError, RunPodError) as e:
                log.warning("pod record %s: bill: %s", rec["id"], e)
            await self.run_store.pod_update(rec["id"], bill_read_at=now,
                                            **({"bill_amount": billed} if billed is not None else {}))
            if billed is not None:
                if last is not None and round(billed, 2) == round(last, 2):
                    await self._charge(rec, counted=billed, delta=billed - rec["counted"], hours=hours,
                                       billed=billed, settle=True)
                    return
                last = billed
        if now - stopped < BILL_WAIT_S:
            return
        if last is not None:
            await self._charge(rec, counted=last, delta=last - rec["counted"], hours=hours, billed=last,
                               settle=True)
            return
        if self.manager is not None and self.manager.node_running(rec["run_id"], rec["node_id"], rec["iteration"]):
            return  # the warning goes on the node's stored step: settle once it is stored
        await self._charge(rec, counted=rec["counted"], delta=0.0, hours=hours, settle=True,
                           warning=f"RunPod sent no bill for pod {rec['pod_id']}; the estimate stands")
