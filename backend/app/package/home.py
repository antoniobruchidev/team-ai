"""A package's home on its server: the settings, the secrets and the data the archive never holds."""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from app.store.destinations import DestinationStore
from app.store.secrets import SecretStore
from app.store.webhook_secrets import WebhookSecrets

TEAMAI_HEALTH = "TEAMAI_HEALTH"  # the secrets.json name of the secret health posts are signed with


class TeamAILink(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    instance: str


class AgentSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: str
    model: str
    max_tokens: int = 8000
    max_rounds: int = 20


class PackageSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    listen: list[str] = ["127.0.0.1:7450"]
    max_runs: int = 2
    max_queued: int = 20
    heartbeat_s: int = 300
    teamai: TeamAILink | None = None  # where health goes; its secret is secrets.json TEAMAI_HEALTH
    agents: AgentSettings | None = None


class PackageHome:
    """`settings.json`; `secrets/` (secrets.json, hook-secrets.json, destinations.json, provider-keys/);
    `data/` (runs.sqlite, storage/, library-envs/)."""

    def __init__(self, home: Path) -> None:
        self.root = Path(home).resolve()
        self.settings_path = self.root / "settings.json"
        self.secrets_dir = self.root / "secrets"
        self.data_dir = self.root / "data"
        self.provider_keys = self.secrets_dir / "provider-keys"
        self.secrets = SecretStore(self.secrets_dir / "secrets.json")
        self.hook_secrets = WebhookSecrets(self.secrets_dir / "hook-secrets.json")
        self.destinations = DestinationStore(self.secrets_dir / "destinations.json")

    @property
    def runs_db(self) -> Path:
        return self.data_dir / "runs.sqlite"

    @property
    def library_envs(self) -> Path:
        return self.data_dir / "library-envs"

    def make(self) -> None:
        """The folders, the secrets one readable by this user alone."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        for folder in (self.secrets_dir, self.provider_keys):
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(folder, 0o700)  # mkdir leaves an existing folder's mode alone

    def settings(self) -> PackageSettings:
        """settings.json, or the defaults when there is none. Raises ValueError when it does not parse."""
        if not self.settings_path.is_file():
            return PackageSettings()
        return PackageSettings.model_validate_json(self.settings_path.read_text())
