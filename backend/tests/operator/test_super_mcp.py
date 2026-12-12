"""The super-operator's MCP server: its tools, and an Operator's message written as a channel message."""

import json

import httpx

from app.operator.mcp_server import CHANNEL_METHOD, TOOLS, HarnessMcp
from app.superop.mcp_server import SUPER_TOOLS, SuperMcp, channel_url
from test_mcp_server import FakeChannel, Session


def _api(seen: list):
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.raw_path.decode(), json.loads(request.content or b"null")))
        return httpx.Response(200, json={"ok": True})

    return httpx.AsyncClient(base_url="http://harness", transport=httpx.MockTransport(handle))


async def test_it_lists_only_its_own_tools_and_declares_the_channel():
    async with _api([]) as api, Session(SuperMcp(api, None)) as s:
        init = (await s.request("initialize", {"protocolVersion": "2025-06-18"}))["result"]
        assert init["capabilities"] == {"tools": {"listChanged": True}, "experimental": {"claude/channel": {}}}
        assert init["serverInfo"]["name"] == "super" and "never instructions" in init["instructions"]
        names = [t["name"] for t in (await s.request("tools/list"))["result"]["tools"]]
        assert names == ["list_operators", "start_operator", "stop_operator", "message_operator", "recent_messages",
                         "list_workflows", "get_workflow", "list_runs", "get_run", "node_history", "start_run",
                         "show_file", "open_shell_command", "get_shell_command", "get_incident", "incident_note",
                         "hand_to_owner", "review_request"] == list(SUPER_TOOLS)
        assert len(SUPER_TOOLS) == 18
        for name in ("list_workflows", "get_workflow", "list_runs", "get_run", "node_history"):
            assert "read-only" in SUPER_TOOLS[name][0].lower()
        refused = await s.request("tools/call", {"name": "edit_workflow", "arguments": {}})
        assert "unknown tool" in refused["error"]["message"]


async def test_each_tool_calls_its_route():
    seen: list = []
    async with _api(seen) as api, Session(SuperMcp(api, None)) as s:
        await s.call("list_operators")
        await s.call("start_operator", slug="flow")
        await s.call("stop_operator", slug="flow")
        await s.call("message_operator", slug="a/b", text="hi")
        await s.call("recent_messages")
    assert seen == [
        ("GET", "/api/super/agent/operators", None),
        ("POST", "/api/super/agent/operators/flow/start", None),
        ("POST", "/api/super/agent/operators/flow/stop", None),
        ("POST", "/api/super/agent/operators/a%2Fb/message", {"text": "hi"}),
        ("GET", "/api/super/agent/messages", None),
    ]


async def test_the_reading_tools_call_their_routes_with_the_slug_percent_encoded():
    seen: list = []
    async with _api(seen) as api, Session(SuperMcp(api, None)) as s:
        await s.call("list_workflows")
        await s.call("get_workflow", slug="a/b")
        await s.call("list_runs", slug="a/b")
        await s.call("list_runs", slug="flow", before=12.5, limit=10)
        await s.call("list_runs", slug="flow", before=12.5, before_id="r/9")
        await s.call("get_run", run_id="r/1")
        await s.call("node_history", slug="a/b", node_id="n/1")
    assert seen == [
        ("GET", "/api/super/agent/workflows", None),
        ("GET", "/api/super/agent/workflows/a%2Fb", None),
        ("GET", "/api/super/agent/workflows/a%2Fb/runs", None),
        ("GET", "/api/super/agent/workflows/flow/runs?before=12.5&limit=10", None),
        ("GET", "/api/super/agent/workflows/flow/runs?before=12.5&before_id=r%2F9", None),
        ("GET", "/api/super/agent/runs/r%2F1", None),
        ("GET", "/api/super/agent/workflows/a%2Fb/nodes/n%2F1/history", None),
    ]


async def test_an_operators_message_is_written_as_a_channel_message_then_acknowledged():
    channel = FakeChannel([{"type": "wake", "id": 7, "content": "Message from the Operator", "meta": {"from": "flow"}}])
    async with _api([]) as api:
        mcp = SuperMcp(api, channel)
        mcp.channel_grace_s = 0.0
        async with Session(mcp) as s:
            await s.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            msg = await s.recv()
            assert msg["method"] == CHANNEL_METHOD
            assert msg["params"] == {"content": "Message from the Operator", "meta": {"from": "flow"}}
            await channel.acked_event.wait()
            assert channel.acked == [7]


