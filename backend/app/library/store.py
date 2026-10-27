from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

from app.engine.graph import slugify
from app.library.spec import LibrarySpec, LibraryVersion

_FILE = re.compile(r"^v(\d+)\.json$")


def _checked(name: str, version: int) -> None:
    if not name or name != slugify(name) or not isinstance(version, int) or version < 1:
        raise KeyError(f"{name}@{version}")


class LibraryStore:
    """Immutable versions at `<directory>/<name>/v<N>.json`; a version is never rewritten."""

    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)
        self._lock = threading.Lock()

    def _numbers(self, name: str) -> list[int]:
        folder = self.dir / name
        if not folder.is_dir():
            return []
        return sorted(int(m.group(1)) for p in folder.iterdir() if (m := _FILE.match(p.name)))

    def versions(self) -> list[LibraryVersion]:
        found = []
        for folder in sorted(self.dir.iterdir()) if self.dir.is_dir() else ():
            if not folder.is_dir():
                continue
            for n in self._numbers(folder.name):
                try:
                    found.append(self.get(folder.name, n))
                except (OSError, ValueError, KeyError):
                    continue
        return found

    def get(self, name: str, version: int) -> LibraryVersion:
        _checked(name, version)
        path = self.dir / name / f"v{version}.json"
        try:
            found = LibraryVersion.model_validate_json(path.read_text())
        except FileNotFoundError:
            raise KeyError(f"{name}@{version}")
        if found.spec.name != name or found.version != version:
            raise KeyError(f"{name}@{version}")  # the file does not say what its path says
        return found

    def latest(self, name: str) -> LibraryVersion | None:
        numbers = self._numbers(name)
        return self.get(name, numbers[-1]) if numbers else None

    def add(
        self, spec: LibrarySpec, *, proposal: dict | None, proposed_by: str, proposed_at: float,
        approved_by: str,
    ) -> LibraryVersion:
        with self._lock:
            numbers = self._numbers(spec.name)
            record = LibraryVersion(
                spec=spec, version=(numbers[-1] + 1) if numbers else 1, proposal=proposal,
                proposed_by=proposed_by, proposed_at=proposed_at, approved_by=approved_by,
                approved_at=time.time(),
            )
            folder = self.dir / spec.name
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f"v{record.version}.json"
            fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
            try:
                with os.fdopen(fd, "w") as f:
                    f.write(json.dumps(record.model_dump(mode="json"), indent=2, sort_keys=True))
                os.link(tmp, target)  # fails if the version exists: never overwritten
            finally:
                Path(tmp).unlink(missing_ok=True)
            return record

    def delete(self, name: str, version: int) -> None:
        _checked(name, version)
        with self._lock:
            (self.dir / name / f"v{version}.json").unlink()
            folder = self.dir / name
            if not any(folder.iterdir()):
                folder.rmdir()
