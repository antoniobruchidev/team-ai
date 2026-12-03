"""A deploy server's services: the storage, validation rules or API it can reach, by id."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from app.services.catalog import ServiceCatalog
from app.services.local import parse_server_address
from app.services.names import _slug


class ServiceEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    address: str | None = None
    takes_key: bool = False
    absent: bool = False

    _id = field_validator("id")(_slug)

    @model_validator(mode="after")
    def _one_of(self) -> "ServiceEntry":
        if self.absent:
            if self.address is not None or self.takes_key:
                raise ValueError("a service marked absent has no address and takes no key")
        elif self.address is None:
            raise ValueError("a service has an address, or is marked absent")
        else:
            parse_server_address(self.address)  # raises ValueError with the rule's text
        return self


class FolderEntry(BaseModel):
    """A named folder on a deploy server, read-only to a package. `path` is a path on that server."""

    model_config = ConfigDict(extra="forbid")

    name: str
    path: str

    _name = field_validator("name")(_slug)

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        if len(v) > 1024 or not v.startswith("/") or "\x00" in v or ".." in v.split("/"):
            raise ValueError("a folder path is absolute, has no .. part and is at most 1024 characters")
        norm = os.path.normpath(v)
        if norm == "/":
            raise ValueError("a folder path cannot be /")
        if norm.startswith("//"):  # normpath keeps a leading double slash
            norm = "/" + norm.lstrip("/")
        return norm


@dataclass
class ServerView:
    """The services a package names, as one server lists them. All lists are sorted."""

    services: dict[str, dict] = field(default_factory=dict)  # id -> {"address", "key": takes a key}
    absent: list[str] = field(default_factory=list)  # listed as not there: the package gets nothing for them
    missing: list[str] = field(default_factory=list)  # not listed at all: the deploy is refused


def server_view(manifest: dict, service_rows: list[dict]) -> ServerView:
    rows = {r["id"]: r for r in service_rows}
    view = ServerView()
    for sid in sorted(set(manifest.get("local_services") or [])):
        row = rows.get(sid)
        if row is None:
            view.missing.append(sid)
        elif row["absent"]:
            view.absent.append(sid)
        else:
            view.services[sid] = {"address": row["address"], "key": bool(row["takes_key"])}
    return view


def folder_view(manifest: dict, folder_rows: list[dict]) -> tuple[dict[str, str], list[str]]:
    """The folders a package names, as one server lists them: ({name: path}, names it does not list)."""
    rows = {r["name"]: r["path"] for r in folder_rows}
    names = sorted(set(manifest.get("folders") or []))
    return {n: rows[n] for n in names if n in rows}, [n for n in names if n not in rows]


def local_view(manifest: dict, catalog: ServiceCatalog) -> ServerView:
    """The same for this machine: the owner's local catalog is the list."""
    view = ServerView()
    for sid in sorted(set(manifest.get("local_services") or [])):
        info = catalog.find_local(sid)
        if info is None:
            view.missing.append(sid)
        else:
            view.services[sid] = {"address": info.address, "key": info.key is not None}
    return view
