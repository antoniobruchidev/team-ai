import subprocess
from pathlib import Path

import pytest

from app.operator.agents import codex_config

REPO, PY, BACKEND = Path("/r/repo"), Path("/r/py"), Path("/r/backend")
REPO_ROOT = Path(__file__).resolve().parents[3]
TOK, TIC = Path("/r/tokens"), Path("/r/tickets")


def ov(mode, ok=True):
    out = codex_config.overrides(mode, REPO, PY, BACKEND, TOK, TIC, ok)
    assert out[0::2] == ["-c"] * (len(out) // 2)
    return dict(kv.split("=", 1) for kv in out[1::2])


COMMON = {
    "approval_policy": '"never"',
    "shell_environment_policy.exclude": '["HARNESS_*"]',
    "mcp_servers.harness.command": '"/r/py"',
    "mcp_servers.harness.args": '["-P", "-m", "app.operator.mcp_server"]',
    "mcp_servers.harness.cwd": '"/r/backend"',
    "mcp_servers.harness.env_vars":
        '["HARNESS_API", "HARNESS_OPERATOR_TOKEN", "HARNESS_SLUG", "HARNESS_AGENT", "PYTHONPATH"]',
    # Codex asks before an MCP tool call by default, which approval_policy "never" turns into a
    # refusal (seen live); the harness tools are pre-approved, and the API still guards them.
    "mcp_servers.harness.default_tools_approval_mode": '"approve"',
}


def test_edit_with_sandbox():
    got = ov("edit")
    assert got == {**COMMON,
                   "default_permissions": '"harness"',
                   "permissions.harness.extends": '":workspace"',
                   "permissions.harness.filesystem":
                       '{"/r/repo/workflows"="read", "/r/repo/data"="read", "/r/repo/config"="read", '
                       '"/r/repo/.env"="read", "/r/tokens"="deny", "/r/tickets"="deny"}'}


def test_edit_without_sandbox():
    assert ov("edit", False) == {**COMMON, "sandbox_mode": '"danger-full-access"'}


def test_monitor():
    got = ov("monitor")
    assert got == {**COMMON,
                   "default_permissions": '"harness"',
                   "permissions.harness.extends": '":read-only"',
                   "permissions.harness.filesystem": '{"/r/tokens"="deny", "/r/tickets"="deny"}'}


def test_never_both_sandbox_mode_and_profile():
    for mode, ok in (("edit", True), ("edit", False), ("monitor", True)):
        keys = ov(mode, ok)
        assert not ({"sandbox_mode", "default_permissions"} <= keys.keys())


def test_monitor_refused_without_sandbox():
    with pytest.raises(RuntimeError) as e:
        codex_config.overrides("monitor", REPO, PY, BACKEND, TOK, TIC, False)
    assert str(e.value) == "Codex's sandbox does not work on this machine: use edit mode or another agent."


def test_no_secret_in_overrides():
    for mode, ok in (("edit", True), ("edit", False), ("monitor", True)):
        text = " ".join(codex_config.overrides(mode, REPO, PY, BACKEND, TOK, TIC, ok))
        assert "HARNESS_OPERATOR_TOKEN=" not in text
        assert "Bearer" not in text


def test_supported(monkeypatch):
    monkeypatch.setattr(codex_config, "MAC", False)
    assert codex_config.supported("0.169.4")
    assert codex_config.supported("0.169.0")
    assert not codex_config.supported("0.170.0")
    assert not codex_config.supported("1.169.0")
    assert not codex_config.supported("garbage")
    assert not codex_config.supported("")


@pytest.mark.parametrize("version, good", [("0.169.1", True), ("0.169.0", False), ("0.169.10", False), ("0.169.1-alpha.1", False),
                                           ("0.170.0", False), ("#", False), ("51542779838", False), ("", False)])
def test_on_a_mac_only_a_version_that_was_checked_there_is_supported(tmp_path, monkeypatch, version, good):
    listed = tmp_path / "codex-checked.txt"
    listed.write_text("# 0.169.0 is only named here\n\n0.169.1 51542779838\n0.170.0 51542779839\n")
    monkeypatch.setattr(codex_config, "MAC", True)
    monkeypatch.setattr(codex_config, "CHECKED_ON_MAC", listed)
    assert codex_config.supported(version) is good
    if not good:
        assert codex_config.unsupported(version).startswith(f"Codex {version} was not checked on a Mac")
        assert "install @openai/codex@0.169.1 (sudo " in codex_config.unsupported(version)


def test_on_a_mac_without_the_list_no_version_is_supported(tmp_path, monkeypatch):
    monkeypatch.setattr(codex_config, "MAC", True)
    monkeypatch.setattr(codex_config, "CHECKED_ON_MAC", tmp_path / "none")
    assert not codex_config.supported("0.169.1")
    assert "none, is missing or empty: install TeamAI again" in codex_config.unsupported("0.169.1")


def test_the_list_is_where_a_release_has_it_and_names_the_installers_codex():
    from app.installer.subscription import CODEX_VERSION
    assert codex_config.CHECKED_ON_MAC == REPO_ROOT / "scripts/macos/codex-checked.txt"
    tracked = subprocess.run(["git", "ls-files", "scripts/macos/codex-checked.txt"], cwd=REPO_ROOT, capture_output=True, text=True).stdout
    assert tracked and CODEX_VERSION in codex_config.checked_on_mac()
