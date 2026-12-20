"""In-memory conversation lists, one per key. Never persisted or logged."""
import itertools
import sys
from itertools import islice
from collections import deque

from app.store.bus import Bus
from app.transcript.entries import FRAME_ENTRIES_MAX, brief, clean

PAGE = 100


# What an entry takes besides its texts: its dict, its time and its places in the indexes. Measured on
# Python 3.13: 190 to 385 bytes, by kind and by how full the indexes are.
ENTRY_COST = 400


def _size(entry: dict) -> int:
    """The memory an entry takes, rounded up. `getsizeof`, as one wide character makes the whole text wide."""
    texts = [v for v in entry.values() if isinstance(v, str)]
    if ask := entry.get("ask"):
        texts += [ask["title"], *ask["options"]]
    return ENTRY_COST + sum(map(sys.getsizeof, texts))


class _List:
    def __init__(self, epoch: int) -> None:
        self.epoch = epoch
        self.available = True
        self.trimmed = False
        self.entries: dict[str, dict] = {}
        self.total = 0  # every entry's `_size`
        self.detailed: dict[str, None] = {}  # ids still holding input/output, oldest first


class TranscriptStore:
    def __init__(self, bus: Bus, *, max_bytes: int = 16 * 1024 * 1024) -> None:
        self.bus = bus
        self.max_bytes = max_bytes
        self._lists: dict[str, _List] = {}
        self._epochs = itertools.count(1)

    def start(self, key: str) -> None:
        self._lists[key] = _List(next(self._epochs))
        self.bus.publish(key, self.head(key))

    def put(self, key: str, entries: list, drop_from: str | None = None) -> None:
        lst = self._lists.get(key)
        if lst is None:
            return
        if not lst.available:
            return
        if drop_from is not None:
            if isinstance(drop_from, str) and drop_from in lst.entries:
                ids = list(lst.entries)
                for gone in ids[ids.index(drop_from):]:
                    self._remove(lst, gone)
            lst.epoch = next(self._epochs)
        changed = []
        for raw in entries if isinstance(entries, list) else []:
            entry = clean(raw)
            if entry is not None:
                self._add(lst, entry)
                changed.append(entry)
        if lst.total > self.max_bytes:
            self._enforce(lst)
        if drop_from is not None:
            self.bus.publish(key, self.head(key))
        elif changed:
            self.bus.publish(key, {"type": "put", "epoch": lst.epoch, "entries": [brief(e) for e in changed]})

    @staticmethod
    def _add(lst: _List, entry: dict) -> None:
        old = lst.entries.get(entry["id"])
        if old is not None:
            lst.total -= _size(old)
            lst.detailed.pop(entry["id"], None)
        lst.entries[entry["id"]] = entry
        lst.total += _size(entry)
        if entry.get("input") or entry.get("output"):
            lst.detailed[entry["id"]] = None

    @staticmethod
    def _remove(lst: _List, id: str) -> None:
        lst.total -= _size(lst.entries.pop(id))
        lst.detailed.pop(id, None)

    def _enforce(self, lst: _List) -> None:
        while lst.total > self.max_bytes and lst.detailed:
            id = next(iter(lst.detailed))
            del lst.detailed[id]
            entry = lst.entries[id]
            lst.total -= _size(entry)
            entry["input"] = entry["output"] = None
            lst.total += _size(entry)
        while lst.total > self.max_bytes and lst.entries:
            self._remove(lst, next(iter(lst.entries)))
            lst.trimmed = True

    def broken(self, key: str) -> None:
        lst = _List(next(self._epochs))
        lst.available = False
        self._lists[key] = lst
        self.bus.publish(key, self.head(key))

    def forget(self, key: str) -> None:
        if self._lists.pop(key, None) is not None:
            self.bus.publish(key, self.head(key))

    def page(self, key: str, before: str | None = None, limit: int = PAGE) -> dict:
        lst = self._lists.get(key)
        if lst is None:
            return {"entries": [], "more": False, "trimmed": False}
        if before is None:
            tail = list(islice(reversed(lst.entries.values()), limit))
            tail.reverse()
            more = len(lst.entries) > len(tail)
        else:
            if not isinstance(before, str) or before not in lst.entries:
                return {"entries": [], "more": False, "trimmed": lst.trimmed}
            tail, seen = deque(maxlen=limit), 0
            for id, entry in lst.entries.items():
                if id == before:
                    break
                tail.append(entry)
                seen += 1
            more = seen > len(tail)
        return {"entries": [brief(e) for e in tail], "more": more, "trimmed": lst.trimmed and not more}

    def head(self, key: str) -> dict:
        lst = self._lists.get(key)
        return {"type": "start", "epoch": lst.epoch if lst else 0, "available": bool(lst and lst.available),
                **self.page(key)}

    def step(self, key: str, id: str) -> dict:
        """A step's details. `dropped`, only there when true: they went for the ceiling, alone or with the step."""
        lst = self._lists.get(key)
        entry = lst.entries.get(id) if lst else None
        empty = {"id": id, "input": "", "output": ""}
        dropped = {**empty, "dropped": True}
        if entry is None:
            return dropped if lst and lst.trimmed else empty
        if entry["kind"] != "step":
            return empty
        if entry["input"] is None:
            return dropped
        return {"id": id, "input": entry["input"], "output": entry["output"]}

    def epoch(self, key: str) -> int:
        lst = self._lists.get(key)
        return lst.epoch if lst else 0


class SessionFeed:
    """One agent session's hold on its workflow's list, for an adapter that reads the conversation
    itself. Closed with the session: whatever the adapter still does can't reach a later list."""

    def __init__(self, store: TranscriptStore, key: str) -> None:
        self._store: TranscriptStore | None = store
        self._key = key

    def start(self) -> None:
        if self._store is not None:
            self._store.start(self._key)

    def put(self, entries: list[dict], drop_from: str | None = None) -> None:
        for at in range(0, max(len(entries), 1), FRAME_ENTRIES_MAX):
            if self._store is not None:
                self._store.put(self._key, entries[at:at + FRAME_ENTRIES_MAX], drop_from if at == 0 else None)

    def broken(self) -> None:
        if self._store is not None:
            self._store.broken(self._key)

    def close(self) -> None:
        self._store = None
