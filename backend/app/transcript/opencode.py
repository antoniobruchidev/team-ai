"""An OpenCode session's messages as transcript entries, and one list kept in step with them.

Shapes as a 2.3.0 server answers them. Messages are listed in the order they were added, which is
not the order of their ids; a revert removes the last ones once the next prompt commits it.
No conversation text is ever logged, nor put in an exception.
"""
import json
from typing import Any

from app.transcript.entries import clean, cut, step_title
from app.transcript.wake import wake_entry

PAGE = 100  # messages a request while reading far
POLL = 20  # the newest messages each poll looks at
_WAKE_PREFIX = "[harness wake] "
_TOOLS = {"read": "Read", "edit": "Edit", "write": "Write", "shell": "Bash"}  # as `step_title` knows them
_STATES = {"streaming": "running", "running": "running", "completed": "done", "error": "failed"}


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _dicts(value: object) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _at(holder: dict, default: float = 0.0) -> float:
    ms = _dict(holder.get("time")).get("created")
    return ms / 1000 if isinstance(ms, (int, float)) else default


def _files(files: object) -> list[str]:
    return ["[image]" if _str(f.get("mime")).startswith("image/") else "[file]" for f in _dicts(files)]


def _output(content: object) -> str:
    return "\n".join(_str(c.get("text")) if c.get("type") == "text" else _files([c])[0] for c in _dicts(content))


def _title(name: str, args: dict, calls: list[dict]) -> str:
    if name == "execute":  # it runs code, which is how every MCP tool is reached
        called = [_str(c.get("tool")) for c in calls]
        titles = [step_title("mcp__" + t.replace(".", "__", 1), None) if "." in t else t for t in called]
        return ", ".join(dict.fromkeys(t for t in titles if t)) or "Ran code"
    return step_title(_TOOLS.get(name, name), {"file_path": args.get("path"), "command": args.get("command")})


def _step(part: dict) -> dict | None:
    name, state = _str(part.get("name")), _dict(part.get("state"))
    shown = _STATES.get(_str(state.get("status")))
    if shown is None:
        return None
    args, meta = _dict(state.get("input")), _dict(state.get("metadata"))  # the input is a string until it is whole
    if name == "execute" and meta.get("error") is True:
        shown = "failed"  # the code failed; the server calls the step completed
    whole = _str(args.get({"shell": "command", "execute": "code"}.get(name, "")))
    output = _str(_dict(state.get("error")).get("message")) or _output(state.get("content"))
    return {"kind": "step", "state": shown, "title": _title(name, args, _dicts(meta.get("toolCalls"))) or "Tool",
            "input": cut(whole or (json.dumps(args, indent=2, ensure_ascii=False) if args else "")),
            "output": cut(output)}


def _assistant(message: dict, closed: bool) -> list[dict]:
    time, at, out = _dict(message.get("time")), _at(message), []
    closed = closed or "streamed" in time or "completed" in time
    content = message.get("content")
    for n, part in enumerate(content if isinstance(content, list) else []):
        part = _dict(part)
        entry = None
        if part.get("type") == "text":
            text = _str(part.get("text"))
            if text.strip():
                entry = {"kind": "say", "text": text}
            elif not closed:
                break  # listed empty until it is whole: what follows waits, to stay in order
        elif part.get("type") == "tool":
            entry = _step(part)
        if entry is not None:  # a tool's own id may come again in a later message
            out.append({**entry, "id": f"{message.get('id')}:{n}", "at": _at(part, at)})
    return out


def _single(message: dict) -> dict | None:
    """The entry of a message that gives one at most."""
    type_, text = message.get("type"), _str(message.get("text"))
    if type_ == "user":
        return {"kind": "owner", "text": "\n".join([*([text] if text.strip() else []), *_files(message.get("files"))])}
    if type_ == "synthetic":
        meta = {k: v for k, v in _dict(message.get("metadata")).items() if isinstance(v, str)}
        if meta.get("source") == "shell":
            return None  # the owner's own shell command and its output, told to the agent
        return wake_entry(meta, text.removeprefix(_WAKE_PREFIX))
    if type_ == "compaction" and message.get("status") == "completed":
        return {"kind": "note", "text": "Conversation summarised"}
    if type_ == "idle" and message.get("outcome") == "interrupted":
        return {"kind": "note", "text": "Interrupted"}
    return None


