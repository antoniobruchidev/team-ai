"""OpenCode as the Operator: an HTTP server holding the session, and a TUI pane attached to it.

The server is a plain background process (not the pane), so this adapter stops it itself."""

import asyncio
import json
import logging
import os
import pwd
import re
import secrets
import signal
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path

from app.config import REPO, Settings
from app.operator import files
from app.operator.agents.base import Launched, LaunchContext
from app.operator.agents.opencode_client import OpenCodeClient, OpenCodeError
from app.operator.agents.opencode_config import ProviderKeyError, config, provider_key
from app.operator.launcher import Launcher, PtyProcess, SpawnSpec
from app.providers.catalog import Catalog

log = logging.getLogger(__name__)

STOP_GRACE_S = 5.0  # between the server's SIGTERM and its SIGKILL
KILL_WAIT_S = 5.0  # after the SIGKILL; a server still alive then is logged and left
_SID = re.compile(r"ses_[A-Za-z0-9]+")
_WAKE_PREFIX = "[harness wake] "
_XDG = ("config", "data", "state", "cache")
NOT_FOUND = "opencode not found: install @opencode/cli@2.3.0 or set HARNESS_OPENCODE_COMMAND"
SKILLS_DIR = REPO / ".claude" / "skills"


@dataclass
class _OcState:
    client: OpenCodeClient
    server: asyncio.subprocess.Process
    password: str
    os_user: str | None
    pid_file: Path | None = None  # names the server for the next boot, should this backend die first
    poll: asyncio.Task | None = None  # follows the session's status, replies and permission asks
    closed: bool = False
    status: str | None = None  # "idle" | "busy" | "disconnected"; None before the first poll
    last_reply: str | None = None  # the id of the last assistant message seen
    baseline: bool = False  # last_reply was read once, so an old message is never posted again
    turn: bool = False  # busy was seen since the last reply was read
    pushed: bool = False  # a wake was accepted since then: its turn may start and end between polls
    gone: bool = False  # the server no longer knows the session (a 404): nothing reaches it until a restart


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _children(pid: int) -> list[int]:
    try:
        return [int(p) for p in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()]
    except (OSError, ValueError):
        return []


def _pid_uid(pid: int) -> int | None:
    """The real uid of `pid`, from the `Uid:` line of /proc/<pid>/status."""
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
    try:
        return _parse_uids(Path(f"/proc/{pid}/status").read_text())
    except OSError:
        return None


def _user_uid(os_user: str) -> int | None:
    try:
        return pwd.getpwnam(os_user).pw_uid
    except KeyError:
        return None


def _user_pids(pid: int, os_user: str) -> list[int]:
    """The processes under sudo `pid` that run as `os_user`: the topmost of that user in each
    branch. Between sudo and the command there may be root's own processes (sudo-rs puts a pty
    monitor there when the command has a tty), so the direct child is not enough."""
    uid = _user_uid(os_user)
    if uid is None:
        return []
    found: list[int] = []
    todo, seen = _children(pid), {pid}
    while todo:
        cur = todo.pop(0)
        if cur in seen:
            continue
        seen.add(cur)
        if _pid_uid(cur) == uid:
            found.append(cur)
        else:
            todo.extend(_children(cur))
    return found


def _start_time(pid: int) -> int | None:
    """Field 22 of /proc/<pid>/stat (its start, in clock ticks since boot); None when the pid is
    gone or a zombie. With the pid it names one process: a reused pid has another start."""
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return None if fields[0] == "Z" else int(fields[19])
    except (OSError, ValueError, IndexError):
        return None


PID_FILE = "opencode-server.pid"  # in the work dir, which the operator user cannot write


def _write_pid_file(path: Path, pid: int, os_user: str | None, perm: int) -> None:
    files.write_private_text(path, json.dumps({"pid": pid, "start": _start_time(pid), "os_user": os_user}), perm)


def _comm(pid: int) -> str | None:
    try:
        return Path(f"/proc/{pid}/comm").read_text().strip()
    except OSError:
        return None


def _is_our_server(pid: int, start: int, os_user: str | None) -> bool:
    """Whether `pid` is still the process a backend spawned as an OpenCode server: the recorded
    start, and in 2a our own uid leading its own session (start_new_session); in 2b a sudo (or
    sudo-rs) with effective uid root and our own real uid, so the owner started it. Anyone can read a pid's start time, so that alone proves nothing."""
    if pid <= 1 or _start_time(pid) != start:
        return False
    if not os_user:
        try:
            return _pid_uid(pid) == os.getuid() and os.getsid(pid) == pid and os.getpgid(pid) == pid
        except OSError:
            return False
    # sudo runs setuid: its real uid stays the owner's who ran it, its effective uid is root.
    return _pid_uids(pid) == (os.getuid(), 0) and _comm(pid) in ("sudo", "sudo-rs")


