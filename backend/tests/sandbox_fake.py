"""Test-only sandboxes: run code directly, with no isolation (never selectable from app/)."""
from __future__ import annotations

import asyncio
import os

from app.sandbox import Limits, Mount


class PassthroughSpawned:
    def __init__(self, proc: asyncio.subprocess.Process):
        self.proc = proc

    async def kill(self) -> None:
        if self.proc.returncode is None:
            try:
                self.proc.kill()
            except ProcessLookupError:
                pass

    async def outcome(self) -> str | None:
        return None


class PassthroughSandbox:
    available = True
    reason = None
    network = True
    memory_max_mb = 12288

    async def spawn(self, argv: list[str], *, python: str, limits: Limits, network: bool, mounts: list[Mount],
                    timeout_s: float | None, env: dict[str, str] | None = None, lan: bool = False,
                    host_ports: list[int] | None = None, inbound_ports: list[int] | None = None) -> PassthroughSpawned:
        if lan and not network:
            raise ValueError("lan needs network")
        if host_ports and not network:
            raise ValueError("host_ports needs network")
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env={**os.environ, **env} if env else None)
        return PassthroughSpawned(proc)

    def path_inside(self, mount: Mount) -> str:
        """It cannot bind-mount, so code sees the host folder itself."""
        return str(mount.host)

    async def sweep(self) -> int:
        return 0

    def look_again(self) -> None:
        pass

    async def close(self) -> None:
        pass


class RecordingSandbox(PassthroughSandbox):
    """A passthrough that keeps the keyword arguments of every spawn."""

    def __init__(self):
        self.calls: list[dict] = []

    async def spawn(self, argv, **kw) -> PassthroughSpawned:
        self.calls.append(kw)
        return await super().spawn(argv, **kw)


def as_run(cmd: list[str]) -> list[str]:
    """What build_command gives, with the unit's command as systemd starts it."""
    at = cmd.index("--") + 1
    return cmd[:at] + [w.replace("$$", "$") for w in cmd[at:]]


def _keys():
    """A KeySource with no keys, for tests that build a RunManager."""
    import tempfile
    from pathlib import Path

    from app.config import Settings
    from app.providers.catalog import Catalog
    from app.providers.keys import KeySource

    d = Path(tempfile.mkdtemp())
    return KeySource(Catalog(Settings().models_yaml), d / "keys", d / ".env", environ={})
