"""Owns both services files: atomic writes, stale-save refusal, and the in-place swap of the live catalog."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from app.providers.catalog_store import CatalogEditError, DriftError, _atomic_write, _hash, _locked, drift_message
from app.services.catalog import ServiceCatalog, ServiceInfo, Source, _load

HEADER = "# Prices of paid services, in USD. Edited by Settings; comments are not kept.\n"
EMPTY = "services: {}\n"
_SOURCES: tuple[Source, Source] = ("shared", "local")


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

    def _read(self, source: Source, *, writing: bool) -> dict[str, dict[str, Any]]:
        """The file as raw {id: fields}. `writing` files must match the last-read hash and parse."""
        path = self.paths[source]
        try:
            data: bytes | None = path.read_bytes()
        except FileNotFoundError:
            data = None
        if writing and _hash(data) != self._hashes.get(source):
            raise DriftError(drift_message(path))
        if data is None:
            return {}
        try:
            _load(path)
            raw = yaml.safe_load(data.decode()) or {}
        except Exception:
            if writing:
                raise CatalogEditError(f"config/{path.name} does not parse: fix it by hand, then Reload") from None
            return {}
        return {str(k): dict(v or {}) for k, v in (raw.get("services") or {}).items()}

    def _open(self, *writing: Source) -> dict[Source, dict[str, dict[str, Any]]]:
        return {s: self._read(s, writing=s in writing) for s in _SOURCES}

    # ---- writing ----

    def _write(self, source: Source, raw: dict[str, dict[str, Any]]) -> None:
        text = HEADER + yaml.safe_dump({"services": raw}, sort_keys=False, allow_unicode=True) if raw else EMPTY
        _atomic_write(self.paths[source], text)
        self._hashes[source] = _hash(text.encode())

    def _commit(self, files: dict[Source, dict[str, dict[str, Any]]], *order: Source) -> None:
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
    def _entry(id: str, fields: dict[str, Any]) -> dict[str, Any]:
        if "id" in fields:
            raise CatalogEditError("id is not a field of the entry")
        try:
            info = ServiceInfo(id=id, **fields)
        except ValidationError as err:
            first = err.errors()[0]
            where = ".".join(str(p) for p in first["loc"])
            raise CatalogEditError(f"{where}: {first['msg']}" if where else first["msg"]) from None
        return info.model_dump(exclude={"id"}, exclude_none=True)

    @staticmethod
    def _find(files: dict[Source, dict[str, dict[str, Any]]], id: str) -> Source | None:
        for s in ("local", "shared"):  # local wins, as in the catalog
            if id in files[s]:
                return s
        return None

    # ---- mutations ----

    @_locked
    def put_service(self, id: str, fields: dict[str, Any], file: Source, create: bool = False) -> None:
        self._check_source(file)
        entry = self._entry(id, fields)
        files = self._open()
        src = self._find(files, id)
        if create and src is not None:
            raise CatalogEditError(f"{id} exists already")
        target = src or file
        files = self._open(target)
        files[target][id] = entry
        self._commit(files, target)

    @_locked
    def delete_service(self, id: str) -> ServiceInfo:
        src = self._find(self._open(), id)
        if src is None:
            raise CatalogEditError(f"no service {id!r}")
        files = self._open(src)
        gone = ServiceInfo(id=id, **files[src].pop(id))
        self._commit(files, src)
        return gone

    @_locked
    def move_service(self, id: str, to: Source) -> None:
        self._check_source(to)
        files = self._open(*_SOURCES)
        src = self._find(files, id)
        if src is None:
            raise CatalogEditError(f"no service {id!r}")
        if src == to:
            return
        files[to][id] = files[src].pop(id)
        self._commit(files, to, src)

    @_locked
    def add_if_missing(self, id: str, fields: dict[str, Any]) -> bool:
        entry = self._entry(id, fields)
        if self._find(self._open(), id) is not None:
            return False
        files = self._open("local")
        files["local"][id] = entry
        self._commit(files, "local")
        return True
