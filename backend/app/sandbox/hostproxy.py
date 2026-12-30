"""The only way out of a node test's sandbox: an HTTPS CONNECT proxy on a unix socket that tunnels to port 443
of its services' sites, and only when every address the name resolves to is out on the internet.

Draft code has no network route of its own; the socket is mounted into the sandbox and exposed there on
127.0.0.1:PROXY_PORT. Anything unexpected is refused, no byte is relayed before every check passed, and the
log names hosts, never data.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import os
import re
import socket
from asyncio import StreamReader, StreamWriter
from collections.abc import Awaitable, Callable
from pathlib import Path

from app.sandbox.command import LAN_V4, LAN_V6
from app.services.sites import host_allowed

PROXY_PORT = 3128  # the loopback port code inside the sandbox talks to
SOCKET_INSIDE = "/run/teamai-proxy/proxy.sock"

HEAD_MAX = 8192
HEAD_TIMEOUT = 10.0
RESOLVE_TIMEOUT_S = 5.0
CONNECT_TIMEOUT_S = 10.0
MAX_CONNECTIONS = 32  # handled and tunnelling at once, per proxy
MAX_HOSTS = 50  # distinct hosts counted by name; the rest are folded into OTHER
MAX_NAME = 253
OVERFLOW_DRAIN_S = 1.0  # how long a refused over-cap client may take to send its head
OTHER = "(other)"
TOO_MANY = "(too many connections)"
CHUNK = 65536
HALF_CLOSED_S = 60.0  # how long the other direction may still flow once one side has finished sending

_NETS = [ipaddress.ip_network(n) for n in [
    *LAN_V4, *LAN_V6, "127.0.0.0/8", "::1/128", "0.0.0.0/8",
    "240.0.0.0/4", "255.255.255.255/32", "198.18.0.0/15", "192.0.0.0/24",  # reserved, broadcast, benchmarking
    "64:ff9b:1::/48",  # local-use NAT64: never globally reachable, whatever prefix length it embeds with
]]
# IPv6 ranges that carry an IPv4 address in their last 32 bits, judged as that address too: NAT64 and
# IPv4-compatible. 6to4 and mapped are read by ipaddress itself; Teredo is refused outright (its IPv4 is
# obfuscated and it tunnels anywhere).
_LAST_32 = [ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("::/96")]
_TOKEN = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_HOST = re.compile(r"^[A-Za-z0-9_.-]{1,254}$")


async def default_resolve(host: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(info[4][0] for info in infos))


async def default_connect(address: str, port: int) -> tuple[StreamReader, StreamWriter]:
    return await asyncio.open_connection(address, port)


class _Refused(Exception):
    def __init__(self, status: str, reason: str):
        super().__init__(reason)
        self.status = status
        self.reason = reason


def _address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    with contextlib.suppress(ValueError):
        return ipaddress.ip_address(text.split("%", 1)[0])
    return None


def _embedded_v4(address: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    if address.sixtofour is not None:
        return address.sixtofour
    if any(address in net for net in _LAST_32):
        return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return None


def _barred(address, blocked: set) -> bool:
    """Whether the address is one the tunnel may never reach. An IPv6 address that carries an IPv4 one
    (mapped, 6to4, NAT64, IPv4-compatible) is judged as that IPv4 too; Teredo never passes."""
    if isinstance(address, ipaddress.IPv6Address):
        if address.teredo is not None:
            return True
        inner = _embedded_v4(address)
        if inner is not None and _barred(inner, blocked):
            return True
    return (address in blocked or address.is_multicast or address.is_unspecified
            or any(address in net for net in _NETS if net.version == address.version))


class NotPublic(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


async def public_address(host: str, *, resolve: Callable[[str], Awaitable[list[str]]],
                         blocked: Callable[[], Awaitable[list[str]]]) -> str:
    """The first address `host` resolves to, once every one of them is out on the internet: none on
    this machine (`blocked`), its networks, loopback, multicast or unspecified. NotPublic says why not."""
    try:
        barred = {a for a in map(_address, await asyncio.wait_for(blocked(), RESOLVE_TIMEOUT_S)) if a is not None}
    except Exception:
        raise NotPublic("this machine's addresses are not known") from None
    try:
        resolved = list(await asyncio.wait_for(resolve(host), RESOLVE_TIMEOUT_S))
    except TimeoutError:
        raise NotPublic(f"cannot resolve {host}") from None
    except Exception:
        raise NotPublic(f"{host} does not resolve") from None
    if not resolved:
        raise NotPublic(f"{host} does not resolve")
    for text in resolved:
        address = _address(text)
        if address is None or _barred(address, barred):
            raise NotPublic(f"{host} resolves to an address on this machine or network")
    return resolved[0]


def _parse_head(head: bytes) -> tuple[str, str]:
    """The method and target of the request line; _Refused 400 when the head is not a well-formed request."""
    try:
        text = head.decode("ascii")
    except UnicodeDecodeError:
        raise _Refused("400 Bad Request", "the request head is not ASCII") from None
    lines = text[:-4].split("\r\n")
    if any(ch < " " and ch != "\t" or ch == "\x7f" for line in lines for ch in line):
        raise _Refused("400 Bad Request", "the request head has control characters")
    parts = lines[0].split(" ")
    if len(parts) != 3 or not _TOKEN.match(parts[0]) or not parts[1] or not re.match(r"^HTTP/1\.[01]$", parts[2]):
        raise _Refused("400 Bad Request", "the request line is not METHOD target HTTP/1.x")
    if any(":" not in line for line in lines[1:]):
        raise _Refused("400 Bad Request", "a header line has no colon")
    return parts[0], parts[1]


async def relay(reader: StreamReader, writer: StreamWriter, up_reader: StreamReader, upstream: StreamWriter,
                stats: dict[str, int] | None = None) -> None:
    """Pipe both ways; stats, when given, counts bytes_up and bytes_down. A side that finishes sending is
    passed on as an end of data (a half-close), and the other direction keeps flowing until it ends too,
    for at most HALF_CLOSED_S; an error, or an end that can't be passed on, ends both at once."""
    async def pump(src: StreamReader, dst: StreamWriter, key: str) -> bool:
        while data := await src.read(CHUNK):
            dst.write(data)
            await dst.drain()
            if stats is not None:
                stats[key] += len(data)
        if not dst.can_write_eof():
            return False
        dst.write_eof()
        return True

    pumps = [asyncio.ensure_future(pump(reader, upstream, "bytes_up")),
             asyncio.ensure_future(pump(up_reader, writer, "bytes_down"))]
    try:
        done, pending = await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
        passed_on = all(not p.cancelled() and p.exception() is None and p.result() for p in done)
        if pending and passed_on:
            await asyncio.wait(pending, timeout=HALF_CLOSED_S)
    finally:
        for p in pumps:
            p.cancel()
        await asyncio.gather(*pumps, return_exceptions=True)


