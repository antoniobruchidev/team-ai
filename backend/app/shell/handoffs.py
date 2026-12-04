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
import signal
import time
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from app.nodes.builtin.operator import SHELL
from app.operator.launcher import Launcher, PtyProcess, SpawnSpec
from app.store.bus import Bus
from app.superop.key import KEY

log = logging.getLogger(__name__)

MAX_HANDOFFS = 10  # sessions at once, across workflows; the oldest finished one is dropped first
EXPIRE_S = 3600  # a waiting handoff nobody ran
EXPIRE_EVERY_S = 60
MAX_COMMAND = 4096
MAX_REASON = 300
TAIL_LINES = 40
SCROLLBACK_BYTES = 64 * 1024
STOP_GRACE_S = 5.0  # between the hang-up and the SIGKILL of the group
KILL_WAIT_S = 5.0
ENTER_ARM_S = 0.4  # an Enter from a viewer this soon after it attached is ignored
MAX_SPACES = 4  # a longer run of spaces could push the real command out of sight
STARTS_CHARS = 60  # the start of the command, repeated above the prompt
WINDOW_COLS, WINDOW_ROWS = 80, 10  # a command taller than this at this width gets TOO_LONG
TOO_LONG = "This command is longer than the window: scroll up and read all of it before pressing Enter."
PROMPT = "Enter to run, Ctrl-C to cancel"
REMINDER = "Only Enter on its own runs the command."
SHELL_OFF = "Shell handoffs are off: set HARNESS_SHELL_HANDOFF=1 in .env and restart TeamAI."
UNKNOWN = "No such handoff: TeamAI restarted or it was dropped."
CHANGED = "Not run: the folder changed since it was shown."
LIVE = ("waiting", "running")
_ENTERS = (b"\r", b"\n", b"\r\n")
# Control, formatting, surrogates, private use, unassigned, separators and combining marks: anything
# that could make what is shown differ from what runs.
_REFUSED_CATEGORIES = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp", "Mn", "Me"}
_BLANK_LOOKING = {"\u2800", "\u3164", "\u115f", "\u1160", "\uffa0"}  # letters and symbols drawn as nothing
_SPACE_RUN = re.compile(" {%d,}" % (MAX_SPACES + 1))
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


def _check_chars(name: str, value: str, spaces: bool = True) -> None:
    """Refused unless every character draws as itself: no control, invisible, combining or
    blank-looking one, and (with `spaces`) no run of spaces long enough to hide what follows.
    The messages never quote `value`, so they are safe to draw."""
    for ch in value:
        cat = unicodedata.category(ch)
        if cat in _REFUSED_CATEGORIES:
            raise HandoffRefused(f"The {name} has a control, invisible or combining character "
                                 f"(U+{ord(ch):04X}, {cat}): what the owner is shown must be what runs. "
                                 "Put it on one line of plain characters.")
        if cat == "Zs" and ch != " ":
            raise HandoffRefused(f"The {name} has a space other than a plain one (U+{ord(ch):04X}).")
        if ch in _BLANK_LOOKING:
            raise HandoffRefused(f"The {name} has a character that draws as blank (U+{ord(ch):04X}).")
    if spaces and _SPACE_RUN.search(value):
        raise HandoffRefused(f"The {name} has a run of more than {MAX_SPACES} spaces, which could push "
                             "part of it out of sight.")


def _check_text(name: str, value: str, limit: int) -> str:
    """The NFC form of `value`, refused unless what the owner is shown is exactly what runs."""
    value = unicodedata.normalize("NFC", value)
    if not value.strip():
        raise HandoffRefused(f"The {name} is empty.")
    if len(value) > limit:
        raise HandoffRefused(f"The {name} is over {limit} characters.")
    _check_chars(name, value)
    return value


