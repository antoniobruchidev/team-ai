from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Protocol

from pydantic import BaseModel

from app.nolinks import Folder, StoragePath
from app.engine.events import EventType
from app.providers.base import ToolSpec, Usage
from app.providers.catalog import Catalog

if TYPE_CHECKING:
    from app.engine.wiring import StorageWire  # wiring imports this module
    from app.store.volumes import VolumeRecord

PortType = Literal["text", "json", "list", "documents", "messages", "number", "boolean", "storage", "any"]


@dataclass(frozen=True)
class Port:
    name: str
    type: PortType
    required: bool = True
    many: bool = False


@dataclass(frozen=True)
class StorageMount:
    """A wired Storage folder as the code that runs gets it."""

    port: str
    host: StoragePath  # the real path, never the configured one; a Path given here becomes one
    inside: str  # f"/storage/{port}"
    writable: bool
    cap_bytes: int
    kind: str = "managed"  # managed: the total counts against the cap; folder: only the growth
    storage_id: str = ""  # the Storage node wired in

    def __post_init__(self) -> None:
        object.__setattr__(self, "host", StoragePath(self.host))

    def open(self) -> Folder:
        """The folder, open: whoever opens it closes it, and does all its work there through it."""
        try:
            return self.host.open()
        except OSError as exc:
            raise NodeError(f"storage {self.port}: the folder cannot be opened ({exc.strerror})") from None


@contextmanager
def opened(mounts: Iterable[StorageMount]) -> Iterator[dict[str, Folder]]:
    """The folder of each mount by its port, open for as long as the block runs."""
    folders: dict[str, Folder] = {}
    try:
        for m in mounts:
            folders[m.port] = m.open()
        yield folders
    finally:
        for folder in folders.values():
            folder.close()


@dataclass(frozen=True)
class Quote:
    """What a write node says it will cost, shown on its approval card."""

    cost_usd: float
    lines: tuple[str, ...] = ()


class NodeError(Exception):
    """Raised by a node's run() to fail the node with a user-facing message."""


class ToolRefused(Exception):
    """A tool call that did not run (code not approved, write rejected); the reason goes back
    to the calling LLM."""


TOOL_TEXT_MAX = 20000  # characters of a tool result the model reads


def cut_text(text: str, limit: int = TOOL_TEXT_MAX) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n[cut: {len(text) - limit} more characters]"


