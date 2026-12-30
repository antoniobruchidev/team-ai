"""The files and argv the operator is launched with: prompt, permission settings, MCP config."""

import asyncio
import json
import logging
import os
import pwd
import shlex
import subprocess
import sys
from pathlib import Path

from app.config import Settings

log = logging.getLogger(__name__)

BACKEND = Path(__file__).resolve().parents[2]
# What the messages name: the script that makes the Operator's user, and the home it gives it.
_MAC = sys.platform == "darwin"
SETUP_SCRIPT = "scripts/setup-operator-user-macos.sh" if _MAC else "scripts/setup-operator-user.sh"
OPERATOR_HOME = "/private/var/lib/harness-operator" if _MAC else "/var/lib/harness-operator"
OPERATOR_USER = "harness-operator"
# On a Mac: root's program that starts the Operator's in a session of their own (the setup script writes it).
RUN_AS_OPERATOR = "/private/var/lib/harness/bin/run-as-operator"
SERVER_NAME = "harness"  # the MCP server's name in mcp.json, its tools' prefix and its channel

# Claude Code 2.1.310 reports Write(...) and NotebookEdit(...) deny rules as never matching:
# Edit(...) covers all three tools, so only Edit rules are written.
_DENY = ["Edit(workflows/**)", "Edit(data/**)", "Edit(config/**)", "Edit(.env)"]
_ALLOW = [
    "mcp__harness__get_workflow", "mcp__harness__get_node_types", "mcp__harness__get_run",
    "mcp__harness__list_runs", "mcp__harness__node_history", "mcp__harness__get_mode",
    "mcp__harness__show_file",
    "mcp__harness__open_shell_command", "mcp__harness__get_shell_command",
    "mcp__harness_box__*",  # a box agent's own server: the harness checks each call against its profile
    "mcp__harness_step__*",  # an agent step's own server: it reaches only its own step
]


def memory_dir(settings: Settings, slug: str) -> Path | None:
    """This workflow's notes folder, inside its work folder; None while operator_dir is unset."""
    base = settings.operator_dir
    return None if base is None else base / slug / "memory"


def ensure_memory(work: Path) -> Path:
    """Creates `work/memory` at a Start when missing: group-writable and setgid, so the Operator's
    OS user writes in it through the work folder's group. An existing folder (its notes, owner
    and mode) is never touched; a symlink or a file in its place is refused."""
    mem = work / "memory"
    work.mkdir(parents=True, exist_ok=True)
    try:
        os.mkdir(mem, 0o2770)
    except FileExistsError:
        if mem.is_symlink() or not mem.is_dir():
            raise RuntimeError(f"{mem} is not a real directory") from None
        return mem
    fd = os.open(mem, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fchmod(fd, 0o2770)  # mkdir honours the umask and may drop setgid
    finally:
        os.close(fd)
    return mem


def system_prompt(slug: str, cwd: Path, mode: str, repos: Path | None = None,
                  memory: Path | None = None) -> str:
    prompt = (
        f'You are the operator of workflow "{slug}" in the Harness canvas at {cwd}. '
        f'Operator mode: {mode}. Before anything else, load the "operator" skill and follow it. '
        'Always answer in English, even when the owner writes or speaks in Italian or mixes the two.'
        " If the workflow's Goal node has no objective, ask the owner what the workflow is for"
        ' before you build or propose anything.'
    )
    if mode == "edit":
        prompt += ' Then write the objective and its criteria into the Goal node.'
    if repos:
        prompt += (f" Your own git repos live in {repos}: one per project, local only, never"
                   ' pushed (see "Your own repos" in the skill).')
    if memory is not None:
        prompt += (f" Your notes about this workflow live in {memory}: read MEMORY.md there before"
                   ' anything else, and keep it current (see "Your memory" in the skill).')
    return prompt


def file_mode(settings: Settings) -> int:
    """0640: the operator runs as its own OS user, and the setup script's setgid directory
    gives the files its group."""
    return 0o640


def python(settings: Settings) -> Path:
    return settings.operator_python or Path(sys.executable)


def sign_in(name: str) -> str:
    """What the owner types to run `name` as the Operator, to sign it in."""
    return f"sudo {RUN_AS_OPERATOR} {name}" if _MAC else f"sudo -iu {OPERATOR_USER} {OPERATOR_HOME}/.local/bin/{name}"


def require_launcher(settings: Settings) -> None:
    """On a Mac only root's launcher may start a program of the Operator: a program or a sudo command of the settings'
    own would start it in the owner's desktop session, where what it opens runs as the owner."""
    if not _MAC:
        return
    own = [name for name in ("operator_claude", "operator_codex", "operator_opencode") if getattr(settings, name) is not None]
    if settings.operator_sudo != Settings.model_fields["operator_sudo"].default:
        own.append("operator_sudo")
    if own:
        names = ", ".join(f"HARNESS_{name.upper()}" for name in own)
        raise RuntimeError(f"On a Mac the Operator's programs start only through {RUN_AS_OPERATOR}, away from your "
                           f"desktop: remove {names} from .env and restart TeamAI.")


def start_as(settings: Settings, os_user: str | None, name: str, path: Path | None,
             preserve: list[str] | None = None) -> list[str]:
    """`name` as the operator's OS user, through the sudo rule; `path` when the settings name another copy than the
    one in that user's home. sudo resets the environment, so the variables it needs are named in `preserve`."""
    require_launcher(settings)
    if not os_user:  # Start refuses first; never the owner's own copy
        raise RuntimeError(f"operator_os_user is not set: run {SETUP_SCRIPT}")
    sudo = [*settings.operator_sudo, *([f"--preserve-env={','.join(preserve)}"] if preserve else [])]
    if path is None or _MAC:
        try:
            home = pwd.getpwnam(os_user).pw_dir
        except KeyError:
            raise RuntimeError(f"OS user {os_user} does not exist: run {SETUP_SCRIPT}") from None
        if _MAC:  # never `sudo -u` (require_launcher says why)
            if os_user != OPERATOR_USER:
                raise RuntimeError(f"on a Mac the Operator's OS user is {OPERATOR_USER}: run {SETUP_SCRIPT}")
            return [*sudo, "--", RUN_AS_OPERATOR, name]
        path = Path(home) / ".local" / "bin" / name
    return [*sudo, "-u", os_user, "--", str(path)]


def command(settings: Settings) -> list[str]:
    """`claude` as the operator's OS user, through the sudo rule."""
    return start_as(settings, settings.operator_os_user, "claude", settings.operator_claude)


def write_private_text(path: Path, text: str, perm: int = 0o600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Never through a symlink: one planted at `path` fails the write instead of redirecting it.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, perm)
    with os.fdopen(fd, "w") as f:
        os.fchmod(f.fileno(), perm)
        f.write(text)
    return path


def _write_private(path: Path, data: dict, perm: int = 0o600) -> Path:
    return write_private_text(path, json.dumps(data, indent=2), perm)


async def sudo_kill(settings: Settings, os_user: str, pid: int, sig: str = "KILL") -> None:
    """Signals another OS user's process through the sudo rule (the backend may not signal it)."""
    cmd = [*settings.operator_sudo, "-u", os_user, "--", settings.operator_kill, f"-{sig}", str(pid)]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
    )
    _, err = await proc.communicate()
    if proc.returncode:
        log.warning("operator kill %s failed (%s): %s", pid, proc.returncode, err.decode(errors="replace").strip())


