"""The way out of a Mac sandbox with network: an HTTP proxy of the backend on this machine's loopback, one per run.

Seatbelt can open one loopback port but cannot tell the internet from the home network, so the run's own sockets
stay closed and this proxy judges every address itself, after looking the name up, and connects to the very address
it judged. It takes CONNECT to any port and plain http:// requests.

Every program on this Mac can reach the port, so each run's proxy has a password, given to the run in the address.
"""
from __future__ import annotations

import asyncio
import base64
import hmac
import ipaddress
import logging
import re
import secrets
from asyncio import StreamReader, StreamWriter
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from .command import LAN_V4, LAN_V6
from .core import SandboxUnavailable
from .hostproxy import (_NETS, CONNECT_TIMEOUT_S, HEAD_TIMEOUT, RESOLVE_TIMEOUT_S, HostProxy, _address, _embedded_v4,
                        _parse_head, _Refused, default_connect, default_resolve, relay)
from .macnet import Address, Here

log = logging.getLogger(__name__)

HEAD_MAX = 64 * 1024
MAX_CONNECTIONS = 128  # at once, per run
MAX_TRIES = 4  # addresses of one name tried in turn
_LAN = [ipaddress.ip_network(n) for n in (*LAN_V4, *LAN_V6)]
_NEVER = [n for n in _NETS if n not in _LAN]  # loopback, reserved ranges: not even with the home network open
_HOST = re.compile(r"^[A-Za-z0-9_.-]{1,254}$")
USER = "teamai"
_HOP = ("connection:", "proxy-connection:", "proxy-authorization:", "keep-alive:")


def _in(address: Address, networks) -> bool:
    return any(address in n for n in networks if n.version == address.version)


def reachable(address: Address, port: int, *, here: Here, lan: bool, host_ports: frozenset[int]) -> bool:
    """Whether a run may connect there: this machine only on its host_ports, the home network (the private
    ranges, and every network this machine is on) only with lan, the internet always."""
    if address in here.addresses or address.is_loopback:
        return port in host_ports
    if isinstance(address, ipaddress.IPv6Address):
        if address.teredo is not None:
            return False
        inner = _embedded_v4(address)
        if inner is not None and not reachable(inner, port, here=here, lan=lan, host_ports=host_ports):
            return False
    if address.is_multicast or address.is_unspecified or _in(address, _NEVER):
        return False
    return lan or not (_in(address, _LAN) or _in(address, here.networks))


def _split(target: str, default_port: int | None) -> tuple[str, int]:
    """host:port or [v6]:port; _Refused 400 when it is neither."""
    host, colon, port = target.rpartition(":")
    if target.endswith("]") or not colon:
        host, port = target, ""
    if not port and default_port is None or port and not (port.isascii() and port.isdigit() and 1 <= int(port) <= 65535):
        raise _Refused("400 Bad Request", "the target is not host:port")
    literal = host.startswith("[") and host.endswith("]")
    host = host[1:-1] if literal else host
    if literal and _address(host) is None or not literal and not _HOST.match(host):
        raise _Refused("400 Bad Request", "the target is not a host name or an address")
    return host, int(port) if port else default_port  # type: ignore[return-value]


def plain_request(head: bytes, method: str, target: str) -> tuple[str, int, bytes]:
    """The host, the port and the head to send on for a plain http:// request; the connection serves only it."""
    try:
        url = urlsplit(target)
    except ValueError:
        raise _Refused("400 Bad Request", "the address is not a URL") from None
    if url.scheme.lower() != "http" or not url.netloc:
        raise _Refused("400 Bad Request", "only CONNECT and http:// addresses are taken")
    host, port = _split(url.netloc.rpartition("@")[2], 80)
    first, *headers = head[:-4].decode("ascii").split("\r\n")
    path = (url.path or "/") + (f"?{url.query}" if url.query else "")
    kept = [h for h in headers if not h.lower().startswith(_HOP)]
    lines = [f"{method} {path} {first.rsplit(' ', 1)[1]}", *kept, "Connection: close"]
    return host, port, ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")


