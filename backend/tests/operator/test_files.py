import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.operator import files

BACKEND = Path(__file__).resolve().parents[2]


def test_system_prompt_exact():
    assert files.system_prompt("flow", Path("/repo"), "monitor") == (
        'You are the operator of workflow "flow" in the Harness canvas at /repo. '
        'Operator mode: monitor. Before anything else, load the "operator" skill and follow it. '
        'Always answer in English, even when the owner writes or speaks in Italian or mixes the two.'
        " If the workflow's Goal node has no objective, ask the owner what the workflow is for"
        ' before you build or propose anything.'
    )


def test_system_prompt_in_edit_mode_says_to_write_the_goal():
    monitor = files.system_prompt("flow", Path("/repo"), "monitor")
    edit = files.system_prompt("flow", Path("/repo"), "edit")
    line = ' Then write the objective and its criteria into the Goal node.'
    assert edit.endswith(line) and line not in monitor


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
    "mcp__harness__show_file",
    "mcp__harness__open_shell_command", "mcp__harness__get_shell_command",
    "mcp__harness_box__*", "mcp__harness_step__*",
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


def test_settings_for_agent_steps(tmp_path):
    def allow(**kw):
        path = files.write_settings(tmp_path / "op", "edit", tmp_path / "tokens", tmp_path / "tickets",
                                    mcp_config=tmp_path / "mcp.json", python=Path("/py"),
                                    steps_dir=tmp_path / "op" / "steps", **kw)
        return json.loads(path.read_text())["permissions"]["allow"]

    steps = tmp_path / "op" / "steps"
    assert allow(web=True, files=True) == [*ALLOW, "WebSearch", "WebFetch",
                                           f"Read(/{steps}/**)", f"Edit(/{steps}/**)"]
    assert allow(web=False, files=False) == ALLOW
    assert "mcp__harness_step__*" in ALLOW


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


SUDO_CLAUDE = ["sudo", "-n", "-H", "-u", "harness-operator", "--", "/x/claude"]


def _os_user_settings(**kw):
    return Settings(operator_os_user="harness-operator", operator_claude=Path("/x/claude"), **kw)


def test_argv_with_and_without_session(monkeypatch):
    monkeypatch.setattr(files, "_MAC", False)
    s = _os_user_settings()
    # Claude Code 2.1.310 drops a non-plugin server's channel notifications unless the
    # session names it as a development channel: `server:<name>`.
    base = [*SUDO_CLAUDE, "--mcp-config", "/m.json",
            "--dangerously-load-development-channels", "server:harness",
            "--settings", "/s.json", "--append-system-prompt", "P"]
    assert files.argv(s, Path("/m.json"), Path("/s.json"), "P", None) == base
    assert files.argv(s, Path("/m.json"), Path("/s.json"), "P", "abc") == [*base, "--resume", "abc"]


def test_settings_defaults():
    s = Settings()
    assert s.claude_sessions_dir == Path.home() / ".claude" / "sessions"
    assert s.operator_dir is None  # Start refuses until setup 2b sets it


def test_argv_runs_claude_through_sudo_as_the_os_user(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "_MAC", False)
    s = Settings(tokens_dir=tmp_path, operator_os_user="harness-operator", operator_claude=Path("/x/claude"))
    assert files.argv(s, Path("m.json"), Path("s.json"), "p", None)[:7] == \
        ["sudo", "-n", "-H", "-u", "harness-operator", "--", "/x/claude"]


def test_on_a_mac_the_operator_is_started_by_the_launcher_of_its_own_session(monkeypatch):
    """`sudo -u` would start it in the owner's desktop session, where what it opens runs as the owner."""
    monkeypatch.setattr(files, "_MAC", True)
    monkeypatch.setattr(files.pwd, "getpwnam", lambda user: SimpleNamespace(pw_dir="/home/of/it"))
    s = Settings(operator_os_user="harness-operator")
    run = "/private/var/lib/harness/bin/run-as-operator"
    assert files.command(s) == ["sudo", "-n", "-H", "--", run, "claude"]
    assert files.start_as(s, "harness-operator", "codex", None, ["A", "B"]) == \
        ["sudo", "-n", "-H", "--preserve-env=A,B", "--", run, "codex"]
    with pytest.raises(RuntimeError, match="harness-operator"):  # the launcher knows no other
        files.start_as(s, "somebody", "codex", None)


