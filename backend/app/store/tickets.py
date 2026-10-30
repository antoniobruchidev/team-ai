import asyncio
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path

KINDS = ("bug", "capability", "plan")
MAX_OPEN = 20
TITLE_MAX = 120
BODY_MAX = 20000
PLAN_BODY_MAX = 120_000
DESIGN_APPROVED_NOTE = "Design approved and committed. Write the implementation plan."
BRANCH = re.compile(r"feat/[a-z0-9][a-z0-9-]{0,60}")
DOC_PATH = re.compile(r"docs/superpowers/(specs|plans)/[A-Za-z0-9._-]+\.md")
ROUTES = ("routine", "actions", "codespace")
LAUNCH_ERROR_MAX = 300
PREVIEW_URL = re.compile(r"^https://([a-z0-9-]+)-7441\.app\.github\.dev/?$")
PREVIEW_LIVE = ("starting", "ready")
TICKET_FILE = re.compile(r"^(\d+)\.md$")
NOTES_MAX = 4000
REASON_MAX = 500
COUNTED = ("open", "returned", "sending", "committing", "approved", "launching", "launch_unknown")  # states that count toward MAX_OPEN
GITHUB_URL = re.compile(r"https://github\.com/\S+")
COMMIT = re.compile(r"[0-9a-fA-F]{7,40}")
FIELDS = ("id", "title", "kind", "status", "filed_by", "workflow", "run_id", "filed_at", "closed_by",
          "format", "issue", "pr", "merge_commit", "auth", "dismissed", "pr_closed_unmerged",
          "stage", "branch", "design_path", "design_commit", "plan_path", "plan_commit", "head_commit", "route",
          "session_url", "launch_error", "preview_url", "preview_commit", "preview_status", "preview_tests")
PLAN_FIELDS = ("stage", "branch", "design_path", "design_commit", "plan_path", "plan_commit", "head_commit",
               "route", "session_url", "launch_error", "preview_url", "preview_commit", "preview_status",
               "preview_tests")  # head_commit: the last commit the backend made on the branch
REQUIRED = ("id", "title", "kind", "status", "workflow")


class TicketError(ValueError):
    pass


class TicketLimit(TicketError):
    pass


class TicketStateError(TicketError):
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


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _is(value, kind: type) -> bool:
    return isinstance(value, kind) and not isinstance(value, bool)


def _history(rest: str) -> dict:
    """A format-2 tail is one JSON object of exactly the shapes the store writes; anything else is unreadable."""
    try:
        data = json.loads(rest)
    except (ValueError, RecursionError):
        raise ValueError("bad ticket history") from None
    if not isinstance(data, dict) or not {"revisions", "returns"} <= data.keys() <= {"revisions", "returns", "pr_title", "design"}:
        raise ValueError("bad ticket history")
    if not isinstance(data.get("pr_title", ""), str):
        raise ValueError("bad pr_title")
    d = data.get("design")
    if "design" in data and not (isinstance(d, dict) and d.keys() == {"n", "title", "body"} and _is(d["n"], int)
                                 and isinstance(d["title"], str) and isinstance(d["body"], str)):
        raise ValueError("bad design")
    for r in data["revisions"] if isinstance(data["revisions"], list) else [None]:
        if not (isinstance(r, dict) and r.keys() == {"n", "author", "at", "title", "body"} and _is(r["n"], int)
                and r["author"] in ("operator", "owner")
                and all(isinstance(r[k], str) for k in ("at", "title", "body"))):
            raise ValueError("bad revision")
    for r in data["returns"] if isinstance(data["returns"], list) else [None]:
        if not (isinstance(r, dict) and r.keys() == {"after", "at", "notes"} and _is(r["after"], int)
                and isinstance(r["at"], str) and isinstance(r["notes"], str)):
            raise ValueError("bad return")
    return data


