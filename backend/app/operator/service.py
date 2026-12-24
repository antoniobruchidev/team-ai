"""One resident operator per workflow: start, stop, status, terminal fan-out."""

import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from app.agents.definitions import BoxAgentFiles, clear_scratch
from app.agents.profiles import ProfileStore
from app.config import Settings
from app.operator import files, wake_feed
from app.operator.agents import get_agent
from app.operator.agents.base import Launched, LaunchContext, OperatorAgent
from app.operator.agents.server_proc import kill_leftover_server
from app.operator.mcp_server import proc_parent
from app.operator.wake import bus_key
from app.operator.launcher import Launcher, PtyProcess
from app.store.bus import Bus
from app.store.runs import RunStore
from app.transcript.entries import FRAME_ENTRIES_MAX
from app.transcript.store import SessionFeed
from app.superop.key import KEY
from app.tokens import TokenStore

log = logging.getLogger(__name__)

SCROLLBACK_BYTES = 64 * 1024
STOP_GRACE_S = 5.0  # between the hang-up (or SIGTERM) and the kill
KILL_WAIT_S = 5.0  # after the kill; a session still alive then is abandoned, never waited on
_SERVER_NAMES = {"opencode": "OpenCode", "codex": "Codex"}  # an agent's background server, for the logs
# Start's refusal without setup 2b: the Operator never runs as the owner.
RESERVED_SLUG = ("The name 'super' is reserved for the super-operator, so this workflow's Operator cannot "
                 "start: rename the workflow, then start it.")
NO_2B = (f"The Operator runs as its own OS user: run sudo {files.SETUP_SCRIPT}, then set the "
         "variables it prints in .env (see docs/guide/operator.md).")


@dataclass
class _Session:
    row_id: int
    agent: OperatorAgent
    launched: Launched
    proc: PtyProcess  # launched.proc
    started_at: float
    session_id: str | None
    os_user: str | None = None
    model: str = ""  # the model it started with; the stored setting may change under it
    scrollback: bytearray = field(default_factory=bytearray)
    reader: asyncio.Task | None = None
    pusher: asyncio.Task | None = None  # pushes wakes to an agent with pushes_wakes
    report: dict | None = None  # the latest session frame from the operator's MCP server
    channels: int = 0  # its MCP server's open channels; none after a report means it is gone
    feed: object = None  # its newest channel: the only one whose transcript frames count
    transcript: SessionFeed | None = None  # what its adapter fills the conversation through
    abandoned: bool = False  # survived its stop: counted as stopped, its pid left behind
    stopping: bool = False  # Stop was asked for; an exit without it is the session ending itself


