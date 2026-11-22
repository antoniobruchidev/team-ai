from __future__ import annotations

import asyncio
import logging
from typing import Any, Sequence

from pydantic import BaseModel, ConfigDict, create_model

from app.engine.boxes import without_agents
from app.library.envs import EnvError, LibraryEnvs
from app.library.registry_index import RegistryIndex, display_name
from app.library.spec import LibrarySpec, LibraryVersion, MasterSpec
from app.nodes.base import NodeError, NodeType, Port, StorageMount
from app.nodes.group import box_ports
from app.nodes.registry import spends_money
from app.nodes.subprocess_runner import run_python
from app.pods.manager import PodError
from app.sandbox import Limits
from app.services.catalog import ServiceCatalog
from app.services.local import run_problem, test_problem
from app.services.sites import PYPI_SITES
from app.store.secrets import SecretStore

SERVICE_ID_SHOWN = 64  # characters of an undeclared service id a refusal names
REFUSED_MAX = 20  # distinct undeclared-service refusals warned about per node run
REFUSED_MORE = "spend refused: more reports refused"
MINUTE_S = 60  # seconds in one minute of a node's time limit

log = logging.getLogger(__name__)


class LibraryNodeType(NodeType):
    family = "library"
    # A test's mounts, given by the Tester (a test run has no wires): used instead of ctx.storage_mounts.
    storage_override: list[StorageMount] | None = None
    # A box test's mounts, by the unpacked id of each inner node of this type: used instead of both.
    storage_by_node: dict[str, list[StorageMount]] | None = None

    def __init__(
        self, version: LibraryVersion, envs: LibraryEnvs, secrets: SecretStore,
        services: ServiceCatalog | None = None, index: RegistryIndex | None = None,
        test: bool = False,
    ) -> None:
        spec = version.spec
        self.test = test  # a draft under test: its local services give their test side
        self.index = index  # read at each export, so an approval shows without a restart
        self.version = version
        self.envs = envs
        self.secrets = secrets
        self.service_catalog = services  # where its services' keys are named; read at each run
        self.services = tuple(spec.services)
        self.name = version.type_key
        self.title = spec.title
        self.description = spec.description
        self.inputs = [Port(p.name, p.type) for p in spec.inputs]
        self.outputs = [Port(p.name, p.type) for p in spec.outputs]
        self.Config = create_model(
            "LibraryConfig", __base__=BaseModel, __config__=ConfigDict(extra="allow")
        )

    def config_schema(self) -> dict:
        return self.version.spec.config_schema

    def input_descriptions(self) -> dict[str, str]:
        return {p.name: p.description for p in self.version.spec.inputs}

    def library(self) -> dict:
        spec = self.version.spec
        entry = self.index.entry(spec.name) if self.index is not None else None
        return {
            "name": spec.name, "version": self.version.version, "effect": spec.effect,
            "family": entry.family if entry else None, "variant": entry.variant if entry else None,
            "registry_name": display_name(entry, self.version.version, name=spec.name),
            "secrets": spec.secrets, "packages": spec.packages,
            "network": spec.network, "lan": spec.lan, "host_ports": spec.host_ports,
        }

    def network(self, config):
        spec = self.version.spec
        return (spec.network, spec.lan)

    def effect(self, config):
        return self.version.spec.effect

    def code_texts(self, config):
        return []  # approved with the version

    def _secret_values(self) -> dict[str, str]:
        """The keys the node is handed: its declared secrets and its services' keys."""
        spec = self.version.spec
        held = self._runpod_keys()
        for name in spec.secrets:
            if name in held:
                raise NodeError(f"{name} is held by TeamAI for RunPod pods; a node can't receive it")
        keys = self._service_keys()
        values = self.secrets.get_many(list(dict.fromkeys([*spec.secrets, *keys.values()])))
        values = {k: v for k, v in values.items() if k not in held}  # whatever the node declares
        for name in spec.secrets:
            if name not in values:
                raise NodeError(f"secret {name} is not set")
        for service, key in keys.items():
            if key not in values:
                raise NodeError(f"add a key for {service} in Settings → Services")
        return values

    def _sandbox_network(self, ctx) -> dict[str, Any]:
        """run_python's network arguments: the approved version's grants."""
        spec = self.version.spec
        return {"network": spec.network, "lan": spec.lan, "host_ports": spec.host_ports}

    async def _python(self) -> str:
        return await self.envs.ensure(self.version.spec.packages)

    def _check_services(self) -> None:
        cat = self.service_catalog
        if cat is None:
            return
        for service in self.version.spec.services:
            if cat.find(service) is None and cat.find_local(service) is None:
                raise NodeError(f"{service} is not a service in Settings → Services")

    def _local(self) -> dict[str, dict]:
        """run_python's `local` argument: each declared local service's real address and the side
        it gets (a test: test_settings and test_key; a run: settings and key), key as a value."""
        cat = self.service_catalog
        if cat is None:
            return {}
        infos = cat.local_of(self.version.spec.services)
        held = self.secrets.names()
        keys: dict[str, str | None] = {}
        for info in infos:
            problem = test_problem(info, held) if self.test else run_problem(info, held)
            if problem:
                raise NodeError(problem)
            keys[info.id] = info.test_key if self.test else info.key
        values = self.secrets.get_many([k for k in keys.values() if k])
        return {
            info.id: {
                "host": info.host, "port": info.port,
                "settings": dict(info.test_settings if self.test else info.settings),
                "key": values.get(keys[info.id]) if keys[info.id] else None,
            }
            for info in infos
        }

    async def run(self, ctx, inputs: dict[str, Any], config) -> dict[str, Any]:
        spec = self.version.spec
        self._check_services()
        values = self._secret_values()
        local = self._local()

        refused: set[str] = set()  # distinct undeclared ids warned about in this node run
        pod_services = self._pod_services()

        def on_spend(service: str, quantity: Any) -> None:
            if service in pod_services:
                ctx.warn(f"{service}: pod time is counted by TeamAI")
                return
            if service not in spec.services:
                # The id is the child's: clip it, and stop naming new ones after REFUSED_MAX.
                message = f"spend refused: {str(service)[:SERVICE_ID_SHOWN]} is not declared by this node"
                if message not in refused and len(refused) >= REFUSED_MAX:
                    ctx.warn(REFUSED_MORE)  # kept and logged once
                    return
                refused.add(message)
                ctx.warn(message)
                return
            cat = self.service_catalog
            if cat is not None and cat.find_local(service) is not None:
                ctx.warn(f"{service} is a local service: nothing to spend")
                return
            ctx.spend(service, quantity)  # it refuses a quantity that is not a number 0 or more

        try:
            python = await self._python()
        except EnvError as exc:
            raise NodeError(f"environment failed: {exc}")
        has_storage = any(p.type == "storage" for p in self.inputs)
        if self.storage_by_node is not None:
            storage = self.storage_by_node.get(ctx.node_id, [])
        elif self.storage_override is not None:
            storage = self.storage_override
        else:
            storage = ctx.storage_mounts(self, config) if has_storage else []
        pods = ctx.pods if pod_services else None
        started: set[str] = set()  # pod ids this node run started

        async def on_pod(request: dict) -> Any:
            if pods is None:
                raise RuntimeError("RunPod pods are not available in this TeamAI")
            op = request.get("op")
            try:
                if op == "start":
                    service = request.get("service")
                    if not isinstance(service, str) or service not in pod_services:
                        shown = str(service)[:SERVICE_ID_SHOWN]
                        raise RuntimeError(f"{shown} is not a RunPod service this node declares")
                    pod = await pods.start(ctx.run_id, ctx.slug, ctx.node_id, ctx.iteration,
                                           service, request.get("spec"))
                    started.add(pod["pod_id"])
                    return pod
                if op == "templates":
                    service = request.get("service")
                    if not isinstance(service, str) or service not in pod_services:
                        shown = str(service)[:SERVICE_ID_SHOWN]
                        raise RuntimeError(f"{shown} is not a RunPod service this node declares")
                    return await pods.list_templates(service)
                if op == "stop":
                    pod_id = request.get("pod_id")
                    if not isinstance(pod_id, str) or pod_id not in started:
                        raise RuntimeError("not a pod this node started")
                    return await pods.stop_pod(ctx.run_id, ctx.node_id, ctx.iteration, pod_id)
            except (PodError, RuntimeError):
                raise
            except Exception:
                log.exception("library node %s: pod request failed", ctx.node_id)
                raise RuntimeError("TeamAI could not handle the pod request") from None
            raise RuntimeError(f"unknown pod request {str(op)[:SERVICE_ID_SHOWN]}")

        try:
            return await run_python(
                spec.code, inputs, [o.name for o in spec.outputs], spec.timeout_minutes * MINUTE_S,
                on_log=lambda m: ctx.log(m), cancelled=ctx.cancelled, goal=ctx.goal,
                python=python, extra={"config": config.model_dump()}, secrets=values,
                limits=Limits.parse(spec.limits), **self._sandbox_network(ctx), storage=storage, on_spend=on_spend,
                on_warn=lambda m: ctx.warn(m), on_pod=on_pod if pod_services else None, local=local,
            )
        finally:
            if pods is not None:
                await _stop_node_pods(pods, ctx)

    def _runpod_keys(self) -> set[str]:
        """The key of every RunPod provider in the catalog: TeamAI holds them, no node gets one."""
        cat = self.service_catalog
        if cat is None:
            return set()
        return {p.key for p in cat.providers.values() if p.kind == "runpod" and p.key}

    def _pod_services(self) -> set[str]:
        """The declared services whose provider is a RunPod one: the node starts their pods."""
        cat = self.service_catalog
        if cat is None:
            return set()
        return {s for s in self.version.spec.services
                if (p := cat.provider_of(s)) is not None and p.kind == "runpod"}

    def _service_keys(self) -> dict[str, str]:
        """The secret name of each declared service's key, its provider's if it has one; a service
        not in the catalog, or with no key, has none. A RunPod provider's key never reaches a node:
        TeamAI starts its pods."""
        keys = {}
        cat = self.service_catalog
        if cat is None:
            return keys
        for service in self.version.spec.services:
            provider = cat.provider_of(service)
            if provider is not None and provider.kind == "runpod":
                continue
            key = cat.key_of(service)
            if key:
                keys[service] = key
        return keys


