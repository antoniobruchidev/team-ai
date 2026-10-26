import asyncio


class Bus:
    """In-process fan-out: each subscriber of a key gets every payload published to it."""

    def __init__(self) -> None:
        self._subs: dict[str, set[asyncio.Queue]] = {}

    def subscribe(self, key: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._subs.setdefault(key, set()).add(q)
        return q

    def unsubscribe(self, key: str, q: asyncio.Queue) -> None:
        subs = self._subs.get(key)
        if subs is None:
            return
        subs.discard(q)
        if not subs:
            del self._subs[key]

    def publish(self, key: str, payload: dict) -> None:
        for q in list(self._subs.get(key, ())):
            q.put_nowait(payload)

    def publish_all(self, payload: dict) -> None:
        for key in list(self._subs):
            self.publish(key, payload)
