"""Claude Code as the Operator: the CLI in a PTY, wakes pulled through its MCP server's channel."""

import asyncio
import re
from pathlib import Path

from app.config import REPO, Settings
from app.operator import files
from app.operator.agents import server_proc
from app.operator.agents.base import Launched, LaunchContext
from app.operator.launcher import Launcher, PtyProcess, SpawnSpec

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

# The CLI paints this prompt by positioning words with cursor moves, so spaces between words
# never reach the byte stream. Match on whitespace-stripped tokens.
CHANNEL_PROMPT_MARKERS = (b"developmentchannels", b"Entertoconfirm")

_KEEP = {"\n", "\t"}
UMASK = 0o007


# "Yes, add it" is the second choice of the --add-dir prompt; the CLI highlights "No, exit".
ADD_DIR_KEYS = b"\x1b[B\r"
# The prompt ignores keys in its first moments (tried on the real CLI: at once and after 0.3 s the
# keys did nothing, after 0.7 s and more they worked), so the answer is written after this long.
ADD_DIR_SETTLE_S = 1.5
# "Enter to confirm · Esc to cancel", or "Esc to exit · To add it, press ↓ to Yes, then Enter".
ADD_DIR_ENDS = (b"Entertoconfirm", b"toYes,thenEnter")


def _painted(scrollback: bytes, markers: tuple[bytes, ...]) -> bool:
    """True once the markers appear in this order, from the last time the first one was painted:
    an earlier prompt's "Enter to confirm" never counts for a later prompt."""
    plain = re.sub(rb"\s+", b"", _strip_ansi(bytes(scrollback)))
    at = plain.rfind(markers[0])
    for m in markers[1:]:
        if at < 0:
            return False
        at = plain.find(m, at + 1)
    return at >= 0


def _asks_channel_confirmation(scrollback: bytes) -> bool:
    """True once the CLI's --dangerously-load-development-channels prompt is fully painted."""
    return _painted(scrollback, CHANNEL_PROMPT_MARKERS)


def _asks_to_add(scrollback: bytes, folder: Path) -> bool:
    """True once the CLI's --add-dir prompt is fully painted, for exactly this folder."""
    named = b"Addinganewdirectory:" + re.sub(rb"\s+", b"", str(folder).encode()) + b"This"
    # The prompt's last line differs between CLI versions; it is the last thing painted in both.
    return any(_painted(scrollback, (named, b"Yes,addit", end)) for end in ADD_DIR_ENDS)


def _strip_ansi(data: bytes) -> bytes:
    return re.sub(rb"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07|\x1b[()][A-Z0-9]|\x1b[=>]", b"", data)


def paste_bytes(text: str) -> bytes:
    """The text as one bracketed paste (Enter is written separately). Escapes and other control characters are
    removed first, so nothing in a transcript can end the paste early or act as a keystroke."""
    clean = "".join(c for c in text if c in _KEEP or (ord(c) >= 0x20 and not 0x7F <= ord(c) <= 0x9F))
    return b"\x1b[200~" + clean.encode() + b"\x1b[201~"


class ClaudeCodeAgent:
    name = "claude_code"
    pushes_wakes = False  # its MCP server pulls wakes through the channel
    writes_to_pane = True
    has_menus = True

    def __init__(self, settings: Settings, launcher: Launcher | None = None):
        self.settings = settings
        self.launcher = launcher or Launcher()

    def valid_session_id(self, sid: str) -> bool:
        return bool(_UUID.fullmatch(sid))

    @staticmethod
    def _base_env() -> dict[str, str]:
        return server_proc.agent_env("HARNESS_")

    def resumable(self, sid: str, recorded: bool) -> bool:
        """True when the session reported it is resumable (`recorded`, from its row). The
        transcripts live in the operator user's home, which the backend does not read; a
        session that booted to idle with no turn leaves none, and `--resume` on it aborts the
        CLI with 'No conversation found with session ID'."""
        return recorded

    async def launch(self, ctx: LaunchContext) -> Launched:
        # ctx.model is OpenCode's alone: Claude Code keeps its own default.
        try:
            py = files.python(self.settings)
            step_tools: set[str] = set()
            if ctx.box_files is not None:
                # before the CLI starts, so its first agent scan sees them
                step_tools = await ctx.box_files() or set()
            mcp = files.write_mcp_config(ctx.work, f"http://127.0.0.1:{self.settings.port}", ctx.token, ctx.slug,
                                         py, ctx.perm)
            sf = files.write_settings(ctx.work, ctx.mode, self.settings.tokens_dir, self.settings.tickets_dir,
                                      ctx.perm, mcp_config=mcp, python=py, steps_dir=ctx.work / "steps",
                                      web="web" in step_tools, files="files" in step_tools)
            prompt = files.system_prompt(ctx.slug, REPO, ctx.mode, self.settings.operator_repos)
            # The harness variables claude needs are set in mcp.json; none of the backend's leak.
            env = self._base_env()
            env["TERM"] = "xterm-256color"
            # What it creates stays group-writable (its steps' scratch folders are the backend's to
            # remove), wherever sudo keeps this umask; the folders' default ACL covers it where not.
            spec = SpawnSpec(slug=ctx.slug, cwd=REPO, env=env,
                             argv=files.argv(self.settings, mcp, sf, prompt, ctx.resume), umask=UMASK)
            proc = self.launcher.spawn(spec)
        except BaseException:
            (ctx.work / "mcp.json").unlink(missing_ok=True)
            raise
        return Launched(proc=proc, session_id=None, files=[mcp], state={"confirmed": False})

    def on_output(self, launched: Launched, scrollback: bytes) -> bytes | tuple[float, bytes] | None:
        """What to type in answer to what was painted: bytes to write now, or (seconds, bytes) to
        write after a delay."""
        state = launched.state if isinstance(launched.state, dict) else {}
        repos = self.settings.operator_repos
        # The CLI asks at every start whether to trust the --add-dir folder. Only the harness's own
        # repos folder is answered here; a prompt naming any other folder stays the owner's.
        if repos is not None and not state.get("added") and _asks_to_add(scrollback, repos):
            launched.state = {**state, "added": True}
            return ADD_DIR_SETTLE_S, ADD_DIR_KEYS
        # The CLI confirms --dangerously-load-development-channels interactively
        # at every start; the first choice is the local-development one.
        if not state.get("confirmed") and _asks_channel_confirmation(scrollback):
            launched.state = {**state, "confirmed": True}
            return b"\r"
        return None

    async def deliver(self, launched: Launched, wake: dict, busy: bool) -> bool:
        raise NotImplementedError("Claude Code pulls its wakes through the channel")

    def state(self, launched: Launched) -> str | None:
        return None  # the service reads its report and session file

    async def send_text(self, launched: Launched, proc: PtyProcess, text: str) -> None:
        proc.write(paste_bytes(text))
        # Claude Code can read an Enter in the same chunk as a paste as part of the paste.
        await asyncio.sleep(0.15)
        proc.write(b"\r")

    def kill_pids(self, launched: Launched, reported_pid: int | None) -> list[int]:
        return [reported_pid] if reported_pid is not None else []

    async def close(self, launched: Launched) -> None:
        return None  # no helpers: the CLI and its MCP server end with the PTY
