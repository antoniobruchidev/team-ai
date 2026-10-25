from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar, Literal, Protocol

from pydantic import BaseModel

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

    async def run(
        self, ctx: RunContext, inputs: dict[str, Any], config: BaseModel
    ) -> dict[str, Any]:
        raise NotImplementedError
