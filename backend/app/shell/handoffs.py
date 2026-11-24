"""Shell handoffs (spec Part 3): a command the Operator hands the owner, run in a PTY as the owner's
OS user (the backend's own) only after the owner presses a bare Enter.

Everything is in memory: after a restart the handoffs and their results are gone. Only the exit
status and the last TAIL_LINES visible lines are kept, never a full log.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from app.nodes.builtin.operator import SHELL
from app.operator.launcher import Launcher, PtyProcess, SpawnSpec
from app.store.bus import Bus

log = logging.getLogger(__name__)

MAX_HANDOFFS = 10  # sessions at once, across workflows; the oldest finished one is dropped first
EXPIRE_S = 3600  # a waiting handoff nobody ran
EXPIRE_EVERY_S = 60
MAX_COMMAND = 4096
MAX_REASON = 300
TAIL_LINES = 40
SCROLLBACK_BYTES = 64 * 1024
STOP_GRACE_S = 5.0
PROMPT = "Enter to run, Ctrl-C to cancel"
REMINDER = "Only Enter on its own runs the command."
SHELL_OFF = "Shell handoffs are off: set HARNESS_SHELL_HANDOFF=1 in .env and restart TeamAI."
UNKNOWN = "No such handoff: TeamAI restarted or it was dropped."
LIVE = ("waiting", "running")
_ENTERS = (b"\r", b"\n", b"\r\n")
_REFUSED_CATEGORIES = {"Cc", "Cf", "Zl", "Zp"}  # control, invisible formatting, line and paragraph separators
_KEPT_ENV = ("LANG", "DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "SSH_AUTH_SOCK")

_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?")
_CSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ESC = re.compile(r"\x1b[@-Z\\-_]?")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class HandoffRefused(Exception):
    """The handoff is not made; the message says why."""


class ShellOff(HandoffRefused):
    def __init__(self) -> None:
        super().__init__(SHELL_OFF)


class UnknownHandoff(KeyError):
    pass


def visible_tail(raw: bytes, lines: int = TAIL_LINES) -> str:
    """The last `lines` lines as a terminal would leave them, roughly: ANSI stripped, a carriage
    return overwriting its line, trailing blank lines dropped."""
    text = raw.decode("utf-8", errors="replace")
    text = _CSI.sub("", _OSC.sub("", text))
    text = _ESC.sub("", text).replace("\r\n", "\n")
    out = []
    for line in text.split("\n"):
        line = line.rstrip("\r").rsplit("\r", 1)[-1]  # a progress line keeps only its last state
        out.append(_CONTROL.sub("", line).rstrip())
    while out and not out[-1]:
        out.pop()
    return "\n".join(out[-lines:])


def _check_text(name: str, value: str, limit: int) -> None:
    if not value or not value.strip():
        raise HandoffRefused(f"The {name} is empty.")
    if len(value) > limit:
        raise HandoffRefused(f"The {name} is over {limit} characters.")
    for ch in value:
        if unicodedata.category(ch) in _REFUSED_CATEGORIES:
            raise HandoffRefused(f"The {name} has a control or invisible character (U+{ord(ch):04X}): "
                                 "what the owner is shown must be what runs. Put it on one line.")


@dataclass
class _Handoff:
    id: str
    slug: str
    command: str
    reason: str
    cwd: Path
    created_at: float  # wall time, for display
    born: float  # the service clock, for expiry
    state: str = "waiting"
    exit: int | None = None
    ended_at: float | None = None
    tail: str | None = None
    scrollback: bytearray = field(default_factory=bytearray)  # what a viewer replays
    output: bytearray = field(default_factory=bytearray)  # the process's own output, for the tail
    line: bytearray = field(default_factory=bytearray)  # typed at the Enter prompt
    attached: bool = False  # keys before the first viewer are dropped
    size: tuple[int, int] | None = None
    proc: PtyProcess | None = None
    drain: asyncio.Task | None = None
    closing: bool = False

    def as_dict(self) -> dict:
        return {"id": self.id, "slug": self.slug, "command": self.command, "reason": self.reason,
                "cwd": str(self.cwd), "state": self.state, "exit": self.exit, "created_at": self.created_at,
                "ended_at": self.ended_at, "tail": self.tail}


def without_command(h: dict) -> dict:
    """What a viewer without the unlock (or the bus, which locked devices hear) may see."""
    return {**h, "command": None, "reason": None}


class HandoffService:
    def __init__(self, launcher: Launcher, wake, workflow_bus: Bus, home: Path,
                 clock: Callable[[], float] = time.monotonic, on: Callable[[], bool] = lambda: True):
        self.launcher = launcher
        self.wake = wake  # WakeService: enqueue and mode
        self.workflow_bus = workflow_bus
        self.home = home
        self.clock = clock
        self.on = on  # whether the shell is switched on, read at each create
        self.terminal_bus = Bus()  # keyed by handoff id; payloads {"data": bytes}
        self._handoffs: dict[str, _Handoff] = {}  # in creation order

    # Reading.

    def _get(self, id: str) -> _Handoff:
        try:
            return self._handoffs[id]
        except KeyError:
            raise UnknownHandoff(id) from None

    def get(self, id: str) -> dict:
        return self._get(id).as_dict()

    def list(self, slug: str) -> list[dict]:
        return [h.as_dict() for h in self._handoffs.values() if h.slug == slug]

    # Making one.

    def _check_cwd(self, cwd: str) -> Path:
        p = Path(cwd)
        if not p.is_absolute():
            raise HandoffRefused(f"The cwd must be an absolute path inside {self.home}.")
        try:
            resolved = p.resolve(strict=True)
        except (OSError, RuntimeError):
            raise HandoffRefused(f"The cwd {cwd} does not exist.") from None
        if not resolved.is_dir():
            raise HandoffRefused(f"The cwd {cwd} is not a directory.")
        home = self.home.resolve()
        if resolved != home and home not in resolved.parents:
            raise HandoffRefused(f"The cwd {cwd} is outside the owner's home {home} (symlinks resolved).")
        return resolved

    def _make_room(self) -> None:
        if len(self._handoffs) < MAX_HANDOFFS:
            return
        finished = next((h for h in self._handoffs.values() if h.state not in LIVE), None)
        if finished is None:
            raise HandoffRefused(f"{MAX_HANDOFFS} handoffs are waiting or running: wait for one to end.")
        del self._handoffs[finished.id]

    def create(self, slug: str, command: str, reason: str, cwd: str) -> dict:
        if not self.on():
            raise ShellOff()
        _check_text("command", command, MAX_COMMAND)
        _check_text("reason", reason, MAX_REASON)
        where = self._check_cwd(cwd)
        self._make_room()
        h = _Handoff(id=secrets.token_hex(6), slug=slug, command=command, reason=reason, cwd=where,
                     created_at=time.time(), born=self.clock())
        h.scrollback += f"{reason}\r\n{command}\r\n{PROMPT}\r\n".encode()
        self._handoffs[h.id] = h
        self._announce(h)
        return h.as_dict()

    # Viewers.

    def attach(self, id: str) -> tuple[bytes, asyncio.Queue]:
        """The scrollback and a queue of what follows, taken in one step so nothing is lost or doubled."""
        h = self._get(id)
        h.attached = True
        return bytes(h.scrollback), self.terminal_bus.subscribe(id)

    def detach(self, id: str, queue: asyncio.Queue) -> None:
        self.terminal_bus.unsubscribe(id, queue)

    def size(self, id: str) -> tuple[int, int] | None:
        return self._get(id).size

    def resize(self, id: str, cols: int, rows: int) -> None:
        h = self._get(id)
        h.size = (cols, rows)
        if h.proc is not None:
            h.proc.resize(cols, rows)

    async def keys(self, id: str, data: bytes) -> None:
        h = self._get(id)
        if h.state == "running":
            if h.proc is not None:
                h.proc.write(data)
            return
        if h.state != "waiting" or not h.attached:
            return  # ended, or nobody was shown the prompt yet
        if data in _ENTERS and not h.line:
            await self._spawn(h)
            return
        for i, byte in enumerate(data):
            if byte == 3:  # Ctrl-C
                self._draw(h, b"^C\r\n")
                await self._end(h, "cancelled")
                return
            if byte in (13, 10):
                if byte == 10 and i > 0 and data[i - 1] == 13:
                    continue  # the \n of a \r\n: one Enter
                h.line.clear()
                self._draw(h, f"{REMINDER}\r\n{PROMPT}\r\n".encode())
            else:
                h.line.append(byte)

    # Running.

    def _env(self, shell: str) -> dict[str, str]:
        env = {"HOME": str(self.home), "SHELL": shell, "TERM": "xterm-256color"}
        for name in ("USER", "LOGNAME", "PATH"):
            if name in os.environ:
                env[name] = os.environ[name]
        env.setdefault("PATH", os.defpath)
        for name in _KEPT_ENV:
            if os.environ.get(name):
                env[name] = os.environ[name]
        return env

    async def _spawn(self, h: _Handoff) -> None:
        shell = os.environ.get("SHELL") or "/bin/bash"
        spec = SpawnSpec(slug=h.slug, cwd=h.cwd, env=self._env(shell), argv=[shell, "-lc", h.command])
        try:
            h.proc = self.launcher.spawn(spec)
        except OSError as e:
            log.warning("shell handoff %s did not start: %s", h.id, e)
            self._draw(h, f"Could not start it: {e}\r\n".encode(), output=True)
            await self._end(h, "exited")
            return
        h.state = "running"
        if h.size is not None:
            h.proc.resize(*h.size)
        self._announce(h)
        h.drain = asyncio.create_task(self._drain(h))

    async def _drain(self, h: _Handoff) -> None:
        proc = h.proc
        assert proc is not None
        try:
            while chunk := await proc.read():
                self._draw(h, chunk, output=True)
            while proc.alive():  # EOF can precede the exit by a moment
                await asyncio.sleep(0.05)
        finally:
            if h.closing:
                await self._end(h, "closed")
            else:
                await self._end(h, "exited", proc.returncode)

    def _draw(self, h: _Handoff, data: bytes, output: bool = False) -> None:
        for buf in (h.scrollback, h.output) if output else (h.scrollback,):
            buf += data
            if len(buf) > SCROLLBACK_BYTES:
                del buf[: len(buf) - SCROLLBACK_BYTES]
        self.terminal_bus.publish(h.id, {"data": data})

    # Ending.

    async def _end(self, h: _Handoff, state: str, exit: int | None = None) -> None:
        if h.state not in LIVE:
            return  # once only
        h.state, h.exit, h.ended_at = state, exit, time.time()
        h.tail = visible_tail(bytes(h.output))
        marker = f"exit {exit}" if state == "exited" and exit is not None else state
        self._draw(h, f"\r\n[{marker}]\r\n".encode())
        self._announce(h)
        try:
            mode = await self.wake.mode(h.slug)
            await self.wake.enqueue(h.slug, "", SHELL, None,
                                    {"handoff_id": h.id, "state": state, "exit": exit}, mode)
        except Exception:  # noqa: BLE001 - the handoff has ended either way; get_shell_command still reads it
            log.exception("shell handoff %s: the wake was not sent", h.id)

    async def close(self, id: str) -> None:
        h = self._get(id)
        if h.state == "waiting":
            await self._end(h, "closed")
        elif h.state == "running" and h.proc is not None:
            if h.proc.alive():
                h.closing = True
                await h.proc.terminate(STOP_GRACE_S)
            if h.drain is not None:
                await asyncio.gather(h.drain, return_exceptions=True)

    async def expire_pass(self) -> None:
        now = self.clock()
        for h in list(self._handoffs.values()):
            if h.state == "waiting" and now - h.born > EXPIRE_S:
                await self._end(h, "expired")

    async def run_expire_loop(self) -> None:
        while True:
            await asyncio.sleep(EXPIRE_EVERY_S)
            try:
                await self.expire_pass()
            except Exception:  # noqa: BLE001 - one bad pass must not end the expiry
                log.exception("shell handoff expiry pass failed")

    async def shutdown(self) -> None:
        """Every live handoff is closed: nothing handed over outlives the backend."""
        live = [h.id for h in self._handoffs.values() if h.state in LIVE]
        await asyncio.gather(*(self.close(i) for i in live), return_exceptions=True)

    def _announce(self, h: _Handoff) -> None:
        # Locked devices hear the bus too: it never carries the command.
        self.workflow_bus.publish(h.slug, {"type": "shell_handoff", "handoff": without_command(h.as_dict())})
