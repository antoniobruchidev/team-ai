"""Owns both model files: atomic writes, stale-save refusal, and the in-place swap of the live catalog."""

from __future__ import annotations

import hashlib
import math
import os
import re
import stat
import tempfile
import threading
from functools import wraps
from pathlib import Path
from typing import Any

import yaml

from app.providers.catalog import Catalog, Source, _load, _strip_prefix
from app.providers.hosts import is_local_url

HEADER = "# Prices are USD per 1M tokens. Edited by Settings → Models; comments are not kept.\n"
EMPTY = "providers: {}\nmodels: []\n"
PRICE_KEYS = ("input_per_m", "output_per_m", "cache_write_per_m", "cache_read_per_m")
MEDIA_KEYS = ("per_image", "per_input_image", "per_second")
_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")


class DriftError(Exception):
    pass


class CatalogEditError(ValueError):
    pass


def _hash(data: bytes | None) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()


def _locked(fn):
    @wraps(fn)
    def run(self, *args, **kwargs):
        with self._lock:
            return fn(self, *args, **kwargs)

    return run


def drift_message(path: Path) -> str:
    return f"config/{path.name} changed on disk; reload Settings"


def _atomic_write(path: Path, text: str) -> None:
    """Write `text` to `path` through a temp file in the same directory, keeping the file's mode."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o644 & ~umask
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        os.chmod(tmp, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


class CatalogStore:
    def __init__(self, shared: Path, local: Path) -> None:
        self.paths: dict[Source, Path] = {"shared": Path(shared), "local": Path(local)}
        self._hashes: dict[Source, str | None] = {}
        self._lock = threading.Lock()
        self.catalog = Catalog(self.paths["shared"], self.paths["local"])
        self._snapshot()

    def _snapshot(self) -> None:
        self._hashes = {s: self._digest(s) for s in self.paths}

    def _digest(self, source: Source) -> str | None:
        try:
            return _hash(self.paths[source].read_bytes())
        except FileNotFoundError:
            return None

    @_locked
    def reload(self) -> None:
        self._snapshot()
        self.catalog.replace_with(Catalog(self.paths["shared"], self.paths["local"]))

    # ---- reading ----

    def _name(self, source: Source) -> str:
        return f"config/{self.paths[source].name}"

    def _read(self, source: Source, *, writing: bool) -> dict[str, Any]:
        """The file as raw {providers, models}. `writing` files must match the last-read hash and parse."""
        path = self.paths[source]
        try:
            data: bytes | None = path.read_bytes()
        except FileNotFoundError:
            data = None
        if writing and _hash(data) != self._hashes.get(source):
            raise DriftError(drift_message(path))
        if data is None:
            return {"providers": {}, "models": []}
        try:
            _load(path)
            raw = yaml.safe_load(data.decode()) or {}
        except Exception:
            if writing:
                raise CatalogEditError(f"{self._name(source)} does not parse: fix it by hand, then Reload") from None
            return {"providers": {}, "models": []}
        return {"providers": dict(raw.get("providers") or {}), "models": list(raw.get("models") or [])}

    def _open(self, *writing: Source) -> dict[Source, dict[str, Any]]:
        return {s: self._read(s, writing=s in writing) for s in ("shared", "local")}

    # ---- writing ----

    def _write(self, source: Source, raw: dict[str, Any]) -> None:
        path = self.paths[source]
        if not raw["providers"] and not raw["models"]:
            text = EMPTY
        else:
            text = HEADER + yaml.safe_dump(
                {"providers": raw["providers"], "models": raw["models"]}, sort_keys=False, allow_unicode=True
            )
        _atomic_write(path, text)
        self._hashes[source] = _hash(text.encode())

    def _commit(self, files: dict[Source, dict[str, Any]], *order: Source) -> None:
        """Write the files in `order` (a move lists the destination first, so a failure in between
        leaves a duplicate, never a loss), then swap the catalog; it is rebuilt from disk even on failure."""
        try:
            for s in order:
                self._write(s, files[s])
        finally:
            self.catalog.replace_with(Catalog(self.paths["shared"], self.paths["local"]))

    # ---- validation ----

    @staticmethod
    def _check_name(name: str) -> None:
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise CatalogEditError(f"name {name!r} must match [a-z0-9][a-z0-9_-]*")

    @staticmethod
    def _check_source(file: str) -> None:
        if file not in ("shared", "local"):
            raise CatalogEditError(f"file must be shared or local, not {file!r}")

    @staticmethod
    def _find_provider(files: dict[Source, dict[str, Any]], name: str) -> Source | None:
        for s in ("local", "shared"):  # local wins, as in Catalog
            if name in files[s]["providers"]:
                return s
        return None

    @staticmethod
    def _index(raw: dict[str, Any], provider: str, model_id: str) -> int | None:
        for i, m in enumerate(raw["models"]):
            if m.get("provider") == provider and _strip_prefix(provider, str(m.get("id"))) == model_id:
                return i
        return None

    # ---- mutations ----

    @_locked
    def put_provider(self, name: str, kind: str, base_url: str | None, file: Source, create: bool = False) -> None:
        self._check_source(file)
        self._check_name(name)
        if kind == "fake":
            raise CatalogEditError("the fake kind cannot be saved")
        if kind not in ("openai_compat", "anthropic"):
            raise CatalogEditError(f"kind {kind!r} must be openai_compat or anthropic")
        if base_url is None:
            if kind != "anthropic":
                raise CatalogEditError("base_url is required for openai_compat")
        elif not base_url.startswith(("http://", "https://")):
            raise CatalogEditError("base_url must start with http:// or https://")
        files = self._open(file)
        if create and self._find_provider(files, name) is not None:
            raise CatalogEditError(f"a provider named {name} already exists")
        entry: dict[str, Any] = {"kind": kind}
        if base_url is not None:
            entry["base_url"] = base_url
        old = files[file]["providers"].get(name) or {}
        if old.get("api_key_env"):
            entry["api_key_env"] = old["api_key_env"]
        files[file]["providers"][name] = entry
        self._commit(files, file)

    @_locked
    def delete_provider(self, name: str) -> int:
        files = self._open()
        src = self._find_provider(files, name)
        if src is None:
            raise CatalogEditError(f"no provider {name!r}")
        files = self._open(src)
        raw = files[src]
        del raw["providers"][name]
        kept = [m for m in raw["models"] if m.get("provider") != name]
        removed = len(raw["models"]) - len(kept)
        raw["models"] = kept
        self._commit(files, src)
        return removed

    @staticmethod
    def _price_entry(provider: str, model_id: str, prices: dict[str, float | None], old: dict[str, Any],
                     free: bool | None = None) -> dict[str, Any]:
        """`free` None keeps the model's flag: a free model then stays exactly as the server set it."""
        entry = dict(old)
        entry["id"] = model_id
        entry["provider"] = provider
        if free is None:
            if old.get("free"):
                return entry
            free = False
        for key in PRICE_KEYS + MEDIA_KEYS + ("free",):
            entry.pop(key, None)
        if free:
            # The server sets a free model's prices, whatever the body carried: no token price, and
            # each media price it already had at 0, so an image or video model stays one.
            for key in MEDIA_KEYS:
                if old.get(key) is None:
                    continue
                value = old[key]
                entry[key] = {str(r): 0.0 for r in value} if isinstance(value, dict) else 0.0
            entry["free"] = True
            return entry

        def number(key: str, value: Any) -> float:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                raise CatalogEditError(f"{key} must be a number of 0 or more")
            return float(value)

        for key, value in prices.items():
            if key not in PRICE_KEYS + MEDIA_KEYS:
                raise CatalogEditError(f"unknown price {key!r}")
            if value is None:
                continue
            if key == "per_second" and isinstance(value, dict):
                entry[key] = {str(r): number(f"per_second[{r}]", v) for r, v in value.items()}
            else:
                entry[key] = number(key, value)
        return entry

    @_locked
    def put_model(self, provider: str, id: str, prices: dict[str, float | None], file: Source, create: bool = False,
                  free: bool | None = None) -> None:
        self._check_source(file)
        model_id = _strip_prefix(provider, id)
        if not model_id.strip():
            raise CatalogEditError("model id is empty")
        files = self._open(file)
        src = self._find_provider(files, provider)
        if src is None:
            raise CatalogEditError(f"no provider {provider!r}")
        if free and is_local_url(files[src]["providers"][provider].get("base_url")):
            raise CatalogEditError("a local model is already free")
        if create and any(self._index(files[s], provider, model_id) is not None for s in ("shared", "local")):
            raise CatalogEditError(f"a model {provider}/{model_id} already exists")
        raw = files[file]
        i = self._index(raw, provider, model_id)
        entry = self._price_entry(provider, model_id, prices, raw["models"][i] if i is not None else {}, free)
        if i is None:
            raw["models"].append(entry)
        else:
            raw["models"][i] = entry
        self._commit(files, file)

    @_locked
    def delete_model(self, provider: str, id: str) -> None:
        model_id = _strip_prefix(provider, id)
        files = self._open()
        src = next((s for s in ("local", "shared") if self._index(files[s], provider, model_id) is not None), None)
        if src is None:
            raise CatalogEditError(f"no model {provider}/{model_id}")
        files = self._open(src)
        del files[src]["models"][self._index(files[src], provider, model_id)]
        self._commit(files, src)

    @_locked
    def move_provider(self, name: str, to: Source) -> None:
        self._check_source(to)
        files = self._open("shared", "local")
        src = self._find_provider(files, name)
        if src is None:
            raise CatalogEditError(f"no provider {name!r}")
        if src == to:
            return
        if name in files[to]["providers"]:
            raise CatalogEditError(f"{name!r} already exists in the {to} file")
        files[to]["providers"][name] = files[src]["providers"].pop(name)
        if to == "local":  # a local provider takes its models along; moving to shared leaves them
            moving = [m for m in files[src]["models"] if m.get("provider") == name]
            files[src]["models"] = [m for m in files[src]["models"] if m.get("provider") != name]
            files[to]["models"].extend(moving)
        self._commit(files, to, src)

    @_locked
    def move_model(self, provider: str, id: str, to: Source) -> None:
        self._check_source(to)
        model_id = _strip_prefix(provider, id)
        files = self._open("shared", "local")
        src = next((s for s in ("local", "shared") if self._index(files[s], provider, model_id) is not None), None)
        if src is None:
            raise CatalogEditError(f"no model {provider}/{model_id}")
        if src == to:
            return
        entry = files[src]["models"].pop(self._index(files[src], provider, model_id))
        entry = dict(entry, id=model_id)
        j = self._index(files[to], provider, model_id)
        if j is None:
            files[to]["models"].append(entry)
        else:
            files[to]["models"][j] = entry
        self._commit(files, to, src)