def _cells(text: str) -> int:
    """Terminal columns: East Asian wide and fullwidth characters take two."""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _header(reason: str, command: str, where: Path) -> bytes:
    """What the owner reads before the Enter. The start of the command is repeated right above the
    prompt, so padding can never push it out of sight, and a command taller than the window says so."""
    start = command[:STARTS_CHARS] + ("\u2026" if len(command) > STARTS_CHARS else "")
    lines = [reason, command, f"in {where} \u00b7 {len(command)} characters", f"starts: {start}"]
    if -(-_cells(command) // WINDOW_COLS) > WINDOW_ROWS:
        lines.append(TOO_LONG)
    lines.append(PROMPT)
    return "".join(line + "\r\n" for line in lines).encode()


def _reminder(line: bytes) -> str:
    """The reminder for a refused line: how much was ignored, never the typed text itself."""
    n = len(bytes(line).decode("utf-8", errors="replace"))
    if not n:
        return REMINDER
    return f"{REMINDER} (ignored: {n} character{'' if n == 1 else 's'})"


@dataclass
class _Handoff:
    id: str
    slug: str
    command: str
    reason: str
    cwd: Path  # resolved at create; never replaced
    ident: tuple[int, int]  # (st_dev, st_ino) of that folder at create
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
    viewers: dict = field(default_factory=dict)  # a viewer's queue -> service clock when armed, or None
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
    return {**h, "command": None, "reason": None, "cwd": None, "tail": None}


class HandoffService:
    def __init__(self, launcher: Launcher, wake, workflow_bus: Bus, home: Path,
                 clock: Callable[[], float] = time.monotonic, on: Callable[[], bool] = lambda: True,
                 forbidden: tuple[Path, ...] = ()):
        self.launcher = launcher
        # TeamAI's own folders (the tokens dir, the Operator's root): the Operator can write in its
        # work dir, and a command run there as the owner could be pointed at anything.
        self.forbidden = forbidden
        self.wake = wake  # WakeService: enqueue and mode
        self.workflow_bus = workflow_bus
        self.home = home
        self.clock = clock
        self.on = on  # whether the shell is switched on, read at each create
        self.terminal_bus = Bus()  # keyed by handoff id; payloads {"data": bytes}
        self._handoffs: dict[str, _Handoff] = {}  # in creation order
        # What the super-operator's command ending calls (it has no wake queue): set once it exists.
        self.on_super_end: Callable[[dict], Awaitable[None]] | None = None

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
        """The resolved cwd. Both the given and the resolved path are drawn for the owner: a folder
        named with escape sequences (the Operator can make one in its work dir) is refused."""
        _check_chars("cwd", cwd, spaces=False)
        p = Path(cwd)
        if not p.is_absolute():
            raise HandoffRefused(f"The cwd must be an absolute path inside {self.home}.")
        try:
            resolved = p.resolve(strict=True)
        except (OSError, RuntimeError, ValueError):  # ValueError: a NUL in the path
            raise HandoffRefused(f"The cwd {cwd} does not exist.") from None
        _check_chars("resolved cwd", str(resolved), spaces=False)  # before any message quotes it
        if not resolved.is_dir():
            raise HandoffRefused(f"The cwd {cwd} is not a directory.")
        home = self.home.resolve()
        if resolved != home and home not in resolved.parents:
            raise HandoffRefused(f"The cwd {cwd} is outside the owner's home {home} (symlinks resolved).")
        for root in self.forbidden:
            root = root.resolve()
            if resolved == root or root in resolved.parents:
                raise HandoffRefused(f"The cwd {cwd} is inside TeamAI's own folders ({root}): pick a folder "
                                     "of the owner's, not your work dir.")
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
        command = _check_text("command", command, MAX_COMMAND)
        reason = _check_text("reason", reason, MAX_REASON)
        where = self._check_cwd(cwd)
        try:
            st = os.stat(where, follow_symlinks=False)  # `where` is resolved: no link left in it
        except OSError:
            raise HandoffRefused(f"The cwd {cwd} does not exist.") from None
        self._make_room()
        h = _Handoff(id=secrets.token_hex(6), slug=slug, command=command, reason=reason, cwd=where,
                     ident=(st.st_dev, st.st_ino), created_at=time.time(), born=self.clock())
        h.scrollback += _header(reason, command, where)
        self._handoffs[h.id] = h
        self._announce(h)
        return h.as_dict()

    # Viewers.

    def attach(self, id: str) -> tuple[bytes, asyncio.Queue]:
        """The scrollback and a queue of what follows, taken in one step so nothing is lost or doubled."""
        h = self._get(id)
        h.attached = True
        queue = self.terminal_bus.subscribe(id)
        h.viewers[queue] = None
        return bytes(h.scrollback), queue

    def arm(self, id: str, queue: asyncio.Queue) -> None:
        """The viewer's backlog has been sent: its keys count from now (an Enter after ENTER_ARM_S)."""
        h = self._handoffs.get(id)  # dropped since the attach: nothing to arm
        if h is not None and queue in h.viewers:
            h.viewers[queue] = self.clock()

    def detach(self, id: str, queue: asyncio.Queue) -> None:
        self.terminal_bus.unsubscribe(id, queue)
        h = self._handoffs.get(id)
        if h is not None:
            h.viewers.pop(queue, None)

    def size(self, id: str) -> tuple[int, int] | None:
        return self._get(id).size

    def resize(self, id: str, cols: int, rows: int) -> None:
        h = self._get(id)
        h.size = (cols, rows)
        if h.proc is not None:
            h.proc.resize(cols, rows)

    async def keys(self, id: str, data: bytes, viewer: asyncio.Queue | None = None) -> None:
        """Keystrokes. From a `viewer` (a socket's queue), they count only once it is armed, and
        an Enter at the prompt only ENTER_ARM_S after that: a keystroke meant for something else
        as the window appeared never runs the command."""
        h = self._get(id)
        if viewer is not None:
            armed = h.viewers.get(viewer)
            if armed is None:
                return
            if (h.state == "waiting" and self.clock() - armed < ENTER_ARM_S
                    and (b"\r" in data or b"\n" in data)):
                return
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
                self._draw(h, f"{_reminder(h.line)}\r\n{PROMPT}\r\n".encode())
                h.line.clear()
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

    def _open_shown(self, h: _Handoff) -> int | None:
        """A handle on the folder the owner was shown, or None if what is at its path now is not
        that folder (swapped for a link or another folder, or gone). An hour may have passed."""
        try:
            fd = os.open(h.cwd, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        except OSError:
            return None
        try:
            st = os.fstat(fd)
            if (st.st_dev, st.st_ino) == h.ident and self._check_cwd(str(h.cwd)) == h.cwd:
                return fd
        except (OSError, HandoffRefused):
            pass
        os.close(fd)
        return None

    async def _spawn(self, h: _Handoff) -> None:
        fd = self._open_shown(h)
        if fd is None:
            self._draw(h, f"{CHANGED}\r\n".encode())
            await self._end(h, "cancelled")
            return
        shell = os.environ.get("SHELL") or "/bin/bash"
        spec = SpawnSpec(slug=h.slug, cwd=h.cwd, env=self._env(shell), argv=[shell, "-lc", h.command], cwd_fd=fd)
        try:
            h.proc = self.launcher.spawn(spec)  # the child fchdir()s to `fd`: nothing is resolved again
        except OSError as e:
            log.warning("shell handoff %s did not start: %s", h.id, e)
            self._draw(h, f"Could not start it: {e}\r\n".encode(), output=True)
            await self._end(h, "exited")
            return
        finally:
            os.close(fd)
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
        if h.slug == KEY:
            try:
                if self.on_super_end is not None:
                    await self.on_super_end(h.as_dict())
            except Exception:  # noqa: BLE001 - as below: the handoff has ended either way
                log.exception("shell handoff %s: the super-operator was not told", h.id)
            return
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
                await self._stop(h.proc)
            if h.drain is not None:
                await asyncio.gather(h.drain, return_exceptions=True)

    async def _stop(self, proc: PtyProcess) -> None:
        """Hang up first: SIGHUP to the group and the PTY's master closed (the kernel's hang-up
        reaches even a root-owned sudo in it). SIGKILL the group if its leader is still alive
        after the grace period, and whatever is left of it (a background child) either way."""

        def signal_group(sig: int) -> None:
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                pass
            except PermissionError:
                log.warning("shell handoff pid %s: signal %s to the group not permitted", proc.pid, sig)

        async def kill() -> None:
            signal_group(signal.SIGKILL)

        signal_group(signal.SIGHUP)  # a shell defers its own hang-up while a foreground child runs
        await proc.terminate(STOP_GRACE_S, kill=kill, kill_wait_s=KILL_WAIT_S)  # `kill`: close the master first
        await kill()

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
