import json
import os
import sys
from pathlib import Path

from app.config import Settings
from app.operator import files

BACKEND = Path(__file__).resolve().parents[2]


def test_system_prompt_exact():
    assert files.system_prompt("flow", Path("/repo"), "monitor") == (
        'You are the operator of workflow "flow" in the Harness canvas at /repo. '
        'Operator mode: monitor. Before anything else, load the "operator" skill and follow it. '
        'Always answer in English, even when the owner writes or speaks in Italian or mixes the two.'
    )


def _settings(tmp_path, mode):
    path = files.write_settings(tmp_path / "op", mode, tmp_path / "tokens", tmp_path / "tickets",
                                mcp_config=tmp_path / "mcp.json", python=Path("/py"))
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
        # the tickets folder is closed the same way: the operator may run as the owner
        tickets_rule = f"Read(/{tmp_path / 'tickets'}/**)"
        assert tickets_rule in perms["deny"]
        assert tickets_rule.replace("Read(", "Edit(") in perms["deny"]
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
    assert server["args"] == ["-P", "-m", "app.operator.mcp_server"]
    # Claude Code ignores a server's "cwd": the backend reaches the package through PYTHONPATH,
    # which the operator's venv needs since it has no editable install of it.
    assert "cwd" not in server
    assert server["env"] == {
        "HARNESS_API": "http://127.0.0.1:7440", "HARNESS_OPERATOR_TOKEN": "tok", "HARNESS_SLUG": "flow",
        "PYTHONPATH": str(BACKEND),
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


def test_argv_runs_claude_through_sudo_as_the_os_user(tmp_path):
    s = Settings(tokens_dir=tmp_path, operator_os_user="harness-operator", operator_claude=Path("/x/claude"))
    assert files.argv(s, Path("m.json"), Path("s.json"), "p", None)[:7] == \
        ["sudo", "-n", "-H", "-u", "harness-operator", "--", "/x/claude"]


def test_command_without_an_os_user_is_the_claude_command():
    assert files.command(Settings(claude_command=["claude", "--x"])) == ["claude", "--x"]


def test_operator_files_are_group_readable_only_with_an_os_user(tmp_path):
    for settings, perm in ((Settings(), 0o600), (Settings(operator_os_user="harness-operator"), 0o640)):
        mode = files.file_mode(settings)
        assert mode == perm
        sf = files.write_settings(tmp_path / str(perm), "edit", tmp_path / "tokens", tmp_path / "tickets", mode,
                                mcp_config=tmp_path / "mcp.json", python=Path("/py"))
        mcp = files.write_mcp_config(tmp_path / str(perm), "http://x", "tok", "flow", Path("/py"), mode)
        assert sf.stat().st_mode & 0o777 == perm
        assert mcp.stat().st_mode & 0o777 == perm


def test_mcp_config_runs_the_operator_python(tmp_path):
    s = Settings(operator_python=Path("/var/lib/harness-operator/mcp-venv/bin/python"))
    path = files.write_mcp_config(tmp_path / "op", "http://x", "tok", "flow", files.python(s))
    assert json.loads(path.read_text())["mcpServers"]["harness"]["command"] == \
        "/var/lib/harness-operator/mcp-venv/bin/python"
    assert files.python(Settings()) == Path(sys.executable)


def test_os_user_settings_defaults():
    s = Settings()
    assert s.operator_os_user is None and s.operator_claude is None and s.operator_python is None
    assert s.operator_sudo == ["sudo", "-n", "-H"] and s.operator_kill == "/usr/bin/kill"


def test_an_os_user_that_does_not_exist_is_a_clear_error():
    import pytest

    with pytest.raises(RuntimeError, match="OS user no-such-harness-user does not exist: run scripts/setup-operator-user.sh"):
        files.command(Settings(operator_os_user="no-such-harness-user"))


def test_the_os_user_claude_defaults_to_its_home():
    import pwd

    me = pwd.getpwuid(os.getuid())
    assert files.command(Settings(operator_os_user=me.pw_name))[-1] == f"{me.pw_dir}/.local/bin/claude"


def test_system_prompt_names_the_repos_folder():
    assert files.system_prompt("flow", Path("/repo"), "edit", Path("/var/lib/harness/repos")) == (
        files.system_prompt("flow", Path("/repo"), "edit")
        + " Your own git repos live in /var/lib/harness/repos: one per project, local only, never"
        ' pushed (see "Your own repos" in the skill).'
    )


def test_argv_adds_the_repos_folder_only_when_set():
    s = Settings(claude_command=["claude"], operator_repos=Path("/var/lib/harness/repos"))
    out = files.argv(s, Path("/m.json"), Path("/s.json"), "P", None)
    assert out == ["claude", "--mcp-config", "/m.json",
                   "--dangerously-load-development-channels", "server:harness",
                   "--settings", "/s.json", "--add-dir", "/var/lib/harness/repos",
                   "--append-system-prompt", "P"]
    assert "--add-dir" not in files.argv(Settings(claude_command=["claude"]), Path("/m.json"),
                                         Path("/s.json"), "P", None)


def test_repos_dir_defaults_to_unset():
    assert Settings().operator_repos is None


def test_repos_dir_is_read_from_harness_operator_repos(monkeypatch):
    # The name the setup script and the guide print for .env.
    monkeypatch.setenv("HARNESS_OPERATOR_REPOS", "/var/lib/harness/repos")
    assert Settings().operator_repos == Path("/var/lib/harness/repos")
