from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

from app.nodes.subprocess_runner import FORWARDER, PROXY_PORT, Wires, hosts_proxy, read_tail
from app.sandbox import Limits, Mount, SandboxUnavailable, get_sandbox
from app.sandbox.core import env_interpreter_problem


# pip in a hosts-only sandbox: it has no network but loopback, so the forwarder first links 127.0.0.1:PROXY_PORT to
# the host proxy's socket, then pip runs as `python -m pip` would.
PIP_LAUNCHER = FORWARDER + r'''
import runpy as _runpy, sys as _sys
_teamai_forward(_os.environ["TEAMAI_PROXY_SOCKET"], ''' + str(PROXY_PORT) + r''')
_sys.argv = ["pip", *_sys.argv[1:]]
_runpy.run_module("pip", run_name="__main__", alter_sys=True)
'''


class EnvError(Exception):
    """Building an environment failed; the message is the installer's output."""


def pins_key(packages: list[str]) -> str:
    if not packages:
        return "base"
    return hashlib.sha256("\n".join(sorted(packages)).encode()).hexdigest()[:16]


class LibraryEnvs:
    """One virtualenv per distinct set of pinned packages; no packages means the backend's own python."""

    def __init__(
        self, root: Path, *, base_python: str = sys.executable,
        run: Callable[[list[str]], Awaitable[tuple[int, str]]] | None = None,
        timeout: float = 600,
    ) -> None:
        self.root = Path(root)
        self.base_python = base_python
        self._run = run
        self.timeout = timeout
        self._locks: dict[str, asyncio.Lock] = {}

    def _dir(self, packages: list[str]) -> Path:
        return self.root / pins_key(packages)

    def python_for(self, packages: list[str]) -> str:
        if not packages:
            return self.base_python
        return str(self._dir(packages) / "bin" / "python")

    async def _sandboxed(self, cmd: list[str], env_dir: Path, hosts: list[str] | None = None) -> tuple[int, str]:
        """Run an installer step in the sandbox, the env folder writable at its own path (a venv records absolute
        paths). Without hosts it has internet-only network; with hosts (even []) none, and reaches only those
        sites, through the host proxy (pip honours HTTPS_PROXY)."""
        env_dir.mkdir(parents=True, exist_ok=True)
        sandbox = get_sandbox()
        async with hosts_proxy(hosts, sandbox, log=lambda _m: None) as wires:
            return await self._spawn(sandbox, cmd, env_dir, hosts, wires)

    async def _spawn(self, sandbox, cmd: list[str], env_dir: Path, hosts: list[str] | None,
                     wires: Wires) -> tuple[int, str]:
        # With a port of its own the proxy is reached directly: pip needs no forwarder.
        if hosts is not None and wires.env and not wires.ports and cmd[1:3] == ["-m", "pip"]:
            cmd = [cmd[0], "-I", "-c", PIP_LAUNCHER, *cmd[3:]]
        try:
            spawned = await sandbox.spawn(
                cmd, python=self.base_python,
                limits=Limits(memory_mb=2048, tasks=128, scratch_mb=2048), network=hosts is None,
                # The data folder may be behind a link of the owner's: resolved here, as no run can write above env_dir.
                mounts=[Mount(Path(os.path.realpath(env_dir.parent)) / env_dir.name, str(env_dir), writable=True),
                        *wires.mounts], timeout_s=self.timeout,
                **({"env": wires.env} if wires.env else {}),
                **({"relay_ports": wires.ports} if wires.ports else {}))
        except SandboxUnavailable as e:
            raise EnvError(f"sandbox unavailable: {e}") from None
        proc = spawned.proc
        readers: list[asyncio.Task] = []
        try:
            if proc.stdin is not None:
                proc.stdin.close()
            readers = [asyncio.ensure_future(read_tail(s)) for s in (proc.stdout, proc.stderr) if s is not None]
            tails = await asyncio.gather(*readers)
            await proc.wait()
        except BaseException:  # timed out or cancelled: never leave the installer running
            await asyncio.shield(spawned.kill())
            for t in readers:
                t.cancel()
            await asyncio.gather(*readers, return_exceptions=True)
            await proc.wait()
            raise
        limit = await spawned.outcome()  # also resets the unit
        out = b"".join(tails).decode(errors="replace")
        if limit:
            raise EnvError(limit)
        return proc.returncode or 0, out

    async def _step(self, cmd: list[str], env_dir: Path, hosts: list[str] | None) -> tuple[int, str]:
        try:
            run = self._run(cmd) if self._run is not None else self._sandboxed(cmd, env_dir, hosts)
            return await asyncio.wait_for(run, self.timeout)
        except asyncio.TimeoutError:
            raise EnvError("timed out")

    async def ensure(self, packages: list[str], *, hosts: list[str] | None = None) -> str:
        """The interpreter for the packages, building their env when it is not ready. hosts: the installer has no
        network of its own and reaches only those sites (PYPI_SITES for pip), through the host proxy."""
        if not packages:
            return self.base_python
        key = pins_key(packages)
        env = self._dir(packages)
        async with self._locks.setdefault(key, asyncio.Lock()):
            ready = env / ".ready"
            if ready.is_file() and not ready.is_symlink() and env_interpreter_problem(env, self.base_python) is None:
                return self.python_for(packages)
            shutil.rmtree(env, ignore_errors=True)  # a dir without .ready was never finished
            self.root.mkdir(parents=True, exist_ok=True)
            try:
                code, out = await self._step([self.base_python, "-m", "venv", str(env)], env, hosts)
                if code == 0:
                    code, out = await self._step(
                        [self.python_for(packages), "-m", "pip", "install", "--no-input", *sorted(packages)], env, hosts
                    )
                if code == 0 and (why := env_interpreter_problem(env, self.base_python)):
                    code, out = 1, why  # setup code replaced an interpreter: never run it
            except BaseException:
                shutil.rmtree(env, ignore_errors=True)
                raise
            if code != 0:
                shutil.rmtree(env, ignore_errors=True)
                raise EnvError(out)
            # The installer could have planted .ready as a link to one of the owner's files.
            try:
                # A link is removed itself, never followed; a real folder is removed with its contents.
                if ready.is_dir() and not ready.is_symlink():
                    shutil.rmtree(ready)
                else:
                    ready.unlink(missing_ok=True)
                os.close(os.open(ready, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644))
            except OSError as exc:
                shutil.rmtree(env, ignore_errors=True)
                raise EnvError(f"cannot mark the environment ready: {exc}") from None
        return self.python_for(packages)

    def purge(self, keep_keys: set[str]) -> None:
        if not self.root.is_dir():
            return
        for child in self.root.iterdir():
            lock = self._locks.get(child.name)
            if lock is not None and lock.locked():
                continue  # being built right now; a later purge takes it if nothing uses it
            if child.is_dir() and child.name not in keep_keys:
                shutil.rmtree(child, ignore_errors=True)