def tool_error(exc: Exception) -> str:
    """The tool result text an LLM gets for a call that refused or failed (cut to size)."""
    return cut_text(f"refused: {exc}" if isinstance(exc, ToolRefused) else f"error: {exc}")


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

    def usage(self, usage: Usage, model: str, provider: str) -> None: ...

    @property
    def catalog(self) -> Catalog:
        """The model catalog `usage` prices with (Settings → Models): read prices here, never from a copy."""
        ...

    def spend(self, service: str, quantity: float) -> None:
        """Report use of a paid service; the run prices it and adds it to the totals."""
        ...

    def warn(self, message: str) -> None:
        """Log at warn and keep the message in this node run's usage."""
        ...

    async def wait_input(self, prompt: str, schema: dict | None) -> Any: ...

    async def wait_agent(self, request: dict) -> Any: ...

    def cancelled(self) -> bool: ...

    def hold(self) -> bool:
        """Keep the run live (serving) after this node returns, until its service is released.
        False when refused: the run is stopping, ending or finished."""
        ...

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

    def tools(self) -> list[ToolSpec]:
        """One per tool edge into this node."""
        ...

    async def call_tool(self, name: str, arguments: dict) -> dict:
        """Run the tool named `name` out of band; its outputs, or raises ToolRefused / NodeError."""
        ...

    def storage_mounts(self, node_type: "NodeType", config: BaseModel) -> list[StorageMount]:
        """The Storage folders wired into this node's storage ports, checked again and ready to
        mount; raises NodeError when one may not be mounted."""
        ...

    def approved(self, texts: list[str]) -> bool:
        """Whether the owner approved every one of these code texts; False without a gate."""
        ...

    def storage_wires(self, node_type: "NodeType", config: BaseModel) -> list[StorageWire]:
        """The Storage wires into this node's storage ports, after the same approval and wiring
        checks as storage_mounts, with nothing mounted; raises NodeError when one may not be used."""
        ...

    @property
    def slug(self) -> str:
        """The slug of the workflow this run runs."""
        ...

    @property
    def volumes(self) -> VolumeRecord | None:
        """Which Podman named volume holds each (slug, Storage node)'s data; None without a record."""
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
    accepts_tools: ClassVar[bool] = False  # takes tool edges into its `tools` handle
    spends_money: ClassVar[bool] = False  # a run costs real money (shown on the palette)
    services: ClassVar[tuple[str, ...]] = ()  # services it uses; any that is not local makes it spend money
    tool_optional: ClassVar[tuple[str, ...]] = ()  # required ports an LLM need not fill when it calls this as a tool

    def ports(self, config: BaseModel | None) -> tuple[list[Port], list[Port]]:
        return list(self.inputs), list(self.outputs)

    def input_descriptions(self) -> dict[str, str]:
        """A line per input port saying what it means (an LLM reads them as tool arguments)."""
        return {}

    def config_schema(self) -> dict:
        return self.Config.model_json_schema()

    def library(self) -> dict | None:
        """Name, version, effect, secrets and packages for a library type; None for builtins."""
        return None

    def code_texts(self, config: BaseModel) -> list[str]:
        """Texts that run as code and so need the owner's approval first."""
        return []

    def folders(self, config: BaseModel) -> list[tuple[str, str]]:
        """The folders of the owner's disk that the config names itself, each as (path as written, access). Their
        real paths are in code_texts(), and a save approves them only as CodeGate.approve_workflow says."""
        return []

    def problems(self, config: BaseModel) -> list[str]:
        """Errors in the config that can be found without running the node."""
        return []

    def missing(self, config: BaseModel) -> list[str]:
        """What must still be set (or set up) before the node can run. Unlike problems(), these do not
        stop the workflow saving: a node is added first and filled in after. A run refuses them."""
        return []

    def network(self, config: BaseModel) -> tuple[bool, bool]:
        """(network, lan): whether the node asks for the internet, and for the home network too."""
        return (False, False)

    def effect(self, config: BaseModel) -> Literal["read", "write"]:
        """Whether the node only reads or can change things outside the run."""
        return "read"

    def approval_summary(self, config: BaseModel) -> str:
        """A few words a write approval page shows ahead of the (truncated) config: what matters
        most about what will run. Empty for most nodes."""
        return ""

    def secret_names(self) -> list[str]:
        """Names of the secrets the node reads."""
        return []

    async def quote(self, ctx: RunContext, inputs: dict[str, Any], config: BaseModel) -> Quote | None:
        """A free price check before a write's approval card; None for no quote. May raise
        NodeError to fail the node before any card. Must not spend or publish."""
        return None

    async def run(
        self, ctx: RunContext, inputs: dict[str, Any], config: BaseModel
    ) -> dict[str, Any]:
        raise NotImplementedError


REACH_WORDS = {"machine": "this machine", "home": "home network"}


def exposed_text(ports: list[tuple[int, str]]) -> str:
    """Exposed ports for an approval page: "Exposes: port 9000 → home network, ..."; empty without any."""
    if not ports:
        return ""
    return "Exposes: " + ", ".join(f"port {p} → {REACH_WORDS.get(r, r)}" for p, r in ports)


def network_text(network: bool, lan: bool) -> str:
    """The words an approval page carries for a node that asks for the network; empty when it does not."""
    parts = (["network: on"] if network else []) + (["home network: on"] if network and lan else [])
    return ". ".join(parts)