def entries_of(message: dict, closed: bool = True) -> list[dict]:
    """The checked entries of one message, in order; none for a kind not known. Not `closed`: the
    agent may still be writing it."""
    if message.get("type") == "assistant":
        found = _assistant(message, closed)
    else:
        entry = _single(message)
        found = [{**entry, "id": message.get("id"), "at": _at(message)}] if entry and entry["text"].strip() else []
    return [e for e in map(clean, found) if e is not None]


class Conversation:
    """One session read into a `SessionFeed`: the whole history first, then what changed."""

    def __init__(self, client: Any, session_id: str, feed: Any) -> None:
        self._client = client
        self._session = session_id
        self._feed = feed
        self._begin()

    def _begin(self) -> None:
        # Every message read, in order, with its entries' ids and a hash of each as last put.
        self._sent: dict[str, list[tuple[str, int]]] = {}
        self._started = False
        self._loading = True
        self._cursor: str | None = None  # where the history's reading goes on, also after a failure

    def broken(self) -> None:
        """It can't be read; the next poll that can starts it again."""
        self._begin()
        self._feed.broken()

    async def poll(self, idle: bool = False) -> None:
        """Bring the list up to date. `idle`: the agent isn't writing. What the server answers wrongly raises."""
        if not self._loading:
            window = await self._newest()
            if window is not None:
                self._merge(window, idle)
                return
            self._begin()  # nothing sent is in the session any more
        await self._load(idle)

    async def _page(self, **kw: Any) -> tuple[list[dict], str | None]:
        page, cursor = await self._client.messages(self._session, **kw)
        return [m for m in page if isinstance(m.get("id"), str)], cursor

    async def _load(self, idle: bool) -> None:
        while True:
            page, cursor = await self._page(order="asc", limit=PAGE, cursor=self._cursor)
            if not self._started:
                self._feed.start()
                self._started = True
            fresh = any(m["id"] not in self._sent for m in page)
            self._merge(page, idle or len(page) >= PAGE)
            if cursor is None or not fresh:
                break
            self._cursor = cursor
        self._cursor = None
        self._loading = not self._sent

    async def _newest(self) -> list[dict] | None:
        """The newest messages, oldest first, back to one already sent; None when there is none."""
        window: dict[str, dict] = {}
        cursor, limit = None, POLL
        while True:
            page, cursor = await self._page(order="desc", limit=limit, cursor=cursor)
            fresh = any(m["id"] not in window for m in page)
            for m in page:
                window.setdefault(m["id"], m)
            if any(m["id"] in self._sent for m in page):
                return list(window.values())[::-1]
            if cursor is None or not fresh:
                return None
            limit = PAGE

    def _merge(self, window: list[dict], closed: bool) -> None:
        """Make the list end as `window` does. `closed`: its last message is no longer written to."""
        tail: list[str] = []  # what was sent, from the first message known here on
        known = next((m["id"] for m in window if m["id"] in self._sent), None)
        if known is not None:
            for id_ in reversed(self._sent):
                tail.append(id_)
                if id_ == known:
                    break
            tail.reverse()
            window = window[next(n for n, m in enumerate(window) if m["id"] == known):]
        old = [e for id_ in tail for e in self._sent[id_]]
        new: list[dict] = []
        sent: dict[str, list[tuple[str, int]]] = {}
        for n, message in enumerate(window):
            entries = entries_of(message, closed or n < len(window) - 1)
            new += entries
            sent[message["id"]] = [(e["id"], hash(tuple(e.values()))) for e in entries]
        hashes = [e for entries in sent.values() for e in entries]
        same = 0  # how many entries stay where they are
        while same < min(len(old), len(new)) and old[same][0] == hashes[same][0]:
            same += 1
        drop = old[same][0] if same < len(old) else None
        puts = [e for n, e in enumerate(new) if n >= same or old[n] != hashes[n]]
        if puts or drop is not None:
            self._feed.put(puts, drop)
        for id_ in tail:
            del self._sent[id_]
        self._sent.update(sent)
