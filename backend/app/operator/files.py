"""The files and argv the operator is launched with: prompt, permission settings, MCP config."""

import json
import os
from pathlib import Path

from app.config import Settings

BACKEND = Path(__file__).resolve().parents[2]
SERVER_NAME = "harness"  # the MCP server's name in mcp.json, its tools' prefix and its channel

# Claude Code 2.1.310 reports Write(...) and NotebookEdit(...) deny rules as never matching:
# Edit(...) covers all three tools, so only Edit rules are written.
_DENY = ["Edit(workflows/**)", "Edit(data/**)", "Edit(config/**)", "Edit(.env)"]
_ALLOW = [
    "mcp__harness__get_workflow", "mcp__harness__get_node_types", "mcp__harness__get_run",
    "mcp__harness__list_runs", "mcp__harness__node_history", "mcp__harness__get_mode",
]


def system_prompt(slug: str, cwd: Path, mode: str) -> str:
    return (
        f'You are the operator of workflow "{slug}" in the Harness canvas at {cwd}. '
        f'Operator mode: {mode}. Before anything else, load the "operator" skill and follow it.'
    )


def _write_private(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2)
    path.chmod(0o600)
    return path


def write_settings(dir: Path, mode: str, tokens_dir: Path) -> Path:
    # Claude Code reads `//path` as absolute; `/path` would be relative to the settings file.
    abs_tokens = tokens_dir.resolve()
    deny = [*_DENY, f"Read(/{abs_tokens}/**)", f"Edit(/{abs_tokens}/**)"]
    if mode == "monitor":
        # Bash cannot be denied per path, and monitor means observe and report;
        # Read, Grep and Glob stay.
        deny.append("Bash")
    return _write_private(dir / f"settings-{mode}.json", {"permissions": {"allow": list(_ALLOW), "deny": deny}})


def write_mcp_config(dir: Path, api_url: str, token: str, slug: str, python: Path) -> Path:
    server = {
        "command": str(python),
        "args": ["-m", "app.operator.mcp_server"],
        "cwd": str(BACKEND),
        "env": {"HARNESS_API": api_url, "HARNESS_OPERATOR_TOKEN": token, "HARNESS_SLUG": slug},
    }
    return _write_private(dir / "mcp.json", {"mcpServers": {SERVER_NAME: server}})


def argv(settings: Settings, mcp_config: Path, settings_file: Path, prompt: str, session_id: str | None) -> list[str]:
    return [
        *settings.claude_command,
        "--mcp-config", str(mcp_config),
        # Without this the CLI skips the harness server's wakes ("server harness not in
        # --channels list for this session"); --channels takes only allowlisted plugins.
        # The session shows a one-time confirmation for it at startup, in the terminal pane.
        "--dangerously-load-development-channels", f"server:{SERVER_NAME}",
        "--settings", str(settings_file),
        "--append-system-prompt", prompt,
    ] + (["--resume", session_id] if session_id else [])