class DraftNodeType(LibraryNodeType):
    """A spec under test, not in the library: it runs once, in one test run, never registered.
    keys=False: no secret or service key reaches it. Its network is only its services' sites,
    through the host proxy. grants=True (the owner approved this test, having seen what it asks for):
    a spec asking for the home network or this machine's ports gets them, on the approved-node
    network path; the proxy does not record what it reaches then (reached stays None)."""

    family = "draft"

    def __init__(self, spec: LibrarySpec, test_id: int, envs: LibraryEnvs, secrets: SecretStore,
                 services: ServiceCatalog | None, *, keys: bool, grants: bool = False,
                 new_sites: Sequence[str] = ()) -> None:
        version = LibraryVersion(spec=spec, version=0, proposed_by="operator", proposed_at=0.0,
                                 approved_by="", approved_at=0.0)
        super().__init__(version, envs, secrets, services, test=True)
        self.name = f"draft:{test_id}"
        self.keys = keys
        self.granted = grants and spec.network and (spec.lan or bool(spec.host_ports))
        self.new_sites = list(new_sites)  # the sites of the services its approved test brought
        # What the host proxy saw, by the node id that ran it (a box test may run one draft at
        # several paths); empty until the node has run.
        self.reached_by: dict[str, list[dict]] = {}

    @property
    def reached(self) -> list[dict] | None:
        """What the host proxy saw over every run of this draft, one entry per host; None before any run."""
        return merge_reached(self.reached_by.values()) if self.reached_by else None

    def library(self) -> dict | None:
        return None  # not a library node: nothing records it as having run

    def network(self, config):
        spec = self.version.spec
        return (spec.network, spec.lan if self.granted else False)

    def _secret_values(self) -> dict[str, str]:
        return super()._secret_values() if self.keys else {}

    def _sandbox_network(self, ctx) -> dict[str, Any]:
        spec = self.version.spec
        if self.granted:
            return {"network": True, "lan": spec.lan, "host_ports": list(spec.host_ports)}
        node_id = ctx.node_id
        self.reached_by.setdefault(node_id, [])
        if not spec.network:
            return {"network": False, "lan": False, "host_ports": []}
        cat = self.service_catalog

        def on_reach(reached: list[dict]) -> None:
            # Added to what this node id reached before: a loop runs it again, and nothing is lost.
            self.reached_by[node_id] = merge_reached([self.reached_by.get(node_id, []), reached])

        # [] when its services name no sites: a hosts-only run with no network at all.
        known = cat.sites_of(spec.services) if cat is not None else []
        return {"network": False, "lan": False, "host_ports": [], "on_reach": on_reach,
                "hosts": sorted({*known, *self.new_sites})}

    def _check_services(self) -> None:
        pass  # a draft may list a service the proposal brings in new_services: an unknown id gives it nothing

    def _pod_services(self) -> set[str]:
        return super()._pod_services() if self.keys else set()  # a pod is paid: it waits for approval

    async def _python(self) -> str:
        return await self.envs.ensure(self.version.spec.packages, hosts=list(PYPI_SITES))


