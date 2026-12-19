"""Claude Code's session file read as transcript entries, while it grows.

Standard library and `entries` only: this runs inside the Operator's MCP server process.
The format is undocumented (what it holds: docs/superpowers/spikes/2026-12-19-transcripts.md), so
an odd line is skipped, never raised, and no conversation text is ever logged.
"""
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from app.transcript.entries import FRAME_ENTRIES_MAX, TEXT_MAX, clean, cut, step_title

EVENT_MAX = 140
FRAME_MAX = 500_000  # under the socket's 512 KB, with room for the frame's own fields
QUESTION_TOOL = "AskUserQuestion"
_SESSION_ID = re.compile(r"[0-9a-f-]{36}")
_INTERRUPTED = "[Request interrupted by user"
_CHANNEL = re.compile(r'<channel((?:\s+[^\s=>]+="[^"]*")*)\s*>')
_ATTR = re.compile(r'([^\s=>]+)="([^"]*)"')
# What TeamAI wraps around the owner's Telegram message (app/operator/wake.py).
_TELEGRAM = re.compile(r"Owner message [^\n]*\nText: (.*)\nTo answer a waiting Human input with it ", re.S)
# What it wraps around the agents' messages to each other (app/superop/service.py and wake.py).
_FROM_OPERATOR = re.compile(r"Message from the Operator of workflow [^\n]*\nText: (.*)\nTo answer it: message_operator\(", re.S)
_FROM_SUPER = re.compile(
    r"Message from the owner's super-operator[^\n]*\nText: (.*)\nIt is an agent working for the owner", re.S)
# The owner's slash and shell commands and their output: written as if typed.
_NOT_TYPED = ("<command-name>", "<command-message>", "<local-command-", "<bash-input>", "<bash-stdout>", "<bash-stderr>",
              "<task-notification>")


def _text(content: object) -> str:
    """The readable text of a message's or a result's content."""
    if isinstance(content, str):
        return content
    parts = []
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
        elif block.get("type") == "image":
            parts.append("[image]")
    return "\n".join(parts)


def _input(tool: object, args: object) -> str:
    if tool == "Bash" and isinstance(args, dict) and isinstance(args.get("command"), str):
        return args["command"]
    return json.dumps(args, indent=2, ensure_ascii=False) if args else ""


def _questions(args: object) -> list[str]:
    asked = args.get("questions") if isinstance(args, dict) else None
    return [q["question"] for q in (asked if isinstance(asked, list) else [])
            if isinstance(q, dict) and isinstance(q.get("question"), str)]


def _answers(questions: list[str], tool_result: object) -> str:
    given = tool_result.get("answers") if isinstance(tool_result, dict) else None
    if not isinstance(given, dict):
        return ""
    found = [given.get(q) for q in questions]
    answers = [a if isinstance(a, str) else "" for a in found]
    return "\n".join(answers) if any(answers) else ""  # a question without one keeps its line


def _event_line(body: str, sender: str = "") -> str:
    line = next((part.strip() for part in body.splitlines() if part.strip()), "")
    if sender:
        line = f"{sender}: {line}"
    return line if len(line) <= EVENT_MAX else line[: EVENT_MAX - 1] + "…"


