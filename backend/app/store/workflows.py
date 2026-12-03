from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from app.engine.boxes import GROUP_TYPE
from app.engine.graph import Node, Position, Workflow, slugify
from app.superop.key import KEY


def ensure_operator(wf: Workflow) -> Workflow:
    if any(n.type == "operator" for n in wf.nodes):
        return wf
    op = Node(id="operator", type="operator", title="Operator", position=Position(x=40, y=140))
    return wf.model_copy(update={"nodes": [*wf.nodes, op]})


def _uses_type(nodes, type_name: str) -> bool:
    """Whether these saved nodes, or the nodes inside their group boxes at any depth, have this type."""
    for n in nodes if isinstance(nodes, list) else ():
        if not isinstance(n, dict):
            continue
        if n.get("type") == type_name:
            return True
        config = n.get("config")
        if n.get("type") == GROUP_TYPE and isinstance(config, dict) and _uses_type(config.get("nodes"), type_name):
            return True
    return False

RESERVED = f"the name {KEY!r} is reserved for the super-operator: pick another"


class WorkflowStore:
    """The user's workflows in `directory`; `examples` (the repo's tracked workflows/) is read-only:
    saving an example writes the user's copy, which then shadows it."""

    def __init__(self, directory: Path, examples: Path | None = None) -> None:
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.examples = Path(examples) if examples else None

    def _path(self, slug: str) -> Path:
        if not slug or slug != slugify(slug):
            raise FileNotFoundError(slug)
        return self.dir / f"{slug}.json"

    def _find(self, slug: str) -> Path:
        """The user's copy when there is one, else the example."""
        path = self._path(slug)
        if not path.exists() and self.examples and (self.examples / path.name).exists():
            return self.examples / path.name
        return path

    def _exists(self, slug: str) -> bool:
        return self._find(slug).exists()

    def list(self) -> list[dict]:
        """Newest first. `source` says which file opens ("user" or "example"); `has_example` that a
        shipped example has this slug, so deleting the user's copy brings it back."""
        items = {}
        shipped = {p.stem for p in self.examples.glob("*.json")} if self.examples else set()
        for folder, source in ((self.examples, "example"), (self.dir, "user")):
            for p in folder.glob("*.json") if folder else ():
                try:
                    name = json.loads(p.read_text())["name"]
                except (ValueError, KeyError, OSError):
                    continue
                mtime = p.stat().st_mtime
                updated = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()
                row = {"slug": p.stem, "name": name, "updated_at": updated, "source": source}
                items[p.stem] = (mtime, {**row, "has_example": p.stem in shipped})
        return [i for _, i in sorted(items.values(), key=lambda t: t[0], reverse=True)]

    def load(self, slug: str) -> Workflow:
        return ensure_operator(Workflow.model_validate_json(self._find(slug).read_text()))

    def examples_all(self) -> list[Workflow]:
        """The shipped examples as tracked in the repo (not the user's copies that shadow them)."""
        found = []
        for p in sorted(self.examples.glob("*.json")) if self.examples else ():
            try:
                found.append(Workflow.model_validate_json(p.read_text()))
            except (OSError, ValueError):
                continue
        return found

    def save(self, wf: Workflow) -> None:
        path = self._path(wf.slug)
        text = json.dumps(wf.model_dump(mode="json"), indent=2, sort_keys=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(text)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def save_new(self, wf: Workflow) -> None:
        """Like save, but never over an existing file: FileExistsError if the slug is taken."""
        path = self._path(wf.slug)
        text = json.dumps(wf.model_dump(mode="json"), indent=2, sort_keys=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(text)
            os.link(tmp, path)  # fails if the file exists, never overwrites
        finally:
            Path(tmp).unlink(missing_ok=True)

    def create(self, name: str) -> Workflow:
        slug = slugify(name)
        if not slug:
            raise ValueError("name must contain letters or digits")
        if slug == KEY:
            raise ValueError(RESERVED)
        if self._exists(slug):
            raise FileExistsError(slug)
        wf = ensure_operator(
            Workflow(
                name=name,
                slug=slug,
                nodes=[Node(id="goal", type="goal", title="Goal", position=Position(x=40, y=40))],
                edges=[],
            )
        )
        self.save(wf)
        return wf

    def add(self, wf: Workflow) -> Workflow:
        """Store an opened workflow under a free slug made from its name (name, name-2, ...)."""
        base = slugify(wf.name)
        if not base:
            raise ValueError("name must contain letters or digits")
        if base == KEY:
            raise ValueError(RESERVED)
        slug, n = base, 1
        while self._exists(slug):
            n += 1
            slug = f"{base}-{n}"
        wf = ensure_operator(wf.model_copy(update={"slug": slug, "revision": 0}))
        self.save(wf)
        return wf

    def using_type(self, type_name: str) -> list[str]:
        """Slugs of saved workflows, user copies and shipped examples alike, with a node of this type."""
        slugs = set()
        for folder in (self.dir, self.examples):
            for p in folder.glob("*.json") if folder else ():
                try:
                    nodes = json.loads(p.read_text()).get("nodes", [])
                except (ValueError, OSError):
                    continue
                if _uses_type(nodes, type_name):
                    slugs.add(p.stem)
        return sorted(slugs)

    def delete(self, slug: str) -> None:
        self._path(slug).unlink()
