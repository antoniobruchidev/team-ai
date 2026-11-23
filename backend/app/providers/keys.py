"""One resolver for provider keys: saved in Settings, then .env, then the process environment."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Literal, Mapping

from dotenv import dotenv_values

from app.operator.agents.opencode_config import ProviderKeyError
from app.providers.catalog import Catalog
from app.tokens import _write_secret

_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
KeyState = Literal["saved", "env", "none", "not_needed"]


class KeySource:
    def __init__(self, catalog: Catalog, keys_dir: Path, env_file: Path | None,
                 environ: Mapping[str, str] | None = None) -> None:
        self._catalog = catalog
        self._dir = Path(keys_dir)
        self._env_file = None if env_file is None else Path(env_file)  # None: no .env (a package)
        self._environ = os.environ if environ is None else environ

    def __repr__(self) -> str:
        return "KeySource()"

    def _path(self, provider: object) -> Path:
        """The one place a provider name becomes a path; it cannot leave keys_dir."""
        if not isinstance(provider, str) or not _NAME.fullmatch(provider) or provider not in self._catalog.providers:
            raise ValueError("not a provider name that can hold a saved key")
        path = self._dir / provider
        if path.resolve().parent != self._dir.resolve():
            raise ValueError("not a provider name that can hold a saved key")
        return path

    def _saved(self, provider: str) -> str | None:
        try:
            value = self._path(provider).read_text().strip()
        except (ValueError, OSError):
            return None
        return value or None

    def _from_env(self, provider: str) -> str | None:
        cfg = self._catalog.providers.get(provider)
        if cfg is None or not cfg.api_key_env:
            return None
        if self._env_file is not None and self._env_file.is_file():
            value = (dotenv_values(self._env_file).get(cfg.api_key_env) or "").strip()
            if value:
                return value
        return (self._environ.get(cfg.api_key_env) or "").strip() or None

    def key(self, provider: str) -> str | None:
        return self._saved(provider) or self._from_env(provider)

    def state(self, provider: str) -> KeyState:
        if self._saved(provider):
            return "saved"
        if self._from_env(provider):
            return "env"
        cfg = self._catalog.providers.get(provider)
        return "not_needed" if cfg is not None and cfg.local else "none"

    def set_key(self, provider: str, value: str) -> None:
        from app.providers import registry

        value = value.strip()
        if not value or any(c.isspace() for c in value):
            raise ValueError("a key is one line with no spaces")
        _write_secret(self._path(provider), value)
        registry.forget(provider)

    def remove_key(self, provider: str) -> None:
        from app.providers import registry

        self._path(provider).unlink(missing_ok=True)
        registry.forget(provider)

    def forget_file(self, provider: str) -> None:
        """Delete a saved key for a provider that has left the catalog; the same name check, minus the catalog."""
        from app.providers import registry

        if isinstance(provider, str) and _NAME.fullmatch(provider):
            path = self._dir / provider
            if path.resolve().parent == self._dir.resolve():
                path.unlink(missing_ok=True)
        registry.forget(provider)

    async def header(self, provider: str) -> tuple[str, str]:
        cfg = self._catalog.providers.get(provider)
        if cfg is None:
            raise ProviderKeyError(f"{provider} is not in config/models.yaml")
        value = self.key(provider)
        if not value:
            raise ProviderKeyError(f"add a key for {provider} in Settings → Models")
        if cfg.kind == "anthropic":
            return "x-api-key", value
        return "Authorization", f"Bearer {value}"
