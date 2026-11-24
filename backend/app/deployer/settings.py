"""The deployer's own settings file and the per-deployment webhook secrets."""

from __future__ import annotations

import json
from pathlib import Path

from app.store.private_file import write_private_json
from app.store.webhook_secrets import WebhookSecrets


class DeployerSettings:
    """Whether TeamAI listens for the packages' posts on the tailnet, and on which port."""

    def __init__(self, path: Path):
        self.path = path

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):  # missing or corrupt: read at startup, so it must not raise
            return {}
        return data if isinstance(data, dict) else {}

    def listener(self) -> dict:
        data = self._read().get("listener") or {}
        return {"enabled": bool(data.get("enabled", False)), "port": data.get("port")}

    def set_listener(self, enabled: bool, port: int | None) -> None:
        data = self._read()
        data["listener"] = {"enabled": bool(enabled), "port": port}
        write_private_json(self.path, data)


class DeploySecrets(WebhookSecrets):
    """One webhook secret per deployed package, keyed "<server>/<slug>"."""