OWN = {"operator_claude": Path("/x/claude"), "operator_codex": Path("/x/codex"), "operator_opencode": Path("/x/opencode"),
       "operator_sudo": ["sudo", "-n", "-u", "harness-operator"]}


def _every_command(s):
    """What starts a program of the Operator, for each agent, as the agents themselves build it."""
    from app.operator.agents.codex import CodexAgent
    from app.operator.agents.opencode import OpenCodeAgent

    return {"claude": lambda: files.argv(s, Path("/m.json"), Path("/s.json"), "P", None),
            "codex": lambda: CodexAgent(s)._command(s.operator_os_user, ["A"]),
            "opencode": lambda: OpenCodeAgent(s, None, None)._command(s.operator_os_user, ["A"])}


@pytest.mark.parametrize("name", ["claude", "codex", "opencode"])
def test_on_a_mac_every_agent_goes_through_the_launcher(monkeypatch, name):
    monkeypatch.setattr(files, "_MAC", True)
    monkeypatch.setattr(files.pwd, "getpwnam", lambda user: SimpleNamespace(pw_dir="/home/of/it"))
    argv = _every_command(Settings(operator_os_user="harness-operator"))[name]()
    at = argv.index("--")
    assert "-u" not in argv[:at] and argv[at + 1:at + 3] == [files.RUN_AS_OPERATOR, name]
    assert files.sign_in(name) == f"sudo {files.RUN_AS_OPERATOR} {name}"


@pytest.mark.parametrize("name", ["claude", "codex", "opencode"])
@pytest.mark.parametrize("setting", OWN)
def test_on_a_mac_a_setting_that_goes_around_the_launcher_is_refused_by_its_name(monkeypatch, name, setting):
    monkeypatch.setattr(files, "_MAC", True)
    monkeypatch.setattr(files.pwd, "getpwnam", lambda user: SimpleNamespace(pw_dir="/home/of/it"))
    s = Settings(operator_os_user="harness-operator", **{setting: OWN[setting]})
    with pytest.raises(RuntimeError, match=f"remove HARNESS_{setting.upper()} from"):
        _every_command(s)[name]()


def test_on_a_mac_all_such_settings_are_named_at_once(monkeypatch):
    monkeypatch.setattr(files, "_MAC", True)
    with pytest.raises(RuntimeError, match="HARNESS_OPERATOR_CLAUDE, HARNESS_OPERATOR_CODEX, HARNESS_OPERATOR_OPENCODE, HARNESS_OPERATOR_SUDO"):
        files.require_launcher(Settings(**OWN))
    files.require_launcher(Settings())
    monkeypatch.setattr(files, "_MAC", False)
    files.require_launcher(Settings(**OWN))


def test_no_other_place_starts_a_program_as_the_operators_user():
    """A new `sudo -u harness-operator` would go around the launcher on a Mac: only these are known. In files.py: the
    sign-in and the start on Linux, and the signal, which starts nothing. The clone script refuses a Mac."""
    repo = files.BACKEND.parent
    as_it = re.compile(r"-i?u['\"]?,? *['\"]?(harness-operator|\$\{?OP_USER|\{?(files\.)?OPERATOR_USER|os_user|[\w.]*operator_os_user)")
    found = {}
    for path in [*(repo / "backend/app").rglob("*.py"), *(repo / "scripts").glob("*.sh")]:
        name = str(path.relative_to(repo))
        if name.startswith(("backend/app/installer/", "scripts/setup-operator-user")):  # with tests of their own
            continue
        if n := sum(bool(as_it.search(line)) for line in path.read_text().splitlines()):
            found[name] = n
    assert found == {"backend/app/operator/files.py": 3, "scripts/clone-operator-repo.sh": 1}