async def _gone(pid: int, start: int, timeout: float) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while _start_time(pid) == start:
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(0.05)
    return True


def _read_pid_file(path: Path) -> dict:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd) as f:
        return json.load(f)


async def kill_leftover_server(settings: Settings, pid_file: Path) -> None:
    """At boot: the server a backend that died (kill -9) left running, named by its pid file.
    Each signal goes only to a process verified as that server (_is_our_server); in 2b only the
    OS user's processes below its sudo are signalled, through the sudo rule. The pid file goes,
    unless the server survived its SIGKILL: the next boot tries again."""
    try:
        rec = _read_pid_file(pid_file)
        pid, start, os_user = int(rec["pid"]), int(rec["start"]), rec.get("os_user")
        if os_user is not None and not isinstance(os_user, str):
            raise TypeError("os_user")
    except (OSError, ValueError, KeyError, TypeError):
        pid_file.unlink(missing_ok=True)
        return
    if _start_time(pid) != start:  # gone, or the pid reused: nothing to do
        pid_file.unlink(missing_ok=True)
        return

    async def signal_it(sig: signal.Signals) -> bool:
        if not _is_our_server(pid, start, os_user):
            log.warning("leftover OpenCode pid file %s names pid %s, which is not an OpenCode server "
                        "this backend started; nothing signalled", pid_file, pid)
            return False
        if os_user:
            for upid in _user_pids(pid, os_user):
                await files.sudo_kill(settings, os_user, upid, sig.name.removeprefix("SIG"))
            return True
        try:
            os.killpg(pid, sig)  # its own group: the MCP server it started goes too
        except (ProcessLookupError, PermissionError):
            pass
        return True

    log.warning("stopping the OpenCode server pid %s a previous backend left running", pid)
    if await signal_it(signal.SIGTERM) and not await _gone(pid, start, STOP_GRACE_S):
        if await signal_it(signal.SIGKILL) and not await _gone(pid, start, KILL_WAIT_S):
            log.error("leftover OpenCode server pid %s still alive; its pid file is kept", pid)
            return
    pid_file.unlink(missing_ok=True)


def _set_dir_mode(path: Path, mode: int) -> None:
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


def _private_dir(path: Path, perm: int) -> None:
    # 2b: the operator user writes here through the setgid group; nobody else gets in.
    _set_dir_mode(path, 0o700 if perm == 0o600 else 0o2770)


def _closed_work_dir(path: Path) -> None:
    """The work dir holds the pid file: never writable by the group or others."""
    path.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        mode = os.fstat(fd).st_mode & 0o7777
        if mode & 0o022:
            os.fchmod(fd, mode & ~0o022)
    finally:
        os.close(fd)


def _open_log(path: Path, perm: int) -> int:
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


