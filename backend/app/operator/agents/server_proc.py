"""Process helpers shared by the background-server adapters (OpenCode, Codex): a free port, the
OS user's processes below a sudo, the leftover-server cleanup, and the stop sequence."""

import asyncio
import logging
import os
import pwd
import signal
import socket
import sys
from pathlib import Path

from app.config import Settings
from app.operator import files, macproc

log = logging.getLogger(__name__)

STOP_GRACE_S = 5.0  # between the server's SIGTERM and its SIGKILL
KILL_WAIT_S = 5.0  # after the SIGKILL; a server still alive then is logged and left

# The owner's desktop session: the Operator user cannot open it, and a TUI that sees these tries
# the X11/Wayland clipboard and prints the refusal into its pane instead of copying with OSC 52.
DESKTOP_VARS = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XAUTHORIZATION")


def agent_env(*drop_prefixes: str, drop: set[str] | frozenset[str] = frozenset()) -> dict[str, str]:
    """The backend's env for an agent: without the given prefixes and names, or the desktop session."""
    return {k: v for k, v in os.environ.items()
            if not k.startswith(drop_prefixes) and k not in drop and k not in DESKTOP_VARS}


# What makes Claude Code bill an API key, a token or a cloud account, or talk to another endpoint,
# instead of the owner's subscription login.
BILLING_VARS = frozenset({"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"})


def _off_subscription(name: str) -> bool:
    if name in BILLING_VARS or name.startswith("CLAUDE_CODE_USE_"):  # _USE_BEDROCK, _USE_VERTEX, ...
        return True
    return name.endswith("_BASE_URL") and name.startswith(("ANTHROPIC_", "CLAUDE_"))


def subscription_env(*drop_prefixes: str) -> dict[str, str]:
    """agent_env for a Claude Code session that must run under the owner's subscription (the
    super-operator and the reviewer): no API key, no auth token, no cloud-provider switch and no
    other endpoint reaches it, whatever the backend was started with."""
    return {k: v for k, v in agent_env(*drop_prefixes).items() if not _off_subscription(k)}


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def children(pid: int) -> list[int]:
    if sys.platform == "darwin":
        return macproc.children(pid)
    try:
        return [int(p) for p in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()]
    except (OSError, ValueError):
        return []


