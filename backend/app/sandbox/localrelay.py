"""How a run reaches its local services: one unix socket per service, each piped to that service's host:port and
nothing else.

The sockets' folder is mounted into the sandbox and each one is exposed there on a loopback port. The relay
connects to the configured address as given (no name resolution) as soon as a client arrives, before reading any
of its bytes; it never looks at what flows through. A connection that fails is just closed.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import os
from asyncio import StreamReader, StreamWriter
from collections.abc import Awaitable, Callable
from pathlib import Path

from app.sandbox.hostproxy import default_connect, relay

MAX_CONNECTIONS = 32  # open at once, per relay, over all its targets
CONNECT_TIMEOUT_S = 10.0


class LocalRelay:
    def __init__(self, targets: list[tuple[str, int]], *, log: Callable[[str], None],
                 connect: Callable[[str, int], Awaitable[tuple[StreamReader, StreamWriter]]] = default_connect,
                 max_connections: int | None = None) -> None:
        self._max = MAX_CONNECTIONS if max_connections is None else max_connections
        self._targets = list(targets)
        self._log = log
        self._connect = connect
        self._refused: set[int] = set()  # targets whose refusal was logged
        self._tasks: set[asyncio.Task] = set()
        self._servers: list[asyncio.AbstractServer] = []
        self._paths: list[Path] = []

    async def start(self, folder: Path) -> list[Path]:
        """One socket per target, 0.sock, 1.sock, ... in target order."""
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
        for index in range(len(self._targets)):
            path = folder / f"{index}.sock"
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
            self._servers.append(await asyncio.start_unix_server(functools.partial(self._serve, index), path=str(path)))
            self._paths.append(path)
        return list(self._paths)

    async def listen(self, ports: list[int] | None = None) -> list[int]:
        """One port of this machine's loopback per target, in target order, instead of sockets: `ports`, or free ones."""
        found = []
        for index in range(len(self._targets)):
            server = await asyncio.start_server(functools.partial(self._serve, index), "127.0.0.1",
                                                ports[index] if ports else 0)
            self._servers.append(server)
            found.append(server.sockets[0].getsockname()[1])
        return found

    async def close(self) -> None:
        for server in self._servers:
            server.close()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for server in self._servers:
            await server.wait_closed()
        self._servers = []
        for path in self._paths:
            with contextlib.suppress(FileNotFoundError):
                path.unlink()
        self._paths = []

    async def _serve(self, index: int, reader: StreamReader, writer: StreamWriter) -> None:
        if len(self._tasks) >= self._max:
            writer.close()
            return
        task = asyncio.current_task()
        self._tasks.add(task)
        upstream: StreamWriter | None = None
        try:
            host, port = self._targets[index]
            try:
                up_reader, upstream = await asyncio.wait_for(self._connect(host, port), CONNECT_TIMEOUT_S)
            except (OSError, asyncio.TimeoutError):
                if index not in self._refused:
                    self._refused.add(index)
                    self._log(f"local: {host}:{port} refused the connection")
                return
            await relay(reader, writer, up_reader, upstream)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            for w in (writer, upstream):
                if w is not None:
                    w.close()
            self._tasks.discard(task)
