"""A Codex thread's items as transcript entries, and one list kept in step with them.

Field names as a 0.169.0 app-server's `thread/resume` answered them; the values' inner shapes were
not recorded, so they are read defensively. No conversation text is ever logged, nor put in an
exception.
"""
import asyncio
import hashlib
import json
import posixpath
import time
from dataclasses import dataclass
from typing import Any

from app.transcript.entries import DETAIL_MAX, ID_MAX, clean, cut, step_title
from app.transcript.wake import wake_text_entry

_WAKE_PREFIX = "[harness wake] "
_STATES = {"completed": "done", "failed": "failed", "declined": "refused"}
_ENCODER = json.JSONEncoder(indent=2, ensure_ascii=False)
_STARTED, _COMPLETED, _ENDED = "item/started", "item/completed", "turn/completed"
_OUTPUT = "item/commandExecution/outputDelta"
_METHODS = (_STARTED, _COMPLETED, _ENDED, _OUTPUT)
SLICE_S = 0.01  # how long a long history is worked on before others get their turn
PUT_MAX = 500  # entries of the history put at once
OUTPUT_EVERY_S = 1.0  # between puts of a running command's growing output


class Unreadable(Exception):
    """The history isn't in a shape known here. Carries no text of it."""


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _dicts(value: object) -> list[dict]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


def _id(text: str) -> str:
    """An id an entry can have: one too long, or that can't be encoded, is replaced, not lost."""
    raw = text.encode("utf-8", "replace")
    return text if len(text) <= ID_MAX and raw.decode() == text else hashlib.sha256(raw).hexdigest()


def _at(item: dict) -> float:
    for ms in (item.get("startedAtMs"), item.get("completedAtMs")):
        if isinstance(ms, (int, float)) and 1 < ms < 1e14:
            return ms / 1000
    return 0.0


def _parts(content: object) -> str:
    """Texts as they are; anything else named in brackets."""
    if isinstance(content, str):
        return content
    return "\n".join(_str(p.get("text")) or ("" if p.get("type") == "text" else
                     "[image]" if "image" in _str(p.get("type")).lower() else "[file]") for p in _dicts(content))


def _json(value: object) -> str:
    """Written out only as far as it is shown."""
    if value is None or value == {}:
        return ""
    if isinstance(value, str):
        return value
    parts, size = [], 0
    for part in _ENCODER.iterencode(value):
        parts.append(part)
        size += len(part)
        if size > DETAIL_MAX:
            break
    return "".join(parts)


def _command(item: dict) -> dict:
    command = _str(item.get("command"))
    return {"title": step_title("Bash", {"command": command}), "input": command,
            "output": _str(item.get("aggregatedOutput"))}


def _mcp(item: dict) -> dict:
    result, error = item.get("result"), item.get("error")
    said = _parts(_dict(result).get("content"))
    return {"title": step_title(f"mcp__{_str(item.get('server'))}__{_str(item.get('tool'))}", item.get("arguments")),
            "input": _json(item.get("arguments")),
            "output": _str(_dict(error).get("message")) or _json(error) or said or _json(result)}


def _search(item: dict) -> dict:
    query = _str(item.get("query"))
    return {"title": f"Searched: {query}" if query.strip() else "Searched the web",
            "input": query if query.strip() else _json(item.get("action")), "output": _json(item.get("results"))}


def _files(item: dict) -> dict:  # not in the recorded thread: named as Codex's protocol names it
    changes = _dicts(item.get("changes"))
    paths = [p for c in changes if (p := _str(c.get("path")))]
    return {"title": "Changed " + (", ".join(map(posixpath.basename, paths)) or "files"), "input": "\n".join(paths),
            "output": "\n".join(_str(c.get("diff")) for c in changes)}


_STEPS = {"commandExecution": _command, "mcpToolCall": _mcp, "webSearch": _search, "fileChange": _files}


def _state(item: dict, running: bool) -> str:
    status, code = item.get("status"), item.get("exitCode")
    if item.get("error") or (isinstance(code, int) and code != 0):
        return "failed"
    if status == "inProgress":
        return "running" if running else "failed"  # nothing will end it any more
    return _STATES.get(_str(status)) or ("running" if running else "done")


