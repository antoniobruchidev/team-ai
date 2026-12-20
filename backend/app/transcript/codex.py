"""A Codex thread's items as transcript entries, and one list kept in step with them.

Field names as a 0.169.0 app-server's `thread/resume` answered them; the values' inner shapes were
not recorded, so they are read defensively. No conversation text is ever logged, nor put in an
exception.
"""
import asyncio
import hashlib
import json
import posixpath
import re
import shlex
import time
from collections.abc import Callable, Iterable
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
_LOST = "connection lost"  # not the server's: put in the queue by `lost`
_WRAPPED = re.compile(r"\S*sh['\"]?\s+-l?c\s")  # a command that may be another one in a shell
_SHELLS = ("sh", "bash", "zsh", "dash", "ksh", "fish")
_WRAPPED_MAX = 64 * 1024  # longer ones are shown as they are: splitting them takes long
DATA_MIN = 200  # characters: a longer result without any whitespace is data, not words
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


def _unwrapped(command: object) -> str:
    """The command itself, without the shell Codex runs it in."""
    if isinstance(command, list) and all(isinstance(part, str) for part in command):
        command = shlex.join(command)
    command = _str(command)
    if len(command) <= _WRAPPED_MAX and _WRAPPED.match(command):
        try:
            parts = shlex.split(command)
        except ValueError:
            return command
        if len(parts) == 3 and posixpath.basename(parts[0]) in _SHELLS and parts[1] in ("-c", "-lc"):
            return parts[2]
    return command


def _command(item: dict) -> dict:
    command = _unwrapped(item.get("command"))
    return {"title": step_title("Bash", {"command": command}), "input": command,
            "output": _str(item.get("aggregatedOutput"))}


