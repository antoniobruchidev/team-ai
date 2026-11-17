from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

_PRIVATE = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")]
_LOCAL_SUFFIXES = (".lan", ".local", ".internal")


def is_local_url(url: str | None) -> bool:
    """True when the URL points at this machine or a private network."""
    if not url:
        return False
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return False
    if not host:
        return False
    host = host.lower().rstrip(".")
    if host == "localhost" or host.endswith(_LOCAL_SUFFIXES):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or any(ip.version == n.version and ip in n for n in _PRIVATE)
