"""Where the Operator key proxy gets the real provider key. The key is returned only by header()."""

from pathlib import Path
from typing import Protocol

from dotenv import dotenv_values

from app.operator.agents.opencode_config import ProviderKeyError
from app.providers.catalog import Catalog


class CredentialSource(Protocol):
    async def header(self, provider: str) -> tuple[str, str]:
        """The header name and value that authenticate a request to `provider`."""
        ...


class EnvKeySource:
    def __init__(self, catalog: Catalog, env_file: Path):
        self._catalog = catalog
        self._env_file = env_file

    async def header(self, provider: str) -> tuple[str, str]:
        cfg = self._catalog.providers.get(provider)
        if cfg is None:
            raise ProviderKeyError(f"{provider} is not in config/models.yaml")
        if not cfg.api_key_env:
            raise ProviderKeyError(f"{provider} has no api_key_env in config/models.yaml")
        env = dotenv_values(self._env_file) if self._env_file.is_file() else {}
        value = (env.get(cfg.api_key_env) or "").strip()
        if not value:
            raise ProviderKeyError(f"set {cfg.api_key_env} in .env")
        if cfg.kind == "anthropic":
            return "x-api-key", value
        return "Authorization", f"Bearer {value}"
