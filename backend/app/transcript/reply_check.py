"""Whether a conversation read from Claude Code's own file holds what the agent said: the sign that
the file's undocumented format is still read right."""
import asyncio
import logging

from app.transcript.entries import TEXT_MAX
from app.transcript.store import TranscriptStore

log = logging.getLogger(__name__)


class ReplyCheck:
    def __init__(self, store: TranscriptStore, *, wait_s: float = 5.0):
        self._store = store
        self.wait_s = wait_s
        self._tasks: dict[str, asyncio.Task] = {}  # one at a time per conversation

    def look_for(self, key: str, reply: str) -> None:
        """Check it in a moment. The text is only compared: never kept, never logged."""
        epoch = self._store.epoch(key)
        if key in self._tasks or not epoch or len(reply) >= TEXT_MAX:  # no list yet, or the reply was cut
            return
        task = asyncio.get_running_loop().create_task(self._check(key, epoch, reply))
        self._tasks[key] = task
        task.add_done_callback(lambda _: self._tasks.pop(key, None))

    async def _check(self, key: str, epoch: int, reply: str) -> None:
        """A reply the conversation doesn't hold by now: its file is no longer read right.
        Any recent `say` will do, not only the last: the next turn may have begun by now. A list
        begun again meanwhile is not judged, since it may still be on its way."""
        await asyncio.sleep(self.wait_s)
        head = self._store.head(key)
        if head["epoch"] != epoch or not head["available"]:
            return
        reply = " ".join(reply.split())
        says = (" ".join(e["text"].split()) for e in head["entries"] if e["kind"] == "say")
        if not any(say and say in reply for say in says):
            log.warning("%s: a reply is missing from its conversation; shown as unavailable", key)
            self._store.broken(key)