def _ticket(name: str, text: str) -> dict:
    header, rest = _parse(text)
    if any(k not in header for k in REQUIRED):
        raise ValueError("missing header field")
    if header.get("format") == "2":
        data = _history(rest)
    else:  # legacy: the whole tail is revision 1's body by the operator, never parsed
        data = {"revisions": [{"n": 1, "author": "operator", "at": header.get("filed_at", ""),
                               "title": header["title"], "body": rest}], "returns": []}
    revisions = data["revisions"]
    if not revisions:
        raise ValueError("no revisions")
    pr_title = data.get("pr_title")
    return {
        "id": int(header["id"]), "title": header["title"], "kind": header["kind"],
        "status": header["status"], "filed_by": header.get("filed_by", ""),
        "workflow": header["workflow"], "run_id": header.get("run_id") or None,
        "filed_at": header.get("filed_at", ""), "closed_by": header.get("closed_by") or None,
        "issue": header.get("issue") or None, "pr": header.get("pr") or None,
        "merge_commit": header.get("merge_commit") or None, "auth": header.get("auth") or None,
        "dismissed": header.get("dismissed") or None,
        "pr_closed_unmerged": header.get("pr_closed_unmerged") == "true",
        "pr_title": pr_title if isinstance(pr_title, str) else None,
        **{k: header.get(k) or None for k in PLAN_FIELDS}, "design": data.get("design"),
        "file": name, "body": revisions[-1].get("body", ""),
        "revisions": revisions, "returns": data["returns"],
    }


def _render(t: dict) -> str:
    """Header values are one-line fields the store validated; all free text lives in the JSON object."""
    values = {k: t.get(k) for k in FIELDS}
    values["format"] = "2"
    values["pr_closed_unmerged"] = "true" if t.get("pr_closed_unmerged") else ""
    header = "".join(f"{k}: {values[k] if values[k] is not None else ''}\n".replace(": \n", ":\n") for k in FIELDS)
    data = {"revisions": t["revisions"], "returns": t["returns"]}
    if t.get("pr_title") is not None:
        data["pr_title"] = t["pr_title"]
    if t.get("design") is not None:
        data["design"] = t["design"]
    return f"---\n{header}---\n\n{json.dumps(data, indent=2, ensure_ascii=False)}\n"


def _unreadable(name: str) -> dict:
    return {"id": int(TICKET_FILE.match(name).group(1)), "file": name, "unreadable": True, "status": "unreadable"}


def _one_line(label: str, value: str) -> str:
    if "\n" in value or "\r" in value:
        raise TicketError(f"{label} must be one line")
    return value.strip()


def _github_url(label: str, value: str) -> str:
    if not GITHUB_URL.fullmatch(value):
        raise TicketError(f"{label} must be a https://github.com/ URL")
    return value


