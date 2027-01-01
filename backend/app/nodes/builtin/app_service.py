"""The App node: runs an installed program in the sandbox as a long-lived service.

The program listens on `port` inside the sandbox; pasta forwards a free port of the host's loopback to it.
Once the app accepts connections the node hands it to the ServiceManager, which keeps the run serving,
opens the approved `expose` ports through its proxy, and turns `TEAMAI-EVENT <json>` stdout lines into
`events` downstream. Any failure before that kills the program: nothing is left running.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.nodes.base import NodeError, NodeType, Port, StorageMount, exposed_text
from app.nodes.subprocess_runner import STORAGE_CHECK_S, STORAGE_FIRST_CHECK_S, folder_growth, start_size
from app.operator.agents.server_proc import free_port
from app.nolinks import Folder, PathChanged, StoragePath, as_written, real_path
from app.sandbox import Limits, Mount, SandboxUnavailable, get_sandbox, shares_loopback
from app.sandbox.paths import SOCKET, _inside, refused_reason, socket_in, speaks
from app.nodes.builtin.service_common import POLL_S, Output, accepts, exposed_port_problems
from app.serving.proxy import Exposure

SHADOWED = ("/tmp", "/proc", "/dev")  # the sandbox's own; a mount on or above one would hide it
# Every sandbox already shows these read-only, so a program installed there may run.
SYSTEM_PROGRAM_DIRS = (("/usr/bin", "/usr/sbin", "/usr/libexec", "/bin", "/sbin") if sys.platform == "darwin"
                       else ("/usr", "/bin", "/sbin", "/lib", "/lib64"))


def _real(path: str) -> Path:
    return real_path(path)


def with_storage_paths(text: str, paths: dict[str, str]) -> str:
    """An argument or variable with each /storage/<name> as the path where the sandbox shows that folder."""
    for inside, seen in paths.items():
        if seen != inside:
            text = re.sub(r"(?<![\w.-])" + re.escape(inside) + r"(?![\w.-])", lambda _m, seen=seen: seen, text)
    return text


def _socket_in(mount: str) -> str | None:
    """Why a socket keeps this folder or file from being mounted, or None. What cannot be opened is refused when it is
    mounted."""
    try:
        if speaks(os.lstat(mount)):
            return "it is a socket or a pipe, through which the app could reach the program behind it"
        with StoragePath(mount).open() as folder:
            found = socket_in(folder)
            return SOCKET.format(found) if found else None
    except OSError:
        return None


def mount_problem(path: str, settings) -> str | None:
    """Why a host folder may not be mounted into an app, or None. Checks its real path."""
    if not Path(path).is_absolute():
        return f"mount {path}: the path must be absolute"
    try:
        real = _real(path)
    except PathChanged as exc:
        return f"mount {exc}"
    why = next((f"it would hide the sandbox's own {d}" for d in SHADOWED if _inside(_real(d), real)), None)
    if why is None:
        why = refused_reason(real, settings)
    return f"mount {path}: {why}" if why else None


def program_problem(program: str, settings) -> str | None:
    """Why a program may not run as an app, or None: its real folder passes the path guard, unless it is
    the backend's own interpreter or in a system folder every sandbox shows read-only."""
    if not Path(program).is_absolute():
        return "program must be an absolute path"
    try:
        real = _real(program)
    except PathChanged as exc:
        return f"program {exc}"
    if real == _real(sys.executable) or any(_inside(real.parent, _real(d)) for d in SYSTEM_PROGRAM_DIRS):
        return None
    why = refused_reason(real.parent, settings)
    return f"program {program}: {why}" if why else None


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

    Both pipes are read from the start (see Output); stdout's event lines go to `lines()`."""

    def __init__(self, spawned, address: str, watched: list[tuple[StorageMount, int]] = (),
                 folders: dict[str, Folder] | None = None):
        self.spawned = spawned
        self.addresses = {"address": address}
        self.folders = folders or {}  # of the watched mounts, open: closed by stop()
        self.failure: str | None = None  # why the app was ended from here (read by the manager)
        self._stop_scans = threading.Event()  # a scan running in its thread ends at its next folder
        self._caps = asyncio.create_task(self._watch_caps(list(watched))) if watched else None
        self.output = Output(spawned.proc.stdout, spawned.proc.stderr)

    async def _watch_caps(self, watched: list[tuple[StorageMount, int]]) -> None:
        """Every writable Storage keeps its cap for as long as the app lives: past it, the app is killed and
        `failure` says why. Ends with the app (its exit, or stop())."""
        await asyncio.sleep(STORAGE_FIRST_CHECK_S)
        while self.spawned.proc.returncode is None:
            for sm, base in watched:
                if full := await folder_growth(self.folders[sm.port], sm, base, self._stop_scans):
                    self.failure = full
                    await self.spawned.kill()
                    return
            await asyncio.sleep(STORAGE_CHECK_S)

    def lines(self) -> AsyncIterator[str]:
        return self.output.lines()

    def tail_text(self) -> str:
        return self.output.tail_text()

    async def wait_exit(self) -> int:
        return await self.spawned.proc.wait()

    async def stop(self) -> None:
        self._stop_scans.set()
        if self._caps is not None and self._caps is not asyncio.current_task():
            self._caps.cancel()
            await asyncio.gather(self._caps, return_exceptions=True)
        for folder in self.folders.values():
            folder.close()
        await self.spawned.kill()
        await self.output.drain(5)


