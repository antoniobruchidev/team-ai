"""What the service nodes (App, Docker) share: reading a service's output, the readiness probe, and the
checks on exposed outside ports."""
from __future__ import annotations

import asyncio
import contextlib
from collections import deque
from collections.abc import AsyncIterator, Iterable

from app.serving.manager import EVENT_PREFIX

HARNESS_PORTS = (7440, 7441)  # TeamAI's own backend and web ports
PROBE_S = 0.5  # how long a probe connection must stay open to count as the service's
POLL_S = 0.2
LINE_MAX = 1024 * 1024  # a longer stdout line is skipped
TAIL_CHARS = 8000  # of the service's output kept for error messages and a box agent's logs
EVENT_QUEUE = 1000


class Output:
    """A service's stdout and stderr, both read from the start so it never blocks on a full pipe.

    stdout's event lines are queued for `lines()`; everything else, and stderr, only feeds a bounded tail
    kept for error messages."""

    def __init__(self, stdout, stderr):
        self.tail: deque[str] = deque()
        self._tail_len = 0
        self._events: asyncio.Queue = asyncio.Queue(EVENT_QUEUE)
        self.readers = [asyncio.create_task(self._read(stdout, events=True)),
                        asyncio.create_task(self._read(stderr, events=False))]

    def _keep(self, line: str) -> None:
        self.tail.append(line)
        self._tail_len += len(line)
        while self._tail_len > TAIL_CHARS and len(self.tail) > 1:
            self._tail_len -= len(self.tail.popleft())

    def tail_text(self) -> str:
        return "\n".join(self.tail).strip()[-TAIL_CHARS:]

    async def _read(self, stream, *, events: bool) -> None:
        pending, skipping = bytearray(), False
        try:
            while chunk := await stream.read(65536):
                pending += chunk
                while (i := pending.find(b"\n")) >= 0:
                    raw, pending = bytes(pending[:i]), pending[i + 1:]
                    if skipping:
                        skipping = False
                        continue
                    await self._line(raw.decode(errors="replace").rstrip("\r"), events)
                if len(pending) > LINE_MAX:
                    pending, skipping = bytearray(), True
            if pending and not skipping:
                await self._line(pending.decode(errors="replace"), events)
        except Exception as e:  # noqa: BLE001 - the stream broke: lines() raises it for the manager
            if events:
                await self._events.put(e)
            return
        finally:
            if events:
                with contextlib.suppress(asyncio.QueueFull):
                    self._events.put_nowait(None)

    async def _line(self, line: str, events: bool) -> None:
        if events and line.startswith(EVENT_PREFIX):
            await self._events.put(line)
        else:
            self._keep(line)

    async def lines(self) -> AsyncIterator[str]:
        while True:
            item = await self._events.get()
            if item is None:
                return
            if isinstance(item, Exception):
                raise item
            yield item

    async def drain(self, timeout: float) -> None:
        """Wait for the last of the output; past the timeout, stop reading."""
        _, waiting = await asyncio.wait(self.readers, timeout=timeout)
        for t in waiting:
            t.cancel()


async def accepts(port: int) -> bool:
    """The service accepts on the host's loopback port. A forwarder (pasta, Podman's) may listen there from
    the start and close a connection at once while nothing listens behind it, so a connection counts only
    when it stays open (or the service speaks first)."""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 2)
    except (OSError, asyncio.TimeoutError):
        return False
    try:
        data = await asyncio.wait_for(reader.read(1), PROBE_S)
        return bool(data)  # b"": the forwarder closed it
    except asyncio.TimeoutError:
        return True  # held open: the service has it
    except OSError:
        return False  # reset: nothing behind it took it
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()


def exposed_port_problems(ports: Iterable[int]) -> list[str]:
    """Why these outside ports may not be exposed: a duplicate, a privileged port, TeamAI's own."""
    ports = list(ports)
    problems = []
    if len(set(ports)) != len(ports):
        problems.append("an exposed port is listed twice")
    for p in sorted(set(ports)):
        if p < 1024:
            problems.append(f"exposed port {p} is below 1024")
        elif p > 65535:
            problems.append(f"exposed port {p} is above 65535")
        elif p in HARNESS_PORTS:
            problems.append(f"exposed port {p} is TeamAI's own")
    return problems
