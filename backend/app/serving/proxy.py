"""A proxy that opens an approved outside port only as far as it was approved."""
from __future__ import annotations

import asyncio
import errno
import ipaddress
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from app.aio import end_tasks

log = logging.getLogger(__name__)


@dataclass
class Exposure:
    port: int  # the outside port
    reach: Literal["machine", "home"]
    target: int  # the service's loopback port


_PRIVATE = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]


def _is_private_v4(a: str) -> bool:
    try:
        ip = ipaddress.ip_address(a)
    except ValueError:
        return False
    return ip.version == 4 and any(ip in n for n in _PRIVATE)


def bind_hosts(reach: str, addresses: list[str]) -> list[str]:
    """Loopback always; for "home" also every private IPv4 address. Never wildcard or public."""
    hosts = ["127.0.0.1"]
    if reach != "home":
        return hosts
    for a in addresses:
        if _is_private_v4(a) and a not in hosts:
            hosts.append(a)
    return hosts


def _peer(writer: asyncio.StreamWriter) -> str:
    peer = writer.get_extra_info("peername")
    if isinstance(peer, (tuple, list)) and len(peer) >= 2:
        host = f"[{peer[0]}]" if ":" in str(peer[0]) else peer[0]
        return f"{host}:{peer[1]}"
    return str(peer)


class ReachProxy:
    def __init__(self, exposure: Exposure, hosts: list[str], on_connection: Callable[[], None],
                 on_peer: Callable[[str], None] | None = None):
        self.exposure = exposure
        self.hosts = hosts
        self.on_connection = on_connection
        self.on_peer = on_peer  # told each connection's peer as "host:port"
        self.count = 0
        self._servers: list[asyncio.base_events.Server] = []
        self._writers: set[asyncio.StreamWriter] = set()
        self._tasks: set[asyncio.Task] = set()

    async def start(self) -> None:
        for host in self.hosts:
            if host != "127.0.0.1" and not _is_private_v4(host):
                raise ValueError(f"refusing to bind {host}: not loopback or a private IPv4 address")
        port = self.exposure.port
        for host in self.hosts:
            try:
                self._servers.append(await asyncio.start_server(self._handle, host, port))
            except OSError as e:
                await self.stop()
                if e.errno == errno.EADDRINUSE:
                    raise OSError(f"port {port} is already in use on this machine") from e
                raise OSError(f"port {port} could not be opened on {host}: {e.strerror}") from e

    async def stop(self) -> None:
        servers, self._servers = self._servers, []
        for s in servers:
            s.close()
        for w in list(self._writers):
            w.close()
        tasks = list(self._tasks)
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for s in servers:
            await s.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        me = asyncio.current_task()
        if me is not None:
            self._tasks.add(me)
        self._writers.add(writer)
        self.count += 1
        up_w = None
        pipes: list[asyncio.Task] = []
        try:
            try:
                self.on_connection()
            except Exception:
                log.exception("on_connection callback failed")
            if self.on_peer is not None:
                try:
                    self.on_peer(_peer(writer))
                except Exception:
                    log.exception("on_peer callback failed")
            try:
                up_r, up_w = await asyncio.open_connection("127.0.0.1", self.exposure.target)
            except OSError:
                return
            self._writers.add(up_w)
            pipes = [asyncio.ensure_future(self._pipe(reader, up_w)),
                     asyncio.ensure_future(self._pipe(up_r, writer))]
            await asyncio.gather(*pipes)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            for w in (writer, up_w):
                if w is not None:
                    w.close()
                    self._writers.discard(w)
            try:
                await end_tasks(*pipes)
            finally:  # last, so a stop() meanwhile still waits for this connection
                if me is not None:
                    self._tasks.discard(me)

    @staticmethod
    async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        """Copy until EOF, then pass the half-close on; errors propagate to tear both down."""
        while data := await src.read(65536):
            dst.write(data)
            await dst.drain()
        if dst.can_write_eof():
            dst.write_eof()
