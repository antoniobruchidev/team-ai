"""PodManager: TeamAI starts RunPod pods on a node's behalf, and stops them.

A pod is recorded (status `starting`) before RunPod is asked to create it, and named
`teamai-<install id>-<run id>`, so a pod whose id was never written can still be found and tied
to its run. A stop counts only once RunPod confirms the pod is gone; until then the record stays
`stopping` and the background loop (Task 10) retries it. The RunPod key never leaves this module:
it is read from the secret store for each call and never stored, logged or returned.
"""

import asyncio
import logging
import os
import re
import secrets as _random
import time
from collections.abc import Awaitable, Callable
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
_SPEC_KEYS = ("image", "ports", "disk_gb", "env")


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
    image = spec.get("image")
    if not isinstance(image, str) or not image.strip():
        raise PodError("image is required")
    body: dict = {"image": image}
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

    # --- start --------------------------------------------------------------

    async def start(self, run_id: str, slug: str, node_id: str, iteration: int | None,
                    service: str, spec: dict) -> dict:
        """Start the service's pod for this node and wait until it is RUNNING."""
        body = _check_spec(spec)
        info, provider = self._runpod_service(service)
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
            return await self._bring_up(rec_id, client, info, body)
        except asyncio.CancelledError:
            # The node was killed while waiting: the pod must not outlive it.
            await asyncio.shield(self._abandon(rec_id, client, "start cancelled"))
            raise
        finally:
            await client.aclose()

    async def _bring_up(self, rec_id: int, client: RunPodClient, info: ServiceInfo, body: dict) -> dict:
        service = info.id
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
            await self._set(rec_id, status="failed", stopped_at=self.clock(), last_error="no pod id")
            raise PodError(f"{service}: RunPod returned no pod id")
        await self._set(rec_id, pod_id=pod_id)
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
                return {"pod_id": pod_id, "ports": ports, "proxy_url": _proxy_url(pod_id, body.get("ports", []))}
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
        """The run ended: every pod of it is stopped."""
        await self._stop_all([r["id"] for r in await self.run_store.pods_where(status=LIVE, run_id=run_id)])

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
