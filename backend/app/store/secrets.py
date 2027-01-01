import json
import os
import re
import tempfile
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import quote, quote_plus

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


def _spellings(value: str) -> set[str]:
    """A value as a traceback, a JSON text or a URL writes it."""
    found = {value, quote(value, safe=""), quote(value), quote_plus(value)}
    for text in (value, *_twice(value)):  # also JSON in JSON
        found |= {repr(text)[1:-1], ascii(text)[1:-1], *_twice(text)}
    return found


def _twice(text: str) -> tuple[str, str]:
    return json.dumps(text)[1:-1], json.dumps(text, ensure_ascii=False)[1:-1]


def mask(text: str, values: Iterable[str]) -> str:
    """Longest values first, so a value that contains another is hidden whole. Each line of a
    multi-line value is hidden too, since logs are masked one line at a time. So is every usual way to write a value
    with quotes, backslashes or other letters: as Python shows it, in JSON, in a URL."""
    parts: set[str] = set()
    for value in values:
        for part in (value, *(value.splitlines() if "\n" in value or "\r" in value else ())):
            if len(part) >= 4:
                parts |= _spellings(part)
    for part in sorted(parts, key=len, reverse=True):
        text = text.replace(part, "***")
    return text
