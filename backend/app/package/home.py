"""A package's home on its server: the settings, the secrets and the data the archive never holds."""

from __future__ import annotations

import json
import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.packager.health import INTERVAL_MAX_S

from app.services.local import parse_server_address
from app.services.names import _slug
from app.store.destinations import DestinationStore
from app.store.secrets import SecretStore
from app.store.webhook_secrets import WebhookSecrets

TEAMAI_HEALTH = "TEAMAI_HEALTH"  # the secrets.json name of the secret health posts are signed with
HEARTBEAT_MIN_S = 30  # a beat more often than this is noise; TeamAI takes at most INTERVAL_MAX_S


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


class LocalServiceSetting(BaseModel):
    """A local service as this server reaches it; its key, when it has one, is secrets.json's
    local_key_name(id)."""

    model_config = ConfigDict(extra="forbid")

    address: str
    key: bool = False

    @field_validator("address")
    @classmethod
    def _address(cls, v: str) -> str:
        parse_server_address(v, home_network=True)
        return v


class PackageSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    listen: list[str] = ["127.0.0.1:7450"]
    max_runs: int = Field(2, ge=1)
    max_queued: int = Field(20, ge=1)
    heartbeat_s: int = Field(300, ge=HEARTBEAT_MIN_S, le=INTERVAL_MAX_S)
    teamai: TeamAILink | None = None  # where health goes; its secret is secrets.json TEAMAI_HEALTH
    agents: AgentSettings | None = None
    local_services: dict[str, LocalServiceSetting] = {}
    local_services_absent: list[str] = []  # ids a node may name that this server has no address for
    folders: dict[str, str] = {}  # a server folder's name: where it is on this server (an absolute path)

    @field_validator("local_services")
    @classmethod
    def _local_ids(cls, v: dict[str, LocalServiceSetting]) -> dict[str, LocalServiceSetting]:
        for service_id in v:
            _slug(service_id)
        return v

    @field_validator("local_services_absent")
    @classmethod
    def _absent_ids(cls, v: list[str]) -> list[str]:
        for service_id in v:
            _slug(service_id)
        return v


    @field_validator("folders")
    @classmethod
    def _folders(cls, v: dict[str, str]) -> dict[str, str]:
        for name, path in v.items():
            _slug(name)
            if not os.path.isabs(path):
                raise ValueError(f"folder {name}: {path} is not an absolute path")
        return v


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
        return PackageSettings.model_validate(_json_file(self.settings_path))

    def check_files(self) -> None:
        """Raises ValueError naming the first secrets file that is not what it should be: secrets.json and
        hook-secrets.json map names to strings, destinations.json maps names to objects (what each one
        holds is missing_setup's to say)."""
        for store, values in ((self.secrets, str), (self.hook_secrets, str), (self.destinations, dict)):
            if not store.path.is_file():
                continue
            data = _json_file(store.path)
            if not isinstance(data, dict) or not all(isinstance(v, values) for v in data.values()):
                kind = "strings" if values is str else "objects"
                raise ValueError(f"{store.path.name} is not a JSON object of names to {kind}")


def _json_file(path: Path):
    try:
        text = path.read_text()
    except OSError as exc:
        raise ValueError(f"{path.name} cannot be read: {exc.strerror}") from None
    except ValueError:  # not UTF-8
        raise ValueError(f"{path.name} is not valid JSON") from None
    try:
        return json.loads(text)
    except ValueError:
        raise ValueError(f"{path.name} is not valid JSON") from None
