import json

import httpx
import pytest

from app.operator.mcp_server import BOX_TOOLS, BoxMcp, _token

READ = ["get_box", "list_runs", "get_run", "service_logs"]


def _mcp(actions, seen=None, fail=None):
    def handler(req: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append((req.method, req.url.path, req.content))
        if fail and req.url.path != "/api/agent/me":
            return httpx.Response(fail[0], json={"detail": fail[1]})
        if req.url.path == "/api/agent/me":
            return httpx.Response(200, json={"slug": "s", "box": "b", "profile": "p", "actions": actions})
        return httpx.Response(200, json={"ok": True})
    return BoxMcp(httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://t"))


async def test_box_mode_lists_only_allowed_tools():
    mcp = _mcp(["stop_service"])
    names = [t["name"] for t in await mcp._tool_list()]
    assert names == [*READ, "stop_service"]
    assert set(names) <= set(BOX_TOOLS)
    # narrowed profile shows on the next call
    mcp.api = _mcp([]).api
    assert [t["name"] for t in await mcp._tool_list()] == READ


async def test_calls_map_to_routes():
    seen = []
    mcp = _mcp(["stop_service"], seen)
    await mcp._call_tool("stop_service", {"run_id": "r1", "node_id": "n", "reason": "loop"})
    await mcp._call_tool("service_logs", {"run_id": "r1", "node_id": "n"})
    assert seen[0][:2] == ("POST", "/api/agent/runs/r1/services/n/stop")
    assert json.loads(seen[0][2]) == {"reason": "loop"}
    assert seen[1][:2] == ("GET", "/api/agent/runs/r1/services/n/logs")


def test_token_file_wins(tmp_path):
    f = tmp_path / "tok"
    f.write_text("from-file\n")
    env = {"HARNESS_TOKEN_FILE": str(f), "HARNESS_OPERATOR_TOKEN": "from-env"}
    assert _token(env) == "from-file"
    assert _token({"HARNESS_OPERATOR_TOKEN": "from-env"}) == "from-env"


async def test_a_403_comes_back_as_a_tool_error_with_its_message():
    mcp = _mcp(["run_tests"], fail=(403, "run_tests is not in this profile"))
    res = await mcp._call_tool("run_box_tests", {})
    assert res["isError"] is True
    body = json.loads(res["content"][0]["text"])
    assert body == {"status": 403, "detail": "run_tests is not in this profile"}


async def test_operator_tools_are_unknown():
    from app.operator.mcp_server import _RpcError
    with pytest.raises(_RpcError):
        await _mcp([])._call_tool("add_node", {})
