"""The `-c key=value` overrides a Codex app-server starts with, per mode.

Values are TOML. None is a secret: the MCP server's environment is named (`env_vars`) and
copied from the app-server's own environment, so no value reaches argv."""

import json
import re
from pathlib import Path

MONITOR_REFUSAL = "Codex's sandbox does not work on this machine: use edit mode or another agent."
SUPPORTED_MINOR = "0.169"
_MCP_ENV = ["HARNESS_API", "HARNESS_OPERATOR_TOKEN", "HARNESS_SLUG", "HARNESS_AGENT", "PYTHONPATH"]
_EDIT_READ_ONLY = ("workflows", "data", "config", ".env")


def _table(entries: dict[str, str]) -> str:
    # An inline TOML table uses `=`, which json.dumps of a dict does not.
    return "{" + ", ".join(f"{json.dumps(k)}={json.dumps(v)}" for k, v in entries.items()) + "}"


def supported(version: str) -> bool:
    return re.fullmatch(r"0\.169\.\d+(?:[-+].*)?", version or "") is not None


def _flags(pairs: dict[str, str]) -> list[str]:
    out: list[str] = []
    for key, value in pairs.items():
        out += ["-c", f"{key}={value}"]
    return out


def pane_overrides() -> list[str]:
    """The pane's only `-c`: Codex's own right-click paste reads the desktop clipboard, which the
    Operator user cannot open, and prints "clipboard text is unavailable" in red; off leaves the
    paste to the terminal, which delivers it anyway. Not a permission override, which a remote
    resume refuses."""
    return _flags({"tui.right_click_paste": json.dumps("off")})


def _safety(mode: str, repo: Path, tokens_dir: Path, tickets_dir: Path, sandbox_ok: bool) -> dict[str, str]:
    if mode == "monitor" and not sandbox_ok:
        raise RuntimeError(MONITOR_REFUSAL)
    pairs: dict[str, str] = {"approval_policy": json.dumps("never")}
    denies = {str(tokens_dir): "deny", str(tickets_dir): "deny"}
    if mode == "monitor":
        pairs["default_permissions"] = json.dumps("harness")
        pairs["permissions.harness.extends"] = json.dumps(":read-only")
        pairs["permissions.harness.filesystem"] = _table(denies)
    elif sandbox_ok:
        pairs["default_permissions"] = json.dumps("harness")
        pairs["permissions.harness.extends"] = json.dumps(":workspace")
        reads = {str(repo / name): "read" for name in _EDIT_READ_ONLY}
        pairs["permissions.harness.filesystem"] = _table({**reads, **denies})
    else:
        # No profile: sandbox_mode and default_permissions cannot both be set.
        pairs["sandbox_mode"] = json.dumps("danger-full-access")
    return pairs


def overrides(mode: str, repo: Path, python: Path, backend: Path, tokens_dir: Path,
              tickets_dir: Path, sandbox_ok: bool) -> list[str]:
    """The app-server's: the safety overrides, the harness MCP server, and the shell's environment."""
    safety = _safety(mode, repo, tokens_dir, tickets_dir, sandbox_ok)
    tools = {
        "shell_environment_policy.exclude": json.dumps(["HARNESS_*"]),
        "mcp_servers.harness.command": json.dumps(str(python)),
        "mcp_servers.harness.args": json.dumps(["-P", "-m", "app.operator.mcp_server"]),
        "mcp_servers.harness.cwd": json.dumps(str(backend)),
        "mcp_servers.harness.env_vars": json.dumps(_MCP_ENV),
        # Without it every harness tool call is refused under approval_policy "never".
        "mcp_servers.harness.default_tools_approval_mode": json.dumps("approve"),
    }
    return _flags({**safety, **tools})