def _tool(item: dict) -> dict:
    """Any tool call; one of a type not known here is named by its tool, or else by its type."""
    result, error, tool = item.get("result"), item.get("error"), _str(item.get("tool"))
    said = _parts(_dict(result).get("content"))
    if isinstance(result, str) and len(result) > DATA_MIN and not re.search(r"\s", result.strip()):
        result = "[data]"
    if item.get("type") == "mcpToolCall":
        title = step_title(f"mcp__{_str(item.get('server'))}__{tool}", item.get("arguments"))
    else:
        title = (step_title(tool, item.get("arguments")) if tool.strip()
                 else re.sub(r"(?<=[a-z])(?=[A-Z])|_", " ", _str(item.get("type"))).capitalize())
    return {"title": title, "input": _json(item.get("arguments")),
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


_STEPS = {"commandExecution": _command, "mcpToolCall": _tool, "webSearch": _search, "fileChange": _files}
_HIDDEN = ("reasoning", "sleep")
_KNOWN = (*_STEPS, *_HIDDEN, "userMessage", "agentMessage", "contextCompaction")


def _state(item: dict, running: bool) -> str:
    status, code = item.get("status"), item.get("exitCode")
    if item.get("error") or (isinstance(code, int) and code != 0):
        return "failed"
    if status == "inProgress":
        return "running" if running else "failed"  # nothing will end it any more
    return _STATES.get(_str(status)) or ("running" if running else "done")


def _questions(value: object) -> str:
    asked = [q if isinstance(q, str) else next(
                 (t for k in ("title", "question", "text") if (t := _str(_dict(q).get(k))).strip()), "")
             for q in (value if isinstance(value, list) else [value])]
    return "\n".join(q for q in asked if q.strip())


def _readable(item: dict) -> bool | None:
    """Whether a message has the shape known here; None for an item that is no message."""
    if item.get("type") == "userMessage":
        content = item.get("content")
        return isinstance(content, str) or content == [] or any(
            isinstance(p.get("text"), str) or re.search("image|file", _str(p.get("type")), re.I) is not None
            for p in _dicts(content))
    if item.get("type") == "agentMessage":
        return isinstance(item.get("text"), str) or bool(_questions(item.get("questions")))
    return None


def entry_of(item: dict, *, running: bool) -> dict | None:
    """The checked entry of one item; None for one that isn't shown. `running`: it may still go on."""
    type_, id_ = _str(item.get("type")), item.get("id")
    if not isinstance(id_, str):
        return None
    unknown = bool(type_) and type_ not in _KNOWN
    if type_ in _STEPS or (unknown and (item.get("status") is not None or item.get("tool") is not None)):
        found = {"kind": "step", "state": _state(item, running), **_STEPS.get(type_, _tool)(item)}
        found.update(title=found["title"] or "Tool", input=cut(found["input"]), output=cut(found["output"]))
    else:
        if type_ == "userMessage":
            text = _parts(item.get("content"))
            found = (wake_text_entry(text.removeprefix(_WAKE_PREFIX)) if text.startswith(_WAKE_PREFIX)
                     else {"kind": "owner", "text": text})
        elif type_ == "agentMessage":
            text = _str(item.get("text"))
            asked = item.get("questions")
            found = {"kind": "say", "text": text if text.strip() else _questions(asked)}
            if isinstance(asked, list) and len(asked) == 1:  # a tap answers one question, not several
                found["ask"] = asked[0]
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


def _print(entry: dict) -> int:
    """Tells whether an entry changed. By its `repr`: `ask` is a dict, which has no hash."""
    return hash(repr(entry))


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

    def __init__(self, feed: Any, turns: Any, trouble: Callable[[str], None] = lambda kind: None) -> None:
        """`trouble`: told once, when a notification can't be converted, the error's type."""
        self._feed = feed
        self._trouble: Callable[[str], None] | None = trouble
        self._late: dict[str, _Held] = {}  # running commands with output not put yet, by entry id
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

    def lost(self) -> None:
        """The connection is gone: after what it still brought, nothing runs as far as is known."""
        if self._queue is not None:
            self._queue.put_nowait((_LOST, {}))

    def broken(self) -> None:
        self._queue = None
        self._feed.broken()

    async def load(self) -> None:
        """The history, whole, as a new list; raises when it can't be read, before anything is shown."""
        turns, self._turns = self._turns, None
        entries: dict[str, dict] = {}
        items = known = messages = readable = 0
        since = time.perf_counter()
        for turn in self._list(turns):
            id_ = _str(_dict(turn).get("id"))
            self._last_turn, self._retold = id_, []
            for item in self._list(_dict(turn).get("items")):
                fits = _readable(_dict(item))
                items += 1
                known += isinstance(_dict(item).get("id"), str) and item.get("type") in _KNOWN
                messages += fits is not None
                readable += fits is True
                entry = self._item(item, id_, _dict(turn).get("status") == "inProgress", told=False)
                if entry is not None:
                    entries[entry["id"]] = entry
                if time.perf_counter() - since > SLICE_S:
                    await asyncio.sleep(0)
                    since = time.perf_counter()
            for entry in self._end(id_, turn.get("status"), next(reversed(entries.values()), {}).get("at", 0.0)):
                entries[entry["id"]] = entry
        if (items and not known) or (messages and not readable):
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
            try:
                wait = self._show_late()
            except Exception as exc:  # noqa: BLE001 - as below
                self._skipped(exc)
                wait = None
            try:
                async with asyncio.timeout(wait):
                    method, params = await queue.get()
            except TimeoutError:
                continue
            try:
                entries = self._told(method, params)
                if entries:
                    self._feed.put(entries)
            except Exception as exc:  # noqa: BLE001 - one odd item is skipped
                self._skipped(exc)
            finally:
                queue.task_done()
            await asyncio.sleep(0)

    def _skipped(self, exc: Exception) -> None:
        if self._trouble is not None:
            trouble, self._trouble = self._trouble, None
            trouble(type(exc).__name__)

    def _show_late(self) -> float | None:
        """Puts the output held back long enough; how long until the next is due."""
        now, wait = time.monotonic(), None
        for held in list(self._late.values()):
            left = held.put_at + OUTPUT_EVERY_S - now
            if held.running is None:
                del self._late[held.id]
            elif left > 0:
                wait = left if wait is None else min(wait, left)
            else:
                self._feed.put([self._shown(held, now)])
        return wait

    def _shown(self, held: _Held, now: float) -> dict:
        """The running step with its output so far."""
        self._late.pop(held.id, None)
        held.put_at = now
        held.running = {**held.running, "output": cut(held.output)}
        held.last = _print(held.running)
        return held.running

    def _told(self, method: str, params: dict) -> list[dict]:
        if method == _LOST:
            return self._fail(held for turns in self._held.values() for held in turns.values())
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
        if not told and isinstance(item, dict) and item.get("status") is None:
            running = running and item.get("completedAtMs") is None  # it has ended, though its turn has not
        try:
            entry = entry_of(item, running=running) if isinstance(item, dict) else None
        except Exception as exc:  # noqa: BLE001 - skipped, as in `follow`
            if told:
                self._skipped(exc)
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
        if now - held.put_at < OUTPUT_EVERY_S and len(held.output) <= DETAIL_MAX:
            self._late[held.id] = held
            return None
        return self._shown(held, now)  # also once it is as long as it is shown: no more is taken

    def _end(self, turn: str, status: object, at: float) -> list[dict]:
        """What a turn's end changes. A command may go on after a turn that completed."""
        if status not in ("interrupted", "failed"):
            return []
        out = self._fail(held for turns in self._held.values() for held in turns.values() if held.turn == turn)
        if status == "interrupted":
            id_ = f"{turn}:interrupted"
            if id_ not in self._held:
                self._held[id_] = {turn: _Held(_id(id_), turn, at)}
                out.append({"id": _id(id_), "kind": "note", "at": at, "text": "Interrupted"})
        return out

    def _fail(self, ended: Iterable[_Held]) -> list[dict]:
        """The steps of these that still ran, as failed. A real end told later still corrects them."""
        out = []
        for held in ended:
            if held.running is not None:
                entry = {**held.running, "state": "failed", "output": cut(held.output)}
                held.running, held.last = None, _print(entry)
                out.append(entry)
        return out

    @staticmethod
    def _changed(held: _Held, entry: dict) -> dict | None:
        now = _print(entry)
        if now == held.last:
            return None
        held.last = now
        return entry
