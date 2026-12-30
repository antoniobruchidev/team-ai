"""What every sandbox shares: limits, mounts, and the protocol code nodes spawn through."""
from __future__ import annotations

import asyncio
import os
import re
import sys
import time
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from app.nolinks import PathChanged, real_path

if TYPE_CHECKING:
    from app.nolinks import Folder

CHECK_AGAIN_S = 60  # a network that failed its check is looked at again when a run or the canvas asks, at most this often
INTERPRETER = re.compile(r"python(\d+(\.\d+)?)?")  # python, python3, python3.13; not python-dotenv


def env_interpreter_problem(venv: Path, base_python: str) -> str | None:
    """Why a virtualenv's interpreters cannot be trusted, or None: every bin/python* must resolve to
    the interpreter it was made from. Installs write the env folder, so setup code could swap one."""
    base = str(real_path(base_python))
    folder = venv / "bin"
    if folder.is_symlink() or not folder.is_dir():
        return "environment has no interpreter"
    # A Mac's disk does not tell Python from python: a file of either name is the one that would run.
    known = (lambda name: name.lower()) if sys.platform == "darwin" else (lambda name: name)
    found = sorted(p for p in folder.iterdir() if INTERPRETER.fullmatch(known(p.name)))
    if not found:
        return "environment has no interpreter"
    for p in found:
        try:
            real = str(real_path(p))
        except PathChanged:
            real = ""
        if real != base:
            return f"{p.name} in the environment is not the backend's interpreter"
    return None


# Per-node upper bounds an override cannot pass.
BOUNDS = {"memory_mb": 8192, "cpus": 4.0, "tasks": 256, "scratch_mb": 4096}


@dataclass(frozen=True)
class Limits:
    memory_mb: int = 1024
    cpus: float = 1.0
    tasks: int = 64
    scratch_mb: int = 512

    def __post_init__(self) -> None:
        # The text goes into the approval hash, so Limits(cpus=2) must read like Limits.parse({"cpus": 2}).
        for f in fields(self):
            object.__setattr__(self, f.name, (float if f.name == "cpus" else int)(getattr(self, f.name)))

    @classmethod
    def parse(cls, d: dict | None) -> Limits:
        """Limits from a node config or a library spec; ValueError names the bad key."""
        if not d:
            return cls()
        values = {}
        for key, value in d.items():
            if key not in BOUNDS:
                raise ValueError(f"unknown limit {key}")
            kind = float if key == "cpus" else int
            if isinstance(value, bool) or not isinstance(value, (int, float)) or (kind is int and not float(value).is_integer()):
                raise ValueError(f"limit {key} must be a number")
            if value <= 0 or value > BOUNDS[key]:
                raise ValueError(f"limit {key} must be above 0 and at most {BOUNDS[key]}")
            values[key] = kind(value)
        return cls(**values)

    def is_default(self) -> bool:
        return self == Limits()

    def text(self) -> str:
        return ",".join(f"{f.name}={getattr(self, f.name)}" for f in fields(self))


def mb_text(mb: int) -> str:
    """512 -> '512 MB', 1024 -> '1 GB'; a size that is not whole GB stays in MB."""
    return f"{mb // 1024} GB" if mb >= 1024 and mb % 1024 == 0 else f"{mb} MB"


@dataclass(frozen=True)
class Mount:
    host: Path
    inside: str
    writable: bool = False
    # The caller's open folder, when it has one: this very folder is mounted, whatever is at `host` by then.
    folder: Folder | None = field(default=None, compare=False, repr=False)


class SandboxUnavailable(Exception):
    """The sandbox cannot run this; the message is the reason."""


class Spawned(Protocol):
    proc: asyncio.subprocess.Process

    async def kill(self) -> None:
        """Stop the run and everything it started; safe to call twice."""

    async def outcome(self) -> str | None:
        """After proc exits: the limit it hit, as the run's error text, or None."""


class Sandbox(Protocol):
    available: bool
    reason: str | None
    network: bool
    memory_max_mb: int

    async def spawn(self, argv: list[str], *, python: str, limits: Limits, network: bool, mounts: list[Mount],
                    timeout_s: float | None, env: dict[str, str] | None = None, lan: bool = False,
                    host_ports: list[int] | None = None, inbound_ports: list[int | tuple[int, int]] | None = None) -> Spawned:
        """lan=True opens the home network to a network run; host_ports opens those TCP ports of this
        machine's own addresses. With network=False either is a ValueError. timeout_s=None runs without a time
        limit. inbound_ports are forwarded from the host's loopback only; with network=False the run answers
        them and reaches nothing outbound. A plain port is the same number on both sides; a (host port,
        port inside) pair maps one to the other."""

    def path_inside(self, mount: Mount) -> str:
        """Where code finds the mount. Not always mount.inside: a Mac shows it at the host's own path."""

    async def sweep(self) -> int: ...

    def look_again(self) -> None:
        """Without a network: have it looked at again in the background, if that is due. Never waits."""

    async def close(self) -> None: ...


class NetworkLooks:
    """A network that failed its check is looked at again when a run or the canvas asks, on Linux and on a Mac."""

    network: bool

    def _start_looks(self) -> None:
        self._network_checked = time.monotonic()
        self._network_lock = asyncio.Lock()
        self._again: asyncio.Task | None = None  # see look_again

    async def _check_network(self) -> None:
        raise NotImplementedError

    async def _check_again(self) -> None:
        """The network of this computer may have changed since the last check."""
        async with self._network_lock:
            if not self.network and self._due():
                await self._check_network()
                self._network_checked = time.monotonic()

    def _due(self) -> bool:
        return time.monotonic() - self._network_checked > CHECK_AGAIN_S

    def look_again(self) -> None:
        """Start a check that is due, in the background; the next one who asks for `network` sees what it found."""
        if not self.network and self._due() and (self._again is None or self._again.done()):
            self._again = asyncio.ensure_future(self._check_again())

    async def close(self) -> None:
        if self._again is not None:
            self._again.cancel()
            await asyncio.gather(self._again, return_exceptions=True)


def shares_loopback(sandbox: object) -> bool:
    """The sandbox has no loopback of its own (a Mac): the caller's relays for a run listen on this machine's,
    and spawn takes their ports as relay_ports, the only ones the run can reach."""
    return bool(getattr(sandbox, "shares_loopback", False))


class UnavailableSandbox:
    """The sandbox failed its start check; every spawn says why."""

    available = False
    network = False
    memory_max_mb = 0

    def __init__(self, reason: str):
        self.reason = reason

    async def spawn(self, argv, *, python, limits, network, mounts, timeout_s, env=None, lan=False,
                    host_ports=None, inbound_ports=None) -> Spawned:
        if lan and not network:
            raise ValueError("lan needs network")
        if host_ports and not network:
            raise ValueError("host_ports needs network")
        raise SandboxUnavailable(self.reason)

    def path_inside(self, mount: Mount) -> str:
        return mount.inside

    async def sweep(self) -> int:
        return 0

    def look_again(self) -> None:
        pass

    async def close(self) -> None:
        pass
