from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, field_validator, model_validator

from app.nodes.base import NodeType, Port
from app.nodes.subprocess_runner import run_python
from app.sandbox import Limits


class PythonCodeConfig(BaseModel):
    code: str = "result = inputs['input']"
    inputs: list[str] = ["input"]
    outputs: list[str] = ["result"]
    timeout_s: int = 300
    effect: Literal["read", "write"] = "read"
    network: bool = False
    lan: bool = False  # the home network; only with network
    limits: dict = {}
    storage: list[str] = []  # names of storage input ports

    @field_validator("limits")
    @classmethod
    def _limits(cls, v: dict) -> dict:
        Limits.parse(v)
        return v

    @model_validator(mode="after")
    def _storage(self) -> "PythonCodeConfig":
        if self.lan and not self.network:
            raise ValueError("lan needs network")
        if not all(n.isidentifier() for n in self.storage):  # each names a folder: /storage/<name>
            raise ValueError("storage names must be identifiers")
        clash = set(self.storage) & set(self.inputs)
        if clash:
            raise ValueError(f"storage names must differ from inputs: {sorted(clash)}")
        if len(set(self.storage)) != len(self.storage):
            raise ValueError("storage names must be unique")
        return self


class PythonCode(NodeType):
    family = "code"
    name = "python_code"
    title = "Python"
    description = "Runs Python code in a sandbox"
    Config = PythonCodeConfig
    ui = {"color": "#4cc38a", "widgets": {"code": "code:python"}}

    def ports(self, config):
        config = config or PythonCodeConfig()
        return (
            [Port(n, "any") for n in config.inputs] + [Port(n, "storage") for n in config.storage],
            [Port(n, "any") for n in config.outputs],
        )

    def network(self, config):
        return (config.network, config.lan)

    def code_texts(self, config):
        head = f"effect:{config.effect}\n"
        if config.network:
            head += "network:on\n"
        if config.lan:
            head += "lan:on\n"
        limits = Limits.parse(config.limits)
        if not limits.is_default():
            head += f"limits:{limits.text()}\n"
        return [head + config.code]

    def effect(self, config):
        return config.effect

    async def run(self, ctx, inputs, config):
        storage = ctx.storage_mounts(self, config) if config.storage else []
        return await run_python(
            config.code, inputs, config.outputs, config.timeout_s,
            on_log=lambda m: ctx.log(m), cancelled=ctx.cancelled, goal=ctx.goal,
            limits=Limits.parse(config.limits), network=config.network,
            lan=config.lan, storage=storage,
        )
