from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, create_model

from app.library.envs import EnvError, LibraryEnvs
from app.library.spec import LibrarySpec, LibraryVersion
from app.nodes.base import NodeError, NodeType, Port
from app.nodes.subprocess_runner import run_python
from app.sandbox import Limits
from app.store.secrets import SecretStore


class LibraryNodeType(NodeType):
    family = "library"

    def __init__(self, version: LibraryVersion, envs: LibraryEnvs, secrets: SecretStore) -> None:
        spec = version.spec
        self.version = version
        self.envs = envs
        self.secrets = secrets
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
        values = self.secrets.get_many(spec.secrets)
        for name in spec.secrets:
            if name not in values:
                raise NodeError(f"secret {name} is not set")
        try:
            python = await self.envs.ensure(spec.packages)
        except EnvError as exc:
            raise NodeError(f"environment failed: {exc}")
        has_storage = any(p.type == "storage" for p in self.inputs)
        storage = ctx.storage_mounts(self, config) if has_storage else []
        return await run_python(
            spec.code, inputs, [o.name for o in spec.outputs], 300,
            on_log=lambda m: ctx.log(m), cancelled=ctx.cancelled, goal=ctx.goal,
            python=python, extra={"config": config.model_dump()}, secrets=values,
            limits=Limits.parse(spec.limits), network=spec.network,
            lan=spec.lan, host_ports=spec.host_ports, storage=storage,
        )


def publish_version(
    library, envs: LibraryEnvs, registry, secrets: SecretStore, spec: LibrarySpec, *,
    proposal: dict | None, proposed_by: str, proposed_at: float, approved_by: str,
) -> LibraryVersion:
    """Store the next version of spec and register its node type; the caller has already built
    the environment."""
    version = library.add(
        spec, proposal=proposal, proposed_by=proposed_by, proposed_at=proposed_at, approved_by=approved_by
    )
    registry.register_library(LibraryNodeType(version, envs, secrets))
    return version