def merge_reached(lists) -> list[dict]:
    """Host proxy reports as one: an entry per host, in first-seen order, its counts added up."""
    merged: dict[str, dict] = {}
    for entries in lists:
        for entry in entries:
            host = entry.get("host")
            if host not in merged:
                merged[host] = dict(entry)
                continue
            into = merged[host]
            for key, value in entry.items():
                if key == "host":
                    continue
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    into[key] = into.get(key, 0) + value
                else:
                    into.setdefault(key, value)
    return list(merged.values())


async def _stop_node_pods(pods, ctx) -> None:
    """Every pod the node started is stopped, awaited to the end even if the node is cancelled
    (again) meanwhile; a cancel that came in is raised once the stop is done."""
    task = asyncio.ensure_future(pods.stop_node(ctx.run_id, ctx.node_id, ctx.iteration))
    interrupted = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            interrupted = True
        except Exception:  # noqa: BLE001 - logged; the node's own outcome stands
            break
    if not task.cancelled() and task.exception() is not None:
        log.error("library node %s: stopping its pods failed: %s", ctx.node_id,
                  type(task.exception()).__name__)
    if interrupted:
        raise asyncio.CancelledError


class _NoConfig(BaseModel):
    pass


class MasterNodeType(NodeType):
    """A published master node: a box whose graph pins its inner versions. It never runs itself:
    before a run, `unpack` replaces it with its inner nodes."""

    family = "library"
    Config = _NoConfig

    def __init__(self, version: LibraryVersion, registry, services: ServiceCatalog | None = None,
                 index: RegistryIndex | None = None) -> None:
        spec = version.spec
        if not isinstance(spec, MasterSpec):
            raise TypeError(f"{version.type_key} is not a master node")
        self.version = version
        self.graph = spec.graph
        self.name = version.type_key
        self.title = spec.title
        self.description = spec.description
        self._registry = registry  # the inner types decide the ports and what the box spends
        self._services = services
        self.index = index

    # Read from the inner types at each use: at startup they may register after the master.
    @property
    def inputs(self) -> list[Port]:
        return box_ports(self.graph, self._registry)[0]

    @property
    def outputs(self) -> list[Port]:
        return box_ports(self.graph, self._registry)[1]

    def ports(self, config):
        return box_ports(self.graph, self._registry)

    def _inner_types(self) -> list[NodeType]:
        found = []
        for node in self.graph.nodes:
            try:
                found.append(self._registry.get(node.type))
            except KeyError:
                continue
        return found

    @property
    def services(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(s for t in self._inner_types() for s in t.services))

    @property
    def spends_money(self) -> bool:
        return any(spends_money(t, self._services) for t in self._inner_types())

    def config_schema(self) -> dict:
        return {"type": "object", "properties": {}}

    def library(self) -> dict:
        spec = self.version.spec
        entry = self.index.entry(spec.name) if self.index is not None else None
        return {
            "name": spec.name, "version": self.version.version,
            "family": entry.family if entry else None, "variant": entry.variant if entry else None,
            "registry_name": display_name(entry, self.version.version, name=spec.name),
            "master": True, "inside": len(self.graph.nodes),
            # What a single node shows, empty: the inner nodes carry their own.
            "secrets": [], "packages": [], "network": False, "lan": False, "host_ports": [],
        }

    async def run(self, ctx, inputs, config):
        raise RuntimeError("a master node runs unpacked")


