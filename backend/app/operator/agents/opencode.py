"""OpenCode as the Operator: an HTTP server holding the session, and a TUI pane attached to it.

The server is a plain background process (not the pane), so this adapter stops it itself."""

import asyncio
import json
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
from app.operator.agents.base import Launched, LaunchContext
from app.operator.agents.opencode_client import OpenCodeClient, OpenCodeError
from app.operator.agents import server_proc
from app.operator.agents.opencode_config import ProviderKeyError, config
from app.operator.launcher import Launcher, PtyProcess, SpawnSpec
from app.operator.proxy.grants import Grant
from app.providers.catalog import Catalog
from app.providers.keys import KeySource
from app.transcript.opencode import Conversation

log = logging.getLogger(__name__)

_SID = re.compile(r"ses_[A-Za-z0-9]+")
_WAKE_PREFIX = "[harness wake] "
_XDG = ("config", "data", "state", "cache")
NO_PRICE = "add a price for this model in Settings → Models, or clear the cap."
ANTHROPIC_BASE = "https://api.anthropic.com/v1"
NOT_FOUND = "opencode not found: install @opencode/cli@2.3.0 as the Operator's OS user (see docs/guide/operator.md)"
SKILLS_DIR = REPO / ".claude" / "skills"
UNREADABLE_AFTER = 5  # failed reads in a row of a conversation whose server answers the rest
UNREADABLE_RETRY_S = 30.0  # each retry reads the whole history
IDLE_READ_S = 5.0  # between reads of an idle session's conversation, when the last found nothing new


@dataclass
class _OcState:
    client: OpenCodeClient
    server: asyncio.subprocess.Process
    password: str
    os_user: str | None
    on_server_gone: Any = None  # clears the server's record in the database once it has exited
    poll: asyncio.Task | None = None  # follows the session's status, replies and permission asks
    reader: asyncio.Task | None = None  # reads its conversation, apart from `poll` so it can't hold that up
    sends: int = 0  # wakes and texts the server accepted: the conversation is about to change
    closed: bool = False
    status: str | None = None  # "idle" | "busy" | "disconnected"; None before the first poll
    last_reply: str | None = None  # the id of the last assistant message seen
    baseline: bool = False  # last_reply was read once, so an old message is never posted again
    turn: bool = False  # busy was seen since the last reply was read
    pushed: bool = False  # a wake was accepted since then: its turn may start and end between polls
    grants: Any = None  # the proxy's Grants, and the Start's token in it: revoked when the session closes
    token: str | None = None
    gone: bool = False  # the server no longer knows the session (a 404): nothing reaches it until a restart


def _private_dir(path: Path, perm: int) -> None:
    # The operator user writes here through the setgid group; nobody else gets in.
    server_proc.set_dir_mode(path, 0o2770)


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


