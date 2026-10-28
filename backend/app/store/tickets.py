import asyncio
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path

KINDS = ("bug", "capability")
MAX_OPEN = 20
TITLE_MAX = 120
BODY_MAX = 20000
TICKET_FILE = re.compile(r"^(\d+)\.md$")
FIELDS = ("id", "title", "kind", "status", "filed_by", "workflow", "run_id", "filed_at", "closed_by")
REQUIRED = ("id", "title", "kind", "status", "workflow")


class TicketError(ValueError):
    pass


class TicketLimit(TicketError):
    pass


class TicketNotFound(KeyError):
    pass


def _parse(text: str) -> tuple[dict[str, str], str]:
    """The header is the first block between two `---` lines; everything after is body, never parsed."""
    lines = text.split("\n")
    if lines[0] != "---":
        raise ValueError("no header")
    try:
        end = lines.index("---", 1)
    except ValueError:
        raise ValueError("unterminated header") from None
    header: dict[str, str] = {}
    for line in lines[1:end]:
        key, sep, value = line.partition(": ")
        if not sep:
            key, sep, value = line.partition(":")
            if not sep:
                raise ValueError(f"bad header line: {line!r}")
        header[key.strip()] = value.strip()
    body = "\n".join(lines[end + 1:])
    return header, body.removeprefix("\n").removesuffix("\n")


def _ticket(name: str, text: str) -> dict:
    header, body = _parse(text)
    if any(k not in header for k in REQUIRED):
        raise ValueError("missing header field")
    return {
        "id": int(header["id"]), "title": header["title"], "kind": header["kind"],
        "status": header["status"], "filed_by": header.get("filed_by", ""),
        "workflow": header["workflow"], "run_id": header.get("run_id") or None,
        "filed_at": header.get("filed_at", ""), "closed_by": header.get("closed_by") or None,
        "file": name, "body": body,
    }


def _unreadable(name: str) -> dict:
    return {"id": int(TICKET_FILE.match(name).group(1)), "file": name, "unreadable": True, "status": "unreadable"}


def _one_line(label: str, value: str) -> str:
    if "\n" in value or "\r" in value:
        raise TicketError(f"{label} must be one line")
    return value.strip()


class TicketStore:
    """Tickets are markdown files in a folder outside the repo: a header the store writes, then a body."""

    def __init__(self, directory: Path):
        self.dir = directory
        self._lock = asyncio.Lock()

    def _names(self) -> list[str]:
        if not self.dir.is_dir():
            return []
        return sorted(p.name for p in self.dir.iterdir() if TICKET_FILE.match(p.name))

    def _rows(self) -> list[dict]:
        rows = []
        for name in self._names():
            try:
                rows.append(_ticket(name, (self.dir / name).read_text()))
            except (ValueError, OSError):  # UnicodeDecodeError is a ValueError
                rows.append(_unreadable(name))
        rows.sort(key=lambda r: r["id"], reverse=True)
        return rows

    def _next_id(self) -> int:
        highest = max((int(TICKET_FILE.match(n).group(1)) for n in self._names()), default=0)
        try:
            highest = max(highest, int((self.dir / ".last").read_text().strip()))
        except (OSError, ValueError):
            pass
        return highest + 1

    def _write_atomic(self, path: Path, text: str, *, exclusive: bool) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.dir, suffix=".tmp")  # mkstemp makes it 600
        try:
            with os.fdopen(fd, "w") as f:
                f.write(text)
            if exclusive:
                os.link(tmp, path)  # fails if the number is taken, never overwrites
                os.unlink(tmp)
            else:
                os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    async def file(self, slug: str, title: str, kind: str, body: str, run_id: str | None) -> dict:
        title = _one_line("title", title)
        slug = _one_line("workflow", slug)
        run_id = _one_line("run_id", run_id) if run_id else None
        if not title or len(title) > TITLE_MAX:
            raise TicketError(f"title must be 1 to {TITLE_MAX} characters")
        if kind not in KINDS:
            raise TicketError(f"kind must be one of {', '.join(KINDS)}")
        if not body.strip() or len(body) > BODY_MAX:
            raise TicketError(f"body must be 1 to {BODY_MAX} characters")
        async with self._lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            self.dir.chmod(0o700)
            open_count = sum(1 for r in self._rows()
                             if r.get("workflow") == slug and r["status"] == "open")
            if open_count >= MAX_OPEN:
                raise TicketLimit(f"{slug} already has {MAX_OPEN} open tickets")
            number = self._next_id()
            name = f"{number:04d}.md"
            values = {
                "id": str(number), "title": title, "kind": kind, "status": "open",
                "filed_by": f"operator:{slug}", "workflow": slug, "run_id": run_id or "",
                "filed_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "closed_by": "",
            }
            header = "".join(f"{k}: {values[k]}\n".replace(": \n", ":\n") for k in FIELDS)
            text = f"---\n{header}---\n\n{body.rstrip(chr(10))}\n"
            self._write_atomic(self.dir / name, text, exclusive=True)
            self._write_atomic(self.dir / ".last", f"{number}\n", exclusive=False)
            return _ticket(name, text)

    def list(self, slug: str | None = None) -> list[dict]:
        rows = self._rows()
        if slug is not None:
            rows = [r for r in rows if r.get("workflow") == slug]
        return [{k: v for k, v in r.items() if k != "body"} for r in rows]

    def get(self, id: int) -> dict:
        name = f"{id:04d}.md"
        path = self.dir / name
        if not TICKET_FILE.match(name) or not path.is_file():
            raise TicketNotFound(id)
        try:
            return _ticket(name, path.read_text())
        except (ValueError, OSError):
            raise TicketNotFound(id) from None