def library_node_type(
    version: LibraryVersion, envs: LibraryEnvs, registry, secrets: SecretStore,
    services: ServiceCatalog | None = None, index: RegistryIndex | None = None,
) -> NodeType:
    """The node type a stored version registers as: a single node or a master node."""
    if isinstance(version.spec, MasterSpec):
        return MasterNodeType(version, registry, services, index)
    return LibraryNodeType(version, envs, secrets, services, index)


def publish_version(
    library, envs: LibraryEnvs, registry, secrets: SecretStore, spec: LibrarySpec | MasterSpec, *,
    proposal: dict | None, proposed_by: str, proposed_at: float, approved_by: str,
    services: ServiceCatalog | None = None, index: RegistryIndex | None = None,
) -> LibraryVersion:
    """Store the next version of spec and register its node type; the caller has already built
    the environment. A version its registry refuses (a master that contains itself) is not kept.
    A master's version keeps no box agent at any depth; its hash is the hash of what is stored."""
    if isinstance(spec, MasterSpec):
        spec = spec.model_copy(update={"graph": without_agents(spec.graph)})
    version = library.add(
        spec, proposal=proposal, proposed_by=proposed_by, proposed_at=proposed_at, approved_by=approved_by
    )
    try:
        registry.register_library(library_node_type(version, envs, registry, secrets, services, index))
    except Exception:
        try:
            library.delete(spec.name, version.version)
        except Exception as exc:  # noqa: BLE001 - the registration's refusal is what the caller hears
            log.error("library %s: refused version not removed: %s", version.type_key, exc)
        raise
    return version