def entry_of(item: dict, *, running: bool) -> dict | None:
    """The checked entry of one item; None for one that isn't shown. `running`: it may still go on."""
    type_, id_ = _str(item.get("type")), item.get("id")
    if not isinstance(id_, str):
        return None
    if type_ in _STEPS:
        found = {"kind": "step", "state": _state(item, running), **_STEPS[type_](item)}
        found.update(title=found["title"] or "Tool", input=cut(found["input"]), output=cut(found["output"]))
    else:
        if type_ == "userMessage":
            text = _parts(item.get("content"))
            found = (wake_text_entry(text.removeprefix(_WAKE_PREFIX)) if text.startswith(_WAKE_PREFIX)
                     else {"kind": "owner", "text": text})
        elif type_ == "agentMessage":
            found = {"kind": "say", "text": _str(item.get("text"))}
        elif type_ == "contextCompaction":  # as `fileChange`
            found = {"kind": "note", "text": "Conversation summarised"}
        else:
            return None
        if not found["text"].strip():
            return None
    return clean({**found, "id": _id(id_), "at": _at(item)})


def _same(entry: dict) -> int:
    """What two tellings of one item share, whatever became of it."""
    return hash((entry["kind"], entry.get("text"), entry.get("title"), entry.get("input")))


@dataclass
class _Held:
    """What is remembered of an entry in the list."""
    id: str
    turn: str
    at: float
    last: int = 0  # a hash of it as last put
    running: dict | None = None  # the entry, while its step runs
    output: str = ""  # a running command's output so far, as far as it is shown
    put_at: float = float("-inf")


