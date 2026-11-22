import json

import httpx
import pytest

from app.operator.mcp_server import STEP_TOOLS, StepMcp, _RpcError, _token


def _mcp(seen):
    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.raw_path.decode(), req.content))
        return httpx.Response(200, json={})
    return StepMcp(httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://t"))


CASES = [
    ("get_step", {"run_id": "r1"}, "GET", "/api/agent/step/r1", None),
    ("get_step", {"run_id": "a/b"}, "GET", "/api/agent/step/a%2Fb", None),
    ("answer_step", {"run_id": "r1", "answer": {"ok": [1]}}, "POST", "/api/agent/step/r1/answer",
     {"answer": {"ok": [1]}}),
    ("answer_step", {"run_id": "r1", "answer": "fine"}, "POST", "/api/agent/step/r1/answer", {"answer": "fine"}),
]


@pytest.mark.parametrize("name,args,method,path,body", CASES)
async def test_every_tool_maps_to_its_route(name, args, method, path, body):
    seen = []
    res = await _mcp(seen)._call_tool(name, args)
    assert "isError" not in res
    [(m, raw_path, content)] = seen
    assert (m, raw_path) == (method, path)
    assert (json.loads(content) if content else None) == body


@pytest.mark.parametrize("bad", [".", "..", ""])
@pytest.mark.parametrize("name", ["get_step", "answer_step"])
async def test_dot_and_empty_run_ids_are_refused(bad, name):
    seen = []
    args = {"run_id": bad, "answer": "x"} if name == "answer_step" else {"run_id": bad}
    res = await _mcp(seen)._call_tool(name, args)
    assert res["isError"] is True and seen == []


async def test_only_the_step_tools_are_listed_and_known():
    mcp = _mcp([])
    assert [t["name"] for t in await mcp._tool_list()] == list(STEP_TOOLS) == ["get_step", "answer_step"]
    with pytest.raises(_RpcError):
        await mcp._call_tool("get_box", {})
    init = await mcp._dispatch("initialize", {})
    assert "tools" in init["capabilities"] and "experimental" not in init["capabilities"]


def test_the_step_reads_its_token_file(tmp_path):
    f = tmp_path / "tok"
    f.write_text("from-file\n")
    assert _token({"HARNESS_AGENT": "step", "HARNESS_TOKEN_FILE": str(f), "HARNESS_OPERATOR_TOKEN": "x"}) == "from-file"
