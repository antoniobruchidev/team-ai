import httpx
import pytest

from app.operator.mcp_server import BOX_TOOLS, STEP_TOOLS, TOOLS, HarnessMcp, ToolError


class _Api:
    def __init__(self, status=201, body=None):
        self.calls = []
        self.status, self.body = status, body if body is not None else {"id": "h1", "state": "waiting"}

    async def request(self, method, path, **kw):
        self.calls.append((method, path, kw.get("json")))
        return httpx.Response(self.status, json=self.body)


def _mcp(status=201, body=None):
    api = _Api(status, body)
    return api, HarnessMcp(api, "flow", None)


async def test_open_posts_the_arguments():
    api, mcp = _mcp()
    out = await mcp.tool_open_shell_command("sudo apt update", "refresh", "/home/me/proj")
    assert api.calls == [("POST", "/api/workflows/flow/shell",
                          {"command": "sudo apt update", "reason": "refresh", "cwd": "/home/me/proj"})]
    assert out["id"] == "h1"


async def test_shell_off_is_the_tool_error_with_its_message():
    _, mcp = _mcp(409, {"detail": {"error": "shell_off", "message": "the shell is off"}})
    with pytest.raises(ToolError) as e:
        await mcp.tool_open_shell_command("ls", "r", "/home/me")
    assert str(e.value) == "the shell is off"


async def test_refusal_message_comes_back_verbatim():
    _, mcp = _mcp(422, {"detail": {"error": "shell_refused", "message": "cwd is not inside your home"}})
    with pytest.raises(ToolError) as e:
        await mcp.tool_open_shell_command("ls", "r", "/etc")
    assert str(e.value) == "cwd is not inside your home"


async def test_string_detail_is_passed_too():
    _, mcp = _mcp(422, {"detail": "plain refusal"})
    with pytest.raises(ToolError, match="plain refusal"):
        await mcp.tool_open_shell_command("ls", "r", "/etc")


async def test_get_returns_state_exit_and_tail():
    body = {"id": "h1", "state": "exited", "exit": 0, "tail": "done\n"}
    api, mcp = _mcp(200, body)
    out = await mcp.tool_get_shell_command("h1")
    assert api.calls[0][:2] == ("GET", "/api/workflows/flow/shell/h1")
    assert (out["state"], out["exit"], out["tail"]) == ("exited", 0, "done\n")


async def test_get_unknown_handoff_is_the_tool_error():
    _, mcp = _mcp(404, {"detail": {"error": "unknown_handoff", "message": "no such handoff"}})
    with pytest.raises(ToolError, match="no such handoff"):
        await mcp.tool_get_shell_command("zz")


async def test_get_id_cannot_escape_the_route():
    api, mcp = _mcp(200, {})
    await mcp.tool_get_shell_command("../x")
    assert "/../" not in api.calls[0][1]


def test_listed_in_monitor_mode():
    for name in ("open_shell_command", "get_shell_command"):
        assert TOOLS[name][2] is False
        assert name not in BOX_TOOLS and name not in STEP_TOOLS
    assert TOOLS["open_shell_command"][1]["required"] == ["command", "reason", "cwd"]
    assert TOOLS["get_shell_command"][1]["required"] == ["id"]


def test_allowed_for_claude_code():
    from app.operator.files import _ALLOW
    assert "mcp__harness__open_shell_command" in _ALLOW
    assert "mcp__harness__get_shell_command" in _ALLOW