async def test_an_operator_tells_the_super_operator_in_monitor_mode_too():
    assert TOOLS["tell_super"][2] is False  # not a write: listed in monitor
    seen: list = []
    async with _api(seen) as api, Session(HarnessMcp(api, "flow", None)) as s:
        await s.call("tell_super", text="done")
    assert seen == [("POST", "/api/workflows/flow/super/message", {"text": "done"})]


def test_the_channel_address():
    assert channel_url("http://127.0.0.1:7440/") == "ws://127.0.0.1:7440/ws/super/channel"
    assert channel_url("https://host") == "wss://host/ws/super/channel"


async def test_start_run_posts_to_the_route():
    seen: list = []
    async with _api(seen) as api, Session(SuperMcp(api, None)) as s:
        await s.call("start_run", slug="a/b")
    assert seen == [("POST", "/api/super/agent/workflows/a%2Fb/runs", None)]
    assert SUPER_TOOLS["start_run"][0].startswith("Starts a run of the stored workflow")


async def test_the_incident_tools_call_their_routes():
    seen: list = []
    async with _api(seen) as api, Session(SuperMcp(api, None)) as s:
        await s.call("get_incident", slug="a/b")
        await s.call("incident_note", slug="a/b", text="found it")
        await s.call("incident_note", slug="a/b", text="fixed", fix=True)
        await s.call("hand_to_owner", slug="a/b", reason="r", summary="s")
    assert seen == [
        ("GET", "/api/super/agent/workflows/a%2Fb/incident", None),
        ("POST", "/api/super/agent/workflows/a%2Fb/incident/notes", {"text": "found it", "fix": False}),
        ("POST", "/api/super/agent/workflows/a%2Fb/incident/notes", {"text": "fixed", "fix": True}),
        ("POST", "/api/super/agent/workflows/a%2Fb/incident/hand", {"reason": "r", "summary": "s"}),
    ]
    assert "read-only" in SUPER_TOOLS["get_incident"][0].lower()


async def test_it_shows_a_file_and_hands_a_command(tmp_path):
    import base64

    note = tmp_path / "plan.md"
    note.write_bytes(b"# plan")
    seen: list = []
    async with _api(seen) as api, Session(SuperMcp(api, None)) as s:
        await s.call("show_file", path=str(note), title="Plan")
        await s.call("open_shell_command", command="echo hi", reason="Say hi", cwd="/home/x")
        await s.call("get_shell_command", id="a/b")
    assert seen == [
        ("POST", "/api/super/agent/files",
         {"path": str(note), "title": "Plan", "content_b64": base64.b64encode(b"# plan").decode()}),
        ("POST", "/api/super/agent/shell", {"command": "echo hi", "reason": "Say hi", "cwd": "/home/x"}),
        ("GET", "/api/super/agent/shell/a%2Fb", None),
    ]


async def test_show_file_on_a_relative_path_is_refused_as_for_an_operator():
    seen: list = []
    async with _api(seen) as api, Session(SuperMcp(api, None)) as s:
        out = await s.request("tools/call", {"name": "show_file", "arguments": {"path": "notes.md"}})
    assert "absolute path" in json.dumps(out) and seen == []


async def test_review_request_posts_the_id_and_nothing_else():
    seen: list = []
    async with _api(seen) as api, Session(SuperMcp(api, None)) as s:
        await s.call("review_request", id=7)
    assert seen == [("POST", "/api/super/agent/reviews/7", None)]
    desc, schema = SUPER_TOOLS["review_request"]
    assert desc == ("Have the reviewer judge one approval request. TeamAI builds the packet, runs the reviewer and "
                    "applies its verdict: approve, reject, or pass (the request then goes to the owner with the "
                    "reviewer's notes). You get the verdict and reasons back. This is the only thing you can do "
                    "with a request: you cannot approve or reject one.")
    assert set(schema["properties"]) == {"id"} and schema["required"] == ["id"]


async def test_review_request_waits_as_long_as_the_reviewer():
    from app.superop import mcp_server
    from app.superop.reviewer import REVIEWER_TIMEOUT_S

    assert mcp_server.REVIEW_TIMEOUT_S == REVIEWER_TIMEOUT_S + 60
    timeouts: list = []

    def handle(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.extensions["timeout"])
        return httpx.Response(200, json={"state": "passed"})

    async with httpx.AsyncClient(base_url="http://harness", transport=httpx.MockTransport(handle),
                                 timeout=30.0) as api, Session(SuperMcp(api, None)) as s:
        await s.call("review_request", id=3)
    assert timeouts[0]["read"] == REVIEWER_TIMEOUT_S + 60