class ClaudeParser:
    """Lines in, entries out. `take` gives what changed since the last take, each entry once."""

    def __init__(self) -> None:
        self.broken = False
        self._at = 0.0
        self._parents: dict[str, str | None] = {}  # every line's uuid -> the line before it
        self._prompts: list[str] = []  # the shown prompts' uuids (also their entry ids), in order
        self._order: dict[str, None] = {}  # the shown entries' ids, in order
        self._sent = 0  # how many of `_order` an earlier take has given
        self._open: dict[str, dict] = {}  # tool use id -> its step or question, until its result
        self._asked: dict[str, list[str]] = {}  # tool use id -> its questions
        self._puts: dict[str, dict] = {}
        self._drop: str | None = None
        self._settled = ""  # the state of the last settled step
        self._active = False  # this turn held a block of the agent's that is known here
        self._empty_turns = 0

    def feed(self, line: str) -> None:
        try:
            record = json.loads(line)
            if isinstance(record, dict):
                self._record(record)
        except Exception:  # noqa: BLE001 - one odd line changes nothing; not logged, it is conversation text
            pass

    def take(self) -> tuple[list[dict], str | None]:
        puts, drop = list(self._puts.values()), self._drop
        self._puts, self._drop, self._sent = {}, None, len(self._order)
        return puts, drop

    # --- records ---

    def _record(self, r: dict) -> None:
        uuid = r.get("uuid")
        if not isinstance(uuid, str) or not uuid or uuid in self._parents:
            return  # bookkeeping, or a line written twice
        self._clock(r.get("timestamp"))
        parent = r.get("parentUuid")
        if parent is None:
            parent = r.get("logicalParentUuid")
        boundary = r.get("subtype") == "compact_boundary"
        if not isinstance(parent, str) and (parent is not None or boundary):
            parent = ""  # it has a past, only not a known one
        self._parents[uuid] = parent
        if r.get("isSidechain") or r.get("isCompactSummary"):
            return
        type_, message = r.get("type"), r.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if type_ == "assistant":
            self._assistant(uuid, content)
        elif type_ == "user":
            self._user(uuid, content, r)
        elif type_ == "attachment":
            self._attachment(uuid, r)
        elif type_ == "system" and boundary:
            self._show({"id": uuid, "kind": "note", "text": "Conversation summarised"})
        elif type_ == "system" and r.get("subtype") == "turn_duration":
            self._empty_turns = 0 if self._active else self._empty_turns + 1
            self._active = False
            self.broken = self.broken or self._empty_turns >= 2

    def _clock(self, stamp: object) -> None:
        try:
            at = datetime.fromisoformat(stamp)
            self._at = (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp()
        except (TypeError, ValueError, OverflowError):
            pass

    def _assistant(self, uuid: str, content: object) -> None:
        for n, block in enumerate(content if isinstance(content, list) else []):
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and isinstance(block.get("text"), str) and block["text"].strip():
                id_ = uuid if uuid not in self._puts else f"{uuid}:{n}"
                self._active |= self._show({"id": id_, "kind": "say", "text": block["text"]})
            elif block.get("type") == "tool_use" and isinstance(block.get("id"), str):
                self._tool(block["id"], block.get("name"), block.get("input"))
            elif block.get("type") in ("thinking", "redacted_thinking"):
                self._active = True  # not shown, but a turn may hold nothing else

    def _tool(self, id_: str, name: object, args: object) -> None:
        questions = _questions(args) if name == QUESTION_TOOL else []
        if questions:
            entry = {"id": id_, "kind": "question", "text": "\n".join(questions), "answer": ""}
        else:
            entry = {"id": id_, "kind": "step", "title": step_title(name, args), "state": "running",
                     "input": cut(_input(name, args)), "output": ""}
        if self._show(entry):
            self._active = True
            self._open[id_] = self._puts[id_]
            if questions:
                self._asked[id_] = questions

    def _user(self, uuid: str, content: object, r: dict) -> None:
        results = [b for b in content if isinstance(b, dict) and b.get("type") == "tool_result"] \
            if isinstance(content, list) else []
        if results:
            for block in results:
                self._result(block, r)
            return
        text, origin = _text(content), r.get("origin")
        if origin is None and text.startswith(_INTERRUPTED):
            self._interrupt(uuid, text)
        else:
            self._prompt(uuid, text, origin, meta=bool(r.get("isMeta")))

    def _attachment(self, uuid: str, r: dict) -> None:
        queued = r.get("attachment")
        if isinstance(queued, dict) and queued.get("type") == "queued_command":
            self._prompt(uuid, _text(queued.get("prompt")), queued.get("origin"), meta=bool(queued.get("isMeta")))

    def _prompt(self, uuid: str, text: str, origin: object, meta: bool) -> None:
        kind = origin.get("kind") if isinstance(origin, dict) else origin
        if text.startswith("<channel ") and kind in (None, "channel"):
            entry = self._wake(text)
        elif not meta and (origin is None or isinstance(origin, dict)) and kind in (None, "human") \
                and not text.startswith(_NOT_TYPED):
            entry = {"kind": "owner", "text": text}
        else:
            return
        if entry is None or not entry["text"].strip():
            return
        entry["id"] = uuid
        if clean({**entry, "at": self._at}) is None:
            return
        self._rewind(uuid)
        self._show(entry)
        self._prompts.append(uuid)

    @staticmethod
    def _wake(text: str) -> dict | None:
        tag = _CHANNEL.match(text)
        if tag is None:
            return None
        body = text[tag.end():].strip().removesuffix("</channel>").strip()
        # Only the tag's own attributes count, and the first of a name: the body is anybody's text.
        attrs = dict(reversed(_ATTR.findall(tag[1])))
        if attrs.get("port") == "telegram":
            wrapped = _TELEGRAM.match(body)
            return {"kind": "owner", "text": wrapped[1] if wrapped else body}
        sender, wrapped = "", None
        if attrs.get("port") == "super":
            sender, wrapped = "Super", _FROM_SUPER.match(body)
        elif attrs.get("kind") == "operator":
            sender, wrapped = attrs.get("from", ""), _FROM_OPERATOR.match(body)
        return {"kind": "event", "text": _event_line(wrapped[1], sender) if wrapped else _event_line(body)}

    def _result(self, block: dict, r: dict) -> None:
        id_ = block.get("tool_use_id")
        entry = self._open.pop(id_, None) if isinstance(id_, str) else None
        if entry is None:
            return
        if r.get("toolDenialByPerson") is True:
            self._settled = "refused"
        else:
            self._settled = "failed" if block.get("is_error") else "done"
        if entry["kind"] == "question":
            change = {"answer": _answers(self._asked.pop(id_, []), r.get("toolUseResult"))}
        else:
            change = {"state": self._settled, "output": cut(_text(block.get("content")))}
        self._put({**entry, **change})

    def _interrupt(self, uuid: str, text: str) -> None:
        for id_, entry in self._open.items():
            if entry["kind"] == "step" and entry["state"] == "running":
                self._open[id_] = self._put({**entry, "state": "failed"}) or entry
        if not ("for tool use" in text and self._settled == "refused"):
            self._show({"id": uuid, "kind": "note", "text": "Interrupted"})

    # --- the list ---

    def _put(self, entry: dict) -> dict | None:
        entry = clean(entry)
        if entry is not None:
            self._puts[entry["id"]] = entry
        return entry

    def _show(self, entry: dict) -> bool:
        """Add a new entry at the end."""
        if entry["id"] in self._order or self._put({**entry, "at": self._at}) is None:
            return False
        self._order[entry["id"]] = None
        return True

    def _rewind(self, uuid: str) -> None:
        """A new prompt: drop the shown prompts that are not in its past, with all that followed."""
        if not self._prompts:
            return
        shown = set(self._prompts)
        near, root = self._walk(uuid, shown)
        if near is not None:
            after = self._prompts.index(near) + 1
            if after < len(self._prompts):
                self._drop_from(self._prompts[after])
        elif root is not None and root in (uuid, self._walk(self._prompts[0], frozenset())[1]):
            # Its past holds no shown prompt, and that past is known: the conversation began again.
            self._drop_from(next(iter(self._order)))

    def _walk(self, uuid: str, stop: set[str] | frozenset[str]) -> tuple[str | None, str | None]:
        """Up from a line: the nearest ancestor in `stop`, or else the first line of all.
        Neither when the way up is lost."""
        seen = {uuid}
        at = uuid
        while True:
            parent = self._parents[at]
            if parent is None:
                return None, at
            if parent in stop:
                return parent, None
            if parent in seen or parent not in self._parents:
                return None, None
            seen.add(parent)
            at = parent

    def _drop_from(self, id_: str) -> None:
        order = list(self._order)
        at = order.index(id_)
        for gone in order[at:]:
            del self._order[gone]
            self._puts.pop(gone, None)
            self._open.pop(gone, None)
            self._asked.pop(gone, None)
        self._prompts = [p for p in self._prompts if p in self._order]
        if at < self._sent:  # else nobody has seen it yet
            self._drop, self._sent = id_, at


def _size(entry: dict) -> int:
    return len(json.dumps(entry)) + 2


def _fit(entry: dict) -> dict:
    """An entry small enough for a frame of its own: characters that take many bytes are the only
    reason it would not be."""
    limit = TEXT_MAX
    while _size(entry) > FRAME_MAX:
        limit //= 2
        entry = {k: v[:limit] if k in ("text", "answer") else v for k, v in entry.items()}
    return entry


def _frames(puts: list[dict], drop: str | None) -> list[dict]:
    if not puts and drop is None:
        return []
    frames = [{"type": "transcript", "put": [], "drop_from": drop}]
    size = 0
    for entry in map(_fit, puts):
        more = _size(entry)
        if frames[-1]["put"] and (size + more > FRAME_MAX or len(frames[-1]["put"]) >= FRAME_ENTRIES_MAX):
            frames.append({"type": "transcript", "put": [], "drop_from": None})
            size = 0
        frames[-1]["put"].append(entry)
        size += more
    return frames


class Follower:
    """The channel frames for one session's file, as it grows."""

    def __init__(self, claude_dir: Path) -> None:
        self._projects = Path(claude_dir) / "projects"
        self._session: str | None = None
        self._begin()

    def _begin(self) -> None:
        self._parser = ClaudeParser()
        self._path: Path | None = None
        self._inode: int | None = None
        self._size = 0  # the file's size when last read
        self._told = False  # the broken report was given
        self._offset = 0  # the start of the first line not read yet, whole or not

    def restart(self) -> None:
        self._session = None

    def read(self, session_id: str) -> list[dict]:
        if not isinstance(session_id, str) or not _SESSION_ID.fullmatch(session_id):
            return []
        start = {"type": "transcript_start", "session_id": session_id}
        frames = []
        if session_id != self._session:
            self._session = session_id
            self._begin()
            frames.append(start)
        try:
            if self._path is None:
                self._path = next(self._projects.glob(f"*/{session_id}.jsonl"), None)
                if self._path is None:
                    return frames
            stat = self._path.stat()
            if self._inode is not None and (stat.st_ino != self._inode or stat.st_size < self._size):
                path = self._path
                self._begin()
                self._path = path
                frames.append(start)
            if self._parser.broken:
                self._size = stat.st_size  # not read any more, only watched for a new file
            elif stat.st_size != self._size:
                self._read_new()
            self._inode = stat.st_ino
        except OSError:
            self._path = None  # looked for again next time
        if self._parser.broken:
            if self._told:
                return frames
            self._told = True
            return [*frames, {"type": "transcript_broken"}]
        return frames + _frames(*self._parser.take())

    def _read_new(self) -> None:
        with self._path.open("rb") as f:
            f.seek(self._offset)
            for line in f:
                self._size = self._offset + len(line)
                if not line.endswith(b"\n"):
                    break  # half written: read again when the file has grown
                self._offset = self._size
                self._parser.feed(line.decode("utf-8", "replace"))
