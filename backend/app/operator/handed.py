"""Files the Operator hands the owner: a small per-workflow store the owner can read.

The Operator's home is unreadable to the owner, so a handed file is copied here, under
`root/<slug>/` as `index.json` plus one blob per entry, newest first, at most KEEP kept."""
from __future__ import annotations

import json
import os
import secrets
import tempfile
import time
from pathlib import Path

FILE_MAX = 2 * 1024 * 1024
KEEP = 50

_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


def kind_of(path: str, data: bytes) -> str | None:
    """md | text | html | image, or None when the file is none of those."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".md":
        return "md"
    if ext in (".html", ".htm"):
        return "html"
    if ext in _IMAGE_EXT:
        return "image"
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return "text"


def _write(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class HandedFiles:
    def __init__(self, root: Path, clock=time.time):
        self.root = Path(root)
        self._clock = clock

    def _dir(self, slug: str) -> Path:
        d = self.root / slug
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        d.mkdir(mode=0o700, exist_ok=True)
        return d

    def _index(self, slug: str) -> list[dict]:
        try:
            return json.loads((self.root / slug / "index.json").read_text())
        except (FileNotFoundError, ValueError):
            return []

    def _save(self, slug: str, entries: list[dict]) -> None:
        _write(self._dir(slug) / "index.json", json.dumps(entries).encode())

    def put(self, slug: str, path: str, title: str, data: bytes) -> dict:
        kind = kind_of(path, data)
        if kind is None:
            raise ValueError("unsupported file kind")
        d = self._dir(slug)
        entries = self._index(slug)
        dropped = [e for e in entries if e["path"] == path]
        entries = [e for e in entries if e["path"] != path]
        id_ = secrets.token_hex(8)
        entry = {"id": id_, "title": title, "path": path, "kind": kind, "size": len(data), "handed_at": self._clock()}
        _write(d / id_, data)
        entries.insert(0, entry)
        dropped += entries[KEEP:]
        entries = entries[:KEEP]
        self._save(slug, entries)
        for e in dropped:
            (d / e["id"]).unlink(missing_ok=True)
        return entry

    def list(self, slug: str) -> list[dict]:
        return self._index(slug)

    def content(self, slug: str, id: str) -> tuple[dict, bytes]:
        entry = next((e for e in self._index(slug) if e["id"] == id), None)
        if entry is None:
            raise KeyError(id)
        try:
            return entry, (self.root / slug / id).read_bytes()
        except FileNotFoundError:
            raise KeyError(id)

    def remove(self, slug: str, id: str) -> bool:
        entries = self._index(slug)
        kept = [e for e in entries if e["id"] != id]
        if len(kept) == len(entries):
            return False
        self._save(slug, kept)
        (self.root / slug / id).unlink(missing_ok=True)
        return True
