"""The interface every Operator agent implements: how it launches, what its pane needs, how text and
wakes reach it, which pids a stop kills."""

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from app.operator.launcher import PtyProcess


@dataclass
class LaunchContext:
    slug: str
    mode: str            # "edit" | "monitor"
    model: str           # operator_model; "" for the agent's default
    token: str           # this Start's operator token
    resume: str | None   # a session id that passed valid_session_id and resumable
    os_user: str | None
    work: Path           # the per-workflow operator dir
    perm: int            # files.file_mode(settings)
    replies: Any = None  # the ReplyService, for an agent that posts its own turns' replies
    # For an agent with a background server (OpenCode): on_server(pid, start) records it in the
    # backend's database as soon as it is spawned, on_server_gone() clears it once it has exited.
    on_server: Any = None
    on_server_gone: Any = None
    cap_usd: float | None = None  # the per-Start spending cap of a proxied agent; None: no cap
    proxy: Any = None  # (Grants, ProxyServer) for an agent whose provider is reached through the proxy
    box_files: Any = None  # async () -> set[str]: writes the box agents' and agent steps' subagent files (Claude Code only), answers the steps' profile tools; None: none
    # The conversation's list, for an agent whose adapter reads it: start() a new one,
    # put(entries, drop_from=None), broken(). None: not kept. Claude Code's comes over its channel.
    transcript: Any = None


@dataclass
class Launched:
    proc: PtyProcess              # the process shown in the pane
    session_id: str | None        # known at launch (OpenCode); None until reported (Claude Code)
    files: list[Path]             # deleted when the session closes (Claude Code: mcp.json)
    state: Any = None             # adapter-private per-session state


class OperatorAgent(Protocol):
    name: str                     # "claude_code" | "opencode" | "codex"
    pushes_wakes: bool            # True: the service pushes wakes through deliver()
    writes_to_pane: bool          # True: send_text types into proc, whose guard re-checks the session per write
    has_menus: bool               # True: the owner's menu keys and the phone's choice buttons apply

    def valid_session_id(self, sid: str) -> bool: ...

    def resumable(self, sid: str, recorded: bool) -> bool: ...

    async def launch(self, ctx: LaunchContext) -> Launched: ...

    def on_output(self, launched: Launched, scrollback: bytes) -> bytes | None: ...  # bytes to write back

    async def deliver(self, launched: Launched, wake: dict, busy: bool) -> bool: ...  # push agents only

    def state(self, launched: Launched) -> str | None: ...  # "idle"|"busy"|"disconnected"|None (unknown)

    async def send_text(self, launched: Launched, proc: PtyProcess, text: str) -> None: ...

    def kill_pids(self, launched: Launched, reported_pid: int | None) -> list[int]: ...

    async def close(self, launched: Launched) -> None: ...  # stop helpers and loops; idempotent
