"""Codex as the Operator: an app-server holding the thread, and a remote TUI pane attached to it,
both run as the Operator's OS user through the sudo rule.

The server is a plain background process (not the pane), so this adapter stops it itself. The
capability token reaches the server only as its SHA-256 digest (argv), the pane only through its
environment, and this backend's client only in memory."""

import asyncio
import hashlib
import logging
import os
import pwd
import re
import secrets
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import REPO, Settings
from app.operator import files
from app.operator.agents import server_proc
from app.operator.agents.base import Launched, LaunchContext
from app.operator.agents.codex_client import CodexClient, CodexError
from app.operator.agents.codex_config import SUPPORTED_MINOR, overrides, supported
from app.operator.launcher import Launcher, PtyProcess, SpawnSpec

log = logging.getLogger(__name__)

_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
NOT_FOUND = "codex not found: run sudo scripts/setup-operator-user.sh --codex $(command -v codex)"
SIGN_IN = ("Codex isn't signed in: run sudo -iu harness-operator "
           "/var/lib/harness-operator/.local/bin/codex login --device-auth")
SKILL = REPO / ".claude" / "skills" / "operator" / "SKILL.md"
PANE_TOKEN_ENV = "HARNESS_CODEX_WS_TOKEN"
# What the harness MCP server reads; Codex copies them from its own environment (env_vars).
_SERVER_ENV = ["HARNESS_API", "HARNESS_OPERATOR_TOKEN", "HARNESS_SLUG", "HARNESS_AGENT", "PYTHONPATH"]


def unsupported(found: str) -> str:
    return (f"Codex {found} is not supported: install @openai/codex@{SUPPORTED_MINOR} "
            "(sudo scripts/setup-operator-user.sh --codex PATH).")


def _describe(exc: BaseException) -> str:
    """An exception's type and message, for a refusal; the token is only ever in a header, never
    in a connect error's text."""
    msg = str(exc).strip()
    return f"{type(exc).__name__}: {msg[:200]}" if msg else type(exc).__name__


def _thread_id(result: Any) -> str | None:
    thread = result.get("thread") if isinstance(result, dict) else None
    tid = thread.get("id") if isinstance(thread, dict) else None
    return tid if isinstance(tid, str) else None


class _Rpc:
    """Calls on the launch's connection, each bounded by the launch's one deadline: a server that
    stops answering fails the Start instead of holding its lock."""

    def __init__(self, client: CodexClient, deadline: float):
        self.client, self.deadline = client, deadline

    async def __call__(self, method: str, params: dict) -> Any:
        left = self.deadline - asyncio.get_running_loop().time()
        try:
            async with asyncio.timeout(max(left, 0)):
                return await self.client.call(method, params)
        except TimeoutError:
            raise RuntimeError(f"Codex server did not answer {method}") from None


@dataclass
class _CxState:
    client: CodexClient
    server: asyncio.subprocess.Process
    token: str
    os_user: str | None
    thread_id: str = ""
    on_server_gone: Any = None  # clears the server's record in the database once it has exited
    events: asyncio.Task | None = None  # follows the server's notifications
    closed: bool = False
    status: str | None = None  # "idle" | "busy" | "disconnected"; None before the thread is open


