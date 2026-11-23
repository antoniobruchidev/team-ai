"""The deployer's own settings file and the per-deployment webhook secrets."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from app.store.webhook_secrets import WebhookSecrets


class DeployerSettings:
    """Whether TeamAI listens for the packages' posts on the tailnet, and on which port."""

    def __init__(self, path: Path):
        self.path = path

    def _read(self) -> dict:
        if not self.path.is_file():
            return {}
        return json.loads(self.path.read_text())

    def listener(self) -> dict:
        data = self._read().get("listener") or {}
        return {"enabled": bool(data.get("enabled", False)), "port": data.get("port")}

    def set_listener(self, enabled: bool, port: int | None) -> None:
        data = self._read()
        data["listener"] = {"enabled": bool(enabled), "port": port}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")  # mkstemp makes it 600
        try:
            with os.fdopen(fd, "w") as f:
                f.write(json.dumps(data, indent=2, sort_keys=True))
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


class DeploySecrets(WebhookSecrets):
    """One webhook secret per deployed package, keyed "<server>/<slug>"."""
