from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

from pydantic import BaseModel, ValidationError, field_validator

from app.engine.graph import slugify

UNSORTED = "unsorted"


class RegistryError(Exception):
    pass


class Entry(BaseModel):
    family: str
    variant: str

    @field_validator("family", "variant")
    @classmethod
    def _slug(cls, value: str) -> str:
        if not value or value != slugify(value):
            raise ValueError(f"{value!r} is not a slug")
        return value

    @field_validator("family")
    @classmethod
    def _not_unsorted(cls, value: str) -> str:
        if value == UNSORTED:
            raise ValueError(f"{UNSORTED!r} is not a family")
        return value


def display_name(entry: Entry | None, version: int, *, name: str | None = None) -> str:
    if entry is None:
        return f"{UNSORTED}[{name}][v{version}]"
    return f"{entry.family}[{entry.variant}][v{version}]"


class RegistryIndex:
    """Side index from library names to a registry family and variant, kept in one JSON file:
    `{"families": {family: description}, "entries": {name: {"family", "variant"}}}`."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def _load(self) -> tuple[dict[str, str], dict[str, Entry]]:
        """Raises RegistryError when the file exists but cannot be read; a missing file is empty."""
        try:
            raw = json.loads(self.path.read_text())
            families = {str(k): str(v) for k, v in raw["families"].items()}
            entries = {str(k): Entry.model_validate(v) for k, v in raw["entries"].items()}
        except FileNotFoundError:
            return {}, {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError, ValidationError) as e:
            raise RegistryError(f"{self.path.name} cannot be read: {e}") from e
        return families, entries

    def _read_or_empty(self) -> tuple[dict[str, str], dict[str, Entry]]:
        try:
            return self._load()
        except RegistryError:
            return {}, {}

    def entry(self, name: str) -> Entry | None:
        return self._read_or_empty()[1].get(name)

    def name_for(self, family: str, variant: str) -> str | None:
        for name, e in self._read_or_empty()[1].items():
            if e.family == family and e.variant == variant:
                return name
        return None

    def families(self) -> dict[str, str]:
        return self._read_or_empty()[0]

    def entries(self) -> dict[str, Entry]:
        return self._read_or_empty()[1]

    @staticmethod
    def _check(
        stored_families: dict[str, str], stored: dict[str, Entry], assign: dict[str, Entry],
        families: dict[str, str],
    ) -> dict[str, Entry]:
        """Returns the entries that are new or changed; raises RegistryError on any conflict."""
        for family, description in families.items():
            if not description.strip():
                raise RegistryError(f"family {family} needs a description")
        taken = {(e.family, e.variant): n for n, e in stored.items()}
        fresh: dict[str, Entry] = {}
        for name, e in assign.items():
            have = stored.get(name)
            if have is not None and have != e:
                raise RegistryError(f"{name} is already {have.family}[{have.variant}], not {e.family}[{e.variant}]")
            if have is not None:
                continue
            owner = taken.get((e.family, e.variant))
            if owner is not None and owner != name:
                raise RegistryError(f"{e.family}[{e.variant}] is already {owner}")
            taken[(e.family, e.variant)] = name
            if e.family not in stored_families and e.family not in families:
                raise RegistryError(f"family {e.family} needs a description")
            fresh[name] = e
        return fresh

    def check(self, assign: dict[str, Entry], families: dict[str, str]) -> None:
        stored_families, stored = self._load()
        self._check(stored_families, stored, assign, families)

    def apply(self, assign: dict[str, Entry], families: dict[str, str]) -> None:
        with self._lock:
            stored_families, stored = self._load()
            fresh = self._check(stored_families, stored, assign, families)
            merged_families = {**stored_families, **families}
            if not fresh and merged_families == stored_families:
                return
            document = {
                "families": merged_families,
                "entries": {n: e.model_dump() for n, e in {**stored, **fresh}.items()},
            }
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
            try:
                with os.fdopen(fd, "w") as f:
                    f.write(json.dumps(document, indent=2, sort_keys=True))
                os.replace(tmp, self.path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
