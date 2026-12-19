"""In-memory conversation lists, one per key. Never persisted or logged."""
import itertools

from app.store.bus import Bus
from app.transcript.entries import brief, clean

PAGE = 100


def _size(entry: dict) -> int:
    return sum(len(v.encode("utf-8")) for v in entry.values() if isinstance(v, str))


class _List:
    def __init__(self, epoch: int) -> None:
        self.epoch = epoch
        self.available = True
        self.trimmed = False
        self.entries: dict[str, dict] = {}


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
        if drop_from is not None:
            if drop_from in lst.entries:
                ids = list(lst.entries)
                for gone in ids[ids.index(drop_from):]:
                    del lst.entries[gone]
            lst.epoch = next(self._epochs)
        changed = []
        for raw in entries if isinstance(entries, list) else []:
            entry = clean(raw)
            if entry is not None:
                lst.entries[entry["id"]] = entry
                changed.append(entry)
        self._enforce(lst)
        if drop_from is not None:
            self.bus.publish(key, self.head(key))
        elif changed:
            self.bus.publish(key, {"type": "put", "epoch": lst.epoch, "entries": [brief(e) for e in changed]})

    def _enforce(self, lst: _List) -> None:
        total = sum(_size(e) for e in lst.entries.values())
        if total <= self.max_bytes:
            return
        for entry in lst.entries.values():
            if total <= self.max_bytes:
                return
            for field in ("input", "output"):
                if entry.get(field):
                    total -= len(entry[field].encode("utf-8"))
                    entry[field] = ""
        while total > self.max_bytes and lst.entries:
            oldest = next(iter(lst.entries))
            total -= _size(lst.entries.pop(oldest))
            lst.trimmed = True

    def broken(self, key: str) -> None:
        lst = _List(next(self._epochs))
        lst.available = False
        self._lists[key] = lst
        self.bus.publish(key, self.head(key))

    def forget(self, key: str) -> None:
        self._lists.pop(key, None)

    def page(self, key: str, before: str | None = None, limit: int = PAGE) -> dict:
        lst = self._lists.get(key)
        if lst is None:
            return {"entries": [], "more": False, "trimmed": False}
        items = list(lst.entries.values())
        end = len(items)
        if before is not None:
            if before not in lst.entries:
                return {"entries": [], "more": False, "trimmed": False}
            end = items.index(lst.entries[before])
        begin = max(0, end - limit)
        more = begin > 0
        return {"entries": [brief(e) for e in items[begin:end]], "more": more, "trimmed": lst.trimmed and not more}

    def head(self, key: str) -> dict:
        lst = self._lists.get(key)
        return {"type": "start", "epoch": lst.epoch if lst else 0, "available": bool(lst and lst.available),
                **self.page(key)}

    def step(self, key: str, id: str) -> dict:
        lst = self._lists.get(key)
        entry = lst.entries.get(id) if lst else None
        if not entry or entry["kind"] != "step":
            return {"id": id, "input": "", "output": ""}
        return {"id": id, "input": entry["input"], "output": entry["output"]}

    def epoch(self, key: str) -> int:
        lst = self._lists.get(key)
        return lst.epoch if lst else 0

    def last_say(self, key: str) -> str:
        lst = self._lists.get(key)
        for entry in reversed(list(lst.entries.values())) if lst else ():
            if entry["kind"] == "say":
                return entry["text"]
        return ""