class OperatorService:
    def __init__(self, settings: Settings, tokens: TokenStore, run_store: RunStore, launcher: Launcher,
                 agents: Callable[[str], OperatorAgent] | None = None, wake=None, replies=None,
                 proxy=None, workflows=None, registry=None, transcripts=None):
        self.settings = settings
        self.workflows = workflows  # the WorkflowStore a Start reads its box agents from; None: none
        self.wake = wake  # WakeService; None: no wakes are pushed
        self.replies = replies  # ReplyService
        self.transcripts = transcripts  # TranscriptStore keyed by slug; None: conversations are not kept
        self.proxy = proxy  # (Grants, ProxyServer) or None
        self.tokens = tokens
        self.run_store = run_store
        self.launcher = launcher
        # The service's launcher, read at each Start: one injected in tests captures every agent's spawns.
        self.agents = agents or (lambda name: get_agent(name, settings, self.launcher))  # replaceable in tests
        self.parent_of = proc_parent  # replaceable in tests
        self.terminal_bus = Bus()  # keyed by slug; payloads {"data": bytes}
        self._sessions: dict[str, _Session] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        # Each box agent of a running Claude Code Operator as a subagent file with its own token.
        # So is each agent step (`registry` opens published masters to find theirs).
        self.box_files = BoxAgentFiles(settings, tokens, ProfileStore(run_store), self._operator_root(),
                                       running=self._runs_claude_code, lock=self._lock, registry=registry)

    def _operator_root(self) -> Path:
        return self.settings.operator_dir or self.settings.tokens_dir / "operator"

    def _work_dir(self, slug: str) -> Path:
        return self._operator_root() / slug

    async def clear_leftovers(self) -> None:
        """At boot, before any Start: a session the previous backend left running (a crash, a
        kill -9) is gone, so its operator token is revoked and its mcp.json deleted. An OpenCode
        or Codex server it left (holding the session), as its session row records
        it, is killed. A row with no OS user (an Operator that ran as the owner) is never
        signalled: its record is cleared."""
        self.tokens.revoke_all_operators()
        self.box_files.clear_all()  # its tokens too
        for mcp in self._operator_root().glob("*/mcp.json"):
            mcp.unlink(missing_ok=True)
        for steps in self._operator_root().glob("*/steps"):  # nor does any run, nor its steps' scratch
            clear_scratch(steps.parent)
        # From the backend's own database only: nothing under the operator dir (which the
        # operator user can write in 2b) decides what is signalled.
        for row in await self.run_store.operator_sessions_with_server():
            what = _SERVER_NAMES.get(row["agent"], row["agent"])
            try:
                if not row["os_user"]:
                    log.warning("leftover %s server pid %s from an Operator that ran as the owner "
                                "is not signalled; stop it by hand", what, row["server_pid"])
                    await self.run_store.operator_session_clear_server(row["id"])
                    continue
                if await kill_leftover_server(self.settings, int(row["server_pid"]), int(row["server_start"]),
                                              what):
                    await self.run_store.operator_session_clear_server(row["id"])
            except Exception:  # noqa: BLE001 - one workflow's leftover must not stop the boot
                log.exception("operator leftover server of session %s not cleared", row["id"])

    def _lock(self, slug: str) -> asyncio.Lock:
        return self._locks.setdefault(slug, asyncio.Lock())

    def work_dir(self, slug: str) -> Path:
        return self._work_dir(slug)

    def lock(self, slug: str) -> asyncio.Lock:
        """The per-slug lock Start and Stop hold; a workflow rename holds it too."""
        return self._lock(slug)

    def _live(self, slug: str) -> _Session | None:
        s = self._sessions.get(slug)
        return s if s is not None and not s.abandoned and s.proc.alive() else None

    def session_for(self, slug: str) -> _Session | None:
        """The live session of `slug` (its `agent` and `launched`), else None."""
        return self._live(slug)

    def is_running(self, slug: str) -> bool:
        return self._live(slug) is not None

    def _runs_claude_code(self, slug: str) -> bool:
        s = self.session_for(slug)
        return s is not None and s.agent.name == "claude_code"

    async def _write_box_files(self, slug: str) -> set[str]:
        """At a Claude Code launch, before the CLI starts: the box agents and agent steps of the
        stored workflow. Answers the tools (`web`, `files`) its agent steps' profiles hold."""
        wf = None
        if self.workflows is not None:
            try:
                wf = self.workflows.load(slug)
            except (OSError, ValueError):
                log.warning("operator %s: workflow not loaded; no box agents", slug)
        return await self.box_files.write(slug, wf)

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
        # Setup 2b only: the operator's own OS user, and its files outside the owner's tokens dir
        # (the default there is closed to another OS user).
        if slug == KEY:
            raise RuntimeError(RESERVED_SLUG)
        if not self.settings.operator_os_user or self.settings.operator_dir is None:
            raise RuntimeError(NO_2B)
        files.require_launcher(self.settings)
        if self._live(slug):
            raise RuntimeError("already running")
        await self._reap(slug)  # a session that ended on its own may still be cleaning up
        wf = await self.run_store.get_workflow_settings(slug)
        mode = wf["operator_mode"]
        agent = self.agents(wf["operator_agent"])
        last = await self.run_store.last_operator_session(slug, agent.name)
        # A conversation belongs to the OS user that held it: another user's id aborts --resume.
        same_user = last is not None and last["os_user"] == self.settings.operator_os_user
        resume = last["session_id"] if same_user else None
        # Not re-checked with valid_session_id here: Claude Code's session file may name an id its
        # report never would, and today such an id is resumed. The rows are per agent, so another
        # agent's id never reaches this one.
        if resume and not agent.resumable(resume, bool(last["resumable"])):
            resume = None  # no persisted transcript: --resume would abort the CLI
        os_user = self.settings.operator_os_user
        # Before anything is issued or written, so a refusal leaves nothing of this Start behind.
        files.ensure_memory(self._work_dir(slug))
        token = self.tokens.issue_operator(slug)
        row: dict[str, int | None] = {"id": None}

        async def on_server(pid: int, start: int) -> None:
            # A background server is recorded the moment it exists, before the agent finishes
            # launching: its session row is made now (its pane's pid follows).
            if row["id"] is None:
                row["id"] = await self.run_store.operator_session_start(slug, None, mode, by, os_user,
                                                                        agent=agent.name)
            await self.run_store.operator_session_set_server(row["id"], pid, start)

        async def on_server_gone() -> None:
            if row["id"] is not None:
                await self.run_store.operator_session_clear_server(row["id"])

        transcript = None
        if self.transcripts is not None and agent.pushes_wakes:  # else its MCP server reads the conversation
            transcript = SessionFeed(self.transcripts, slug)
        ctx = LaunchContext(slug=slug, mode=mode, model=wf["operator_model"], token=token, resume=resume,
                            os_user=os_user, work=self._work_dir(slug), perm=files.file_mode(self.settings),
                            replies=self.replies, on_server=on_server, on_server_gone=on_server_gone,
                            cap_usd=wf["operator_cap_usd"], proxy=self.proxy,
                            box_files=lambda: self._write_box_files(slug), transcript=transcript)
        try:
            launched = await agent.launch(ctx)
        except BaseException:
            self._end_transcript(slug, transcript)
            self.tokens.revoke_operator(slug)
            self.box_files.remove(slug)
            if row["id"] is not None:
                await self.run_store.operator_session_discard(row["id"])
            raise
        proc = launched.proc
        row_id = row["id"]
        try:
            if row_id is None:
                row_id = await self.run_store.operator_session_start(slug, proc.pid, mode, by, os_user,
                                                                     agent=agent.name)
            else:
                await self.run_store.operator_session_set_pid(row_id, proc.pid)
            session_id = launched.session_id or resume
            if session_id:  # a resumed id is carried forward until the agent names the id it resumed into
                await self.run_store.operator_session_set_session_id(row_id, session_id)
                await self.run_store.operator_session_set_resumable(row_id, True)  # it passed the check
        except BaseException:
            self._end_transcript(slug, transcript)
            await self._abort_launch(slug, agent, launched, os_user, row_id)
            raise
        session = _Session(row_id=row_id, agent=agent, launched=launched, proc=proc, started_at=time.time(),
                           session_id=session_id, os_user=os_user, model=ctx.model,
                           transcript=transcript)
        self._sessions[slug] = session
        session.reader = asyncio.create_task(self._pump(slug, session))
        if agent.pushes_wakes and self.wake is not None:
            session.pusher = asyncio.create_task(self._push_wakes(slug, session))

    def _end_transcript(self, slug: str, transcript: SessionFeed | None) -> None:
        """A Start failed: what its adapter read goes, and nothing more of it comes."""
        if transcript is not None:
            transcript.close()
            self.transcripts.forget(slug)

    async def _push_wakes(self, slug: str, session: _Session) -> None:
        """The channel socket's feed, pushed: the open wakes, then each new one, each through
        the agent's deliver(). A refused wake is retried, and no later one overtakes it."""
        while True:  # a failure (the replay's database read, say) starts the feed over
            queue = self.wake.bus.subscribe(bus_key(slug))  # before the replay, so nothing is missed
            try:
                await wake_feed.send_backlog(self.wake, slug, queue, lambda f: self._push(slug, session, f))
                while True:
                    await self._push(slug, session, await queue.get())
            except Exception:  # noqa: BLE001 - the replay sends only open wakes, so a restart is safe
                log.exception("operator %s: wake push failed; restarting it", slug)
            finally:
                self.wake.bus.unsubscribe(bus_key(slug), queue)
            await asyncio.sleep(self.settings.opencode_wake_retry_s)

    async def _push(self, slug: str, session: _Session, frame: dict) -> None:
        frame = {**frame, "content": "[harness wake] " + frame["content"]}
        agent, launched = session.agent, session.launched
        while True:
            if session.stopping:  # its server is about to go: the wake stays open for the next Start
                await asyncio.sleep(self.settings.opencode_wake_retry_s)
                continue
            try:
                if await agent.deliver(launched, frame, busy=agent.state(launched) == "busy"):
                    await wake_feed.delivered(self.wake, self.replies, slug, int(frame["id"]))
                    return
            except Exception:  # noqa: BLE001 - retried like a refusal; the feed must not end
                log.exception("operator %s: pushing wake %s failed", slug, frame.get("id"))
            await asyncio.sleep(self.settings.opencode_wake_retry_s)

    async def _abort_launch(self, slug: str, agent: OperatorAgent, launched: Launched, os_user: str | None,
                            row_id: int | None) -> None:
        """Start failed after the agent launched: nothing it started may outlive the failure."""
        self.tokens.revoke_operator(slug)
        self.box_files.remove(slug)
        try:
            await launched.proc.terminate(STOP_GRACE_S, hang_up=bool(os_user), kill_wait_s=KILL_WAIT_S)
        except Exception:
            log.exception("operator pane of %s did not stop after a failed start", slug)
        try:
            await agent.close(launched)
        except Exception:
            log.exception("operator agent %s of %s did not close after a failed start", agent.name, slug)
        for path in launched.files:
            path.unlink(missing_ok=True)
        if row_id is not None:
            try:
                await self.run_store.operator_session_stop(row_id)
            except Exception:
                log.exception("operator session row of %s not closed after a failed start", slug)

    async def _pump(self, slug: str, session: _Session) -> None:
        """Drains the PTY into the scrollback and the terminal subscribers; closes the session at EOF."""
        try:
            while chunk := await session.proc.read():
                session.scrollback += chunk
                if len(session.scrollback) > SCROLLBACK_BYTES:
                    del session.scrollback[: len(session.scrollback) - SCROLLBACK_BYTES]
                self.terminal_bus.publish(slug, {"data": chunk})
                reply = session.agent.on_output(session.launched, session.scrollback)
                if reply:
                    session.proc.write(reply)
            while session.proc.alive():  # EOF can precede the exit by a moment
                await asyncio.sleep(0.05)
        finally:
            await self._close(slug, session)

    async def _close(self, slug: str, session: _Session) -> None:
        if session.transcript is not None:
            session.transcript.close()
        if session.pusher is not None:
            session.pusher.cancel()
            await asyncio.gather(session.pusher, return_exceptions=True)
        try:
            await session.agent.close(session.launched)
        except Exception:
            log.exception("operator agent %s of %s did not close cleanly", session.agent.name, slug)
        if self._sessions.get(slug) is session:
            self.tokens.revoke_operator(slug)
            self.box_files.remove(slug)
            if self.transcripts is not None:
                self.transcripts.forget(slug)
            for path in session.launched.files:
                path.unlink(missing_ok=True)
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
        (the backend may not signal that user's processes). None means the plain terminate
        path: no OS user, or no pid to kill."""
        pids = s.agent.kill_pids(s.launched, s.report["pid"] if s.report else None)
        if not s.os_user or not pids:
            return None
        os_user = s.os_user

        async def kill() -> None:
            for pid in pids:
                await files.sudo_kill(self.settings, os_user, pid)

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
        if not (isinstance(sid, str) and s.agent.valid_session_id(sid)):
            sid = None  # never reaches --resume
        s.report = {"pid": self._own_pid(s, frame.get("pid")), "session_id": sid, "status": state,
                    "resumable": resumable}
        if sid is None:
            return
        if sid != s.session_id:
            s.session_id = sid
            await self.run_store.operator_session_set_session_id(s.row_id, sid)
        await self.run_store.operator_session_set_resumable(s.row_id, resumable)

    def transcript(self, slug: str, frame: dict) -> None:
        """One transcript frame from the operator's MCP server, for this workflow's conversation only.
        Untrusted: the store checks each entry. Ignored when no session of this workflow is live, or
        when its adapter, not its MCP server, reads the conversation (the agents wakes are pushed to)."""
        s = self._live(slug)
        if self.transcripts is None or s is None or s.agent.pushes_wakes:
            return
        kind = frame.get("type")
        if kind == "transcript_start":
            self.transcripts.start(slug)
        elif kind == "transcript" and isinstance(frame.get("put"), list):
            self.transcripts.put(slug, frame["put"][:FRAME_ENTRIES_MAX], frame.get("drop_from"))
        elif kind == "transcript_broken":
            self.transcripts.broken(slug)

    def channel_opened(self, slug: str, channel: object = None) -> _Session | None:
        """The operator's MCP server connected its channel; pass the result to channel_closed."""
        s = self._live(slug)
        if s is not None:
            s.channels += 1
            s.feed = channel
        return s

    def feeds(self, slug: str, s: _Session | None, channel: object) -> bool:
        """Whether `channel`, opened for `s`, may fill the conversation: the live session's newest one only.
        A frame still queued on an older one would land in a list begun after it."""
        return s is not None and s is self._live(slug) and s.feed is channel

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
            "agent": wf["operator_agent"], "model": wf["operator_model"], "cap_usd": wf["operator_cap_usd"],
            "mode": wf["operator_mode"], "wake_on_run_end": wf["wake_on_run_end"],
            "state": "stopped", "pid": None, "session_id": None, "started_at": None,
            "pending_wakes": await self.run_store.wakes_pending_count(slug), "os_user": None,
            # The OS user a Start would run as, known while stopped (os_user is the live session's).
            "runs_as": self.settings.operator_os_user,
            "has_menus": self.agents(wf["operator_agent"]).has_menus,
            "waiting": False,  # a permission prompt or a question is up (Claude Code says so)
        }
        s = self._live(slug)
        if s is None:
            last = await self.run_store.last_operator_session(slug)
            out["session_id"] = last["session_id"] if last else None
            return out
        state = "starting"
        known = s.agent.state(s.launched)  # None: this agent's state comes from its report or session file
        info = self._session_file(s.proc.pid) if known is None and s.report is None else None
        if known is not None:
            state = known
        elif s.report is not None:
            if s.channels == 0:  # it reported, then its MCP server went away: wakes cannot reach it
                state = "disconnected"
            else:
                out["waiting"] = s.report["status"] == "waiting"
                if s.report["status"] in ("idle", "busy"):
                    state = s.report["status"]
        elif isinstance(info, dict):
            if info.get("status") in ("idle", "busy"):
                state = info["status"]
            out["waiting"] = info.get("status") == "waiting"
            sid = info.get("sessionId")
            if isinstance(sid, str) and sid and sid != s.session_id:
                s.session_id = sid
                await self.run_store.operator_session_set_session_id(s.row_id, sid)
        out.update(state=state, pid=s.proc.pid, session_id=s.session_id, started_at=s.started_at,
                   os_user=s.os_user, has_menus=s.agent.has_menus, agent=s.agent.name, model=s.model)
        return out