class HostProxy:
    def __init__(self, sites: list[str], *, blocked: Callable[[], Awaitable[list[str]]],
                 resolve: Callable[[str], Awaitable[list[str]]] = default_resolve,
                 connect: Callable[[str, int], Awaitable[tuple[StreamReader, StreamWriter]]] = default_connect,
                 log: Callable[[str], None] = lambda m: None) -> None:
        self._sites = list(sites)
        self._blocked = blocked
        self._resolve = resolve
        self._connect = connect
        self._log = log
        self._stats: dict[str, dict[str, int]] = {}
        self._tasks: set[asyncio.Task] = set()
        self._overflow: set[asyncio.Task] = set()  # over-cap connections being answered 503, at most MAX_CONNECTIONS
        self._server: asyncio.AbstractServer | None = None
        self._path: Path | None = None

    def reached(self) -> list[dict]:
        out = []
        for host in sorted(self._stats):
            s = self._stats[host]
            entry: dict = {"host": host}
            if s["connections"]:
                entry.update(connections=s["connections"], bytes_up=s["bytes_up"], bytes_down=s["bytes_down"])
            if s["refused"]:
                entry["refused"] = s["refused"]
            out.append(entry)
        return out

    async def start(self, folder: Path) -> Path:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
        path = folder / "proxy.sock"
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        self._server = await asyncio.start_unix_server(self._serve, path=str(path), limit=HEAD_MAX)
        self._path = path
        return path

    async def listen(self) -> int:
        """Serve on a free port of this machine's loopback instead of a socket file (a Mac sandbox has no loopback
        of its own); the port."""
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0, limit=HEAD_MAX)
        return self._server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
        tasks = [*self._tasks, *self._overflow]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._server is not None:
            await self._server.wait_closed()
            self._server = None
        if self._path is not None:
            with contextlib.suppress(FileNotFoundError):
                self._path.unlink()
            self._path = None

    def _count(self, host: str) -> dict[str, int]:
        named = sum(1 for h in self._stats if h not in (OTHER, TOO_MANY))
        if host not in self._stats and host not in (OTHER, TOO_MANY) and named >= MAX_HOSTS:
            host = OTHER
        return self._stats.setdefault(host, {"connections": 0, "bytes_up": 0, "bytes_down": 0, "refused": 0})

    async def _serve(self, reader: StreamReader, writer: StreamWriter) -> None:
        task = asyncio.current_task()
        upstream: StreamWriter | None = None
        if len(self._tasks) >= MAX_CONNECTIONS:
            self._count(TOO_MANY)["refused"] += 1
            if len(self._overflow) >= MAX_CONNECTIONS:  # a flood: no answer, no drain, the descriptor goes now
                writer.close()
                return
            self._overflow.add(task)
            try:
                self._log(f"proxy refused a request: over {MAX_CONNECTIONS} connections")
                await self._answer(writer, "503 Service Unavailable", "too many connections")
                # Closing with the client's head unread resets the socket and loses the answer: discard a bounded
                # amount first.
                with contextlib.suppress(OSError, TimeoutError):
                    writer.write_eof()
                    await asyncio.wait_for(reader.read(HEAD_MAX), OVERFLOW_DRAIN_S)
            finally:
                writer.close()
                self._overflow.discard(task)
            return
        self._tasks.add(task)
        try:
            try:
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEAD_TIMEOUT)
            except (asyncio.LimitOverrunError, ValueError):
                await self._answer(writer, "400 Bad Request", f"the request head is over {HEAD_MAX} bytes")
                return
            except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError):
                return
            if len(head) > HEAD_MAX:
                await self._answer(writer, "400 Bad Request", f"the request head is over {HEAD_MAX} bytes")
                return
            host = None
            try:
                method, target = _parse_head(head)
                if method != "CONNECT":
                    raise _Refused("403 Forbidden", "only CONNECT to port 443 of a site is allowed")
                name, colon, port = target.rpartition(":")
                if not colon or not name:
                    raise _Refused("400 Bad Request", "the CONNECT target is not host:port")
                if len(name.removesuffix(".")) > MAX_NAME or any(ch == "%" or ch.isspace() or not ch.isprintable() for ch in target):
                    raise _Refused("400 Bad Request", "the CONNECT target is not host:port")
                literal = _address(name.strip("[]"))
                if literal is not None:
                    host = str(literal)
                    raise _Refused("403 Forbidden", f"{host} is an IP address: only sites are allowed")
                if not _HOST.match(name):
                    raise _Refused("400 Bad Request", "the CONNECT host is not a DNS name")
                host = name.lower().rstrip(".")
                if port != "443":
                    raise _Refused("403 Forbidden", f"{host}: only port 443 is allowed")
                if not host_allowed(host, self._sites):
                    raise _Refused("403 Forbidden", f"{host} is not one of the sites of this test")
                address = await self._check_addresses(host)
            except _Refused as refused:
                if host is not None:
                    self._count(host)["refused"] += 1
                self._log(f"proxy refused {host or 'a request'}: {refused.reason}")
                await self._answer(writer, refused.status, refused.reason)
                return
            try:
                up_reader, upstream = await asyncio.wait_for(self._connect(address, 443), CONNECT_TIMEOUT_S)
            except (OSError, asyncio.TimeoutError):
                self._log(f"proxy could not connect to {host} ({address})")
                await self._answer(writer, "502 Bad Gateway", f"could not connect to {host}")
                return
            stats = self._count(host)
            stats["connections"] += 1
            self._log(f"proxy tunnel to {host} ({address})")
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            await relay(reader, writer, up_reader, upstream, stats)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            for w in (writer, upstream):
                if w is not None:
                    w.close()
            self._tasks.discard(task)

    async def _check_addresses(self, host: str) -> str:
        """The first resolved address of the host, once every one of them is out on the internet."""
        try:
            return await public_address(host, resolve=self._resolve, blocked=self._blocked)
        except NotPublic as refused:
            raise _Refused("403 Forbidden", refused.reason) from None

    @staticmethod
    async def _answer(writer: StreamWriter, status: str, reason: str) -> None:
        body = (reason + "\n").encode("ascii", "replace")
        writer.write(f"HTTP/1.1 {status}\r\nContent-Type: text/plain\r\nContent-Length: {len(body)}\r\n"
                     f"Connection: close\r\n\r\n".encode() + body)
        with contextlib.suppress(ConnectionError):
            await writer.drain()
