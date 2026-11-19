"""Owns both services files: atomic writes, stale-save refusal, and the in-place swap of the live catalog."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from app.providers.catalog_store import CatalogEditError, DriftError, _atomic_write, _hash, _locked, drift_message
from app.services.catalog import ProviderInfo, ServiceCatalog, ServiceInfo, Source, _load, provider_problem
from app.services.local import LocalServiceInfo

HEADER = "# Prices of paid services, in USD, and (local file only) local services. Edited by Settings; comments are not kept.\n"
EMPTY = "services: {}\n"
_SOURCES: tuple[Source, Source] = ("shared", "local")
_SECTIONS = ("providers", "services", "local_services")

Raw = dict[str, dict[str, dict[str, Any]]]  # {"providers": ..., "services": ..., "local_services": {id: fields}}


class ServiceStore:
    def __init__(self, shared: Path, local: Path, catalog: ServiceCatalog) -> None:
        self.paths: dict[Source, Path] = {"shared": Path(shared), "local": Path(local)}
        self.catalog = catalog
        self._hashes: dict[Source, str | None] = {}
        self._lock = threading.Lock()
        self._snapshot()

    def _snapshot(self) -> None:
        self._hashes = {s: self._digest(s) for s in self.paths}

    def _digest(self, source: Source) -> str | None:
        try:
            return _hash(self.paths[source].read_bytes())
        except FileNotFoundError:
            return None

    def _rebuild(self) -> ServiceCatalog:
        return ServiceCatalog(self.paths["shared"], self.paths["local"])

    @_locked
    def reload(self) -> None:
        self._snapshot()
        self.catalog.replace_with(self._rebuild())

    # ---- reading ----

    def _read(self, source: Source, *, writing: bool) -> Raw:
        """The file as raw sections of {id: fields}. `writing` files must match the last-read hash and parse."""
        path = self.paths[source]
        empty: Raw = {name: {} for name in _SECTIONS}
        try:
            data: bytes | None = path.read_bytes()
        except FileNotFoundError:
            data = None
        if writing and _hash(data) != self._hashes.get(source):
            raise DriftError(drift_message(path))
        if data is None:
            return empty
        try:
            _load(path)
            raw = yaml.safe_load(data.decode()) or {}
        except Exception:
            if writing:
                raise CatalogEditError(f"config/{path.name} does not parse: fix it by hand, then Reload") from None
            return empty
        return {name: {str(k): dict(v or {}) for k, v in (raw.get(name) or {}).items()} for name in _SECTIONS}

    def _open(self, *writing: Source) -> dict[Source, Raw]:
        return {s: self._read(s, writing=s in writing) for s in _SOURCES}

    # ---- writing ----

    def _write(self, source: Source, raw: Raw) -> None:
        if not any(raw.values()):
            text = EMPTY
        else:
            doc = {name: raw[name] for name in _SECTIONS if raw[name]}
            text = HEADER + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)
        _atomic_write(self.paths[source], text)
        self._hashes[source] = _hash(text.encode())

    def _commit(self, files: dict[Source, Raw], *order: Source) -> None:
        """Write the files in `order` (a move lists the destination first, so a failure in between
        leaves a duplicate, never a loss), then swap the catalog; it is rebuilt from disk even on failure."""
        try:
            for s in order:
                self._write(s, files[s])
        finally:
            self.catalog.replace_with(self._rebuild())

    # ---- validation ----

    @staticmethod
    def _check_source(file: str) -> None:
        if file not in _SOURCES:
            raise CatalogEditError(f"file must be shared or local, not {file!r}")

    @staticmethod
    def _entry(model: type[ServiceInfo] | type[ProviderInfo] | type[LocalServiceInfo], id: str, fields: dict[str, Any]) -> dict[str, Any]:
        if "id" in fields:
            raise CatalogEditError("id is not a field of the entry")
        try:
            info = model(id=id, **fields)
        except ValidationError as err:
            first = err.errors()[0]
            where = ".".join(str(p) for p in first["loc"])
            raise CatalogEditError(f"{where}: {first['msg']}" if where else first["msg"]) from None
        return info.model_dump(exclude={"id"}, exclude_none=True)

    @staticmethod
    def _find(files: dict[Source, Raw], section: str, id: str) -> Source | None:
        for s in ("local", "shared"):  # local wins, as in the catalog
            if id in files[s][section]:
                return s
        return None

    @staticmethod
    def _merged(files: dict[Source, Raw], section: str) -> dict[str, dict[str, Any]]:
        """One section over both files, local shadowing shared, as the catalog reads it."""
        return {**files["shared"][section], **files["local"][section]}

    @classmethod
    def _check_refs(cls, files: dict[Source, Raw], service_ids: list[str]) -> None:
        """Refuse the edit if any of these services would not stand under the provider it names."""
        providers = cls._merged(files, "providers")
        services = cls._merged(files, "services")
        for sid in service_ids:
            service = ServiceInfo(id=sid, **services[sid])
            raw = providers.get(service.provider or "")
            problem = provider_problem(service, None if raw is None else ProviderInfo(id=service.provider, **raw))
            if problem is not None:
                raise CatalogEditError(f"{sid}: {problem}")

    # ---- services ----

    @_locked
    def put_service(self, id: str, fields: dict[str, Any], file: Source, create: bool = False) -> None:
        self._check_source(file)
        entry = self._entry(ServiceInfo, id, fields)
        files = self._open()
        if id in files["local"]["local_services"]:
            raise CatalogEditError(f"{id} is a local service already")
        src = self._find(files, "services", id)
        if create and src is not None:
            raise CatalogEditError(f"{id} exists already")
        target = src or file
        files = self._open(target)
        files[target]["services"][id] = entry
        self._check_refs(files, [id])
        self._commit(files, target)

    @_locked
    def delete_service(self, id: str) -> ServiceInfo:
        src = self._find(self._open(), "services", id)
        if src is None:
            raise CatalogEditError(f"no service {id!r}")
        files = self._open(src)
        gone = ServiceInfo(id=id, **files[src]["services"].pop(id))
        self._commit(files, src)
        return gone

    @_locked
    def move_service(self, id: str, to: Source) -> None:
        self._move("services", id, to)

    @_locked
    def add_if_missing(self, id: str, fields: dict[str, Any]) -> bool:
        entry = self._entry(ServiceInfo, id, fields)
        files = self._open()
        if id in files["local"]["local_services"]:
            raise CatalogEditError(f"{id} is a local service already")
        if self._find(files, "services", id) is not None:
            return False
        files = self._open("local")
        files["local"]["services"][id] = entry
        self._check_refs(files, [id])
        self._commit(files, "local")
        return True

    # ---- local services (always the local file) ----

    @_locked
    def put_local_service(self, id: str, fields: dict[str, Any], create: bool = False) -> None:
        entry = self._entry(LocalServiceInfo, id, fields)
        if self._find(self._open(), "services", id) is not None:
            raise CatalogEditError(f"{id} is a paid service already")
        files = self._open("local")
        if create and id in files["local"]["local_services"]:
            raise CatalogEditError(f"{id} exists already")
        files["local"]["local_services"][id] = entry
        self._commit(files, "local")

    @_locked
    def delete_local_service(self, id: str) -> LocalServiceInfo:
        files = self._open("local")
        if id not in files["local"]["local_services"]:
            raise CatalogEditError(f"no local service {id!r}")
        gone = LocalServiceInfo(id=id, **files["local"]["local_services"].pop(id))
        self._commit(files, "local")
        return gone

    # ---- providers ----

    @staticmethod
    def _users(files: dict[Source, Raw], provider: str) -> list[str]:
        """The services, in either file, that name the provider."""
        found = [sid for s in _SOURCES for sid, raw in files[s]["services"].items() if raw.get("provider") == provider]
        return sorted(set(found))

    @_locked
    def put_provider(self, id: str, fields: dict[str, Any], file: Source, create: bool = False) -> None:
        self._check_source(file)
        entry = self._entry(ProviderInfo, id, fields)
        files = self._open()
        src = self._find(files, "providers", id)
        if create and src is not None:
            raise CatalogEditError(f"{id} exists already")
        target = src or file
        files = self._open(target)
        files[target]["providers"][id] = entry
        named = [sid for sid, raw in self._merged(files, "services").items() if raw.get("provider") == id]
        self._check_refs(files, named)
        self._commit(files, target)

    @_locked
    def add_provider_if_missing(self, id: str, fields: dict[str, Any]) -> bool:
        entry = self._entry(ProviderInfo, id, fields)
        if self._find(self._open(), "providers", id) is not None:
            return False
        files = self._open("local")
        files["local"]["providers"][id] = entry
        self._commit(files, "local")
        return True

    @_locked
    def delete_provider(self, id: str) -> ProviderInfo:
        files = self._open()
        src = self._find(files, "providers", id)
        if src is None:
            raise CatalogEditError(f"no provider {id!r}")
        users = self._users(files, id)
        if users:
            raise CatalogEditError(f"{id} still has services: {', '.join(users)}")
        files = self._open(src)
        gone = ProviderInfo(id=id, **files[src]["providers"].pop(id))
        self._commit(files, src)
        return gone

    @_locked
    def move_provider(self, id: str, to: Source) -> None:
        self._move("providers", id, to)

    def _move(self, section: str, id: str, to: Source) -> None:
        self._check_source(to)
        files = self._open(*_SOURCES)
        src = self._find(files, section, id)
        if src is None:
            raise CatalogEditError(f"no {section[:-1]} {id!r}")
        if src == to:
            return
        files[to][section][id] = files[src][section].pop(id)
        self._commit(files, to, src)