class CodexAgent:
    name = "codex"
    pushes_wakes = True  # wakes go to the server as turns
    writes_to_pane = False  # owner text goes over the WebSocket, not into the pane
    has_menus = False  # approval_policy="never": no approval menus

    def __init__(self, settings: Settings, launcher: Launcher | None = None):
        self.settings = settings
        self.launcher = launcher or Launcher()

    def valid_session_id(self, sid: str) -> bool:
        return bool(_UUID.fullmatch(sid))

    def resumable(self, sid: str, recorded: bool) -> bool:
        # Whether the server still knows it is asked at launch; an unknown id gets a fresh thread.
        return recorded

    def _command(self, os_user: str | None, preserve: list[str]) -> list[str]:
        """`codex` as the operator's OS user. sudo resets the environment, so the variables the
        process needs are named for it to keep."""
        if not os_user:  # Start refuses first; never the owner's own codex
            raise RuntimeError("operator_os_user is not set: run scripts/setup-operator-user.sh")
        codex = self.settings.operator_codex
        if codex is None:
            try:
                home = pwd.getpwnam(os_user).pw_dir
            except KeyError:
                raise RuntimeError(f"OS user {os_user} does not exist: run scripts/setup-operator-user.sh") from None
            codex = Path(home) / ".local" / "bin" / "codex"
        return [*self.settings.operator_sudo, f"--preserve-env={','.join(preserve)}", "-u", os_user, "--",
                str(codex)]

    @staticmethod
    def _base_env() -> dict[str, str]:
        """The backend's env without its harness variables or a Codex setting of the owner's own."""
        return {k: v for k, v in os.environ.items() if not k.startswith(("HARNESS_", "CODEX_"))}

    def _skills_root(self, cx: Path, perm: int) -> Path:
        """A root holding only the operator skill: the repo's skills dir has every dev skill too.
        The operator user's group reads it; only the owner writes it."""
        root = cx / "skills"
        try:
            text = SKILL.read_text()
        except OSError as exc:
            raise RuntimeError(f"the operator skill {SKILL} could not be read: {exc.strerror or exc}") from exc
        target = root / "operator" / "SKILL.md"
        try:
            for d in (root, root / "operator"):
                server_proc.set_dir_mode(d, 0o2750)
            files.write_private_text(target, text, perm)
        except OSError as exc:
            raise RuntimeError(f"the operator skill could not be copied to {target}: {exc.strerror or exc}") from exc
        return root

    async def launch(self, ctx: LaunchContext) -> Launched:
        cfg = overrides(ctx.mode, REPO, files.python(self.settings), files.BACKEND, self.settings.tokens_dir,
                        self.settings.tickets_dir, self.settings.codex_sandbox_ok)  # the monitor refusal
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.settings.codex_start_timeout_s  # one for the whole launch
        port, token = server_proc.free_port(), secrets.token_urlsafe(32)
        url = f"ws://127.0.0.1:{port}"
        cx = ctx.work / "codex"
        try:
            server_proc.set_dir_mode(cx, 0o2770)
        except OSError as exc:
            raise RuntimeError(f"the Codex dir {cx} could not be set up: {exc.strerror or exc}") from exc
        skills = self._skills_root(cx, ctx.perm)
        base = self._base_env()
        server_env = {**base, "HARNESS_API": f"http://127.0.0.1:{self.settings.port}",
                      "HARNESS_OPERATOR_TOKEN": ctx.token, "HARNESS_SLUG": ctx.slug, "HARNESS_AGENT": "codex",
                      "PYTHONPATH": str(files.BACKEND)}
        server_cmd = self._command(ctx.os_user, _SERVER_ENV)
        pane_cmd = self._command(ctx.os_user, [PANE_TOKEN_ENV])
        digest = hashlib.sha256(token.encode()).hexdigest()

        log_path = cx / "server.log"
        try:
            log_fd = server_proc.open_log(log_path, ctx.perm)
        except OSError as exc:
            raise RuntimeError(f"the Codex server log {log_path} could not be opened: {exc.strerror or exc}") from exc
        try:
            try:
                server = await asyncio.create_subprocess_exec(
                    *server_cmd, "app-server", "--listen", url, "--ws-auth", "capability-token",
                    "--ws-token-sha256", digest, *cfg,
                    stdin=subprocess.DEVNULL, stdout=log_fd, stderr=subprocess.STDOUT,
                    cwd=REPO, env=server_env, start_new_session=True,
                )
            except OSError as exc:  # no such binary, or not executable
                raise RuntimeError(NOT_FOUND) from exc
        finally:
            os.close(log_fd)
        st: _CxState | None = None
        client: CodexClient | None = None
        try:
            start = server_proc.start_time(server.pid)
            if ctx.on_server is not None and start is not None:  # in the database at once: a crash
                await ctx.on_server(server.pid, start)              # from here on leaves a record
            client = await self._connect(server, url, token, log_path, deadline)
            st = _CxState(client=client, server=server, token=token, os_user=ctx.os_user,
                          on_server_gone=ctx.on_server_gone)
            if not supported(client.version):
                raise RuntimeError(unsupported(client.version or "(unknown version)"))
            rpc = _Rpc(client, deadline)
            try:
                account = await rpc("account/read", {})  # carries an email: never logged
            except CodexError as exc:
                raise RuntimeError(f"Codex account could not be read: {exc}") from exc
            if not (isinstance(account, dict) and account.get("account")):
                raise RuntimeError(SIGN_IN)
            st.thread_id = await self._thread(rpc, ctx, skills)
            st.status = "idle"  # a thread just opened has no turn running
            try:
                pane = self.launcher.spawn(SpawnSpec(
                    slug=ctx.slug, cwd=REPO, env={**base, "TERM": "xterm-256color", PANE_TOKEN_ENV: token},
                    argv=[*pane_cmd, "--remote", url, "--remote-auth-token-env", PANE_TOKEN_ENV,
                          "resume", st.thread_id],
                ))
            except OSError as exc:
                raise RuntimeError(NOT_FOUND) from exc
        except BaseException:
            await server_proc.stop_server(self.settings, server, ctx.os_user, ctx.on_server_gone, "Codex")
            if client is not None:
                await client.aclose()
            raise
        st.events = asyncio.create_task(self._events(st, ctx.slug, ctx.replies))
        return Launched(proc=pane, session_id=st.thread_id, files=[], state=st)

    async def _connect(self, server: asyncio.subprocess.Process, url: str, token: str, log_path: Path,
                       deadline: float) -> CodexClient:
        """The client, once the server accepts it; retried until the deadline or the server's exit."""
        loop = asyncio.get_running_loop()
        last: Exception | None = None
        while server.returncode is None:
            left = deadline - loop.time()
            if left <= 0:
                why = f" (last attempt: {_describe(last)})" if last is not None else ""
                raise RuntimeError(f"Codex server did not start{why}")
            try:
                return await CodexClient.connect(url, token, min(left, 5.0))
            except Exception as exc:  # noqa: BLE001 - not listening yet; the server's exit ends the wait
                last = exc
                await asyncio.sleep(0.1)
        await server.wait()
        raise RuntimeError(f"Codex server exited: {self._last_line(log_path)}")

    @staticmethod
    def _last_line(path: Path) -> str:
        try:
            lines = [ln.strip() for ln in path.read_text(errors="replace").splitlines() if ln.strip()]
        except OSError:
            lines = []
        return lines[-1][:300] if lines else "(no output)"

    async def _thread(self, rpc: "_Rpc", ctx: LaunchContext, skills: Path) -> str:
        """The recorded thread when the server still knows it, else a new one."""
        try:
            await rpc("skills/extraRoots/set", {"extraRoots": [str(skills)]})
        except CodexError as exc:
            raise RuntimeError(f"Codex skills could not be set: {exc}") from exc
        if ctx.resume and self.valid_session_id(ctx.resume):
            try:
                tid = _thread_id(await rpc("thread/resume", {"threadId": ctx.resume}))
                if tid is not None and self.valid_session_id(tid):
                    return tid
                log.info("operator %s: Codex resumed no usable thread; starting a new one", ctx.slug)
            except CodexError as exc:
                log.info("operator %s: Codex thread %s not resumed (%s); starting a new one",
                         ctx.slug, ctx.resume, exc)
        params: dict[str, Any] = {
            "cwd": str(REPO),
            "developerInstructions": files.system_prompt(ctx.slug, REPO, ctx.mode, self.settings.operator_repos),
        }
        if ctx.model:
            params["model"] = ctx.model
        try:
            got = await rpc("thread/start", params)
        except CodexError as exc:
            raise RuntimeError(f"Codex thread could not be started: {exc}") from exc
        tid = _thread_id(got)
        if not (tid is not None and self.valid_session_id(tid)):
            raise RuntimeError("Codex server returned an invalid thread id")
        return tid

    async def _events(self, st: _CxState, slug: str, replies) -> None:
        """The server's notifications. Task 7 turns them into status, replies and limits; until
        then they are drained so the queue does not grow."""
        queue = st.client.events()
        while True:
            await queue.get()

    def on_output(self, launched: Launched, scrollback: bytes) -> bytes | None:
        return None

    async def deliver(self, launched: Launched, wake: dict, busy: bool) -> bool:
        return False  # wakes as turns arrive with Task 7; until then a wake stays open

    def state(self, launched: Launched) -> str | None:
        st = launched.state
        return st.status if isinstance(st, _CxState) else None

    async def send_text(self, launched: Launched, proc: PtyProcess, text: str) -> None:
        raise CodexError("sending text to Codex is not supported yet")

    def kill_pids(self, launched: Launched, reported_pid: int | None) -> list[int]:
        """The server's and the pane's real pids: under sudo, the OS user's processes below each sudo."""
        st: _CxState = launched.state
        pids = [st.server.pid, launched.proc.pid]
        return [user_pid for pid in pids for user_pid in server_proc.user_pids(pid, st.os_user)]

    async def close(self, launched: Launched) -> None:
        st = launched.state
        if not isinstance(st, _CxState) or st.closed:
            return
        st.closed = True
        if st.events is not None:
            st.events.cancel()
            await asyncio.gather(st.events, return_exceptions=True)
        try:
            await server_proc.stop_server(self.settings, st.server, st.os_user, st.on_server_gone, "Codex")
        finally:
            await st.client.aclose()
