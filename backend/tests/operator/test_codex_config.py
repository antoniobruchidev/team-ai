from pathlib import Path

import pytest

from app.operator.agents import codex_config

REPO, PY, BACKEND = Path("/r/repo"), Path("/r/py"), Path("/r/backend")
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


def test_supported():
    assert codex_config.supported("0.169.4")
    assert codex_config.supported("0.169.0")
    assert not codex_config.supported("0.170.0")
    assert not codex_config.supported("1.169.0")
    assert not codex_config.supported("garbage")
    assert not codex_config.supported("")


def test_safety_overrides_are_the_servers_without_its_tools():
    for mode, ok in (("edit", True), ("edit", False), ("monitor", True)):
        out = codex_config.safety_overrides(mode, REPO, TOK, TIC, ok)
        got = dict(kv.split("=", 1) for kv in out[1::2])
        server = ov(mode, ok)
        assert got == {k: v for k, v in server.items() if not k.startswith(("mcp_servers.", "shell_"))}
        assert got["approval_policy"] == '"never"'
    with pytest.raises(RuntimeError):
        codex_config.safety_overrides("monitor", REPO, TOK, TIC, False)