class TicketStore:
    """Tickets are files in a folder outside the repo: a header the store writes, then a JSON object holding the text."""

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
            except (ValueError, OSError, RecursionError):  # UnicodeDecodeError is a ValueError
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
        limit = PLAN_BODY_MAX if kind == "plan" else BODY_MAX
        if not body.strip() or len(body) > limit:
            raise TicketError(f"body must be 1 to {limit} characters")
        async with self._lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            self.dir.chmod(0o700)
            open_count = sum(1 for r in self._rows()
                             if r.get("workflow") == slug and r["status"] in COUNTED)
            if open_count >= MAX_OPEN:
                raise TicketLimit(f"{slug} already has {MAX_OPEN} open tickets")
            number = self._next_id()
            name = f"{number:04d}.md"
            filed_at = _now()
            ticket = {
                "id": number, "title": title, "kind": kind, "status": "open",
                "filed_by": f"operator:{slug}", "workflow": slug, "run_id": run_id,
                "filed_at": filed_at, "closed_by": None,
                "revisions": [{"n": 1, "author": "operator", "at": filed_at, "title": title,
                               "body": body.rstrip("\n")}],
                "returns": [],
            }
            if kind == "plan":
                ticket["stage"] = "design"
            text = _render(ticket)
            self._write_atomic(self.dir / name, text, exclusive=True)
            self._write_atomic(self.dir / ".last", f"{number}\n", exclusive=False)
            return _ticket(name, text)

    def _load(self, id: int) -> dict:
        try:
            return self.get(id)
        except (ValueError, OSError):
            raise TicketNotFound(id) from None

    def _save(self, t: dict) -> dict:
        text = _render(t)
        self._write_atomic(self.dir / t["file"], text, exclusive=False)
        return _ticket(t["file"], text)

    def _expect(self, t: dict, *states: str) -> None:
        if t["status"] not in states:
            raise TicketStateError(f"ticket {t['id']} is {t['status']}, not {' or '.join(states)}")

    def _revise(self, t: dict, author: str, title: str, body: str) -> None:
        title = _one_line("title", title)
        if not title or len(title) > TITLE_MAX:
            raise TicketError(f"title must be 1 to {TITLE_MAX} characters")
        limit = PLAN_BODY_MAX if t["kind"] == "plan" else BODY_MAX
        if not body.strip() or len(body) > limit:
            raise TicketError(f"body must be 1 to {limit} characters")
        t["revisions"].append({"n": t["revisions"][-1]["n"] + 1, "author": author, "at": _now(),
                               "title": title, "body": body.rstrip("\n")})
        t["title"] = title

    async def edit(self, id: int, title: str, body: str) -> dict:
        async with self._lock:
            t = self._load(id)
            if t["kind"] == "plan":
                self._expect(t, "open", "approved")
            else:
                self._expect(t, "open")
            self._revise(t, "owner", title, body)
            if t["status"] == "approved":  # editing an approved plan drops the approval
                t["status"], t["plan_commit"] = "open", None
            return self._save(t)

    async def send_back(self, id: int, notes: str) -> dict:
        if not notes.strip() or len(notes) > NOTES_MAX:
            raise TicketError(f"notes must be 1 to {NOTES_MAX} characters")
        async with self._lock:
            t = self._load(id)
            self._expect(t, "open")
            t["returns"].append({"after": t["revisions"][-1]["n"], "at": _now(), "notes": notes})
            t["status"] = "returned"
            return self._save(t)

    async def revise(self, slug: str, id: int, title: str, body: str) -> dict:
        async with self._lock:
            t = self._load(id)
            if t["workflow"] != slug:
                raise TicketNotFound(id)
            self._expect(t, "returned")
            self._revise(t, "operator", title, body)
            t["status"] = "open"
            return self._save(t)

    async def dismiss(self, id: int, reason: str) -> dict:
        reason = _one_line("reason", reason)
        if not reason or len(reason) > REASON_MAX:
            raise TicketError(f"reason must be 1 to {REASON_MAX} characters")
        async with self._lock:
            t = self._load(id)
            self._expect(t, "open", "returned", "sent", "approved", "building", "launch_unknown")  # sent: its pull request closed unmerged, or never came
            t["status"], t["dismissed"] = "closed", reason
            return self._save(t)

    async def begin_send(self, id: int, revision: int | None = None) -> dict:
        """Take the send lock; with `revision`, only if that is still the latest one the owner confirmed."""
        async with self._lock:
            t = self._load(id)
            if t["kind"] == "plan":
                raise TicketStateError(f"ticket {t['id']} is a plan ticket; it is approved, never sent as an issue")
            self._expect(t, "open")
            if revision is not None and revision != t["revisions"][-1]["n"]:
                raise TicketStateError("the ticket changed since you confirmed")
            t["status"] = "sending"
            return self._save(t)

    async def finish_send(self, id: int, issue_url: str, auth: str) -> dict:
        issue_url = _github_url("issue", issue_url)
        auth = _one_line("auth", auth)
        async with self._lock:
            t = self._load(id)
            self._expect(t, "sending")
            t["status"], t["issue"], t["auth"] = "sent", issue_url, auth or None
            return self._save(t)

    async def abort_send(self, id: int) -> dict:
        async with self._lock:
            t = self._load(id)
            self._expect(t, "sending")
            t["status"] = "open"
            return self._save(t)

    def _plan(self, t: dict) -> None:
        if t["kind"] != "plan":
            raise TicketStateError(f"ticket {t['id']} is not a plan")

    async def begin_approve(self, id: int, revision: int) -> dict:
        async with self._lock:
            t = self._load(id)
            self._plan(t)
            self._expect(t, "open")
            if revision != t["revisions"][-1]["n"]:
                raise TicketStateError("the ticket changed since you confirmed")
            t["status"] = "committing"
            return self._save(t)

    async def finish_design(self, id: int, branch: str, path: str, commit: str) -> dict:
        branch, path, commit = _one_line("branch", branch), _one_line("path", path), _one_line("commit", commit)
        if not BRANCH.fullmatch(branch):
            raise TicketError("branch must look like feat/some-name")
        if not DOC_PATH.fullmatch(path):
            raise TicketError("path must be a docs/superpowers spec or plan .md file")
        if not COMMIT.fullmatch(commit):
            raise TicketError("commit must be 7 to 40 hex characters")
        async with self._lock:
            t = self._load(id)
            self._plan(t)
            self._expect(t, "committing")
            if t["stage"] != "design":
                raise TicketStateError(f"ticket {t['id']} is at the {t['stage']} stage, not design")
            last = t["revisions"][-1]
            t["branch"], t["design_path"], t["design_commit"], t["head_commit"] = branch, path, commit, commit
            t["design"] = {"n": last["n"], "title": last["title"], "body": last["body"]}
            t["stage"], t["status"] = "plan", "returned"
            t["returns"].append({"after": last["n"], "at": _now(), "notes": DESIGN_APPROVED_NOTE})
            return self._save(t)

    async def finish_plan(self, id: int, path: str, commit: str) -> dict:
        path, commit = _one_line("path", path), _one_line("commit", commit)
        if not DOC_PATH.fullmatch(path):
            raise TicketError("path must be a docs/superpowers spec or plan .md file")
        if not COMMIT.fullmatch(commit):
            raise TicketError("commit must be 7 to 40 hex characters")
        async with self._lock:
            t = self._load(id)
            self._plan(t)
            self._expect(t, "committing")
            if t["stage"] != "plan":
                raise TicketStateError(f"ticket {t['id']} is at the {t['stage']} stage, not plan")
            t["plan_path"], t["plan_commit"], t["head_commit"], t["status"] = path, commit, commit, "approved"
            return self._save(t)

    async def abort_approve(self, id: int) -> dict:
        async with self._lock:
            t = self._load(id)
            self._expect(t, "committing")
            t["status"] = "open"
            return self._save(t)

    async def reopen_design(self, id: int) -> dict:
        async with self._lock:
            t = self._load(id)
            self._plan(t)
            self._expect(t, "open", "returned", "approved")
            if t["stage"] != "plan" or not t.get("design"):
                raise TicketStateError(f"ticket {t['id']} has no approved design to reopen")
            self._revise(t, "owner", t["design"]["title"], t["design"]["body"])
            t["stage"], t["status"], t["plan_commit"], t["design"] = "design", "open", None, None
            return self._save(t)

    async def begin_launch(self, id: int) -> str:
        async with self._lock:
            t = self._load(id)
            self._plan(t)
            self._expect(t, "approved", "building", "launch_unknown")
            previous = t["status"]
            t["status"] = "launching"
            self._save(t)
            return previous

    async def finish_launch(self, id: int, route: str, session_url: str) -> dict:
        session_url = _one_line("session_url", session_url)
        if route not in ROUTES:
            raise TicketError(f"route must be one of {', '.join(ROUTES)}")
        if not session_url.startswith(("https://claude.ai/", "https://github.com/")):
            raise TicketError("session_url must be a https://claude.ai/ or https://github.com/ URL")
        async with self._lock:
            t = self._load(id)
            self._expect(t, "launching")
            t["status"], t["route"], t["session_url"] = "building", route, session_url
            t["launch_error"], t["pr"], t["pr_closed_unmerged"] = None, None, False
            return self._save(t)

    async def launch_unknown(self, id: int, route: str, error: str) -> dict:
        error = " ".join(error.split())[:LAUNCH_ERROR_MAX]
        if route not in ROUTES:
            raise TicketError(f"route must be one of {', '.join(ROUTES)}")
        async with self._lock:
            t = self._load(id)
            self._expect(t, "launching")
            t["status"], t["route"], t["launch_error"] = "launch_unknown", route, error or None
            return self._save(t)

    async def abort_launch(self, id: int, status: str) -> dict:
        if status not in ("approved", "building", "launch_unknown"):
            raise TicketError("status must be approved, building or launch_unknown")
        async with self._lock:
            t = self._load(id)
            self._expect(t, "launching")
            t["status"] = status
            return self._save(t)

    async def begin_preview(self, id: int) -> dict:
        async with self._lock:
            t = self._load(id)
            self._plan(t)
            if not t.get("pr") or t.get("pr_closed_unmerged") or t["status"] == "merged":
                raise TicketStateError(f"ticket {t['id']} has no open pull request")
            if t.get("preview_status") in PREVIEW_LIVE:
                raise TicketStateError(f"ticket {t['id']} already has a preview")
            t["preview_status"] = "starting"
            t["preview_url"] = t["preview_commit"] = t["preview_tests"] = None
            return self._save(t)

    async def finish_preview(self, id: int, name: str, url: str, commit: str, tests: str) -> dict:
        url, commit, tests = _one_line("url", url), _one_line("commit", commit), _one_line("tests", tests)
        m = PREVIEW_URL.match(url)
        if m is None or m.group(1) != name:
            raise TicketError("url must be the preview address of the recorded Codespace")
        if not COMMIT.fullmatch(commit):
            raise TicketError("commit must be 7 to 40 hex characters")
        async with self._lock:
            t = self._load(id)
            self._plan(t)
            self._expect_preview(t, "starting")
            t["preview_status"], t["preview_url"], t["preview_commit"], t["preview_tests"] = (
                "ready", url, commit, tests or None)
            return self._save(t)

    def _expect_preview(self, t: dict, *states: str) -> None:
        if t.get("preview_status") not in states:
            raise TicketStateError(f"ticket {t['id']} preview is {t.get('preview_status') or 'not started'}")

    async def preview_failed(self, id: int, error: str) -> dict:
        error = " ".join(error.split())[:LAUNCH_ERROR_MAX]
        async with self._lock:
            t = self._load(id)
            self._plan(t)
            self._expect_preview(t, "starting", "ready")
            t["preview_status"], t["preview_url"], t["preview_tests"] = "failed", None, error or None
            return self._save(t)

    async def stop_preview(self, id: int) -> dict:
        async with self._lock:
            t = self._load(id)
            self._plan(t)
            if t.get("preview_status") in PREVIEW_LIVE:
                t["preview_status"], t["preview_url"] = "stopped", None
                return self._save(t)
            return t

    async def mark_pr_open(self, id: int, pr_url: str) -> bool:
        pr_url = _github_url("pr", pr_url)
        async with self._lock:
            t = self._load(id)
            self._expect(t, "building")
            if t["pr"]:
                return False
            t["pr"] = pr_url
            self._save(t)
            return True

    async def note_launch_error(self, id: int, text: str) -> dict:
        text = " ".join(text.split())[:LAUNCH_ERROR_MAX]
        async with self._lock:
            t = self._load(id)
            self._expect(t, "building")
            t["launch_error"] = text or None
            return self._save(t)

    async def reset_stranded(self) -> list[int]:
        """Reopen tickets a crash left in `sending` or `committing`; a `launching` one may have started a session."""
        async with self._lock:
            ids = []
            for row in reversed(self._rows()):
                status = row.get("status")
                if status in ("sending", "committing"):
                    row["status"] = "open"
                elif status == "launching":
                    row["status"], row["launch_error"] = "launch_unknown", "the backend stopped during the launch"
                else:
                    continue
                self._save(row)
                ids.append(row["id"])
            return ids

    async def mark_merged(self, id: int, pr_url: str, pr_title: str, merge_commit: str) -> dict:
        pr_url = _github_url("pr", pr_url)
        if not COMMIT.fullmatch(merge_commit):
            raise TicketError("merge_commit must be 7 to 40 hex characters")
        async with self._lock:
            t = self._load(id)
            self._expect(t, "sent", "building")
            t["status"], t["pr"], t["pr_title"], t["merge_commit"] = "merged", pr_url, pr_title, merge_commit
            return self._save(t)

    async def mark_pr_closed(self, id: int, pr_url: str) -> dict:
        pr_url = _github_url("pr", pr_url)
        async with self._lock:
            t = self._load(id)
            self._expect(t, "sent", "building")
            t["pr"], t["pr_closed_unmerged"] = pr_url, True
            return self._save(t)

    async def close_live(self, id: int, commit: str) -> dict:
        commit = _one_line("commit", commit)
        if not commit:
            raise TicketError("commit must not be empty")
        async with self._lock:
            t = self._load(id)
            self._expect(t, "merged")
            t["status"], t["closed_by"] = "closed", commit
            return self._save(t)

    async def rename_workflow(self, old: str, new: str) -> list[int]:
        """Points every ticket of workflow `old` at `new`: the header only, the body as written."""
        changed = []
        async with self._lock:
            for row in self._rows():
                if row.get("unreadable") or row.get("workflow") != old:
                    continue
                t = self._load(row["id"])
                t["workflow"] = new
                if t.get("filed_by") == f"operator:{old}":
                    t["filed_by"] = f"operator:{new}"
                self._save(t)
                changed.append(t["id"])
        return changed

    def list(self, slug: str | None = None) -> list[dict]:
        rows = self._rows()
        if slug is not None:
            rows = [r for r in rows if r.get("workflow") == slug]
        return [{k: v for k, v in r.items() if k not in ("body", "revisions", "returns", "design")} for r in rows]

    def get(self, id: int) -> dict:
        name = f"{id:04d}.md"
        path = self.dir / name
        if not TICKET_FILE.match(name) or not path.is_file():
            raise TicketNotFound(id)
        try:
            return _ticket(name, path.read_text())
        except (ValueError, OSError):
            raise TicketNotFound(id) from None