class OpenCodeAgent:
    name = "opencode"
    pushes_wakes = True  # the service will push wakes through its server (Task 8)
    writes_to_pane = False  # owner text goes over HTTP, not into the pane
    has_menus = False  # no ask rules, so no permission menus

    def __init__(self, settings: Settings, catalog: Catalog, keys: KeySource, launcher: Launcher | None = None):
        self.settings = settings
        self.catalog = catalog
        self.keys = keys
        self.launcher = launcher or Launcher()

    def valid_session_id(self, sid: str) -> bool:
        return bool(_SID.fullmatch(sid))

    def resumable(self, sid: str, recorded: bool) -> bool:
        # Whether the server still knows it is asked at launch; an unknown id gets a fresh session.
        return recorded

    def _command(self, os_user: str | None, preserve: list[str]) -> list[str]:
        """`opencode` as the operator's OS user. sudo resets the environment, so the variables
        the process needs are named for it to keep."""
        if not os_user:  # Start refuses first; never the owner's own opencode
            raise RuntimeError("operator_os_user is not set: run scripts/setup-operator-user.sh")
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
        names = {p.api_key_env for p in self.catalog.providers.values() if p.api_key_env}
        # Also any other *_API_KEY: sudo's env_reset is the real guard, this does not lean on it.
        names |= {k for k in os.environ if k.upper().endswith("_API_KEY")}
        return server_proc.agent_env("HARNESS_", "OPENCODE_", drop=names)

    def _price(self, name: str, model_id: str) -> tuple[float, float] | None:
        """The catalog's price for the provider-side id, or None when it has none (or only zeros).
        A model marked free is priced at 0."""
        m = self.catalog.find(name, model_id)
        if m is not None and m.free:
            return (0.0, 0.0)
        return (m.input_per_m, m.output_per_m) if m is not None and m.token_priced else None

    async def launch(self, ctx: LaunchContext) -> Launched:
        if not ctx.model:  # the server would start with no model it can authenticate to
            raise ProviderKeyError("choose a model for OpenCode (provider/model)")
        name, _, model_id = ctx.model.partition("/")
        cfg = self.catalog.providers.get(name)
        if cfg is None:
            raise ProviderKeyError(f"{name} is not in config/models.yaml")
        if cfg.local:  # a server on this machine or its network: reached directly, no key, no cap
            return await self._launch(ctx, None, None, None)
        if ctx.proxy is None:
            raise RuntimeError("the Operator key proxy is not running")
        grants, proxy = ctx.proxy
        price = self._price(name, model_id)
        if ctx.cap_usd is not None and price is None:
            raise ProviderKeyError(NO_PRICE)
        upstream = cfg.base_url or (ANTHROPIC_BASE if cfg.kind == "anthropic" else None)
        if not upstream:
            raise ProviderKeyError(f"{name} has no base_url in config/models.yaml")
        await self.keys.header(name)  # ProviderKeyError propagates
        model = self.catalog.find(name, model_id)
        token = grants.issue(Grant(slug=ctx.slug, provider=name, kind=cfg.kind, upstream=upstream, model=model_id,
                                   input_per_m=price[0] if price else 0.0, output_per_m=price[1] if price else 0.0,
                                   cap_usd=ctx.cap_usd,
                                   cache_write_per_m=model.cache_write_per_m if model else None,
                                   cache_read_per_m=model.cache_read_per_m if model else None))
        try:
            launched = await self._launch(ctx, proxy.url, token, grants)
        except BaseException:
            grants.revoke(token)
            raise
        return launched

    async def _launch(self, ctx: LaunchContext, proxy_url: str | None, token: str | None, grants) -> Launched:
        port, password = server_proc.free_port(), secrets.token_urlsafe(24)
        url = f"http://127.0.0.1:{port}"
        prompt = files.write_private_text(
            ctx.work / "operator-prompt.md",
            files.system_prompt(ctx.slug, REPO, ctx.mode, self.settings.operator_repos,
                               files.memory_dir(self.settings, ctx.slug)), ctx.perm)
        _closed_work_dir(ctx.work)
        oc = ctx.work / "opencode"
        for d in (oc, *(oc / x for x in _XDG)):
            _private_dir(d, ctx.perm)
        xdg = {f"XDG_{x.upper()}_HOME": str(oc / x) for x in _XDG}
        # Only what the harness MCP server reads. The provider's key stays in the backend: the server
        # holds a per-Start proxy token (in its config) instead.
        harness_env = {"HARNESS_API": f"http://127.0.0.1:{self.settings.port}",
                       "HARNESS_OPERATOR_TOKEN": ctx.token, "HARNESS_SLUG": ctx.slug}
        cfg = config(ctx.mode, ctx.model, self.catalog, harness_env, files.python(self.settings),
                     self.settings.tokens_dir, self.settings.tickets_dir, prompt, SKILLS_DIR,
                     proxy_url=proxy_url, proxy_token=token)
        base = self._base_env()
        shared = {"TERM": "xterm-256color", "OPENCODE_PASSWORD": password, **xdg}
        server_env = {**base, **shared, "OPENCODE_CONFIG_CONTENT": json.dumps(cfg)}
        server_names = ["OPENCODE_PASSWORD", "OPENCODE_CONFIG_CONTENT", *xdg]
        server_cmd = self._command(ctx.os_user, server_names)
        pane_cmd = self._command(ctx.os_user, ["OPENCODE_PASSWORD", *xdg])

        log_fd = server_proc.open_log(oc / "server.log", ctx.perm)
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
                      on_server_gone=ctx.on_server_gone, grants=grants, token=token)
        try:
            start = server_proc.start_time(server.pid)
            if ctx.on_server is not None and start is not None:  # in the database at once: a crash
                await ctx.on_server(server.pid, start)              # from here on leaves a record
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
        if ctx.transcript is not None:
            st.reader = asyncio.create_task(self._read(st, sid, ctx.slug, ctx.transcript))
        return Launched(proc=pane, session_id=sid, files=[], state=st)

    async def _read(self, st: _OcState, sid: str, slug: str, transcript) -> None:
        """The session's conversation, into the phone's list: at every poll while something happens,
        seldom while it is idle or can't be read. Only an error's kind is logged: its message may
        quote the conversation."""
        conversation, failed = Conversation(st.client, sid, transcript), 0
        loop = asyncio.get_running_loop()
        due, shown = 0.0, 0  # shown: the sends a later read has found a change after
        while True:
            stirring = st.status != "idle" or st.sends != shown
            if not st.gone and (loop.time() >= due or (stirring and not conversation.unreadable)):
                sends, idle, wait = st.sends, st.status == "idle", 0.0
                try:
                    if await conversation.poll(idle=idle):
                        shown = sends
                    elif idle:  # while busy, the end of the turn may come right after this read
                        wait = IDLE_READ_S  # cut short by anything stirring
                    failed = 0
                except Exception as exc:  # noqa: BLE001 - tried again
                    if st.status != "disconnected":  # else the server is away, not its conversation
                        failed += 1
                    if failed >= UNREADABLE_AFTER and not conversation.unreadable:
                        log.warning("operator %s: OpenCode's conversation can't be read (%s, HTTP status %s); "
                                    "shown as unavailable", slug, type(exc).__name__, getattr(exc, "status", None))
                        conversation.broken()
                    if conversation.unreadable:
                        wait = UNREADABLE_RETRY_S
                due = loop.time() + wait
            await asyncio.sleep(self.settings.opencode_poll_s)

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
                sid = ctx.resume
            else:
                sid = await st.client.create_session(REPO, f"Operator · {ctx.slug}")
                if not (isinstance(sid, str) and self.valid_session_id(sid)):
                    raise RuntimeError("OpenCode server returned an invalid session id")
            # A session keeps the model it last used, also over the config's: one resumed after the
            # model was changed would go on asking for the old one, now outside enabled_providers.
            provider, _, model_id = ctx.model.partition("/")
            await st.client.switch_model(sid, provider, model_id)
        except OpenCodeError as exc:
            raise RuntimeError(f"OpenCode session could not be opened: {exc}") from exc
        return sid

    async def _stop_server(self, st: _OcState) -> None:
        await server_proc.stop_server(self.settings, st.server, st.os_user, st.on_server_gone, "OpenCode")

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
        st.sends += 1
        return True

    def state(self, launched: Launched) -> str | None:
        st = launched.state
        return st.status if isinstance(st, _OcState) else None

    async def send_text(self, launched: Launched, proc: PtyProcess, text: str) -> None:
        """The owner's text as a message to the session; the pane is never typed into.
        OpenCodeError propagates to the caller."""
        st: _OcState = launched.state
        await st.client.prompt(launched.session_id, text)
        st.sends += 1

    def kill_pids(self, launched: Launched, reported_pid: int | None) -> list[int]:
        """The server's and the pane's real pids: under sudo, the OS user's processes below each sudo."""
        st: _OcState = launched.state
        pids = [st.server.pid, launched.proc.pid]
        return [user_pid for pid in pids for user_pid in server_proc.user_pids(pid, st.os_user)]

    async def close(self, launched: Launched) -> None:
        st = launched.state
        if not isinstance(st, _OcState) or st.closed:
            return
        st.closed = True
        tasks = [t for t in (st.poll, st.reader) if t is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await self._stop_server(st)
            await st.client.aclose()
        finally:
            if st.grants is not None and st.token is not None:
                st.grants.revoke(st.token)