def reply_hooks(python: Path, mcp_config: Path) -> dict:
    """The settings' Stop hook: it reports each finished reply, with the backend URL and token from mcp.json.
    -P keeps the session's cwd off sys.path: a cwd holding an `operator` package shadows the stdlib."""
    command = (f"PYTHONPATH={shlex.quote(str(BACKEND))} {shlex.quote(str(python))} "
               f"-P -m app.operator.reply_hook {shlex.quote(str(mcp_config))}")
    return {"Stop": [{"hooks": [{"type": "command", "command": command, "timeout": 10}]}]}


def write_settings(dir: Path, mode: str, tokens_dir: Path, tickets_dir: Path, perm: int = 0o600, *,
                   mcp_config: Path, python: Path, steps_dir: Path | None = None, web: bool = False,
                   files: bool = False, repos: Path | None = None,
                   memory: Path | None = None) -> Path:
    """`web` and `files`: whether an agent step of the workflow has a profile with that tool, as
    read at Start. `files` opens only `steps_dir`, which holds each waiting step's scratch folder."""
    # Claude Code reads `//path` as absolute; `/path` would be relative to the settings file.
    abs_tokens = tokens_dir.resolve()
    abs_tickets = tickets_dir.resolve()  # other workflows' tickets: closed to the operator the same way
    deny = [
        *_DENY,
        f"Read(/{abs_tokens}/**)", f"Edit(/{abs_tokens}/**)",
        f"Read(/{abs_tickets}/**)", f"Edit(/{abs_tickets}/**)",
    ]
    if mode == "monitor":
        # Bash cannot be denied per path, and monitor means observe and report;
        # Read, Grep and Glob stay.
        deny.append("Bash")
    allow = list(_ALLOW)
    if web:
        allow += ["WebSearch", "WebFetch"]
    if files and steps_dir is not None:
        abs_steps = steps_dir.resolve()
        allow += [f"Read(/{abs_steps}/**)", f"Edit(/{abs_steps}/**)"]
    if memory is not None:  # both modes: notes are not a change to the workflow
        abs_memory = memory.resolve()
        allow += [f"Read(/{abs_memory}/**)", f"Edit(/{abs_memory}/**)"]
    permissions: dict = {"allow": allow, "deny": deny}
    if repos is not None:
        # The Operator's own repos folder, here and not as --add-dir: the flag asks "Adding a new
        # directory ... trust?" in every new conversation (its answer holds for one session only),
        # and a start nobody watches then waits there. A folder named in the settings file is not asked.
        permissions["additionalDirectories"] = [str(repos)]
    data = {
        "permissions": permissions,
        "hooks": reply_hooks(python, mcp_config),
    }
    return _write_private(dir / f"settings-{mode}.json", data, perm)


def write_mcp_config(dir: Path, api_url: str, token: str, slug: str, python: Path, perm: int = 0o600) -> Path:
    server = {
        "command": str(python),
        "args": ["-P", "-m", "app.operator.mcp_server"],
        # Claude Code ignores "cwd" here (the server starts in the session's cwd, the repo), and
        # the operator's venv has no editable install of the backend: PYTHONPATH finds the package.
        "env": {"HARNESS_API": api_url, "HARNESS_OPERATOR_TOKEN": token, "HARNESS_SLUG": slug,
                "PYTHONPATH": str(BACKEND)},
    }
    return _write_private(dir / "mcp.json", {"mcpServers": {SERVER_NAME: server}}, perm)


def argv(settings: Settings, mcp_config: Path, settings_file: Path, prompt: str, session_id: str | None) -> list[str]:
    return [
        *command(settings),
        "--mcp-config", str(mcp_config),
        # Without this the CLI skips the harness server's wakes ("server harness not in
        # --channels list for this session"); --channels takes only allowlisted plugins.
        # The session shows a one-time confirmation for it at startup, in the terminal pane.
        "--dangerously-load-development-channels", f"server:{SERVER_NAME}",
        "--settings", str(settings_file),
        "--append-system-prompt", prompt,
    ] + (["--resume", session_id] if session_id else [])
