"""Which Python may run in a sandbox, and the folders it needs; the same check on Linux and macOS."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from app.nolinks import PathChanged, real_path

from .core import SandboxUnavailable, env_interpreter_problem


async def run_helper(*cmd: str, timeout: float = 30) -> tuple[int, str, str]:
    """Run a helper command; a missing binary or a hang reads as a failure. It ends with a cancel of the caller too."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    except OSError as e:
        return 127, "", str(e)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except BaseException as e:
        # Kills it and closes our ends of its pipes. wait() waits for those too, and what it started may hold them.
        proc._transport.close()
        await proc.wait()
        if not isinstance(e, asyncio.TimeoutError):
            raise
        return -1, "", f"{cmd[0]} timed out"
    return proc.returncode, out.decode(errors="replace"), err.decode(errors="replace")


def last_line(text: str) -> str:
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    return lines[-1] if lines else "no output"


class InterpreterFolders:
    """`base_python` is the only interpreter ever run outside a sandbox: the backend's own (library envs are
    made from it)."""

    base_python: str
    _python_paths: dict[str, list[Path]]

    async def python_paths(self, python: str) -> list[Path]:
        """The folders an interpreter needs, bound read-only at their own paths.

        `python` is never run here: an environment's folder is written by sandboxed installs, so its
        bin/python could be any script. It must resolve to the backend's own interpreter (checked on
        every call); that trusted interpreter is the one inspected (once), and a virtualenv's folder
        is found by its pyvenv.cfg, read as a file only."""
        try:
            real = str(real_path(python))
        except PathChanged:
            real = ""
        if real != self.base_python:
            raise SandboxUnavailable(f"{python} is not the backend's interpreter")
        venv = next((f for f in (Path(python).parent, Path(python).parent.parent) if (f / "pyvenv.cfg").is_file()),
                    None)
        if venv is not None and (why := env_interpreter_problem(venv, self.base_python)):
            raise SandboxUnavailable(why)
        if python not in self._python_paths:
            # -S: no site, so no .pth file runs here, unsandboxed.
            rc, out, err = await run_helper(self.base_python, "-I", "-S", "-c",
                                            "import sys,json;print(json.dumps([sys.prefix, sys.base_prefix]))")
            if rc != 0:
                raise SandboxUnavailable(f"cannot inspect {self.base_python}: {last_line(err)}")
            found = [Path(p) for p in json.loads(out)] + [Path(self.base_python).parent]
            if venv is not None:  # PEP 405 puts pyvenv.cfg next to bin/
                found.append(venv.absolute())
            paths: list[Path] = []
            for p in sorted(set(found), key=lambda p: len(p.parts)):
                if not any(p.is_relative_to(q) for q in paths):
                    paths.append(p)
            self._python_paths[python] = paths
        return self._python_paths[python]
