from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path

from pydantic import BaseModel, ValidationError, field_validator

from app.engine.graph import slugify

log = logging.getLogger(__name__)

UNSORTED = "unsorted"
SLUG_MAX = 64


class RegistryError(Exception):
    pass


def slug_part(value: str) -> str:
    """A family or variant: a slug of at most SLUG_MAX characters."""
    if not value or value != slugify(value):
        raise ValueError(f"{value!r} is not a slug")
    if len(value) > SLUG_MAX:
        raise ValueError(f"{value[:SLUG_MAX]}… is longer than {SLUG_MAX} characters")
    return value


def family_name(value: str) -> str:
    """A family a node can be sorted into: a slug, and not `unsorted`."""
    slug_part(value)
    if value == UNSORTED:
        raise ValueError(f"{UNSORTED!r} is not a family")
    return value


class Entry(BaseModel):
    family: str
    variant: str

    @field_validator("family")
    @classmethod
    def _family(cls, value: str) -> str:
        return family_name(value)

    @field_validator("variant")
    @classmethod
    def _variant(cls, value: str) -> str:
        return slug_part(value)


def display_name(entry: Entry | None, version: int, *, name: str | None = None) -> str:
    if entry is None:
        return f"{UNSORTED}[{name}][v{version}]"
    return f"{entry.family}[{entry.variant}][v{version}]"


def with_profile(registry_name: str, profile: str | None) -> str:
    """The registry name with a box agent's profile as its fourth tag; a box with no agent has none."""
    return registry_name if profile is None else f"{registry_name}[{profile}]"


class RegistryIndex:
    """Side index from library names to a registry family and variant, kept in one JSON file:
    `{"families": {family: description}, "entries": {name: {"family", "variant"}}}`."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._warned = False  # one warning per spell of an unreadable file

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
            found = self._load()
        except RegistryError as exc:
            if not self._warned:
                log.warning("%s; the registry reads as empty", exc)
                self._warned = True
            return {}, {}
        self._warned = False
        return found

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
        families: dict[str, str], move: bool,
    ) -> dict[str, Entry]:
        """Returns the entries that are new or changed; raises RegistryError on any conflict. With
        `move`, a name that has an entry may get another, onto a pair no other name keeps."""
        for family, description in families.items():
            if not description.strip():
                raise RegistryError(f"family {family} needs a description")
        # Pairs the names this call does not touch keep; the call's own are added as they come.
        taken = {(e.family, e.variant): n for n, e in stored.items() if n not in assign}
        fresh: dict[str, Entry] = {}
        for name, e in assign.items():
            have = stored.get(name)
            if have is not None and have != e and not move:
                raise RegistryError(f"{name} is already {have.family}[{have.variant}], not {e.family}[{e.variant}]")
            owner = taken.get((e.family, e.variant))
            if owner is not None and owner != name:
                raise RegistryError(f"{e.family}[{e.variant}] is already {owner}")
            taken[(e.family, e.variant)] = name
            if have == e:
                continue
            if e.family not in stored_families and e.family not in families:
                raise RegistryError(f"family {e.family} needs a description")
            fresh[name] = e
        return fresh

    def check(self, assign: dict[str, Entry], families: dict[str, str], *, move: bool = False) -> None:
        stored_families, stored = self._load()
        self._check(stored_families, stored, assign, families, move)

    def apply(self, assign: dict[str, Entry], families: dict[str, str], *, move: bool = False) -> None:
        with self._lock:
            stored_families, stored = self._load()
            fresh = self._check(stored_families, stored, assign, families, move)
            merged_families = {**stored_families, **families}
            if not fresh and merged_families == stored_families:
                return
            self._write(merged_families, {**stored, **fresh})

    def remove(self, name: str) -> None:
        """Drops a name's entry (its last version was deleted), and its family once no other
        name uses it."""
        with self._lock:
            stored_families, stored = self._load()
            if name not in stored:
                return
            family = stored.pop(name).family
            if not any(e.family == family for e in stored.values()):
                stored_families.pop(family, None)
            self._write(stored_families, stored)

    def _write(self, families: dict[str, str], entries: dict[str, Entry]) -> None:
        document = {"families": families, "entries": {n: e.model_dump() for n, e in entries.items()}}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
            try:
                with os.fdopen(fd, "w") as f:
                    f.write(json.dumps(document, indent=2, sort_keys=True))
                os.replace(tmp, self.path)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        except OSError as exc:
            raise RegistryError(f"{self.path.name} cannot be written: {exc}") from exc
