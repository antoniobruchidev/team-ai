import json

import httpx
import pytest

from app.operator.mcp_server import BOX_TOOLS, BoxMcp, _token

READ = ["get_box", "list_runs", "get_run", "service_logs"]


def _mcp(actions, seen=None, fail=None):
    def handler(req: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append((req.method, req.url.raw_path.decode(), req.content))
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


async def test_the_test_result_tools_come_with_run_tests():
    names = [t["name"] for t in await _mcp(["run_tests"])._tool_list()]
    assert names == [*READ, "run_box_tests", "test_summary", "list_failures", "get_test_failure"]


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
    env = {"HARNESS_AGENT": "box", "HARNESS_TOKEN_FILE": str(f), "HARNESS_OPERATOR_TOKEN": "from-env"}
    assert _token(env) == "from-file"
    assert _token({"HARNESS_OPERATOR_TOKEN": "from-env"}) == "from-env"
    # the Operator's server ignores the file
    assert _token({**env, "HARNESS_AGENT": "claude_code"}) == "from-env"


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


ALL = ["rerun_step", "run_tests", "restart_service", "stop_service"]
CASES = [
    ("get_box", {}, "GET", "/api/agent/box", None),
    ("list_runs", {}, "GET", "/api/agent/runs", None),
    ("get_run", {"run_id": "r1"}, "GET", "/api/agent/runs/r1", None),
    ("service_logs", {"run_id": "r1", "node_id": "b1.a"}, "GET", "/api/agent/runs/r1/services/b1.a/logs", None),
    ("service_logs", {"run_id": "r1", "node_id": "a/b"}, "GET", "/api/agent/runs/r1/services/a%2Fb/logs", None),
    ("rerun_step", {"run_id": "r1", "node_id": "b1.a"}, "POST", "/api/agent/runs/r1/rerun", {"node": "b1.a"}),
    ("run_box_tests", {}, "POST", "/api/agent/tests", None),
    ("test_summary", {}, "GET", "/api/agent/tests/summary", None),
    ("list_failures", {}, "GET", "/api/agent/tests/failures", None),
    ("get_test_failure", {"id": 11}, "GET", "/api/agent/tests/11/failure", None),
    ("restart_service", {"run_id": "r1", "node_id": "b1.a"}, "POST", "/api/agent/runs/r1/services/b1.a/restart", None),
    ("stop_service", {"run_id": "r1", "node_id": "a/b", "reason": "x"}, "POST",
     "/api/agent/runs/r1/services/a%2Fb/stop", {"reason": "x"}),
]


@pytest.mark.parametrize("name,args,method,path,body", CASES)
async def test_every_tool_maps_to_its_route(name, args, method, path, body):
    seen = []
    res = await _mcp(ALL, seen)._call_tool(name, args)
    assert "isError" not in res
    [(m, raw_path, content)] = seen
    assert (m, raw_path) == (method, path)
    assert (json.loads(content) if content else None) == body


@pytest.mark.parametrize("bad", [".", "..", ""])
@pytest.mark.parametrize("name,field", [("get_run", "run_id"), ("service_logs", "run_id"),
                                        ("restart_service", "node_id"), ("stop_service", "node_id")])
async def test_dot_and_empty_ids_are_refused(bad, name, field):
    seen = []
    args = {"run_id": "r1", "node_id": "n", "reason": "x", field: bad}
    args = {k: v for k, v in args.items() if k in BOX_TOOLS[name][1]["properties"]}
    res = await _mcp(ALL, seen)._call_tool(name, args)
    assert res["isError"] is True and seen == []


async def test_a_refused_me_is_a_clear_error():
    from app.operator.mcp_server import _RpcError
    mcp = _mcp([], fail=None)
    mcp.api = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(403, json={"detail": "revoked"})),
        base_url="http://t")
    with pytest.raises(_RpcError, match=r"refused \(403\): revoked"):
        await mcp._tool_list()


async def test_in_monitor_mode_no_action_tool_is_listed():
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"slug": "s", "box": "b", "profile": "p", "actions": [], "monitor": True})
    mcp = BoxMcp(httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://t"))
    assert [t["name"] for t in await mcp._tool_list()] == READ