def test_the_clone_script_refuses_a_mac(tmp_path):
    (tmp_path / "uname").write_text("#!/bin/sh\necho Darwin\n")
    (tmp_path / "uname").chmod(0o755)
    r = subprocess.run(["bash", str(files.BACKEND.parent / "scripts/clone-operator-repo.sh"), "demo"], capture_output=True,
                       text=True, env={"PATH": f"{tmp_path}:/usr/bin:/bin"})
    assert r.returncode == 1 and "only for Linux" in r.stderr and "setup-operator-user-macos.sh" in r.stderr


def test_elsewhere_it_is_started_as_its_user(monkeypatch):
    monkeypatch.setattr(files, "_MAC", False)
    monkeypatch.setattr(files.pwd, "getpwnam", lambda user: SimpleNamespace(pw_dir="/home/of/it"))
    s = Settings(operator_os_user="somebody")
    assert files.start_as(s, "somebody", "codex", None, ["A"]) == \
        ["sudo", "-n", "-H", "--preserve-env=A", "-u", "somebody", "--", "/home/of/it/.local/bin/codex"]


def test_command_without_an_os_user_never_runs_the_owners_claude():
    with pytest.raises(RuntimeError, match="operator_os_user is not set"):
        files.command(Settings())


def test_operator_files_are_group_readable(tmp_path):
    mode = files.file_mode(Settings(operator_os_user="harness-operator"))
    assert mode == 0o640
    sf = files.write_settings(tmp_path, "edit", tmp_path / "tokens", tmp_path / "tickets", mode,
                              mcp_config=tmp_path / "mcp.json", python=Path("/py"))
    mcp = files.write_mcp_config(tmp_path, "http://x", "tok", "flow", Path("/py"), mode)
    assert sf.stat().st_mode & 0o777 == 0o640
    assert mcp.stat().st_mode & 0o777 == 0o640


def test_mcp_config_runs_the_operator_python(tmp_path):
    s = Settings(operator_python=Path("/var/lib/harness-operator/mcp-venv/bin/python"))
    path = files.write_mcp_config(tmp_path / "op", "http://x", "tok", "flow", files.python(s))
    assert json.loads(path.read_text())["mcpServers"]["harness"]["command"] == \
        "/var/lib/harness-operator/mcp-venv/bin/python"
    assert files.python(Settings()) == Path(sys.executable)


def test_os_user_settings_defaults():
    s = Settings()
    assert s.operator_os_user is None and s.operator_claude is None and s.operator_python is None
    assert s.operator_sudo == ["sudo", "-n", "-H"] and s.operator_kill == ("/bin/kill" if sys.platform == "darwin" else "/usr/bin/kill")


def test_an_os_user_that_does_not_exist_is_a_clear_error():
    with pytest.raises(RuntimeError, match=f"OS user no-such-harness-user does not exist: run {files.SETUP_SCRIPT}"):
        files.command(Settings(operator_os_user="no-such-harness-user"))


def test_the_os_user_claude_defaults_to_its_home(monkeypatch):
    import pwd

    monkeypatch.setattr(files, "_MAC", False)
    me = pwd.getpwuid(os.getuid())
    assert files.command(Settings(operator_os_user=me.pw_name))[-1] == f"{me.pw_dir}/.local/bin/claude"


def test_system_prompt_names_the_repos_folder():
    assert files.system_prompt("flow", Path("/repo"), "edit", Path("/var/lib/harness/repos")) == (
        files.system_prompt("flow", Path("/repo"), "edit")
        + " Your own git repos live in /var/lib/harness/repos: one per project, local only, never"
        ' pushed (see "Your own repos" in the skill).'
    )


