"""Spawns the operator under a PTY. It runs as the operator OS user through sudo."""

import asyncio
import fcntl
import logging
import os
import pty
import signal
import struct
import subprocess
import sys
import termios
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

_CHUNK = 65536
MAX_PENDING_INPUT = 4 * 1024 * 1024  # input beyond this, unread by the child, is dropped
EOF_GRACE_S = 1.0  # after the child exits, how long a surviving grandchild may hold the PTY


@dataclass
class SpawnSpec:
    slug: str
    cwd: Path
    env: dict[str, str]
    argv: list[str]  # complete; files.argv builds it
    umask: int | None = None  # the child's; None: the backend's own
    # An open handle on the directory to start in. The child fchdir()s to it, so no path is
    # resolved after the caller checked the handle; `cwd` is then only what is shown.
    cwd_fd: int | None = None


class PtyProcess:
    def __init__(self, proc: subprocess.Popen, master: int):
        self._proc = proc
        self._master: int | None = master
        self._chunks: asyncio.Queue[bytes] = asyncio.Queue()
        self._pending = bytearray()
        self._writing = False
        self._survivors = False  # EOF came, but the group may outlive it (macOS)
        self.size: tuple[int, int] | None = None  # (cols, rows) from the last resize
        os.set_blocking(master, False)
        self._loop = asyncio.get_running_loop()
        self._loop.add_reader(master, self._on_readable)
        self._watcher = self._loop.create_task(self._close_after_exit())

    @property
    def pid(self) -> int:
        return self._proc.pid

    @property
    def returncode(self) -> int | None:
        return self._proc.poll()

    def _on_readable(self) -> None:
        try:
            data = os.read(self._master, _CHUNK)
        except BlockingIOError:
            return
        except OSError:  # EIO once every slave fd is closed
            data = b""
        if data:
            self._chunks.put_nowait(data)
        else:
            # macOS takes the terminal from everybody when the session's leader exits, so EOF comes also
            # while a grandchild lives on: the watcher goes on, to kill what is left of the group.
            self._close_master(watch=sys.platform == "darwin")

    def _close_master(self, watch: bool = False) -> None:
        if self._master is None:
            return
        self._loop.remove_reader(self._master)
        if self._writing:
            self._loop.remove_writer(self._master)
            self._writing = False
        self._pending.clear()
        os.close(self._master)
        self._master = None
        self._chunks.put_nowait(b"")
        self._survivors = watch
        if not watch and self._watcher is not asyncio.current_task():
            self._watcher.cancel()

    async def _close_after_exit(self) -> None:
        """EOF normally follows the exit; a grandchild that survives holding the slave would
        keep it away for ever, so kill what is left of the group and close the master."""
        while self.alive():
            await asyncio.sleep(0.1)
        await asyncio.sleep(EOF_GRACE_S)
        if self._master is not None:
            self._signal_group(signal.SIGKILL)
            self._close_master()
        elif self._survivors:
            self._signal_group(signal.SIGKILL)

    async def read(self) -> bytes:
        """The next chunk of output; b"" at EOF, and on every call after it."""
        if self._master is None and self._chunks.empty():
            return b""
        return await self._chunks.get()

    def write(self, data: bytes) -> None:
        """Never blocks: what the PTY will not take now is queued and flushed when writable.
        Input after EOF, or beyond MAX_PENDING_INPUT, is dropped."""
        if self._master is None:
            return
        room = MAX_PENDING_INPUT - len(self._pending)
        self._pending += data[: max(room, 0)]
        if not self._writing:
            self._flush()

    def _flush(self) -> None:
        if self._master is None:
            return
        try:
            while self._pending:
                n = os.write(self._master, self._pending)
                del self._pending[:n]
        except BlockingIOError:
            pass
        except OSError:  # EIO: the child side is gone
            self._pending.clear()
        if self._pending and not self._writing:
            self._loop.add_writer(self._master, self._flush)
            self._writing = True
        elif not self._pending and self._writing:
            self._loop.remove_writer(self._master)
            self._writing = False

    def resize(self, cols: int, rows: int) -> None:
        if self._master is not None:
            fcntl.ioctl(self._master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        self.size = (cols, rows)

    def alive(self) -> bool:
        return self._proc.poll() is None

    def _signal_group(self, sig: int) -> None:
        try:
            os.killpg(self._proc.pid, sig)
        except ProcessLookupError:
            pass
        except PermissionError:  # another user's process (sudo runs as root)
            log.warning("operator pid %s: signal %s not permitted", self._proc.pid, sig)

    async def _wait_exit(self, grace_s: float | None = None) -> None:
        deadline = None if grace_s is None else self._loop.time() + grace_s
        while self.alive() and (deadline is None or self._loop.time() < deadline):
            await asyncio.sleep(0.05)

    async def terminate(self, grace_s: float = 5.0, kill: Callable[[], Awaitable[None]] | None = None,
                        hang_up: bool = False, kill_wait_s: float = 5.0) -> None:
        """SIGTERM to the process group, SIGKILL after the grace period. With `hang_up` or `kill`
        (a process of another OS user, which this one may not signal): hang up the PTY, then
        `kill()`, if given, after the grace period. Never waits more than `kill_wait_s` after
        the kill: a process still alive then is logged and left."""
        if not self.alive():
            return
        if hang_up or kill is not None:
            self._close_master()
            await self._wait_exit(grace_s)
            if self.alive() and kill is not None:
                await kill()
                await self._wait_exit(kill_wait_s)
        else:
            self._signal_group(signal.SIGTERM)
            await self._wait_exit(grace_s)
            if self.alive():
                self._signal_group(signal.SIGKILL)
                await self._wait_exit(kill_wait_s)
        if self.alive():
            log.error("operator pid %s still alive after stop; leaving it", self._proc.pid)


class Launcher:
    def spawn(self, spec: SpawnSpec) -> PtyProcess:
        master, slave = pty.openpty()
        fd = spec.cwd_fd

        def child_setup() -> None:
            if fd is not None:
                os.fchdir(fd)
            os.setsid()
            fcntl.ioctl(slave, termios.TIOCSCTTY, 0)

        try:
            proc = subprocess.Popen(
                spec.argv,
                cwd=spec.cwd if fd is None else None,
                env=spec.env,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                umask=-1 if spec.umask is None else spec.umask,
                preexec_fn=child_setup,
            )
        except BaseException:
            os.close(master)
            raise
        finally:
            os.close(slave)
        return PtyProcess(proc, master)