class AppService(NodeType):
    family = "code"
    name = "app_service"
    title = "App"
    description = ("Serves an installed program (such as a packaged Streamlit app) from the sandbox for as long "
                   "as the run lives. The program must listen on 0.0.0.0:<port> inside the sandbox (only this "
                   "machine's loopback is forwarded in), on a Mac on 127.0.0.1:<port>; `address` is where this machine reaches it, and `expose` "
                   "opens it further, as far as approved. A stdout line `TEAMAI-EVENT <json>` sends that value "
                   "out of `events`. Storage folders are at /storage/<name>; on a Mac that works in `args` and "
                   "`env`, where it becomes the folder's own path.")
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

    def approval_summary(self, config):
        parts = [f"Program: {config.program}", exposed_text([(e.port, e.reach) for e in config.expose])]
        if not config.network:
            parts.append("network: off")
        return ". ".join(p for p in parts if p)

    def code_texts(self, config):
        # The real paths: a folder swapped for a link after approval needs approving again.
        return self._texts(config, [str(_real(m)) if Path(m).is_absolute() else m for m in config.mounts])

    def folders(self, config):
        return [(m, "read") for m in config.mounts]

    @staticmethod
    def _texts(config, real: list[str]) -> list[str]:
        # `linked`: as in the Storage node's text, a place that a link leads to is approved together with the link.
        linked = [[w, r] for m, r in zip(config.mounts, real, strict=True)
                  if Path(m).is_absolute() and (w := str(as_written(m))) != r]
        return [json.dumps({**config.model_dump(mode="json"), "mounts": real, **({"linked": linked} if linked else {})},
                           sort_keys=True)]

    def problems(self, config):
        from app.config import get_settings

        settings = get_settings()
        program = program_problem(config.program, settings) if config.program else None
        problems = [p for p in [program,
                                *(mount_problem(m, settings) for m in config.mounts)] if p]
        problems += exposed_port_problems(e.port for e in config.expose)
        if config.lan and not config.network:
            problems.append("lan needs network")
        return problems

    def missing(self, config):
        return [] if config.program else ["set the program the app runs (an absolute path)"]

    async def run(self, ctx, inputs, config):
        if problems := self.missing(config) + self.problems(config):
            raise NodeError("; ".join(problems))
        services = ctx.services
        if services is None:
            raise NodeError("TeamAI cannot serve apps here (no service manager)")
        storage = ctx.storage_mounts(self, config) if config.storage else []
        from app.config import get_settings

        try:
            real = [str(_real(m)) for m in config.mounts]  # resolved once: what is checked is what is mounted
        except PathChanged as exc:
            raise NodeError(f"mount {exc}") from None
        if why := next(filter(None, (mount_problem(m, get_settings()) for m in real)), None):
            raise NodeError(why)
        for m in real:
            if why := await asyncio.to_thread(_socket_in, m):
                raise NodeError(f"mount {m}: {why}")
        if real and not ctx.approved(self._texts(config, real)):  # a link put there since the gate looked
            raise NodeError("a folder this app mounts leads elsewhere than when it was approved; propose it again")
        bases: dict[tuple, int] = {}  # each folder's size when the app first got it: a restart does not begin anew
        loopback = free_port()

        async def launch() -> SandboxedApp:
            """The app spawned and listening on `loopback`; a restart launches it again the same way."""
            folders: dict[str, Folder] = {}
            try:
                watched = []
                for sm in storage:  # opened again at each launch: the owner may have made the folder anew
                    if sm.writable:
                        folder = folders[sm.port] = sm.open()
                        at = os.fstat(folder.fd)
                        key = (sm.port, at.st_dev, at.st_ino)
                        if key not in bases:
                            bases[key] = await start_size(folder, sm)
                        watched.append((sm, bases[key]))
                mounts = [Mount(Path(m), m) for m in real] + [
                    Mount(s.host.for_mount(), s.inside, s.writable, folders.get(s.port)) for s in storage]
                paths = {m.inside: get_sandbox().path_inside(m) for m in mounts[len(real):]}
                args = [with_storage_paths(a, paths) for a in config.args]
                env = {k: with_storage_paths(v, paths) for k, v in config.env.items()}
                spawned = await get_sandbox().spawn(
                    [config.program, *args], python=sys.executable, limits=Limits.parse(config.limits),
                    network=config.network, lan=config.lan, mounts=mounts, timeout_s=None, env=env,
                    inbound_ports=[(loopback, config.port)])
            except BaseException as e:
                for folder in folders.values():
                    folder.close()
                if isinstance(e, SandboxUnavailable):
                    raise NodeError(f"sandbox unavailable: {e}") from None
                raise
            app = SandboxedApp(spawned, f"http://127.0.0.1:{loopback}", watched, folders)
            try:
                await self._wait_listening(app, loopback, config)
            except BaseException:
                await asyncio.shield(app.stop())
                raise
            return app

        app = await launch()
        try:
            exposed = [Exposure(port=e.port, reach=e.reach, target=loopback) for e in config.expose]
            addresses = await services.start(ctx, app, exposed=exposed, relaunch=launch)
        except BaseException:
            await asyncio.shield(app.stop())
            raise
        # No `events` here: a value on it (even None) would launch every node wired to it. Events come
        # from the service, through the manager.
        return {"address": addresses["address"]}

    async def _wait_listening(self, app: SandboxedApp, loopback: int, config: AppConfig) -> None:
        deadline = time.monotonic() + config.start_timeout_s
        proc = app.spawned.proc
        sandbox = get_sandbox()
        listen = f"the app must listen on {getattr(sandbox, 'listen_host', '0.0.0.0')}:{config.port} inside the sandbox"
        # On a Mac the app's port is one of this computer's own, so ask there: macOS leaves a call to a port that is
        # held but not listened on without an answer, and the relay on `loopback` keeps its caller waiting meanwhile.
        port = config.port if shares_loopback(sandbox) else loopback
        while True:
            if app.failure:
                raise NodeError(app.failure)
            if proc.returncode is not None:
                await asyncio.wait(app.output.readers, timeout=2)  # the last of its output
                tail = app.output.tail_text()
                taken = hasattr(sandbox, "listen_host") and "address already in use" in tail.lower()
                raise NodeError(f"the app exited with code {proc.returncode} before it listened"
                                + (f" ({listen}: TeamAI holds that port on the other addresses)" if taken else "")
                                + (f":\n{tail}" if tail else ""))
            if await accepts(port):
                return
            if time.monotonic() >= deadline:
                tail = app.output.tail_text()
                raise NodeError(f"the app did not listen on port {config.port} within {config.start_timeout_s} s "
                                f"({listen})"
                                + (f"; its output:\n{tail}" if tail else ""))
            await asyncio.sleep(POLL_S)
