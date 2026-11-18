from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, create_model

from app.library.envs import EnvError, LibraryEnvs
from app.library.spec import LibrarySpec, LibraryVersion
from app.nodes.base import NodeError, NodeType, Port
from app.nodes.subprocess_runner import run_python
from app.sandbox import Limits
from app.services.catalog import ServiceCatalog
from app.store.secrets import SecretStore

SERVICE_ID_SHOWN = 64  # characters of an undeclared service id a refusal names
REFUSED_MAX = 20  # distinct undeclared-service refusals warned about per node run
REFUSED_MORE = "spend refused: more reports refused"
MINUTE_S = 60  # seconds in one minute of a node's time limit


class LibraryNodeType(NodeType):
    family = "library"

    def __init__(
        self, version: LibraryVersion, envs: LibraryEnvs, secrets: SecretStore,
        services: ServiceCatalog | None = None,
    ) -> None:
        spec = version.spec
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
        return {
            "name": spec.name, "version": self.version.version, "effect": spec.effect,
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

    async def run(self, ctx, inputs: dict[str, Any], config) -> dict[str, Any]:
        spec = self.version.spec
        keys = self._service_keys()
        values = self.secrets.get_many(list(dict.fromkeys([*spec.secrets, *keys.values()])))
        for name in spec.secrets:
            if name not in values:
                raise NodeError(f"secret {name} is not set")
        for service, key in keys.items():
            if key not in values:
                raise NodeError(f"add a key for {service} in Settings → Services")

        refused: set[str] = set()  # distinct undeclared ids warned about in this node run

        def on_spend(service: str, quantity: Any) -> None:
            if service not in spec.services:
                # The id is the child's: clip it, and stop naming new ones after REFUSED_MAX.
                message = f"spend refused: {str(service)[:SERVICE_ID_SHOWN]} is not declared by this node"
                if message not in refused and len(refused) >= REFUSED_MAX:
                    ctx.warn(REFUSED_MORE)  # kept and logged once
                    return
                refused.add(message)
                ctx.warn(message)
                return
            ctx.spend(service, quantity)  # it refuses a quantity that is not a number 0 or more

        try:
            python = await self.envs.ensure(spec.packages)
        except EnvError as exc:
            raise NodeError(f"environment failed: {exc}")
        has_storage = any(p.type == "storage" for p in self.inputs)
        storage = ctx.storage_mounts(self, config) if has_storage else []
        return await run_python(
            spec.code, inputs, [o.name for o in spec.outputs], spec.timeout_minutes * MINUTE_S,
            on_log=lambda m: ctx.log(m), cancelled=ctx.cancelled, goal=ctx.goal,
            python=python, extra={"config": config.model_dump()}, secrets=values,
            limits=Limits.parse(spec.limits), network=spec.network,
            lan=spec.lan, host_ports=spec.host_ports, storage=storage, on_spend=on_spend,
            on_warn=lambda m: ctx.warn(m),
        )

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


def publish_version(
    library, envs: LibraryEnvs, registry, secrets: SecretStore, spec: LibrarySpec, *,
    proposal: dict | None, proposed_by: str, proposed_at: float, approved_by: str,
    services: ServiceCatalog | None = None,
) -> LibraryVersion:
    """Store the next version of spec and register its node type; the caller has already built
    the environment."""
    version = library.add(
        spec, proposal=proposal, proposed_by=proposed_by, proposed_at=proposed_at, approved_by=approved_by
    )
    registry.register_library(LibraryNodeType(version, envs, secrets, services))
    return version
