"""One resolver for provider keys: saved in Settings, then .env, then the process environment."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, Mapping

from dotenv import dotenv_values

from app.operator.agents.opencode_config import ProviderKeyError
from app.providers.catalog import Catalog
from app.tokens import _write_secret

KeyState = Literal["saved", "env", "none", "not_needed"]


class KeySource:
    def __init__(self, catalog: Catalog, keys_dir: Path, env_file: Path,
                 environ: Mapping[str, str] | None = None) -> None:
        self._catalog = catalog
        self._dir = Path(keys_dir)
        self._env_file = Path(env_file)
        self._environ = os.environ if environ is None else environ

    def __repr__(self) -> str:
        return "KeySource()"

    def _path(self, provider: str) -> Path:
        if provider not in self._catalog.providers:  # also keeps names from escaping keys_dir
            raise ValueError(f"{provider} is not in config/models.yaml")
        return self._dir / provider

    def _saved(self, provider: str) -> str | None:
        if provider not in self._catalog.providers:
            return None
        try:
            value = (self._dir / provider).read_text().strip()
        except OSError:
            return None
        return value or None

    def _from_env(self, provider: str) -> str | None:
        cfg = self._catalog.providers.get(provider)
        if cfg is None or not cfg.api_key_env:
            return None
        if self._env_file.is_file():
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
