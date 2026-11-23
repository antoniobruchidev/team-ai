import json
import os
import tempfile
from pathlib import Path


class DestinationStore:
    """Owner-set places a Webhook post sends to: a URL and a secret per name, in a file only the owner can read."""

    def __init__(self, path: Path):
        self.path = path

    def _read(self) -> dict[str, dict]:
        if not self.path.is_file():
            return {}
        return json.loads(self.path.read_text())

    def _write(self, data: dict[str, dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")  # mkstemp makes it 600
        try:
            with os.fdopen(fd, "w") as f:
                f.write(json.dumps(data, indent=2, sort_keys=True))
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def get(self, name: str) -> dict | None:
        return self._read().get(name)

    def put(self, name: str, url: str, secret: str | None) -> None:
        """No secret keeps the old one; a new name needs one. No await inside, so it is atomic on the event loop."""
        data = self._read()
        if secret is None:
            if name not in data:
                raise ValueError("a new destination needs its secret")
            secret = data[name]["secret"]
        data[name] = {"url": url, "secret": secret}
        self._write(data)

    def delete(self, name: str) -> None:
        data = self._read()
        if data.pop(name, None) is not None:
            self._write(data)

    def list(self) -> list[dict]:
        return [{"name": n, "url": d["url"]} for n, d in sorted(self._read().items())]