async def _ask_password(writer: StreamWriter) -> None:
    body = b"this proxy serves one sandboxed run, and needs the password given to it\n"
    writer.write(b'HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm="TeamAI sandbox"\r\n'
                 b"Content-Type: text/plain\r\nContent-Length: %d\r\nConnection: close\r\n\r\n" % len(body) + body)
    await writer.drain()


class NetProxy:
    def __init__(self, *, lan: bool, host_ports: list[int], here: Callable[[], Awaitable[Here]],
                 resolve: Callable[[str], Awaitable[list[str]]] = default_resolve,
                 connect: Callable[[str, int], Awaitable[tuple[StreamReader, StreamWriter]]] = default_connect) -> None:
        self._lan = lan
        self._host_ports = frozenset(host_ports)
        self._here = here
        self._resolve = resolve
        self._connect = connect
        self._tasks: set[asyncio.Task] = set()
        self._server: asyncio.AbstractServer | None = None
        self.password = secrets.token_urlsafe(32)
        self.url = ""  # with the password: for the run's environment only

    async def start(self) -> int:
        """Listen on 127.0.0.1 only; the port."""
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0, limit=HEAD_MAX)
        port = self._server.sockets[0].getsockname()[1]
        self.url = f"http://{USER}:{self.password}@127.0.0.1:{port}"
        return port

    def _knows_password(self, head: bytes) -> bool:
        given = [value.split() for name, _, value in (line.partition(b":") for line in head.split(b"\r\n")[1:])
                 if name.lower() == b"proxy-authorization"]
        if len(given) != 1 or len(given[0]) != 2 or given[0][0].lower() != b"basic":
            return False
        return hmac.compare_digest(given[0][1], base64.b64encode(f"{USER}:{self.password}".encode()))

    async def close(self) -> None:
        if self._server is None:
            return
        self._server.close()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self._server.wait_closed()
        self._server = None

    async def _serve(self, reader: StreamReader, writer: StreamWriter) -> None:
        if len(self._tasks) >= MAX_CONNECTIONS:
            writer.close()
            return
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        upstream: StreamWriter | None = None
        try:
            try:
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEAD_TIMEOUT)
            except (asyncio.LimitOverrunError, ValueError):
                await HostProxy._answer(writer, "400 Bad Request", f"the request head is over {HEAD_MAX} bytes")
                return
            except (asyncio.TimeoutError, asyncio.IncompleteReadError):
                return
            try:
                method, target = _parse_head(head)
                if not self._knows_password(head):
                    await _ask_password(writer)
                    return
                if method == "CONNECT":
                    host, port = _split(target, None)
                    first = b""
                else:
                    host, port, first = plain_request(head, method, target)
                addresses = await self._addresses(host, port)
            except _Refused as refused:
                log.info("sandbox network: %s", refused.reason)
                await HostProxy._answer(writer, refused.status, refused.reason)
                return
            for address in addresses[:MAX_TRIES]:
                try:
                    up_reader, upstream = await asyncio.wait_for(self._connect(address, port), CONNECT_TIMEOUT_S)
                    break
                except (OSError, asyncio.TimeoutError):
                    continue
            else:
                await HostProxy._answer(writer, "502 Bad Gateway", f"could not connect to {host}")
                return
            if first:
                upstream.write(first)
                await upstream.drain()
            else:
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await writer.drain()
            await relay(reader, writer, up_reader, upstream)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            for w in (writer, upstream):
                if w is not None:
                    w.close()
            self._tasks.discard(task)

    async def _addresses(self, host: str, port: int) -> list[str]:
        """The addresses of the host that the run may reach; _Refused when there is none."""
        try:
            here = await self._here()
        except SandboxUnavailable as e:
            raise _Refused("403 Forbidden", str(e)) from None
        try:
            found = await asyncio.wait_for(self._resolve(host), RESOLVE_TIMEOUT_S)
        except (OSError, UnicodeError, asyncio.TimeoutError):
            found = []
        if not found:
            raise _Refused("502 Bad Gateway", f"{host} does not resolve")
        kept = [text for text in found if (a := _address(text)) is not None
                and reachable(a, port, here=here, lan=self._lan, host_ports=self._host_ports)]
        if not kept:
            raise _Refused("403 Forbidden", f"{host} port {port} is on this machine or the home network, "
                                            "which this node may not reach")
        return kept
