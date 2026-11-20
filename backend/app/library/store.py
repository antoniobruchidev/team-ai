from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path

from app.engine.graph import slugify
from app.library.spec import LibrarySpec, LibraryVersion, MasterSpec

_FILE = re.compile(r"^v(\d+)\.json$")
_HIGH = "highest"  # per name: the highest number ever given, so a deleted one is never reused


class KindError(ValueError):
    """A version of the other kind under a name: a name holds single nodes or master nodes."""


def _checked(name: str, version: int) -> None:
    if not name or name != slugify(name) or not isinstance(version, int) or version < 1:
        raise KeyError(f"{name}@{version}")


class LibraryStore:
    """Immutable versions at `<directory>/<name>/v<N>.json`; a version is never rewritten, and
    its number is never given again after a delete (`<name>/highest` keeps the mark)."""

    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)
        self._lock = threading.Lock()

    def _numbers(self, name: str) -> list[int]:
        folder = self.dir / name
        if not folder.is_dir():
            return []
        return sorted(int(m.group(1)) for p in folder.iterdir() if (m := _FILE.match(p.name)))

    def numbers(self, name: str) -> list[int]:
        """The version numbers of `name` that are stored, oldest first."""
        return self._numbers(name)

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

    def _highest(self, name: str) -> int:
        try:
            return int((self.dir / name / _HIGH).read_text().strip())
        except (OSError, ValueError):
            return 0

    def next_version(self, name: str) -> int:
        """The number `add` gives the next version of `name`: past every number ever given."""
        return max([*self._numbers(name), self._highest(name)], default=0) + 1

    def latest(self, name: str) -> LibraryVersion | None:
        numbers = self._numbers(name)
        return self.get(name, numbers[-1]) if numbers else None

    def add(
        self, spec: LibrarySpec | MasterSpec, *, proposal: dict | None, proposed_by: str, proposed_at: float,
        approved_by: str,
    ) -> LibraryVersion:
        with self._lock:
            numbers = self._numbers(spec.name)
            if numbers and (kind := self.get(spec.name, numbers[-1]).spec.kind) != spec.kind:
                raise KindError(f"{spec.name} is a {'master node' if kind == 'master' else 'single node'}")
            record = LibraryVersion(
                spec=spec, version=max([*numbers, self._highest(spec.name)], default=0) + 1, proposal=proposal,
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
            mark = folder / f"{_HIGH}.tmp"
            mark.write_text(str(record.version))
            os.replace(mark, folder / _HIGH)
            return record

    def rename_proposer(self, old_by: str, new_by: str) -> int:
        """Credits `new_by` with the versions `old_by` proposed (a workflow rename); the one
        rewrite of a stored version, every other field kept."""
        count = 0
        with self._lock:
            for v in self.versions():
                if v.proposed_by != old_by:
                    continue
                folder = self.dir / v.spec.name
                record = v.model_copy(update={"proposed_by": new_by})
                fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
                try:
                    with os.fdopen(fd, "w") as f:
                        f.write(json.dumps(record.model_dump(mode="json"), indent=2, sort_keys=True))
                    os.replace(tmp, folder / f"v{v.version}.json")
                except BaseException:
                    Path(tmp).unlink(missing_ok=True)
                    raise
                count += 1
        return count

    def delete(self, name: str, version: int) -> None:
        _checked(name, version)
        with self._lock:
            (self.dir / name / f"v{version}.json").unlink()  # the folder stays: it holds the mark
