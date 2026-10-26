import json
import sys
from pathlib import Path

from app.config import Settings
from app.operator import files

BACKEND = Path(__file__).resolve().parents[2]


def test_system_prompt_exact():
    assert files.system_prompt("flow", Path("/repo"), "monitor") == (
        'You are the operator of workflow "flow" in the Harness canvas at /repo. '
        'Operator mode: monitor. Before anything else, load the "operator" skill and follow it.'
    )


def _settings(tmp_path, mode):
    path = files.write_settings(tmp_path / "op", mode, tmp_path / "tokens")
    assert path == tmp_path / "op" / f"settings-{mode}.json"
    return json.loads(path.read_text())["permissions"]


DENY_BOTH = [
    "Edit(workflows/**)", "Edit(data/**)", "Edit(config/**)", "Edit(.env)",
]
ALLOW = [
    "mcp__harness__get_workflow", "mcp__harness__get_node_types", "mcp__harness__get_run",
    "mcp__harness__list_runs", "mcp__harness__node_history", "mcp__harness__get_mode",
]


def test_settings_per_mode(tmp_path):
    monitor = _settings(tmp_path, "monitor")
    edit = _settings(tmp_path, "edit")
    tokens_rule = f"Read(/{tmp_path / 'tokens'}/**)"  # `//abs/path`: Claude Code's absolute-path form
    for perms in (monitor, edit):
        for rule in DENY_BOTH:
            assert rule in perms["deny"]
        assert tokens_rule in perms["deny"]
        assert tokens_rule.replace("Read(", "Edit(") in perms["deny"]
        assert not any(r.startswith(("Write(", "NotebookEdit(")) for r in perms["deny"])
        assert perms["allow"] == ALLOW
    assert "Bash" in monitor["deny"]
    assert "Bash" not in edit["deny"]
    assert len(monitor["deny"]) == len(edit["deny"]) + 1


def test_mcp_config(tmp_path):
    path = files.write_mcp_config(tmp_path / "op", "http://127.0.0.1:7440", "tok", "flow", Path(sys.executable))
    assert path == tmp_path / "op" / "mcp.json"
    server = json.loads(path.read_text())["mcpServers"]["harness"]
    assert server["command"] == sys.executable
    assert server["args"] == ["-m", "app.operator.mcp_server"]
    assert Path(server["cwd"]) == BACKEND
    assert server["env"] == {
        "HARNESS_API": "http://127.0.0.1:7440", "HARNESS_OPERATOR_TOKEN": "tok", "HARNESS_SLUG": "flow",
    }
    assert path.stat().st_mode & 0o077 == 0  # carries the operator token


def test_argv_with_and_without_session():
    s = Settings(claude_command=["claude", "--x"])
    # Claude Code 2.1.310 drops a non-plugin server's channel notifications unless the
    # session names it as a development channel: `server:<name>`.
    base = ["claude", "--x", "--mcp-config", "/m.json",
            "--dangerously-load-development-channels", "server:harness",
            "--settings", "/s.json", "--append-system-prompt", "P"]
    assert files.argv(s, Path("/m.json"), Path("/s.json"), "P", None) == base
    assert files.argv(s, Path("/m.json"), Path("/s.json"), "P", "abc") == [*base, "--resume", "abc"]


def test_settings_defaults():
    s = Settings()
    assert s.claude_command == ["claude"]
    assert s.claude_sessions_dir == Path.home() / ".claude" / "sessions"
    assert s.operator_dir is None  # resolved to tokens_dir / "operator", outside the repo