class OpenCodeAgent:
    name = "opencode"
    pushes_wakes = True  # the service will push wakes through its server (Task 8)
    writes_to_pane = False  # owner text goes over HTTP, not into the pane
    has_menus = False  # no ask rules, so no permission menus

    def __init__(self, settings: Settings, catalog: Catalog, launcher: Launcher | None = None):
        self.settings = settings
        self.catalog = catalog
        self.launcher = launcher or Launcher()

    def valid_session_id(self, sid: str) -> bool:
        return bool(_SID.fullmatch(sid))

    def resumable(self, sid: str, recorded: bool) -> bool:
        # Whether the server still knows it is asked at launch; an unknown id gets a fresh session.
        return recorded

    def _command(self, os_user: str | None, preserve: list[str]) -> list[str]:
        """`opencode` as this workflow's OS user. In 2b sudo resets the environment, so the
        variables the process needs are named for it to keep."""
        if not os_user:
            return list(self.settings.opencode_command)
        opencode = self.settings.operator_opencode
        if opencode is None:
            try:
                home = pwd.getpwnam(os_user).pw_dir
            except KeyError:
                raise RuntimeError(f"OS user {os_user} does not exist: run scripts/setup-operator-user.sh") from None
            opencode = Path(home) / ".local" / "bin" / "opencode"
        return [*self.settings.operator_sudo, f"--preserve-env={','.join(preserve)}", "-u", os_user, "--",
                str(opencode)]

    def _base_env(self) -> dict[str, str]:
        """The backend's env without its harness variables, any provider key, or an OpenCode
        setting of the owner's own (nothing reads the owner's OpenCode setup)."""
        keys = {p.api_key_env for p in self.catalog.providers.values() if p.api_key_env}
        return {k: v for k, v in os.environ.items()
                if not k.startswith(("HARNESS_", "OPENCODE_")) and k not in keys}

    async def launch(self, ctx: LaunchContext) -> Launched:
        if not ctx.model:  # the server would start with no model it can authenticate to
            raise ProviderKeyError("choose a model for OpenCode (provider/model)")
        key = provider_key(ctx.model, self.catalog, self.settings.env_file)  # ProviderKeyError propagates
        port, password = _free_port(), secrets.token_urlsafe(24)
        url = f"http://127.0.0.1:{port}"
        prompt = files.write_private_text(
            ctx.work / "operator-prompt.md",
            files.system_prompt(ctx.slug, REPO, ctx.mode, self.settings.operator_repos), ctx.perm)
        _closed_work_dir(ctx.work)
        oc = ctx.work / "opencode"
        for d in (oc, *(oc / x for x in _XDG)):
            _private_dir(d, ctx.perm)
        xdg = {f"XDG_{x.upper()}_HOME": str(oc / x) for x in _XDG}
        # Only what the harness MCP server reads; never a provider key.
        harness_env = {"HARNESS_API": f"http://127.0.0.1:{self.settings.port}",
                       "HARNESS_OPERATOR_TOKEN": ctx.token, "HARNESS_SLUG": ctx.slug}
        cfg = config(ctx.mode, ctx.model, self.catalog, harness_env, files.python(self.settings),
                     self.settings.tokens_dir, self.settings.tickets_dir, prompt, SKILLS_DIR)
        base = self._base_env()
        shared = {"TERM": "xterm-256color", "OPENCODE_PASSWORD": password, **xdg}
        server_env = {**base, **shared, "OPENCODE_CONFIG_CONTENT": json.dumps(cfg)}
        server_names = ["OPENCODE_PASSWORD", "OPENCODE_CONFIG_CONTENT", *xdg]
        if key:
            server_env[key[0]] = key[1]
            server_names.append(key[0])
        server_cmd = self._command(ctx.os_user, server_names)
        pane_cmd = self._command(ctx.os_user, ["OPENCODE_PASSWORD", *xdg])

        log_fd = _open_log(oc / "server.log", ctx.perm)
        try:
            try:
                server = await asyncio.create_subprocess_exec(
                    *server_cmd, "serve", "--hostname", "127.0.0.1", "--port", str(port),
                    stdin=subprocess.DEVNULL, stdout=log_fd, stderr=subprocess.STDOUT,
                    cwd=REPO, env=server_env, start_new_session=True,
                )
            except OSError as exc:  # no such binary, or not executable
                raise RuntimeError(NOT_FOUND) from exc
        finally:
            os.close(log_fd)
        st = _OcState(client=OpenCodeClient(url, password), server=server, password=password, os_user=ctx.os_user,
                      pid_file=ctx.work / PID_FILE)
        try:
            _write_pid_file(st.pid_file, server.pid, ctx.os_user, ctx.perm)
            await self._wait_healthy(st)
            sid = await self._session(st, ctx)
            # The pane gets no key and no config: it only talks to the server.
            try:
                pane = self.launcher.spawn(SpawnSpec(
                    slug=ctx.slug, cwd=REPO, env={**base, **shared},
                    argv=[*pane_cmd, "--server", url, "--session", sid, str(REPO)],
                ))
            except OSError as exc:
                raise RuntimeError(NOT_FOUND) from exc
        except BaseException:
            await self._stop_server(st)
            await st.client.aclose()
            raise
        st.poll = asyncio.create_task(self._poll(st, sid, ctx.slug, ctx.replies))
        return Launched(proc=pane, session_id=sid, files=[], state=st)

    async def _poll(self, st: _OcState, sid: str, slug: str, replies) -> None:
        while True:
            if st.gone:
                st.status = "disconnected"
                await asyncio.sleep(self.settings.opencode_poll_s)
                continue
            try:
                await self._poll_once(st, sid, slug, replies)
            except OpenCodeError as exc:
                if st.status != "disconnected":
                    log.warning("operator %s: OpenCode server unreachable: %s", slug, exc)
                st.status = "disconnected"
            except Exception:  # noqa: BLE001 - one bad poll must not end the following
                log.exception("operator %s: polling OpenCode failed", slug)
            await asyncio.sleep(self.settings.opencode_poll_s)

    async def _poll_once(self, st: _OcState, sid: str, slug: str, replies) -> None:
        busy = sid in await st.client.active()
        if not st.baseline:  # a resumed session's last reply was posted by an earlier Start
            got = await st.client.last_assistant_text(sid)
            st.last_reply, st.baseline = (got[0] if got else None), True
        if busy:
            st.turn = True
        elif st.turn or st.pushed:
            got = await st.client.last_assistant_text(sid)
            if got is not None and got[0] != st.last_reply:
                st.last_reply, st.pushed = got[0], False
                if got[1] and replies is not None:  # a turn of tool calls only has no text
                    if not replies.pending_causes(slug):  # no wake led to it: typed in the pane
                        replies.note_cause(slug, "owner")
                    await replies.add(slug, got[1])
            elif st.turn:
                st.pushed = False  # the turn ended with nothing new to post
            st.turn = False
        for rid in await st.client.pending_permissions(sid):
            log.warning("operator %s: rejecting OpenCode permission request %s", slug, rid)
            await st.client.reject_permission(sid, rid)
        st.status = "busy" if busy else "idle"  # only once every call answered: no idle between failures

    async def _wait_healthy(self, st: _OcState) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.settings.opencode_start_timeout_s
        while st.server.returncode is None:
            if await st.client.healthy():
                return
            if loop.time() >= deadline:
                break
            await asyncio.sleep(0.1)
        raise RuntimeError("OpenCode server did not start")

    async def _session(self, st: _OcState, ctx: LaunchContext) -> str:
        """The recorded session when this workflow's server still knows it, else a new one."""
        try:
            if ctx.resume and self.valid_session_id(ctx.resume) and await st.client.session_exists(ctx.resume):
                return ctx.resume
            sid = await st.client.create_session(REPO, f"Operator · {ctx.slug}")
        except OpenCodeError as exc:
            raise RuntimeError(f"OpenCode session could not be opened: {exc}") from exc
        if not (isinstance(sid, str) and self.valid_session_id(sid)):
            raise RuntimeError("OpenCode server returned an invalid session id")
        return sid

    async def _signal_server(self, st: _OcState, sig: signal.Signals) -> None:
        if st.os_user:  # sudo runs as root: signal the user's own processes through the sudo rule
            for pid in _user_pids(st.server.pid, st.os_user):
                await files.sudo_kill(self.settings, st.os_user, pid, sig.name.removeprefix("SIG"))
            return
        try:
            os.killpg(st.server.pid, sig)  # its own group: the MCP server it started goes too
        except ProcessLookupError:
            pass

    async def _stop_server(self, st: _OcState) -> None:
        if st.server.returncode is None:
            await self._signal_server(st, signal.SIGTERM)
            if not await _exited(st.server, STOP_GRACE_S):
                await self._signal_server(st, signal.SIGKILL)
                if not await _exited(st.server, KILL_WAIT_S):
                    # Its pid file stays: the next boot tries again.
                    log.error("opencode server pid %s still alive after stop; leaving it", st.server.pid)
                    return
        if st.pid_file is not None:
            st.pid_file.unlink(missing_ok=True)

    def on_output(self, launched: Launched, scrollback: bytes) -> bytes | None:
        return None

    async def deliver(self, launched: Launched, wake: dict, busy: bool) -> bool:
        """True once the server accepted the wake: queued when the session is idle, steered into
        the running turn when it is busy."""
        st: _OcState = launched.state
        if st.gone:
            return False  # the wake stays open for the next Start
        lines = wake["content"].removeprefix(_WAKE_PREFIX).splitlines()
        summary = lines[0][:80] if lines else ""
        try:
            await st.client.synthetic(
                launched.session_id, text=wake["content"], description=f"harness wake: {summary}",
                delivery="steer" if busy else "queue", metadata={"wake_id": str(wake["id"]), **wake["meta"]},
            )
        except OpenCodeError as exc:
            if exc.status == 404:  # the session is gone from its server: every later push would be too
                st.gone, st.status = True, "disconnected"
                log.warning("OpenCode session %s is gone from its server: wakes are held until the "
                            "Operator is restarted", launched.session_id)
            else:
                log.info("OpenCode refused wake %s: %s", wake["id"], exc)
            return False
        st.pushed = True
        return True

    def state(self, launched: Launched) -> str | None:
        st = launched.state
        return st.status if isinstance(st, _OcState) else None

    async def send_text(self, launched: Launched, proc: PtyProcess, text: str) -> None:
        """The owner's text as a message to the session; the pane is never typed into.
        OpenCodeError propagates to the caller."""
        st: _OcState = launched.state
        await st.client.prompt(launched.session_id, text)

    def kill_pids(self, launched: Launched, reported_pid: int | None) -> list[int]:
        """The server's and the pane's real pids: under sudo, the OS user's processes below each sudo."""
        st: _OcState = launched.state
        pids = [st.server.pid, launched.proc.pid]
        if not st.os_user:
            return pids
        return [user_pid for pid in pids for user_pid in _user_pids(pid, st.os_user)]

    async def close(self, launched: Launched) -> None:
        st = launched.state
        if not isinstance(st, _OcState) or st.closed:
            return
        st.closed = True
        if st.poll is not None:
            st.poll.cancel()
            await asyncio.gather(st.poll, return_exceptions=True)
        await self._stop_server(st)
        await st.client.aclose()
