from __future__ import annotations

import ipaddress
import re
from typing import Literal

from pydantic import BaseModel, field_validator

from app.sandbox.command import LAN_V4, LAN_V6
from app.services.names import _secret_name, _slug

LOCAL_PORT_BASE = 41000
RESERVED_PORTS = frozenset({7440, 7441})
MAX_SETTINGS = 20
NOTE_MAX = 2000
SETTING_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,31}$")

TAILNET = [ipaddress.ip_network(n) for n in ("100.64.0.0/10", "fd7a:115c:a1e0::/48")]
_LAN = [ipaddress.ip_network(n) for n in (*LAN_V4, *LAN_V6)]

SettingValue = str | int | float | bool


def _split_address(text: str) -> tuple[str, int]:
    """Split "host:port" ("[v6]:port" for IPv6) into a literal IP and a port, or say what is wrong."""
    text = text.strip()
    if text.startswith("["):
        host, sep, rest = text[1:].partition("]")
        if not sep or not rest.startswith(":"):
            raise ValueError("write an IPv6 address as [address]:port")
        port_text = rest[1:]
    else:
        host, sep, port_text = text.rpartition(":")
        if not sep or ":" in host:
            raise ValueError("write the address as host:port, or [address]:port for IPv6")
    if not port_text.isascii() or not port_text.isdigit():
        raise ValueError("the port must be a number")
    port = int(port_text)
    if not 1 <= port <= 65535:
        raise ValueError("the port must be between 1 and 65535")
    if host == "localhost":
        host = "127.0.0.1"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raise ValueError(f"{host} is not an IP address: write an IP, or localhost") from None
    return str(ip), port


def _in(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, nets: list) -> bool:
    return any(ip in net for net in nets if net.version == ip.version)


def parse_address(text: str) -> tuple[str, int]:
    """Split "host:port" into a literal IP and a port on this machine or the home network, or say what is wrong."""
    host, port = _split_address(text)
    ip = ipaddress.ip_address(host)
    if not ip.is_loopback and not _in(ip, _LAN):
        raise ValueError(f"{host} is on the internet: local services are on this machine or the home network")
    if ip.is_loopback and port in RESERVED_PORTS:
        raise ValueError(f"port {port} on this machine is TeamAI itself")
    return host, port


def parse_server_address(text: str, *, home_network: bool = False) -> tuple[str, int]:
    """Like parse_address, for a service the deploy server reaches: the server itself or the tailnet
    (and the home network when home_network). Reserved loopback ports are this machine's, not checked."""
    host, port = _split_address(text)
    ip = ipaddress.ip_address(host)
    if not (ip.is_loopback or _in(ip, TAILNET) or (home_network and _in(ip, _LAN))):
        raise ValueError("the address must be on the server itself (127.0.0.1) or on the tailnet")
    return host, port


def where(host: str) -> Literal["this machine", "home network"]:
    return "this machine" if ipaddress.ip_address(host).is_loopback else "home network"


class LocalServiceFields(BaseModel):
    title: str = ""
    address: str
    note: str = ""
    settings: dict[str, SettingValue] = {}
    key: str | None = None
    test_settings: dict[str, SettingValue] = {}
    test_key: str | None = None
    tests: Literal["key", "open"] = "key"

    _key = field_validator("key", "test_key")(_secret_name)

    @field_validator("address")
    @classmethod
    def _address(cls, v: str) -> str:
        parse_address(v)
        return v

    @field_validator("settings", "test_settings")
    @classmethod
    def _settings(cls, v: dict[str, SettingValue]) -> dict[str, SettingValue]:
        if len(v) > MAX_SETTINGS:
            raise ValueError(f"at most {MAX_SETTINGS} settings")
        for name in v:
            if not SETTING_NAME.match(name):
                raise ValueError(f"setting name {name!r}: lower-case letters, digits and underscores, at most 32")
        return v

    @field_validator("note")
    @classmethod
    def _note(cls, v: str) -> str:
        if len(v) > NOTE_MAX:
            raise ValueError(f"the note is at most {NOTE_MAX} characters")
        return v

    @property
    def host(self) -> str:
        return parse_address(self.address)[0]

    @property
    def port(self) -> int:
        return parse_address(self.address)[1]


class LocalServiceInfo(LocalServiceFields):
    id: str

    _id = field_validator("id")(_slug)


class ServerServiceInfo(LocalServiceInfo):
    """A local service as a deploy server reaches it: on the server, the tailnet or the home network."""

    tests: Literal["key", "open"] = "open"

    @field_validator("address")
    @classmethod
    def _address(cls, v: str) -> str:
        parse_server_address(v, home_network=True)
        return v

    @property
    def host(self) -> str:
        return parse_server_address(self.address, home_network=True)[0]

    @property
    def port(self) -> int:
        return parse_server_address(self.address, home_network=True)[1]


def test_problem(info: LocalServiceInfo, secret_names: set[str]) -> str | None:
    if info.tests == "key" and (info.test_key is None or info.test_key not in secret_names):
        return f"{info.id} has no test key: add one in Settings → Services, or mark it open"
    if info.test_key is not None and info.test_key == info.key:
        return f"{info.id}: the test key must be a different secret from the key"
    for name in sorted(info.settings):
        if name not in info.test_settings:
            return f"{info.id}: no test setting for {name}"
    return None


test_problem.__test__ = False  # not a pytest test, whatever imports it


def run_problem(info: LocalServiceInfo, secret_names: set[str]) -> str | None:
    if info.key is not None and info.key not in secret_names:
        return f"add a key for {info.id} in Settings → Services"
    return None
