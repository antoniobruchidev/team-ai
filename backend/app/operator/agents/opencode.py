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
from app.operator.agents.opencode_config import config, provider_key
from app.operator.launcher import Launcher, PtyProcess, SpawnSpec
from app.providers.catalog import Catalog

log = logging.getLogger(__name__)

STOP_GRACE_S = 5.0  # between the server's SIGTERM and its SIGKILL
KILL_WAIT_S = 5.0  # after the SIGKILL; a server still alive then is logged and left
_SID = re.compile(r"ses_[A-Za-z0-9]+")
_XDG = ("config", "data", "state", "cache")
SKILLS_DIR = REPO / ".claude" / "skills"


@dataclass
class _OcState:
    client: OpenCodeClient
    server: asyncio.subprocess.Process
    password: str
    os_user: str | None
    poll: asyncio.Task | None = None  # follows the session's status (Task 8)
    closed: bool = False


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


def _private_dir(path: Path, perm: int) -> None:
    # 2b: the operator user writes here through the setgid group; nobody else gets in.
    mode = 0o700 if perm == 0o600 else 0o2770
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(mode)


async def _exited(proc: asyncio.subprocess.Process, timeout: float) -> bool:
    try:
        await asyncio.wait_for(proc.wait(), timeout)
    except TimeoutError:
        return False
    return True


class OpenCodeAgent:
    name = "opencode"
    pushes_wakes = True  # the service will push wakes through its server (Task 8)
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
        key = provider_key(ctx.model, self.catalog, self.settings.env_file)  # ProviderKeyError propagates
        port, password = _free_port(), secrets.token_urlsafe(24)
        url = f"http://127.0.0.1:{port}"
        prompt = files.write_private_text(
            ctx.work / "operator-prompt.md",
            files.system_prompt(ctx.slug, REPO, ctx.mode, self.settings.operator_repos), ctx.perm)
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

        log_fd = os.open(oc / "server.log", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, ctx.perm)
        try:
            os.fchmod(log_fd, ctx.perm)
            server = await asyncio.create_subprocess_exec(
                *server_cmd, "serve", "--hostname", "127.0.0.1", "--port", str(port),
                stdin=subprocess.DEVNULL, stdout=log_fd, stderr=subprocess.STDOUT,
                cwd=REPO, env=server_env, start_new_session=True,
            )
        finally:
            os.close(log_fd)
        st = _OcState(client=OpenCodeClient(url, password), server=server, password=password, os_user=ctx.os_user)
        try:
            await self._wait_healthy(st)
            sid = await self._session(st, ctx)
            # The pane gets no key and no config: it only talks to the server.
            pane = self.launcher.spawn(SpawnSpec(
                slug=ctx.slug, cwd=REPO, env={**base, **shared},
                argv=[*pane_cmd, "--server", url, "--session", sid, str(REPO)],
            ))
        except BaseException:
            await self._stop_server(st)
            await st.client.aclose()
            raise
        return Launched(proc=pane, session_id=sid, files=[], state=st)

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
        if st.server.returncode is not None:
            return
        await self._signal_server(st, signal.SIGTERM)
        if await _exited(st.server, STOP_GRACE_S):
            return
        await self._signal_server(st, signal.SIGKILL)
        if not await _exited(st.server, KILL_WAIT_S):
            log.error("opencode server pid %s still alive after stop; leaving it", st.server.pid)

    def on_output(self, launched: Launched, scrollback: bytes) -> bytes | None:
        return None

    async def deliver(self, launched: Launched, wake: dict, busy: bool) -> bool:
        return False  # wakes reach the server in Task 8

    def state(self, launched: Launched) -> str | None:
        return None  # followed from the server in Task 8

    async def send_text(self, launched: Launched, proc: PtyProcess, text: str) -> None:
        raise NotImplementedError("OpenCode owner input arrives in Task 9")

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
