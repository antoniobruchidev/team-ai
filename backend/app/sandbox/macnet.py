"""This Mac's own addresses and the networks it is on, from ifconfig."""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass

from .core import SandboxUnavailable
from .interpreter import last_line, run_helper

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network


@dataclass(frozen=True)
class Here:
    addresses: list[Address]
    networks: list[Network]


def parse_ifconfig(text: str) -> Here:
    """ValueError when the output is not ifconfig's."""
    addresses, networks = [], []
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
        network = ipaddress.ip_network(f"{address}/{prefix}", strict=False)
        if network not in networks:
            networks.append(network)
    if not addresses:
        raise ValueError("no address in ifconfig's output")
    return Here(addresses, networks)


async def here() -> Here:
    """Read now: addresses change. SandboxUnavailable when they cannot be read."""
    rc, out, err = await run_helper("/sbin/ifconfig", "-a")
    try:
        if rc != 0:
            raise ValueError(last_line(err))
        return parse_ifconfig(out)
    except (ValueError, IndexError) as e:
        raise SandboxUnavailable(f"cannot read this machine's addresses: {e}") from None


async def host_addresses() -> list[str]:
    """This Mac's addresses without the loopback ones."""
    return [str(a) for a in (await here()).addresses if not a.is_loopback]
