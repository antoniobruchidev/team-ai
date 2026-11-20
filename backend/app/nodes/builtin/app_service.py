"""The App node: runs an installed program in the sandbox as a long-lived service.

The program listens on `port` inside the sandbox; pasta forwards a free port of the host's loopback to it.
Once the app accepts connections the node hands it to the ServiceManager, which keeps the run serving,
opens the approved `expose` ports through its proxy, and turns `TEAMAI-EVENT <json>` stdout lines into
`events` downstream. Any failure before that kills the program: nothing is left running.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import time
from collections import deque
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.nodes.base import NodeError, NodeType, Port
from app.operator.agents.server_proc import free_port
from app.sandbox import Limits, Mount, SandboxUnavailable, get_sandbox
from app.serving.manager import EVENT_PREFIX
from app.serving.proxy import Exposure

HARNESS_PORTS = (7440, 7441)  # TeamAI's own backend and web ports
PROBE_S = 0.5  # how long a probe connection must stay open to count as the app's
POLL_S = 0.2
LINE_MAX = 1024 * 1024  # a longer stdout line is skipped
TAIL_CHARS = 2000  # of the app's output kept for error messages
EVENT_QUEUE = 1000


class Expose(BaseModel):
    port: int  # the outside port
    reach: Literal["machine", "home"]


class AppConfig(BaseModel):
    program: str = ""  # an absolute path
    args: list[str] = []
    env: dict[str, str] = {}
    port: int = Field(8501, ge=1, le=65535)  # where it listens inside the sandbox
    expose: list[Expose] = []
    network: bool = False
    lan: bool = False  # the home network; only with network
    limits: dict = {}
    start_timeout_s: int = Field(60, ge=1)
    mounts: list[str] = []  # absolute host directories it needs, read-only (its install dir)
    storage: list[str] = []  # names of storage input ports, mounted at /storage/<name>

    @field_validator("limits")
    @classmethod
    def _limits(cls, v: dict) -> dict:
        Limits.parse(v)
        return v

    @field_validator("storage")
    @classmethod
    def _storage(cls, v: list[str]) -> list[str]:
        if not all(n.isidentifier() for n in v):
            raise ValueError("storage names must be identifiers")
        if len(set(v)) != len(v):
            raise ValueError("storage names must be unique")
        return v


class SandboxedApp:
    """The spawned program as a Service: its stdout lines, its exit, and a stop that kills it.

    Both pipes are read from the start, so the app never blocks on a full pipe. stdout's event lines are
    queued for `lines()`; everything else, and stderr, only feeds the tail kept for error messages."""

    def __init__(self, spawned, address: str):
        self.spawned = spawned
        self.addresses = {"address": address}
        self.tail: deque[str] = deque()
        self._tail_len = 0
        self._events: asyncio.Queue = asyncio.Queue(EVENT_QUEUE)
        self._readers = [asyncio.create_task(self._read(spawned.proc.stdout, events=True)),
                         asyncio.create_task(self._read(spawned.proc.stderr, events=False))]

    def _keep(self, line: str) -> None:
        self.tail.append(line)
        self._tail_len += len(line)
        while self._tail_len > TAIL_CHARS and len(self.tail) > 1:
            self._tail_len -= len(self.tail.popleft())

    def tail_text(self) -> str:
        return "\n".join(self.tail).strip()[-TAIL_CHARS:]

    async def _read(self, stream, *, events: bool) -> None:
        pending, skipping = bytearray(), False
        try:
            while chunk := await stream.read(65536):
                pending += chunk
                while (i := pending.find(b"\n")) >= 0:
                    raw, pending = bytes(pending[:i]), pending[i + 1:]
                    if skipping:
                        skipping = False
                        continue
                    await self._line(raw.decode(errors="replace").rstrip("\r"), events)
                if len(pending) > LINE_MAX:
                    pending, skipping = bytearray(), True
            if pending and not skipping:
                await self._line(pending.decode(errors="replace"), events)
        except Exception as e:  # noqa: BLE001 - the stream broke: lines() raises it for the manager
            if events:
                await self._events.put(e)
            return
        finally:
            if events:
                with contextlib.suppress(asyncio.QueueFull):
                    self._events.put_nowait(None)

    async def _line(self, line: str, events: bool) -> None:
        if events and line.startswith(EVENT_PREFIX):
            await self._events.put(line)
        else:
            self._keep(line)

    async def lines(self) -> AsyncIterator[str]:
        while True:
            item = await self._events.get()
            if item is None:
                return
            if isinstance(item, Exception):
                raise item
            yield item

    async def wait_exit(self) -> int:
        return await self.spawned.proc.wait()

    async def stop(self) -> None:
        await self.spawned.kill()
        _, waiting = await asyncio.wait(self._readers, timeout=5)
        for t in waiting:
            t.cancel()


async def _accepts(port: int) -> bool:
    """The app accepts on the host's loopback port. pasta itself listens there from the start and closes a
    connection at once while nothing listens inside, so a connection counts only when it stays open (or
    the app speaks first)."""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 2)
    except (OSError, asyncio.TimeoutError):
        return False
    try:
        data = await asyncio.wait_for(reader.read(1), PROBE_S)
        return bool(data)  # b"": pasta closed it
    except asyncio.TimeoutError:
        return True  # held open: the app has it
    except OSError:
        return False  # reset: nothing inside took it
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()


class AppService(NodeType):
    family = "code"
    name = "app_service"
    title = "App"
    description = ("Serves an installed program (such as a packaged Streamlit app) from the sandbox for as long "
                   "as the run lives. The program must listen on 0.0.0.0:<port> inside the sandbox (only this "
                   "machine's loopback is forwarded in); `address` is where this machine reaches it, and `expose` "
                   "opens it further, as far as approved. A stdout line `TEAMAI-EVENT <json>` sends that value "
                   "out of `events`. Storage folders are at /storage/<name>.")
    Config = AppConfig
    ui = {"color": "#4cc38a"}

    def ports(self, config):
        config = config or AppConfig()
        return ([Port(n, "storage") for n in config.storage],
                [Port("address", "text"), Port("events", "any")])

    def network(self, config):
        return (config.network, config.lan)

    def effect(self, config):
        return "write"

    def code_texts(self, config):
        return [json.dumps(config.model_dump(mode="json"), sort_keys=True)]

    def problems(self, config):
        problems = []
        if not Path(config.program).is_absolute():
            problems.append("program must be an absolute path")
        if any(not Path(m).is_absolute() for m in config.mounts):
            problems.append("mounts must be absolute paths")
        ports = [e.port for e in config.expose]
        if len(set(ports)) != len(ports):
            problems.append("an exposed port is listed twice")
        for p in sorted(set(ports)):
            if p < 1024:
                problems.append(f"exposed port {p} is below 1024")
            elif p > 65535:
                problems.append(f"exposed port {p} is above 65535")
            elif p in HARNESS_PORTS:
                problems.append(f"exposed port {p} is TeamAI's own")
        if config.lan and not config.network:
            problems.append("lan needs network")
        return problems

    async def run(self, ctx, inputs, config):
        if problems := self.problems(config):
            raise NodeError("; ".join(problems))
        services = ctx.services
        if services is None:
            raise NodeError("TeamAI cannot serve apps here (no service manager)")
        storage = ctx.storage_mounts(self, config) if config.storage else []
        mounts = [Mount(Path(m), m) for m in config.mounts] + [Mount(s.host, s.inside, s.writable) for s in storage]
        loopback = free_port()
        try:
            spawned = await get_sandbox().spawn(
                [config.program, *config.args], python=sys.executable, limits=Limits.parse(config.limits),
                network=config.network, lan=config.lan, mounts=mounts, timeout_s=None, env=dict(config.env),
                inbound_ports=[(loopback, config.port)])
        except SandboxUnavailable as e:
            raise NodeError(f"sandbox unavailable: {e}") from None
        app = SandboxedApp(spawned, f"http://127.0.0.1:{loopback}")
        try:
            await self._wait_listening(app, loopback, config)
            exposed = [Exposure(port=e.port, reach=e.reach, target=loopback) for e in config.expose]
            addresses = await services.start(ctx, app, exposed=exposed)
        except BaseException:
            await asyncio.shield(app.stop())
            raise
        return {"address": addresses["address"], "events": None}

    async def _wait_listening(self, app: SandboxedApp, loopback: int, config: AppConfig) -> None:
        deadline = time.monotonic() + config.start_timeout_s
        proc = app.spawned.proc
        while True:
            if proc.returncode is not None:
                await asyncio.wait(app._readers, timeout=2)  # the last of its output
                tail = app.tail_text()
                raise NodeError(f"the app exited with code {proc.returncode} before it listened"
                                + (f":\n{tail}" if tail else ""))
            if await _accepts(loopback):
                return
            if time.monotonic() >= deadline:
                tail = app.tail_text()
                raise NodeError(f"the app did not listen on port {config.port} within {config.start_timeout_s} s "
                                f"(the app must listen on 0.0.0.0:{config.port} inside the sandbox)"
                                + (f"; its output:\n{tail}" if tail else ""))
            await asyncio.sleep(POLL_S)
