"""This Mac's own addresses and the networks it is on, from ifconfig."""
from __future__ import annotations

import errno
import ipaddress
import socket
from dataclasses import dataclass

from .core import SandboxUnavailable
from .interpreter import last_line, run_helper

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network


@dataclass(frozen=True)
class Here:
    addresses: list[Address]
    networks: list[Network]
    texts: list[str]  # the addresses as given, with their interface (fe80::1%en0)


def parse_ifconfig(text: str) -> Here:
    """ValueError when the output is not ifconfig's."""
    addresses, networks, texts = [], [], []
    for words in (line.split() for line in text.splitlines()):
        if not words or words[0] not in ("inet", "inet6"):
            continue
        address = ipaddress.ip_address(words[1].split("%", 1)[0])
        if "prefixlen" in words:
            prefix = int(words[words.index("prefixlen") + 1])
        elif "netmask" in words:
            prefix = int(words[words.index("netmask") + 1], 16).bit_count()
        else:
            prefix = address.max_prefixlen
        if address not in addresses:
            addresses.append(address)
        texts.append(words[1])
        network = ipaddress.ip_network(f"{address}/{prefix}", strict=False)
        if network not in networks:
            networks.append(network)
    if not addresses:
        raise ValueError("no address in ifconfig's output")
    return Here(addresses, networks, texts)


async def here() -> Here:
    """Read now: addresses change. SandboxUnavailable when they cannot be read."""
    rc, out, err = await run_helper("/sbin/ifconfig", "-a")
    try:
        if rc != 0:
            raise ValueError(last_line(err))
        return parse_ifconfig(out)
    except (ValueError, IndexError) as e:
        raise SandboxUnavailable(f"cannot read this machine's addresses: {e}") from None


class PortHold:
    """Keeps a port on every address of this Mac but the loopback ones, without listening there: a program can
    then bind it on 127.0.0.1 only (with SO_REUSEADDR, which servers set), never where the home network gets in."""

    def __init__(self, port: int, here: Here):
        self._sockets: list[socket.socket] = []
        try:
            for text in ["0.0.0.0", "::", *(t for t in here.texts if not ipaddress.ip_address(t).is_loopback)]:
                family, _, _, _, address = socket.getaddrinfo(text, port, type=socket.SOCK_STREAM)[0]
                s = socket.socket(family, socket.SOCK_STREAM)
                self._sockets.append(s)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if family == socket.AF_INET6:
                    s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                try:
                    s.bind(address)
                except OSError as e:
                    if e.errno != errno.EADDRNOTAVAIL:  # the address went away meanwhile
                        raise
        except BaseException:
            self.release()
            raise

    def release(self) -> None:
        for s in self._sockets:
            s.close()


async def host_addresses() -> list[str]:
    """This Mac's addresses without the loopback ones."""
    return [str(a) for a in (await here()).addresses if not a.is_loopback]
