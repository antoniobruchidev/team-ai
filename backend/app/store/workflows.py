from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from app.engine.graph import Node, Position, Workflow, slugify


def ensure_operator(wf: Workflow) -> Workflow:
    if any(n.type == "operator" for n in wf.nodes):
        return wf
    op = Node(id="operator", type="operator", title="Operator", position=Position(x=40, y=140))
    return wf.model_copy(update={"nodes": [*wf.nodes, op]})


class WorkflowStore:
    def __init__(self, directory: Path) -> None:
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)

    def _path(self, slug: str) -> Path:
        if not slug or slug != slugify(slug):
            raise FileNotFoundError(slug)
        return self.dir / f"{slug}.json"

    def list(self) -> list[dict]:
        items = []
        for p in self.dir.glob("*.json"):
            try:
                name = json.loads(p.read_text())["name"]
            except (ValueError, KeyError, OSError):
                continue
            mtime = p.stat().st_mtime
            updated = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()
            items.append((mtime, {"slug": p.stem, "name": name, "updated_at": updated}))
        items.sort(key=lambda t: t[0], reverse=True)
        return [i for _, i in items]

    def load(self, slug: str) -> Workflow:
        return ensure_operator(Workflow.model_validate_json(self._path(slug).read_text()))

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

    def create(self, name: str) -> Workflow:
        slug = slugify(name)
        if not slug:
            raise ValueError("name must contain letters or digits")
        if self._path(slug).exists():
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

    def delete(self, slug: str) -> None:
        self._path(slug).unlink()
