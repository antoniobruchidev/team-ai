"""One resident operator per workflow: start, stop, status, terminal fan-out."""

import asyncio
import logging
import re
import json
import os
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.config import REPO, Settings
from app.operator import files
from app.operator.mcp_server import proc_parent
from app.operator.launcher import Launcher, PtyProcess, SpawnSpec
from app.store.bus import Bus
from app.store.runs import RunStore
from app.tokens import TokenStore

log = logging.getLogger(__name__)

SCROLLBACK_BYTES = 64 * 1024
STOP_GRACE_S = 5.0  # between the hang-up (or SIGTERM) and the kill
KILL_WAIT_S = 5.0  # after the kill; a session still alive then is abandoned, never waited on
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


@dataclass
class _Session:
    row_id: int
    mcp_config: Path
    proc: PtyProcess
    started_at: float
    session_id: str | None
    os_user: str | None = None
    scrollback: bytearray = field(default_factory=bytearray)
    reader: asyncio.Task | None = None
    report: dict | None = None  # the latest session frame from the operator's MCP server
    channels: int = 0  # its MCP server's open channels; none after a report means it is gone
    abandoned: bool = False  # survived its stop: counted as stopped, its pid left behind
    stopping: bool = False  # Stop was asked for; an exit without it is the session ending itself


# The CLI paints this prompt by positioning words with cursor moves, so spaces between words
# never reach the byte stream. Match on whitespace-stripped tokens.
CHANNEL_PROMPT_MARKERS = (b"developmentchannels", b"Entertoconfirm")


def _asks_channel_confirmation(scrollback: bytes) -> bool:
    """True once the CLI's --dangerously-load-development-channels prompt is fully painted."""
    plain = re.sub(rb"\s+", b"", _strip_ansi(bytes(scrollback)))
    return all(m in plain for m in CHANNEL_PROMPT_MARKERS)


def _strip_ansi(data: bytes) -> bytes:
    return re.sub(rb"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\x1b[()][A-Z0-9]|\x1b[=>]", b"", data)


