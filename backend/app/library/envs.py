from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path

from app.nodes.subprocess_runner import read_tail
from app.sandbox import Limits, Mount, SandboxUnavailable, get_sandbox
from app.sandbox.core import env_interpreter_problem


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

    async def _sandboxed(self, cmd: list[str], env_dir: Path) -> tuple[int, str]:
        """Run an installer step in the sandbox: internet-only network, the env folder writable at its own path
        (a venv records absolute paths)."""
        env_dir.mkdir(parents=True, exist_ok=True)
        try:
            spawned = await get_sandbox().spawn(
                cmd, python=self.base_python,
                limits=Limits(memory_mb=2048, tasks=128, scratch_mb=2048), network=True,
                mounts=[Mount(env_dir, str(env_dir), writable=True)], timeout_s=self.timeout)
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

    async def _step(self, cmd: list[str], env_dir: Path) -> tuple[int, str]:
        try:
            run = self._run(cmd) if self._run is not None else self._sandboxed(cmd, env_dir)
            return await asyncio.wait_for(run, self.timeout)
        except asyncio.TimeoutError:
            raise EnvError("timed out")

    async def ensure(self, packages: list[str]) -> str:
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
                code, out = await self._step([self.base_python, "-m", "venv", str(env)], env)
                if code == 0:
                    code, out = await self._step(
                        [self.python_for(packages), "-m", "pip", "install", "--no-input", *sorted(packages)], env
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
