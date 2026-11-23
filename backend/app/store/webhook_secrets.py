import json
import secrets
from collections.abc import Iterable
from pathlib import Path

from app.store.private_file import write_private_json


class WebhookSecrets:
    """One signing secret per webhook name, in a file only the owner can read.

    Rotation grace: a deployed package posting to a webhook holds the secret it was last pushed.
    `rotate` records, per webhook, each such deployment with the secret it holds (in a second file
    beside this one); those secrets stay accepted until `pushed` says the deployment got the current
    one, or it is removed."""

    def __init__(self, path: Path):
        self.path = path
        self.grace_path = path.with_name(path.stem + ".grace.json")

    def _read(self) -> dict[str, str]:
        if not self.path.is_file():
            return {}
        return json.loads(self.path.read_text())

    def _write(self, data: dict[str, str]) -> None:
        write_private_json(self.path, data)

    def _grace(self) -> dict[str, dict[str, str]]:
        """webhook name -> {deployment "<server>/<slug>": the older secret it holds}"""
        try:
            data = json.loads(self.grace_path.read_text())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write_grace(self, data: dict) -> None:
        data = {name: held for name, held in data.items() if held}
        if data or self.grace_path.exists():
            write_private_json(self.grace_path, data)

    def get(self, name: str) -> str | None:
        return self._read().get(name)

    def set(self, name: str, value: str) -> None:
        data = self._read()
        data[name] = value
        self._write(data)

    def delete(self, name: str) -> None:
        data = self._read()
        if data.pop(name, None) is not None:
            self._write(data)
        grace = self._grace()
        if grace.pop(name, None) is not None:
            self._write_grace(grace)

    def rotate(self, name: str, held_by: Iterable[str]) -> str:
        """A new secret for `name`. Each deployment in `held_by` (those posting to this webhook)
        keeps the secret it holds valid: the one before this rotation, or an older one it was never
        pushed past."""
        old = self.get(name)
        new = secrets.token_urlsafe(32)
        grace = self._grace()
        held = dict(grace.get(name) or {})
        if old:
            for who in held_by:
                held.setdefault(who, old)
        grace[name] = held
        self._write_grace(grace)  # first: a crash before the next write leaves the old secret valid anyway
        self.set(name, new)
        return new

    def accepted(self, name: str) -> list[str]:
        """The current secret, then the older ones a deployment still holds; none without a current one."""
        current = self.get(name)
        if not current:
            return []
        out = [current]
        for secret in (self._grace().get(name) or {}).values():
            if secret and secret not in out:
                out.append(secret)
        return out

    def pushed(self, holder: str) -> None:
        """`holder` was pushed every destination's current secret, or removed: it holds no older one."""
        grace = self._grace()
        changed = False
        for held in grace.values():
            if held.pop(holder, None) is not None:
                changed = True
        if changed:
            self._write_grace(grace)
