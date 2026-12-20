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
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.aio import end_tasks
from app.config import REPO, Settings
from app.operator import files
from app.operator.agents import server_proc
from app.operator.agents.base import Launched, LaunchContext
from app.operator.agents.codex_client import CodexClient, CodexError, error_kind
from app.operator.agents.codex_config import SUPPORTED_MINOR, overrides, pane_overrides, supported
from app.operator.launcher import Launcher, PtyProcess, SpawnSpec
from app.transcript.codex import Conversation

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
    conversation: Conversation | None = None  # the phone's list, filled apart from the rest by `reader`
    reader: asyncio.Task | None = None
    closed: bool = False
    status: str | None = None  # "idle" | "busy" | "disconnected"; None before the thread is open
    slug: str = ""
    thread_active: bool = False  # the thread's own status is active
    active_turn: str | None = None  # the running turn's id: a wake steers it
    finished: deque = field(default_factory=lambda: deque(maxlen=16))  # turns completed, newest last
    finals: dict = field(default_factory=dict)  # turn id -> its last non-commentary agentMessage
    limit_logged: bool = False  # the usage limit is logged once per Start
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)  # one turn/start or steer at a time

    def settle(self) -> None:
        """Busy while the thread is active or a turn is running, so the outcome does not depend on
        whether turn/completed or the idle status arrives first."""
        if self.status != "disconnected":
            self.status = "busy" if self.thread_active or self.active_turn else "idle"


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
        return server_proc.agent_env("HARNESS_", "CODEX_")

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
        if "/" in (ctx.model or ""):  # an OpenCode provider/model, which Codex would not know
            raise RuntimeError(f"Codex model names have no provider prefix: clear Model or use one like "
                               f"{ctx.model.rsplit('/', 1)[1]}")
        cfg = overrides(ctx.mode, REPO, files.python(self.settings), files.BACKEND, self.settings.tokens_dir,
                        self.settings.tickets_dir, self.settings.codex_sandbox_ok)  # the monitor refusal
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.settings.codex_start_timeout_s  # one for the whole launch
        port, token = server_proc.free_port(), secrets.token_urlsafe(32)
        url = f"ws://127.0.0.1:{port}"
        cx = ctx.work / "codex"
        # The thread's workspace: Codex's sandbox makes mount points in it (.codex, .git, .agents, ...),
        # so it must be a dir the Operator user can write. The repo stays readable, never writable.
        workspace = cx / "workspace"
        try:
            server_proc.set_dir_mode(cx, 0o2770)
            server_proc.set_dir_mode(workspace, 0o2770)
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
                          on_server_gone=ctx.on_server_gone, slug=ctx.slug)
            if not supported(client.version):
                raise RuntimeError(unsupported(client.version or "(unknown version)"))
            rpc = _Rpc(client, deadline)
            try:
                account = await rpc("account/read", {})  # carries an email: never logged
            except CodexError as exc:
                raise RuntimeError(f"Codex account could not be read: {exc}") from exc
            if not (isinstance(account, dict) and account.get("account")):
                raise RuntimeError(SIGN_IN)
            st.thread_id, turns = await self._thread(rpc, ctx, skills, workspace)
            st.status = "idle"  # a thread just opened has no turn running
            try:
                pane = self.launcher.spawn(SpawnSpec(
                    slug=ctx.slug, cwd=workspace, env={**base, "TERM": "xterm-256color", PANE_TOKEN_ENV: token},
                    argv=[*pane_cmd, *pane_overrides(), "--remote", url, "--remote-auth-token-env", PANE_TOKEN_ENV,
                          "resume", st.thread_id],
                ))
            except OSError as exc:
                raise RuntimeError(NOT_FOUND) from exc
        except BaseException:
            await server_proc.stop_server(self.settings, server, ctx.os_user, ctx.on_server_gone, "Codex")
            if client is not None:
                await client.aclose()
            raise
        if ctx.transcript is not None:
            st.conversation = Conversation(ctx.transcript, turns, lambda kind: log.warning(
                "operator %s: a Codex item could not be shown in the conversation (%s)", ctx.slug, kind))
            st.reader = asyncio.create_task(self._read(st.conversation, ctx.slug))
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
        """The log's last line; "" when it cannot be read, or is a symlink the OS user put there."""
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            with os.fdopen(fd, "rb") as f:
                text = f.read().decode(errors="replace")
        except OSError:
            return ""
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return lines[-1][:300] if lines else "(no output)"

    async def _thread(self, rpc: "_Rpc", ctx: LaunchContext, skills: Path, workspace: Path) -> tuple[str, Any]:
        """The recorded thread when the server still knows it, else a new one; with its turns so
        far, as the server answered them (unchecked)."""
        try:
            await rpc("skills/extraRoots/set", {"extraRoots": [str(skills)]})
        except CodexError as exc:
            raise RuntimeError(f"Codex skills could not be set: {exc}") from exc
        # Both a resume and a new thread take the current mode's instructions and the model.
        params: dict[str, Any] = {
            "cwd": str(workspace),
            "developerInstructions": files.system_prompt(ctx.slug, REPO, ctx.mode, self.settings.operator_repos,
                                                  files.memory_dir(self.settings, ctx.slug)),
        }
        if ctx.model:
            params["model"] = ctx.model
        if ctx.resume and self.valid_session_id(ctx.resume):
            try:
                got = await rpc("thread/resume", {"threadId": ctx.resume, **params})
                tid = _thread_id(got)
                if tid is not None and self.valid_session_id(tid):
                    return tid, got["thread"].get("turns")
                log.info("operator %s: Codex resumed no usable thread; starting a new one", ctx.slug)
            except CodexError as exc:
                log.info("operator %s: Codex thread %s not resumed (%s); starting a new one",
                         ctx.slug, ctx.resume, exc)
        try:
            got = await rpc("thread/start", params)
        except CodexError as exc:
            raise RuntimeError(f"Codex thread could not be started: {exc}") from exc
        tid = _thread_id(got)
        if not (tid is not None and self.valid_session_id(tid)):
            raise RuntimeError("Codex server returned an invalid thread id")
        # A new thread has no rollout until it is named or has a turn, and until then the pane's
        # resume fails with "no rollout found"; naming it writes the rollout.
        try:
            await rpc("thread/name/set", {"threadId": tid, "name": f"harness {ctx.slug}"})
        except CodexError as exc:
            raise RuntimeError(f"Codex thread could not be saved: {exc}") from exc
        return tid, []

    @staticmethod
    async def _read(conversation: Conversation, slug: str) -> None:
        """The thread's conversation, into the phone's list. Only an error's kind is logged: its
        message may quote the conversation."""
        try:
            await conversation.load()
        except Exception as exc:  # noqa: BLE001 - shown as unavailable; the rest of the Operator goes on
            log.warning("operator %s: Codex's conversation can't be read (%s); shown as unavailable until the "
                        "next Start", slug, type(exc).__name__)
            conversation.broken()
            return
        await conversation.follow()

    async def _events(self, st: _CxState, slug: str, replies) -> None:
        """The server's notifications for this thread: its status, its turns and their replies.
        Ends as "disconnected" once the connection closes and what it sent has been read."""
        queue, client = st.client.events(), st.client
        closed = asyncio.create_task(client.closed.wait())
        try:
            while True:
                if queue.empty() and client.closed.is_set():
                    st.status = "disconnected"
                    log.warning("operator %s: Codex server connection closed", slug)
                    if st.conversation is not None:
                        st.conversation.lost()
                    return
                get = asyncio.create_task(queue.get())
                await asyncio.wait({get, closed}, return_when=asyncio.FIRST_COMPLETED)
                if not get.done():
                    get.cancel()
                    await asyncio.gather(get, return_exceptions=True)
                    if get.cancelled():  # else it got an event just before the cancel
                        continue
                try:
                    await self._event(st, slug, replies, get.result())
                except Exception:  # noqa: BLE001 - one odd event must not end the following
                    log.exception("operator %s: a Codex event could not be handled", slug)
        finally:
            closed.cancel()

    async def _event(self, st: _CxState, slug: str, replies, ev: Any) -> None:
        params = ev.get("params") if isinstance(ev, dict) else None
        if not isinstance(params, dict) or params.get("threadId") != st.thread_id:
            return  # another thread's (a side thread, say), or no thread's: none of this one's state
        method = ev.get("method")
        if st.conversation is not None:
            st.conversation.event(method, params)
        if method == "thread/status/changed":
            status = params.get("status")
            st.thread_active = isinstance(status, dict) and status.get("type") == "active"
        elif method == "turn/started":
            turn = params.get("turn")
            tid = turn.get("id") if isinstance(turn, dict) else None
            if isinstance(tid, str) and tid not in st.finished:
                st.active_turn = tid
        elif method == "item/completed":
            item = params.get("item")
            if (isinstance(item, dict) and item.get("type") == "agentMessage" and item.get("phase") != "commentary"
                    and isinstance(item.get("text"), str) and item["text"].strip()):
                st.finals[params.get("turnId") or st.active_turn or ""] = item["text"]
        elif method == "error":
            if error_kind(params.get("error")) == "limit":
                self._note_limit(st)
        elif method == "turn/completed":
            turn = params.get("turn")
            if not isinstance(turn, dict):
                return
            tid = turn.get("id")
            st.finished.append(tid)
            if st.active_turn == tid:
                st.active_turn = None
            if error_kind(turn.get("error")) == "limit":
                self._note_limit(st)
            text = st.finals.pop(tid, None) or st.finals.pop("", None)
            st.finals.clear()  # nothing from an earlier turn is posted later
            st.settle()
            if text and replies is not None:  # a turn of tool calls or commentary only has no reply
                if not replies.pending_causes(slug):  # no wake led to it: typed in the pane
                    replies.note_cause(slug, "owner")
                await replies.add(slug, text)
            return
        st.settle()

    @staticmethod
    def _note_limit(st: _CxState) -> None:
        """The usage limit ran out; logged once per Start."""
        if not st.limit_logged:
            st.limit_logged = True
            log.info("operator %s: Codex usage limit reached: wakes are taken but not answered", st.slug)

    def on_output(self, launched: Launched, scrollback: bytes) -> bytes | None:
        return None

    async def _call(self, st: _CxState, method: str, params: dict) -> Any:
        """A call bounded by codex_rpc_timeout_s: a server that stops answering refuses, so it
        never holds the send lock (the wake push, the owner's voice) until Stop."""
        try:
            async with asyncio.timeout(self.settings.codex_rpc_timeout_s):
                return await st.client.call(method, params)
        except TimeoutError:
            raise CodexError(f"Codex server did not answer {method}") from None

    async def _send(self, st: _CxState, text: str) -> None:
        """text into the thread: steered into the running turn, else a new turn. A steer refused
        because the turn just ended becomes a new turn, once. CodexError propagates."""
        params = {"threadId": st.thread_id, "input": [{"type": "text", "text": text}]}
        async with st.send_lock:
            turn = st.active_turn
            if turn is None and st.thread_active:
                # A turn (typed in the pane) is starting, its id not known yet: a turn/start now
                # would race it, and there is nothing to steer yet.
                raise CodexError("Codex is starting a turn; try again")
            if turn is not None:
                try:
                    await self._call(st, "turn/steer", {**params, "expectedTurnId": turn})
                    return
                except CodexError as exc:
                    if exc.kind != "stale_turn":
                        raise
                    if st.active_turn == turn:  # its turn/completed is still on the way
                        st.active_turn = None
            got = await self._call(st, "turn/start", params)
            turn = got.get("turn") if isinstance(got, dict) else None
            tid = turn.get("id") if isinstance(turn, dict) else None
            # Known before turn/started is read, so a wake right after steers it; never one already over.
            if isinstance(tid, str) and tid not in st.finished and st.active_turn is None:
                st.active_turn = tid
                st.settle()

    async def deliver(self, launched: Launched, wake: dict, busy: bool) -> bool:
        """True once the server took the wake (its content already carries the wake prefix), or
        refused it for the usage limit, which a retry would not change."""
        st: _CxState = launched.state
        try:
            await self._send(st, wake["content"])
        except CodexError as exc:
            if exc.kind == "limit":
                self._note_limit(st)
                return True
            log.info("operator %s: Codex refused wake %s: %s", st.slug, wake.get("id"), exc)
            return False
        return True

    def state(self, launched: Launched) -> str | None:
        st = launched.state
        return st.status if isinstance(st, _CxState) else None

    async def send_text(self, launched: Launched, proc: PtyProcess, text: str) -> None:
        """The owner's text into the thread; the pane is never typed into. CodexError propagates."""
        await self._send(launched.state, text)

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
        await end_tasks(st.events, st.reader)
        try:
            await server_proc.stop_server(self.settings, st.server, st.os_user, st.on_server_gone, "Codex")
        finally:
            await st.client.aclose()
