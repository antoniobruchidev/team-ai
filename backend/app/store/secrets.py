import json
import os
import re
import tempfile
from collections.abc import Iterable
from pathlib import Path

SECRET_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


class SecretStore:
    """Write-only from the outside: values leave only through get_many, for node runs."""

    def __init__(self, path: Path):
        self.path = path

    def _read(self) -> dict[str, str]:
        if not self.path.is_file():
            return {}
        return json.loads(self.path.read_text())

    def _write(self, data: dict[str, str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")  # mkstemp makes it 600
        try:
            with os.fdopen(fd, "w") as f:
                f.write(json.dumps(data, indent=2, sort_keys=True))
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def names(self) -> set[str]:
        return set(self._read())

    def set(self, name: str, value: str) -> None:
        if not SECRET_NAME.match(name):
            raise ValueError(f"invalid secret name: {name!r}")
        data = self._read()
        data[name] = value
        self._write(data)

    def delete(self, name: str) -> None:
        data = self._read()
        if data.pop(name, None) is not None:
            self._write(data)

    def get_many(self, names: Iterable[str]) -> dict[str, str]:
        data = self._read()
        return {n: data[n] for n in names if n in data}


def mask(text: str, values: Iterable[str]) -> str:
    """Longest values first, so a value that contains another is hidden whole. Each line of a
    multi-line value is hidden too, since logs are masked one line at a time."""
    parts: set[str] = set()
    for value in values:
        parts.add(value)
        if "\n" in value or "\r" in value:
            parts.update(value.splitlines())
    for value in sorted(parts, key=len, reverse=True):
        if len(value) >= 4:
            text = text.replace(value, "***")
    return text
