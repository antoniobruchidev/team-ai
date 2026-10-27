from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar, Literal, Protocol

from pydantic import BaseModel

from app.engine.events import EventType

PortType = Literal["text", "json", "list", "documents", "messages", "number", "boolean", "any"]


@dataclass(frozen=True)
class Port:
    name: str
    type: PortType
    required: bool = True
    many: bool = False


class NodeError(Exception):
    """Raised by a node's run() to fail the node with a user-facing message."""


class RunContext(Protocol):
    run_id: str
    node_id: str
    iteration: int
    goal: dict | None

    def log(self, msg: str, level: str = "info") -> None: ...

    def chunk(self, text: str) -> None:
        """Stream a partial output."""
        ...

    def reset_chunks(self) -> None:
        """Discard streamed partial output (a retry is about to restart the stream)."""
        ...

    async def provider(self, name: str) -> Any: ...

    def usage(self, tokens_in: int, tokens_out: int, model: str) -> None: ...

    async def wait_input(self, prompt: str, schema: dict | None) -> Any: ...

    def cancelled(self) -> bool: ...

    async def memory_get(self, key: str) -> Any: ...

    async def memory_set(self, key: str, value: Any) -> None: ...

    def stop_run(self, reason: str) -> None:
        """Stop the whole run; the reason rides on run_finished. Idempotent."""
        ...

    def run_state(self) -> dict:
        """One dict per node per run, gone when the run ends."""
        ...

    async def event(self, type_: EventType, payload: dict) -> None:
        """Record an event for this node; returns once it is stored and its hook has run."""
        ...


class NodeType:
    family: str
    name: str
    title: str
    description: str = ""
    inputs: ClassVar[list[Port]] = []
    outputs: ClassVar[list[Port]] = []
    Config: type[BaseModel]
    ui: ClassVar[dict] = {}

    def ports(self, config: BaseModel | None) -> tuple[list[Port], list[Port]]:
        return list(self.inputs), list(self.outputs)

    def config_schema(self) -> dict:
        return self.Config.model_json_schema()

    def library(self) -> dict | None:
        """Name, version, effect, secrets and packages for a library type; None for builtins."""
        return None

    def code_texts(self, config: BaseModel) -> list[str]:
        """Texts that run as code and so need the owner's approval first."""
        return []

    def effect(self, config: BaseModel) -> Literal["read", "write"]:
        """Whether the node only reads or can change things outside the run."""
        return "read"

    async def run(
        self, ctx: RunContext, inputs: dict[str, Any], config: BaseModel
    ) -> dict[str, Any]:
        raise NotImplementedError