class OperatorService:
    def __init__(self, settings: Settings, tokens: TokenStore, run_store: RunStore, launcher: Launcher):
        self.settings = settings
        self.tokens = tokens
        self.run_store = run_store
        self.launcher = launcher
        self.parent_of = proc_parent  # replaceable in tests
        self.terminal_bus = Bus()  # keyed by slug; payloads {"data": bytes}
        self._sessions: dict[str, _Session] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _operator_root(self) -> Path:
        return self.settings.operator_dir or self.settings.tokens_dir / "operator"

    def _work_dir(self, slug: str) -> Path:
        return self._operator_root() / slug

    def clear_leftovers(self) -> None:
        """At boot, before any Start: a session the previous backend left running (a crash, a
        kill -9) is gone, so its operator token is revoked and its mcp.json deleted."""
        self.tokens.revoke_all_operators()
        for mcp in self._operator_root().glob("*/mcp.json"):
            mcp.unlink(missing_ok=True)

    def _lock(self, slug: str) -> asyncio.Lock:
        return self._locks.setdefault(slug, asyncio.Lock())

    def work_dir(self, slug: str) -> Path:
        return self._work_dir(slug)

    def lock(self, slug: str) -> asyncio.Lock:
        """The per-slug lock Start and Stop hold; a workflow rename holds it too."""
        return self._lock(slug)

    def _resumable(self, session_id: str, recorded: bool = False) -> bool:
        """True when the session reported it is resumable (`recorded`, from its row) or Claude
        Code has a persisted transcript for this id. A session that booted to idle with no
        turn leaves none, and `--resume` on it aborts the CLI with 'No conversation found
        with session ID'."""
        if recorded:
            return True
        if self.settings.operator_os_user:
            return False  # that user's transcripts are not the owner's; only its report counts
        try:
            return any(self.settings.claude_projects_dir.glob(f"*/{session_id}.jsonl"))
        except OSError:
            return False

    def _live(self, slug: str) -> _Session | None:
        s = self._sessions.get(slug)
        return s if s is not None and not s.abandoned and s.proc.alive() else None

    def is_running(self, slug: str) -> bool:
        return self._live(slug) is not None

    def process(self, slug: str) -> PtyProcess | None:
        s = self._live(slug)
        return s.proc if s else None

    def scrollback(self, slug: str) -> bytes:
        s = self._sessions.get(slug)
        return bytes(s.scrollback) if s else b""

    async def start(self, slug: str, by: str) -> dict:
        async with self._lock(slug):
            await self._start(slug, by)
        return await self.status(slug)

    async def _start(self, slug: str, by: str) -> None:
        if self._live(slug):
            raise RuntimeError("already running")
        if self.settings.operator_os_user and self.settings.operator_dir is None:
            # The default (under the owner's tokens dir) is closed to another OS user.
            raise RuntimeError(
                "operator_dir must be set when operator_os_user is set: see scripts/setup-operator-user.sh"
            )
        await self._reap(slug)  # a session that ended on its own may still be cleaning up
        mode = (await self.run_store.get_workflow_settings(slug))["operator_mode"]
        last = await self.run_store.last_operator_session(slug)
        # A conversation belongs to the OS user that held it: another user's id aborts --resume.
        same_user = last is not None and last["os_user"] == self.settings.operator_os_user
        resume = last["session_id"] if same_user else None
        if resume and not self._resumable(resume, bool(last["resumable"])):
            resume = None  # no persisted transcript: --resume would abort the CLI
        work = self._work_dir(slug)
        perm = files.file_mode(self.settings)
        token = self.tokens.issue_operator(slug)
        try:
            py = files.python(self.settings)
            mcp = files.write_mcp_config(work, f"http://127.0.0.1:{self.settings.port}", token, slug, py, perm)
            sf = files.write_settings(work, mode, self.settings.tokens_dir, self.settings.tickets_dir, perm,
                                      mcp_config=mcp, python=py)
            prompt = files.system_prompt(slug, REPO, mode, self.settings.operator_repos)
            # The harness variables claude needs are set in mcp.json; none of the backend's leak.
            env = {k: v for k, v in os.environ.items() if not k.startswith("HARNESS_")}
            env["TERM"] = "xterm-256color"
            spec = SpawnSpec(slug=slug, cwd=REPO, env=env, argv=files.argv(self.settings, mcp, sf, prompt, resume))
            proc = self.launcher.spawn(spec)
        except BaseException:
            self.tokens.revoke_operator(slug)
            (work / "mcp.json").unlink(missing_ok=True)
            raise
        os_user = self.settings.operator_os_user
        row_id = await self.run_store.operator_session_start(slug, proc.pid, mode, by, os_user)
        if resume:  # carried forward until Claude Code's session file names the id it resumed into
            await self.run_store.operator_session_set_session_id(row_id, resume)
            await self.run_store.operator_session_set_resumable(row_id, True)  # it passed the check
        session = _Session(row_id=row_id, mcp_config=mcp, proc=proc, started_at=time.time(),
                           session_id=resume, os_user=os_user)
        self._sessions[slug] = session
        session.reader = asyncio.create_task(self._pump(slug, session))

    async def _pump(self, slug: str, session: _Session) -> None:
        """Drains the PTY into the scrollback and the terminal subscribers; closes the session at EOF."""
        confirmed = False
        try:
            while chunk := await session.proc.read():
                session.scrollback += chunk
                if len(session.scrollback) > SCROLLBACK_BYTES:
                    del session.scrollback[: len(session.scrollback) - SCROLLBACK_BYTES]
                self.terminal_bus.publish(slug, {"data": chunk})
                if not confirmed and _asks_channel_confirmation(session.scrollback):
                    # The CLI confirms --dangerously-load-development-channels interactively
                    # at every start; the first choice is the local-development one.
                    confirmed = True
                    session.proc.write(b"\r")
            while session.proc.alive():  # EOF can precede the exit by a moment
                await asyncio.sleep(0.05)
        finally:
            await self._close(slug, session)

    async def _close(self, slug: str, session: _Session) -> None:
        if self._sessions.get(slug) is session:
            self.tokens.revoke_operator(slug)
            session.mcp_config.unlink(missing_ok=True)
        if session.report is None and not session.stopping:
            # Ended on its own before its MCP server reported (a failed --resume does this):
            # never resume into it again.
            await self.run_store.operator_session_set_resumable(session.row_id, False)
        await self.run_store.operator_session_stop(session.row_id)

    async def _reap(self, slug: str) -> None:
        s = self._sessions.get(slug)
        if s is not None and s.reader is not None:
            await asyncio.gather(s.reader, return_exceptions=True)

    async def stop(self, slug: str) -> None:
        async with self._lock(slug):
            await self._stop(slug)

    async def _stop(self, slug: str) -> None:
        s = self._sessions.get(slug)
        if s is None:
            return
        s.stopping = True
        # Another OS user's session is never signalled directly (its group is led by sudo, as
        # root): it is hung up, then killed through the sudo rule when it reported its pid.
        await s.proc.terminate(STOP_GRACE_S, kill=self._killer(s), hang_up=bool(s.os_user),
                               kill_wait_s=KILL_WAIT_S)
        if s.proc.alive():
            s.abandoned = True
            if s.reader is not None:
                s.reader.cancel()  # its finally still records the stop
        await self._reap(slug)

    def _killer(self, s: _Session):
        """For another OS user's session that reported its pid: SIGKILL through the sudo rule
        (the backend may not signal that user's processes). None means the 2a terminate path."""
        pid = s.report["pid"] if s.report else None
        if not s.os_user or pid is None:
            return None
        cmd = [*self.settings.operator_sudo, "-u", s.os_user, "--", self.settings.operator_kill, "-KILL", str(pid)]

        async def kill() -> None:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
            )
            _, err = await proc.communicate()
            if proc.returncode:
                log.warning("operator kill %s failed (%s): %s", pid, proc.returncode, err.decode(errors="replace").strip())

        return kill

    async def shutdown(self) -> None:
        for slug in list(self._sessions):
            await self.stop(slug)

    async def set_mode(self, slug: str, mode: str, by: str) -> dict:
        async with self._lock(slug):
            await self.run_store.set_operator_mode(slug, mode, by)
            if self._live(slug):
                await self._stop(slug)
                await self._start(slug, by)  # --resume keeps the conversation
        return await self.status(slug)

    async def report(self, slug: str, frame: dict) -> None:
        """The operator's own account of its session (the MCP server reads Claude's files where
        the backend may not). Ignored when no session of this workflow is live or the frame is
        malformed; the latest one replaces the file read in `status`."""
        s = self._live(slug)
        if s is None:
            return
        sid, state, resumable = frame.get("session_id"), frame.get("status"), frame.get("resumable")
        if not isinstance(state, str) or not isinstance(resumable, bool):
            return
        if not (isinstance(sid, str) and _UUID.fullmatch(sid)):
            sid = None  # never reaches --resume
        s.report = {"pid": self._own_pid(s, frame.get("pid")), "session_id": sid, "status": state,
                    "resumable": resumable}
        if sid is None:
            return
        if sid != s.session_id:
            s.session_id = sid
            await self.run_store.operator_session_set_session_id(s.row_id, sid)
        await self.run_store.operator_session_set_resumable(s.row_id, resumable)

    def channel_opened(self, slug: str) -> _Session | None:
        """The operator's MCP server connected its channel; pass the result to channel_closed."""
        s = self._live(slug)
        if s is not None:
            s.channels += 1
        return s

    def channel_closed(self, s: _Session | None) -> None:
        if s is not None:
            s.channels -= 1

    def _own_pid(self, s: _Session, pid: object) -> int | None:
        """`pid` when it is the session's process or a descendant of it (a later task kills it,
        so a forged frame must not name anyone else's process), else None."""
        if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 1:
            return None
        cur: int | None = pid
        for _ in range(8):
            if cur == s.proc.pid:
                return pid
            if not cur or cur <= 1:
                return None
            cur = self.parent_of(cur)
        return None

    def _session_file(self, pid: int) -> dict | None:
        try:
            return json.loads((self.settings.claude_sessions_dir / f"{pid}.json").read_text())
        except (OSError, ValueError):
            return None

    async def status(self, slug: str) -> dict:
        wf = await self.run_store.get_workflow_settings(slug)
        out = {
            "agent": wf["operator_agent"], "model": wf["operator_model"],
            "mode": wf["operator_mode"], "wake_on_run_end": wf["wake_on_run_end"],
            "state": "stopped", "pid": None, "session_id": None, "started_at": None,
            "pending_wakes": await self.run_store.wakes_pending_count(slug), "os_user": None,
        }
        s = self._live(slug)
        if s is None:
            last = await self.run_store.last_operator_session(slug)
            out["session_id"] = last["session_id"] if last else None
            return out
        state = "starting"
        info = self._session_file(s.proc.pid) if s.report is None else None
        if s.report is not None:
            if s.channels == 0:  # it reported, then its MCP server went away: wakes cannot reach it
                state = "disconnected"
            elif s.report["status"] in ("idle", "busy"):
                state = s.report["status"]
        elif isinstance(info, dict):
            if info.get("status") in ("idle", "busy"):
                state = info["status"]
            sid = info.get("sessionId")
            if isinstance(sid, str) and sid and sid != s.session_id:
                s.session_id = sid
                await self.run_store.operator_session_set_session_id(s.row_id, sid)
        out.update(state=state, pid=s.proc.pid, session_id=s.session_id, started_at=s.started_at,
                   os_user=s.os_user)
        return out