def _pid_uid(pid: int) -> int | None:
    """The real uid of `pid`, from the `Uid:` line of /proc/<pid>/status."""
    if sys.platform == "darwin":
        proc = macproc.info(pid)
        return None if proc is None else proc.ruid
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("Uid:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def _parse_uids(status: str) -> tuple[int, int] | None:
    """(real, effective) from the `Uid:` line of a /proc/<pid>/status text."""
    for line in status.splitlines():
        if line.startswith("Uid:"):
            try:
                real, effective = line.split()[1:3]
                return int(real), int(effective)
            except ValueError:
                return None
    return None


def _pid_uids(pid: int) -> tuple[int, int] | None:
    """(real, effective)."""
    if sys.platform == "darwin":
        proc = macproc.info(pid)
        return None if proc is None else (proc.ruid, proc.euid)
    try:
        return _parse_uids(Path(f"/proc/{pid}/status").read_text())
    except OSError:
        return None


def _user_uid(os_user: str) -> int | None:
    try:
        return pwd.getpwnam(os_user).pw_uid
    except KeyError:
        return None


def user_pids(pid: int, os_user: str) -> list[int]:
    """The processes under sudo `pid` that run as `os_user`: the topmost of that user in each
    branch. Between sudo and the command there may be root's own processes (sudo-rs puts a pty
    monitor there when the command has a tty), so the direct child is not enough."""
    uid = _user_uid(os_user)
    if uid is None:
        return []
    found: list[int] = []
    todo, seen = children(pid), {pid}
    while todo:
        cur = todo.pop(0)
        if cur in seen:
            continue
        seen.add(cur)
        if _pid_uid(cur) == uid:
            found.append(cur)
        else:
            todo.extend(children(cur))
    return found


def start_time(pid: int) -> int | None:
    """Field 22 of /proc/<pid>/stat (its start, in clock ticks since boot); None when the pid is
    gone or a zombie. With the pid it names one process: a reused pid has another start.
    On macOS: microseconds since 1970."""
    if sys.platform == "darwin":
        proc = macproc.info(pid)
        return None if proc is None or proc.zombie else proc.start
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return None if fields[0] == "Z" else int(fields[19])
    except (OSError, ValueError, IndexError):
        return None


def _comm(pid: int) -> str | None:
    if sys.platform == "darwin":
        proc = macproc.info(pid)
        return None if proc is None else proc.name
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip()
    except OSError:
        return None


def is_our_server(pid: int, start: int, os_user: str | None) -> bool:
    """Whether `pid` is still the process a backend spawned as a background server: the recorded
    start, and a sudo (or sudo-rs) with effective uid root and our own real uid, so the owner
    started it. Anyone can read a pid's start time, so that alone proves nothing."""
    if pid <= 1 or not os_user or start_time(pid) != start:
        return False
    # sudo runs setuid: its real uid stays the owner's who ran it, its effective uid is root.
    return _pid_uids(pid) == (os.getuid(), 0) and _comm(pid) in ("sudo", "sudo-rs")


async def _gone(pid: int, start: int, timeout: float) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while start_time(pid) == start:
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(0.05)
    return True


async def kill_leftover_server(settings: Settings, pid: int, start: int, what: str) -> bool:
    """At boot: the server a backend that died (kill -9) left running, as its session row in
    the database names it. The OS user comes from the settings, never from the record. Each
    signal goes only to a process verified as that server (is_our_server), and only to the OS
    user's processes below its sudo, through the sudo rule. True when it is gone (its record may
    be cleared); False when it survived its SIGKILL or no OS user is set, so a later boot tries
    again."""
    os_user = settings.operator_os_user
    if start_time(pid) != start:  # gone, or the pid reused since
        return True
    if not os_user:  # no sudo rule to signal it through
        log.warning("leftover %s server pid %s kept: operator_os_user is not set", what, pid)
        return False

    async def signal_it(sig: signal.Signals) -> bool:
        if not is_our_server(pid, start, os_user):
            log.warning("leftover %s server record names pid %s, which is not the %s server "
                        "this backend started; nothing signalled", what, pid, what)
            return False
        for upid in user_pids(pid, os_user):
            await files.sudo_kill(settings, os_user, upid, sig.name.removeprefix("SIG"))
        return True

    log.warning("stopping the %s server pid %s a previous backend left running", what, pid)
    if not await signal_it(signal.SIGTERM):
        return True  # not ours: the record is dropped, nothing is signalled
    if await _gone(pid, start, STOP_GRACE_S):
        return True
    if await signal_it(signal.SIGKILL) and not await _gone(pid, start, KILL_WAIT_S):
        log.error("leftover %s server pid %s still alive; its record is kept", what, pid)
        return False
    return True


def set_dir_mode(path: Path, mode: int) -> None:
    """chmod of a directory that is never a symlink: one planted there is removed first, and the
    mode is set on the opened directory, so it cannot land on a directory of the owner's."""
    if path.is_symlink():
        path.unlink()
    path.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchmod(fd, mode)
    finally:
        os.close(fd)


def open_log(path: Path, perm: int) -> int:
    """A fresh server.log in the shared dir: a symlink or file planted there is replaced, never
    followed (O_EXCL with O_NOFOLLOW: a planted one that reappears fails the Start instead)."""
    path.unlink(missing_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, perm)
    os.fchmod(fd, perm)
    return fd


async def _exited(proc: asyncio.subprocess.Process, timeout: float) -> bool:
    try:
        await asyncio.wait_for(proc.wait(), timeout)
    except TimeoutError:
        return False
    return True


async def stop_server(settings: Settings, server: asyncio.subprocess.Process, os_user: str | None, on_gone,
                      what: str) -> None:
    """SIGTERM, a grace period, SIGKILL, a last wait. sudo runs as root, so the signals go to the
    user's own processes through the sudo rule. A server still alive at the end keeps its record
    (the next boot tries again); otherwise `on_gone` clears it."""
    async def signal_it(sig: signal.Signals) -> None:
        for pid in user_pids(server.pid, os_user):
            await files.sudo_kill(settings, os_user, pid, sig.name.removeprefix("SIG"))

    if server.returncode is None:
        await signal_it(signal.SIGTERM)
        if not await _exited(server, STOP_GRACE_S):
            await signal_it(signal.SIGKILL)
            if not await _exited(server, KILL_WAIT_S):
                log.error("%s server pid %s still alive after stop; leaving it", what, server.pid)
                return
    if on_gone is not None:
        await on_gone()
