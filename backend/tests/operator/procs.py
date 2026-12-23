"""What the tests ask about processes: from /proc on Linux, from `ps` on macOS."""

import subprocess
import sys
from pathlib import Path


def _ps(*args: str) -> str:
    return subprocess.run(["/bin/ps", "-ww", *args], capture_output=True, text=True, errors="replace").stdout


def alive(pid: int) -> bool:
    """Whether `pid` runs: neither gone nor a zombie."""
    if sys.platform == "darwin":
        state = _ps("-o", "state=", "-p", str(pid)).strip()
        return bool(state) and not state.startswith("Z")
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] not in ("Z", "X")
    except (OSError, IndexError):
        return False


def cmdline(pid: int) -> str:
    if sys.platform == "darwin":
        return _ps("-o", "command=", "-p", str(pid))
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
    except OSError:
        return ""


def with_env(entry: str) -> list[int]:
    """The live processes that have `NAME=value` in their environment."""
    if sys.platform == "darwin":
        lines = (line.split(None, 1) for line in _ps("-A", "-E", "-o", "pid=,command=").splitlines())
        return [int(line[0]) for line in lines if len(line) == 2 and entry in line[1].split() and alive(int(line[0]))]
    found = []
    for d in Path("/proc").iterdir():
        if d.name.isdigit():
            try:
                if entry.encode() in (d / "environ").read_bytes().split(b"\0") and alive(int(d.name)):
                    found.append(int(d.name))
            except OSError:
                continue
    return found
