import asyncio
import json

import httpx

from app.operator.mcp_server import TV_TOOLS, HarnessMcp
from tests.operator.test_mcp_server import Session, _text


class FakeApi:
    """A fake harness API: `casting` is what the casting route answers (an Exception is raised, an int is that status)."""

    def __init__(self, casting=False, runs=None):
        self.casting = casting
        self.runs = [{"id": "run-9"}] if runs is None else runs
        self.calls: list[tuple[str, str, dict | None]] = []
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self._handle), base_url="http://t")

    def _handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body))
        path = request.url.path
        if path.endswith("/tv/casting"):
            if isinstance(self.casting, Exception):
                raise self.casting
            if isinstance(self.casting, int) and not isinstance(self.casting, bool):
                return httpx.Response(self.casting, json={"error": "boom"})
            return httpx.Response(200, json={"casting": self.casting})
        if path.endswith("/operator"):
            return httpx.Response(200, json={"mode": "full"})
        if path == "/api/runs":
            return httpx.Response(200, json=self.runs)
        if path.endswith("/tv/camera"):
            return httpx.Response(200, json={"camera": {"path": [], "focus": body["name"]}, "changed": True})
        if path.endswith("/runs"):
            return httpx.Response(201, json={"id": "run-10"})
        return httpx.Response(404, json={})

    def posts(self, suffix):
        return [b for m, p, b in self.calls if m == "POST" and p.endswith(suffix)]


def _mcp(fake, **kw):
    return HarnessMcp(fake.client, "flow", None, claude=False, cast_poll_s=0.02, **kw)


async def _names(s):
    return {t["name"] for t in (await s.request("tools/list"))["result"]["tools"]}


async def _notified(s):
    while True:
        msg = await s.recv()
        if msg.get("method") == "notifications/tools/list_changed":
            return


async def _initialized(s):
    await s.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
    await s.send({"jsonrpc": "2.0", "method": "notifications/initialized"})


async def test_tv_tools_hidden_until_cast():
    fake = FakeApi(casting=False)
    async with Session(_mcp(fake)) as s:
        await _initialized(s)
        assert not (await _names(s)) & TV_TOOLS
        fake.casting = True
        await asyncio.wait_for(_notified(s), 5)
        assert TV_TOOLS <= await _names(s)
    assert TV_TOOLS == {"tv_focus", "tv_zoom_out", "tv_open_box", "tv_back"}


async def test_first_tool_list_has_the_tv_tools_while_casting():
    fake = FakeApi(casting=True)
    mcp = HarnessMcp(fake.client, "flow", None, claude=False, cast_poll_s=3600)
    async with Session(mcp) as s:
        await _initialized(s)
        assert TV_TOOLS <= await asyncio.wait_for(_names(s), 5)


async def test_list_changed_when_cast_stops():
    fake = FakeApi(casting=True)
    async with Session(_mcp(fake)) as s:
        await _initialized(s)
        await asyncio.wait_for(_notified(s), 5)
        assert TV_TOOLS <= await _names(s)
        fake.casting = False
        await asyncio.wait_for(_notified(s), 5)
        assert not (await _names(s)) & TV_TOOLS


async def test_cast_watch_keeps_state_on_errors():
    fake = FakeApi(casting=True)
    async with Session(_mcp(fake)) as s:
        await _initialized(s)
        await asyncio.wait_for(_notified(s), 5)
        for failure in (httpx.ConnectError("down"), 500):
            fake.casting = failure
            n = len([c for c in fake.calls if c[1].endswith("/tv/casting")])
            while len([c for c in fake.calls if c[1].endswith("/tv/casting")]) < n + 2:
                await asyncio.sleep(0.02)
        # nothing was sent meanwhile: read raw, the first frame must be the ping's reply
        await s.send({"jsonrpc": "2.0", "id": 900, "method": "ping"})
        first = await s.recv()
        assert first.get("id") == 900, first
        assert TV_TOOLS <= await _names(s)


async def test_initialize_advertises_list_changed():
    for claude in (True, False):
        fake = FakeApi()
        mcp = HarnessMcp(fake.client, "flow", None, claude=claude, cast_poll_s=0.02)
        async with Session(mcp) as s:
            res = (await s.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}}))["result"]
            assert res["capabilities"]["tools"] == {"listChanged": True}


async def test_tv_focus_posts_the_name():
    fake = FakeApi(casting=True)
    async with Session(_mcp(fake)) as s:
        res = (await s.request("tools/call", {"name": "tv_focus", "arguments": {"name": "Render"}}))["result"]
        assert not res.get("isError")
        assert _text(res)["changed"] is True
    assert fake.posts("/api/workflows/flow/tv/camera") == [{"action": "focus", "name": "Render"}]


async def test_tv_error_surfaces_as_a_tool_error():
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(409, json={"error": "not_casting"})), base_url="http://t")
    async with Session(HarnessMcp(client, "flow", None, claude=False)) as s:
        res = await s.call("tv_back")
        assert res["isError"] is True
        assert _text(res)["detail"] == {"error": "not_casting"}


async def test_start_run_from_a_node_uses_the_newest_run():
    fake = FakeApi()
    async with Session(_mcp(fake)) as s:
        assert not (await s.call("start_run", from_node="render")).get("isError")
        assert not (await s.call("start_run", from_node="render", only_node=True)).get("isError")
    assert ("GET", "/api/runs", None) in fake.calls
    assert fake.posts("/api/workflows/flow/runs") == [
        {"step": False, "from_node": "render", "parent_run_id": "run-9", "continue_downstream": True},
        {"step": False, "from_node": "render", "parent_run_id": "run-9", "continue_downstream": False},
    ]


async def test_start_run_from_a_node_without_runs_is_an_error():
    fake = FakeApi(runs=[])
    async with Session(_mcp(fake)) as s:
        res = await s.call("start_run", from_node="render")
        assert res["isError"] is True
        assert _text(res) == {"error": "no_earlier_run"}
    assert fake.posts("/api/workflows/flow/runs") == []


async def test_plain_start_run_is_unchanged():
    fake = FakeApi()
    async with Session(_mcp(fake)) as s:
        await s.call("start_run")
    assert fake.posts("/api/workflows/flow/runs") == [{"step": False}]
