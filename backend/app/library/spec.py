from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, Field, ValidationInfo, field_validator, model_validator

from app.engine.boxes import GROUP_TYPE, InnerGraph, tested_box_refusal
from app.engine.graph import slugify
from app.nodes.base import PortType
from app.sandbox import Limits
from app.services.catalog import SERVICE_ID
from app.services.names import LOCAL_KEY_PREFIX
from app.store.secrets import SECRET_NAME

# The backend and the dev server: a node may never reach them, whatever the owner approves.
REFUSED_HOST_PORTS = {7440, 7441}
PIN =re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?==[A-Za-z0-9.+!_-]+$")


class LibraryInput(BaseModel):
    name: str
    type: PortType = "any"
    description: str


class LibraryOutput(BaseModel):
    name: str
    type: PortType = "any"


DRAFT_PREFIX = "draft:"  # a graph node of type `draft:<key>` runs drafts[<key>]: tests and proposals only


def _slug(v: str) -> str:
    if not v or v != slugify(v):
        raise ValueError("name must be a slug: lower-case letters, digits and hyphens")
    return v


class LibrarySpec(BaseModel):
    kind: Literal["node"] = "node"
    name: str  # slug
    title: str
    description: str
    inputs: list[LibraryInput]
    outputs: list[LibraryOutput]
    config_schema: dict = {"type": "object", "properties": {}}
    secrets: list[str] = []
    services: list[str] = []  # ids of the paid services it reports use of with spend()
    packages: list[str] = []
    effect: Literal["read", "write"]
    code: str
    network: bool = False
    lan: bool = False  # the home network; only with network
    host_ports: list[int] = []  # TCP ports of this machine's own addresses; only with network
    limits: dict = {}
    timeout_minutes: int = Field(default=5, ge=1, le=1440)  # how long one run of the node may take

    @field_validator("host_ports")
    @classmethod
    def _host_ports(cls, v: list[int]) -> list[int]:
        for p in v:
            if not 1 <= p <= 65535:
                raise ValueError(f"host port out of range: {p}")
            if p in REFUSED_HOST_PORTS:
                raise ValueError(f"host port {p} is the Harness itself and cannot be listed")
        if len(set(v)) != len(v):
            raise ValueError("host_ports must be unique")
        return v

    @field_validator("limits")
    @classmethod
    def _limits(cls, v: dict) -> dict:
        Limits.parse(v)
        return v

    @field_validator("name")
    @classmethod
    def _slug(cls, v: str) -> str:
        return _slug(v)

    @field_validator("secrets")
    @classmethod
    def _secrets(cls, v: list[str], info: ValidationInfo) -> list[str]:
        stored = bool((info.context or {}).get("stored"))  # versions already on disk keep loading
        for n in v:
            if not SECRET_NAME.match(n):
                raise ValueError("secret names are upper-case letters, digits and underscores")
            if n.startswith(LOCAL_KEY_PREFIX) and not stored:
                raise ValueError(f"{n} is reserved for service keys")
        return v

    @field_validator("services")
    @classmethod
    def _services(cls, v: list[str]) -> list[str]:
        for n in v:
            if not SERVICE_ID.match(n):
                raise ValueError(f"service ids are lower-case letters, digits and hyphens: {n!r}")
        if len(set(v)) != len(v):
            raise ValueError("services must be unique")
        return v

    @field_validator("packages")
    @classmethod
    def _packages(cls, v: list[str]) -> list[str]:
        for p in v:
            if not PIN.fullmatch(p):
                raise ValueError(f"package must be pinned as name==version: {p!r}")
        return v

    @model_validator(mode="after")
    def _ports(self) -> "LibrarySpec":
        if self.lan and not self.network:
            raise ValueError("lan needs network")
        if self.host_ports and not self.network:
            raise ValueError("host_ports needs network")
        for kind, ports in (("input", self.inputs), ("output", self.outputs)):
            names = [p.name for p in ports]
            if not all(n.isidentifier() for n in names):
                raise ValueError(f"{kind} names must be identifiers")
            if len(set(names)) != len(names):
                raise ValueError(f"{kind} names must be unique")
        return self


class MasterSpec(BaseModel):
    """A master node: a box of pinned nodes. Before it is published its graph may use the drafts it
    carries; a published one has none."""

    kind: Literal["master"] = "master"
    name: str  # slug
    title: str
    description: str
    graph: InnerGraph
    drafts: dict[str, LibrarySpec] = {}

    @field_validator("name")
    @classmethod
    def _slug(cls, v: str) -> str:
        return _slug(v)


def _published_master(spec: MasterSpec) -> None:
    if spec.drafts:
        raise ValueError("a published master node carries no drafts")
    for node in spec.graph.nodes:
        if node.type == GROUP_TYPE:
            raise ValueError(f"a published master node holds no group: {node.id}")
        if node.type.startswith(DRAFT_PREFIX):
            raise ValueError(f"a published master node holds no draft: {node.id}")
        if refusal := tested_box_refusal(node.type):
            raise ValueError(refusal)


class LibraryVersion(BaseModel):
    spec: Annotated[LibrarySpec | MasterSpec, Field(discriminator="kind")]
    version: int
    proposal: dict | None = None
    proposed_by: str
    proposed_at: float
    approved_by: str
    approved_at: float

    @model_validator(mode="before")
    @classmethod
    def _kind(cls, data):
        """A version stored before master nodes has no `kind`: it is a single node."""
        if isinstance(data, dict) and isinstance(data.get("spec"), dict) and "kind" not in data["spec"]:
            data = {**data, "spec": {**data["spec"], "kind": "node"}}
        return data

    @model_validator(mode="after")
    def _published(self) -> "LibraryVersion":
        if isinstance(self.spec, MasterSpec):
            _published_master(self.spec)
        return self

    @property
    def type_key(self) -> str:
        return f"lib:{self.spec.name}@{self.version}"