class Conversation:
    """One thread read into a `SessionFeed`: the history it was resumed with, then the server's
    notifications. They wait in a queue of their own, so that whatever happens here holds up
    nothing else of the adapter."""

    def __init__(self, feed: Any, turns: Any) -> None:
        self._feed = feed
        self._turns = turns
        self._queue: asyncio.Queue | None = asyncio.Queue()
        self._held: dict[str, dict[str, _Held]] = {}  # item id -> turn id -> its entry
        # The history's last turn may still be running, and its items be told again. Whether they
        # then have the same ids is not recorded, so there they are also known by what they say.
        self._last_turn = ""
        self._retold: list[tuple[int, _Held]] = []
        self._begun: set[str] = set()  # ids that started since, in that turn

    def event(self, method: Any, params: dict) -> None:
        """Takes a notification of this thread; never waits and never raises."""
        if self._queue is not None and method in _METHODS:
            self._queue.put_nowait((method, params))

    def broken(self) -> None:
        self._queue = None
        self._feed.broken()

    async def load(self) -> None:
        """The history, whole, as a new list; raises when it can't be read, before anything is shown."""
        turns, self._turns = self._turns, None
        entries: dict[str, dict] = {}
        seen, known, since = 0, 0, time.perf_counter()
        for turn in self._list(turns):
            id_ = _str(_dict(turn).get("id"))
            self._last_turn, self._retold = id_, []
            for item in self._list(_dict(turn).get("items")):
                seen += 1
                known += isinstance(_dict(item).get("id"), str) and isinstance(item.get("type"), str)
                entry = self._item(item, id_, _dict(turn).get("status") == "inProgress", told=False)
                if entry is not None:
                    entries[entry["id"]] = entry
                if time.perf_counter() - since > SLICE_S:
                    await asyncio.sleep(0)
                    since = time.perf_counter()
            for entry in self._end(id_, turn.get("status"), next(reversed(entries.values()), {}).get("at", 0.0)):
                entries[entry["id"]] = entry
        if seen and not known:
            raise Unreadable
        self._feed.start()
        whole = list(entries.values())
        for n in range(0, len(whole), PUT_MAX):
            self._feed.put(whole[n:n + PUT_MAX])
            await asyncio.sleep(0)

    @staticmethod
    def _list(value: object) -> list:
        if not isinstance(value, list):
            raise Unreadable
        return value

    async def follow(self) -> None:
        """The notifications, for as long as the session lasts."""
        while self._queue is not None:
            queue = self._queue
            method, params = await queue.get()
            try:
                entries = self._told(method, params)
                if entries:
                    self._feed.put(entries)
            except Exception:  # noqa: BLE001 - one odd item is skipped; not logged, it is conversation text
                pass
            finally:
                queue.task_done()
            await asyncio.sleep(0)

    def _told(self, method: str, params: dict) -> list[dict]:
        if method == _ENDED:
            turn = _dict(params.get("turn"))
            return self._end(_str(turn.get("id")), turn.get("status"), time.time())
        turn_id = _str(params.get("turnId"))
        if method == _OUTPUT:
            entry = self._output(_str(params.get("itemId")), turn_id, _str(params.get("delta")))
        else:
            entry = self._item(params.get("item"), turn_id, method == _STARTED, told=True)
        return [entry] if entry is not None else []

    def _find(self, id_: str, turn: str) -> _Held | None:
        turns = self._held.get(id_, {})
        if turn in turns:
            return turns[turn]
        if not turn:
            return next(reversed(turns.values()), None)
        # An id used again in another turn is another item, unless the first still runs.
        return next((h for h in turns.values() if h.running is not None or not h.turn), None)

    def _item(self, item: object, turn: str, running: bool, *, told: bool) -> dict | None:
        """The entry to put for an item, if it is new or changed. `told`: by a notification."""
        try:
            entry = entry_of(item, running=running) if isinstance(item, dict) else None
        except Exception:  # noqa: BLE001 - skipped, as in `follow`
            return None
        id_ = _str(_dict(item).get("id"))
        held = self._find(id_, turn)
        if told and running and held is not None:
            return None  # its start is told after what came of it
        fresh = told and (running or id_ not in self._begun)
        if told and running and turn == self._last_turn:
            self._begun.add(id_)
        if entry is None:
            return None
        if held is None:
            held = self._told_again(entry, turn, running) if fresh else None
            if held is None:
                taken = id_ in self._held
                held = _Held(_id(f"{turn}:{id_}") if taken else entry["id"], turn, entry["at"] or time.time())
                if not told:
                    self._retold.append((_same(entry), held))
            self._held.setdefault(id_, {})[turn] = held
        entry = {**entry, "id": held.id, "at": held.at}
        if entry["kind"] == "step" and not entry["output"]:
            entry["output"] = cut(held.output)
        held.running = entry if entry.get("state") == "running" else None
        if held.running is not None:
            held.output = held.output or entry["output"]
        return self._changed(held, entry)

    def _told_again(self, entry: dict, turn: str, running: bool) -> _Held | None:
        """The history's entry for an item told under another id: a start of one still running
        there, or the end of one whose start was not told since."""
        if turn != self._last_turn:
            return None
        for n, (same, held) in enumerate(self._retold):
            if same == _same(entry) and (held.running is not None or not running):
                del self._retold[n]
                return held
        return None

    def _output(self, id_: str, turn: str, text: str) -> dict | None:
        held = self._find(id_, turn)
        if held is None or held.running is None or not text or len(held.output) > DETAIL_MAX:
            return None
        held.output = (held.output + text)[:DETAIL_MAX + 1]
        now = time.monotonic()
        if now - held.put_at < OUTPUT_EVERY_S:
            return None
        held.put_at = now
        held.running = {**held.running, "output": cut(held.output)}
        return self._changed(held, held.running)

    def _end(self, turn: str, status: object, at: float) -> list[dict]:
        """What a turn's end changes. A command may go on after a turn that completed."""
        if status not in ("interrupted", "failed"):
            return []
        out = []
        for turns in self._held.values():
            for held in turns.values():
                if held.turn == turn and held.running is not None:
                    entry, held.running = {**held.running, "state": "failed", "output": cut(held.output)}, None
                    out.append(self._changed(held, entry))
        if status == "interrupted":
            id_ = f"{turn}:interrupted"
            if id_ not in self._held:
                self._held[id_] = {turn: _Held(_id(id_), turn, at)}
                out.append({"id": _id(id_), "kind": "note", "at": at, "text": "Interrupted"})
        return [e for e in out if e is not None]

    @staticmethod
    def _changed(held: _Held, entry: dict) -> dict | None:
        now = hash(tuple(entry.values()))
        if now == held.last:
            return None
        held.last = now
        return entry
