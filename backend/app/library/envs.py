from __future__ import annotations

import asyncio
import hashlib
import shutil
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path


class EnvError(Exception):
    """Building an environment failed; the message is the installer's output."""


def pins_key(packages: list[str]) -> str:
    if not packages:
        return "base"
    return hashlib.sha256("\n".join(sorted(packages)).encode()).hexdigest()[:16]


async def _run(cmd: list[str]) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    out, _ = await proc.communicate()
    return proc.returncode or 0, out.decode(errors="replace")


class LibraryEnvs:
    """One virtualenv per distinct set of pinned packages; no packages means the backend's own python."""

    def __init__(
        self, root: Path, *, base_python: str = sys.executable,
        run: Callable[[list[str]], Awaitable[tuple[int, str]]] | None = None,
    ) -> None:
        self.root = Path(root)
        self.base_python = base_python
        self._run = run or _run
        self._locks: dict[str, asyncio.Lock] = {}

    def _dir(self, packages: list[str]) -> Path:
        return self.root / pins_key(packages)

    def python_for(self, packages: list[str]) -> str:
        if not packages:
            return self.base_python
        return str(self._dir(packages) / "bin" / "python")

    async def ensure(self, packages: list[str]) -> str:
        if not packages:
            return self.base_python
        key = pins_key(packages)
        env = self._dir(packages)
        async with self._locks.setdefault(key, asyncio.Lock()):
            if (env / ".ready").exists():
                return self.python_for(packages)
            shutil.rmtree(env, ignore_errors=True)
            self.root.mkdir(parents=True, exist_ok=True)
            code, out = await self._run([self.base_python, "-m", "venv", str(env)])
            if code == 0:
                code, out = await self._run(
                    [self.python_for(packages), "-m", "pip", "install", "--no-input", *sorted(packages)]
                )
            if code != 0:
                shutil.rmtree(env, ignore_errors=True)
                raise EnvError(out)
            env.mkdir(parents=True, exist_ok=True)
            (env / ".ready").write_text("")
        return self.python_for(packages)

    def purge(self, keep_keys: set[str]) -> None:
        if not self.root.is_dir():
            return
        for child in self.root.iterdir():
            if child.is_dir() and child.name not in keep_keys:
                shutil.rmtree(child, ignore_errors=True)
