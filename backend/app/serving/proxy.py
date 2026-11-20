"""A proxy that opens an approved outside port only as far as it was approved."""
from __future__ import annotations

import asyncio
import ipaddress
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal


@dataclass
class Exposure:
    port: int  # the outside port
    reach: Literal["machine", "home"]
    target: int  # the service's loopback port


def bind_hosts(reach: str, addresses: list[str]) -> list[str]:
    """Loopback always; for "home" also every private IPv4 address. Never wildcard or public."""
    hosts = ["127.0.0.1"]
    if reach != "home":
        return hosts
    for a in addresses:
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            continue
        if ip.version != 4 or ip.is_loopback or ip.is_unspecified:
            continue
        if ip in ipaddress.ip_network("10.0.0.0/8") or ip in ipaddress.ip_network("172.16.0.0/12") \
                or ip in ipaddress.ip_network("192.168.0.0/16"):
            if a not in hosts:
                hosts.append(a)
    return hosts


class ReachProxy:
    def __init__(self, exposure: Exposure, hosts: list[str], on_connection: Callable[[], None]):
        self.exposure = exposure
        self.hosts = hosts
        self.on_connection = on_connection
        self.count = 0
        self._servers: list[asyncio.base_events.Server] = []
        self._writers: set[asyncio.StreamWriter] = set()
        self._tasks: set[asyncio.Task] = set()

    async def start(self) -> None:
        try:
            for host in self.hosts:
                self._servers.append(await asyncio.start_server(self._handle, host, self.exposure.port))
        except OSError as e:
            await self.stop()
            raise OSError(f"port {self.exposure.port} is already in use on this machine") from e

    async def stop(self) -> None:
        servers, self._servers = self._servers, []
        for s in servers:
            s.close()
        for w in list(self._writers):
            w.close()
        for t in list(self._tasks):
            t.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        for s in servers:
            await s.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        self.count += 1
        try:
            self.on_connection()
            up_r, up_w = await asyncio.open_connection("127.0.0.1", self.exposure.target)
        except Exception:
            writer.close()
            self._writers.discard(writer)
            return
        self._writers.add(up_w)
        tasks = [asyncio.ensure_future(self._pipe(reader, up_w)), asyncio.ensure_future(self._pipe(up_r, writer))]
        self._tasks.update(tasks)
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._tasks.difference_update(tasks)
            for w in (writer, up_w):
                w.close()
                self._writers.discard(w)

    @staticmethod
    async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        try:
            while data := await src.read(65536):
                dst.write(data)
                await dst.drain()
        except (ConnectionError, OSError):
            pass