def test_the_repos_folder_is_in_the_settings_file_never_a_flag(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "_MAC", False)
    """--add-dir asks "Adding a new directory ... trust?" in every new conversation, and an unattended
    start waits there. A folder named in the settings file is part of the workspace without a question
    (checked against the real CLI as the Operators' user, 2026-12-03)."""
    repos = Path("/var/lib/harness/repos")
    s = _os_user_settings(operator_repos=repos)
    out = files.argv(s, Path("/m.json"), Path("/s.json"), "P", None)
    assert out == [*SUDO_CLAUDE, "--mcp-config", "/m.json",
                   "--dangerously-load-development-channels", "server:harness",
                   "--settings", "/s.json", "--append-system-prompt", "P"]
    assert "--add-dir" not in out

    def perms(**kw):
        sf = files.write_settings(tmp_path / "op", "edit", tmp_path / "tokens", tmp_path / "tickets",
                                  mcp_config=tmp_path / "mcp.json", python=Path("/usr/bin/python3"), **kw)
        return json.loads(sf.read_text())["permissions"]

    assert perms(repos=repos)["additionalDirectories"] == ["/var/lib/harness/repos"]
    assert "additionalDirectories" not in perms()  # no repos folder configured: nothing is added


def test_repos_dir_defaults_to_unset():
    assert Settings().operator_repos is None


def test_repos_dir_is_read_from_harness_operator_repos(monkeypatch):
    # The name the setup script and the guide print for .env.
    monkeypatch.setenv("HARNESS_OPERATOR_REPOS", "/var/lib/harness/repos")
    assert Settings().operator_repos == Path("/var/lib/harness/repos")


def test_memory_dir_is_under_the_workflows_work_folder_and_none_without_operator_dir(tmp_path):
    assert files.memory_dir(Settings(operator_dir=tmp_path / "op"), "wf") == tmp_path / "op" / "wf" / "memory"
    assert files.memory_dir(Settings(operator_dir=None), "wf") is None


@pytest.mark.parametrize("umask", [0o022, 0o077])
def test_ensure_memory_creates_a_group_writable_setgid_folder(tmp_path, umask):
    old = os.umask(umask)
    try:
        made = files.ensure_memory(tmp_path / "work")
    finally:
        os.umask(old)
    assert made == tmp_path / "work" / "memory"
    assert made.is_dir() and made.stat().st_mode & 0o7777 == 0o2770


def test_ensure_memory_leaves_an_existing_folder_and_its_notes_alone(tmp_path):
    mem = tmp_path / "work" / "memory"
    mem.mkdir(parents=True)
    note = mem / "MEMORY.md"
    note.write_text("- a note\n")
    mem.chmod(0o750)
    assert files.ensure_memory(tmp_path / "work") == mem
    assert note.read_text() == "- a note\n"
    assert mem.stat().st_mode & 0o7777 == 0o750


def test_ensure_memory_refuses_a_symlink(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (tmp_path / "elsewhere").mkdir()
    (work / "memory").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(RuntimeError):
        files.ensure_memory(work)
    (work / "memory").unlink()
    (work / "memory").write_text("a file")
    with pytest.raises(RuntimeError):
        files.ensure_memory(work)


def test_the_prompt_names_the_memory_folder_only_when_given():
    base = files.system_prompt("flow", Path("/repo"), "edit")
    assert "memory" not in base
    assert files.system_prompt("flow", Path("/repo"), "edit", memory=Path("/op/flow/memory")) == (
        base + ' Your notes about this workflow live in /op/flow/memory: read MEMORY.md there before'
        ' anything else, and keep it current (see "Your memory" in the skill).')


@pytest.mark.parametrize("mode", ["edit", "monitor"])
def test_settings_allow_reading_and_editing_the_memory_folder_in_edit_and_monitor(tmp_path, mode):
    mem = tmp_path / "op" / "wf" / "memory"
    path = files.write_settings(tmp_path / "op", mode, tmp_path / "tokens", tmp_path / "tickets",
                                mcp_config=tmp_path / "mcp.json", python=Path("/py"), memory=mem)
    allow = json.loads(path.read_text())["permissions"]["allow"]
    assert f"Read(/{mem.resolve()}/**)" in allow and f"Edit(/{mem.resolve()}/**)" in allow
