import asyncio
import contextlib
import inspect
import json
import os
import threading

import httpx
import pytest

from app.main import create_app
from tests.library.passed_test import passed_test
from app.operator.mcp_server import (
    HarnessMcp, WsChannel, _harness_kwargs, channel_url, find_session_file, session_report, stdio_streams,
)

GOAL = {"id": "goal", "type": "goal", "config": {"objective": "shout", "criteria": ["loud"]}}
OPERATOR = {"id": "operator", "type": "operator"}
ASK = {"id": "ask", "type": "human_input", "config": {"prompt": "Approve?"}}


class FakeChannel:
    """Yields the given wakes once, then stays open; records delivery acks."""

    def __init__(self, wakes):
        self.wakes = wakes
        self.acked: list[int] = []
        self.acked_event = asyncio.Event()
        self.calls = 0

    async def _gen(self):
        for w in self.wakes:
            yield w
        await asyncio.Event().wait()

    def __call__(self):
        self.calls += 1
        return self._gen()

    async def delivered(self, wake_id):
        self.acked.append(wake_id)
        self.acked_event.set()


class Session:
    """A HarnessMcp served over a pair of os.pipe()s, driven as Claude Code would."""

    def __init__(self, mcp):
        self.mcp = mcp
        self.next_id = 0

    async def __aenter__(self):
        to_srv_r, self._to_srv_w = os.pipe()
        self._from_srv_r, from_srv_w = os.pipe()
        srv_reader, srv_writer = await stdio_streams(to_srv_r, from_srv_w)
        self.reader, self.writer = await stdio_streams(self._from_srv_r, self._to_srv_w)
        self.task = asyncio.create_task(self.mcp.serve(srv_reader, srv_writer))
        return self

    async def __aexit__(self, *exc):
        self.writer.close()  # EOF on the server's stdin
        await asyncio.wait_for(self.task, 5)

    async def send(self, msg):
        self.writer.write((json.dumps(msg) + "\n").encode())
        await self.writer.drain()

    async def recv(self):
        line = await asyncio.wait_for(self.reader.readline(), 5)
        assert line, "server closed its stdout"
        return json.loads(line)

    async def request(self, method, params=None):
        self.next_id += 1
        await self.send({"jsonrpc": "2.0", "id": self.next_id, "method": method,
                         "params": params or {}})
        while True:
            msg = await self.recv()
            if msg.get("id") == self.next_id:
                return msg

    async def call(self, name, **arguments):
        msg = await self.request("tools/call", {"name": name, "arguments": arguments})
        return msg["result"]


@pytest.fixture
async def app(settings):
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        yield app


def _client(app, token):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://t",
        headers={"Authorization": f"Bearer {token}"},
    )


@pytest.fixture
async def owner(app):
    async with _client(app, app.state.tokens.owner_token()) as c:
        yield c


@pytest.fixture
async def api(app):
    async with _client(app, app.state.tokens.issue_operator("flow")) as c:
        yield c


async def _save(owner, nodes, edges=()):
    wf = (await owner.post("/api/workflows", json={"name": "Flow"})).json()
    wf["nodes"], wf["edges"] = [GOAL, OPERATOR, *nodes], list(edges)
    r = await owner.put("/api/workflows/flow", json=wf)
    assert r.status_code == 200, r.text
    return r.json()["workflow"]


async def _monitor(owner):
    r = await owner.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"})
    assert r.status_code == 200, r.text


def _text(result):
    [item] = result["content"]
    assert item["type"] == "text"
    return json.loads(item["text"])


async def test_initialize_declares_channel_and_name(api, owner):
    await _save(owner, [])
    async with Session(HarnessMcp(api, "flow", None)) as s:
        msg = await s.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        res = msg["result"]
        assert res["protocolVersion"] == "2025-06-18"
        assert res["capabilities"] == {"tools": {"listChanged": True}, "experimental": {"claude/channel": {}}}
        assert res["serverInfo"] == {"name": "harness", "version": "0.1"}
        assert '<channel source="harness">' in res["instructions"]
        assert (await s.request("ping"))["result"] == {}


async def test_initialize_answers_a_revision_with_unsolicited_notifications(api, owner):
    """Claude Code skips a channel whose connection negotiated a "modern" revision; the
    server/discover probe must fail (legacy era) and initialize must answer a legacy revision."""
    await _save(owner, [])
    async with Session(HarnessMcp(api, "flow", None)) as s:
        probe = await s.request("server/discover", {})
        assert probe["error"]["code"] == -32601
        msg = await s.request("initialize", {"protocolVersion": "2026-07-28", "capabilities": {}})
        assert msg["result"]["protocolVersion"] == "2025-11-25"
        msg = await s.request("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}})
        assert msg["result"]["protocolVersion"] == "2025-03-26"


async def test_tools_list_hides_writes_in_monitor(api, owner):
    await _save(owner, [])
    async with Session(HarnessMcp(api, "flow", None)) as s:
        names = {t["name"] for t in (await s.request("tools/list"))["result"]["tools"]}
        assert {"emit", "done", "add_node", "get_workflow", "get_mode"} <= names
        await _monitor(owner)
        names = {t["name"] for t in (await s.request("tools/list"))["result"]["tools"]}
        assert "emit" not in names and "add_node" not in names
        assert {"get_workflow", "get_run", "list_runs", "get_mode"} <= names


async def test_add_node_then_get_workflow(api, owner):
    before = await _save(owner, [])
    async with Session(HarnessMcp(api, "flow", None)) as s:
        added = await s.call("add_node", type="text", config={"text": "hi"}, title="Hello")
        assert not added.get("isError"), added
        node_id = _text(added)["id"]
        assert node_id.startswith("text-") and len(node_id) == len("text-") + 6
        got = _text(await s.call("get_workflow"))
        wf = got["workflow"]
        assert wf["revision"] == before["revision"] + 1
        [node] = [n for n in wf["nodes"] if n["id"] == node_id]
        assert node["type"] == "text" and node["config"] == {"text": "hi"}
        assert node["title"] == "Hello"


async def test_connect_bad_port_returns_issues(api, owner):
    await _save(owner, [{"id": "txt", "type": "text", "config": {"text": "x"}}])
    async with Session(HarnessMcp(api, "flow", None)) as s:
        res = await s.call("connect", source="txt", source_port="nope",
                           target="goal", target_port="result")
        assert res["isError"] is True
        body = _text(res)
        assert body["error"] == "edge_rejected"
        [issue] = body["issues"]
        assert issue["edge_id"] == "txt:nope->goal:result"
        wf = (await owner.get("/api/workflows/flow")).json()["workflow"]
        assert wf["edges"] == []


async def test_connect_missing_node_returns_400_issues(api, owner):
    await _save(owner, [])
    async with Session(HarnessMcp(api, "flow", None)) as s:
        res = await s.call("connect", source="ghost", source_port="text",
                           target="goal", target_port="result")
        assert res["isError"] is True
        body = _text(res)
        assert body["status"] == 400
        [issue] = body["detail"]["issues"]
        assert issue["edge_id"] == "ghost:text->goal:result" and issue["level"] == "error"


async def test_emit_in_monitor_is_refused(api, owner):
    await _save(owner, [ASK])
    run = (await owner.post("/api/workflows/flow/runs", json={})).json()
    await _monitor(owner)
    async with Session(HarnessMcp(api, "flow", None)) as s:
        res = await s.call("emit", run_id=run["id"], port="answer", value="x")
        assert res["isError"] is True
        body = _text(res)
        assert body["error"] == "monitor_mode"
        assert body["attempted"] == f"POST /api/runs/{run['id']}/emit"


async def test_channel_wake_is_written_and_acknowledged(api, owner):
    await _save(owner, [])
    wake = {"type": "wake", "id": 7, "content": "Wake: workflow flow ...",
            "meta": {"wake_id": 7, "run_id": "r1"}}
    channel = FakeChannel([wake])
    async with Session(HarnessMcp(api, "flow", channel, channel_grace_s=0)) as s:
        await s.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        await s.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        msg = await s.recv()
        assert msg == {
            "jsonrpc": "2.0",
            "method": "notifications/claude/channel",
            "params": {"content": wake["content"], "meta": wake["meta"]},
        }
        await asyncio.wait_for(channel.acked_event.wait(), 5)
        assert channel.acked == [7]


class FlakyChannel:
    """First iteration yields a malformed wake, then fails; the next one yields a good wake."""

    def __init__(self, good):
        self.good = good
        self.calls = 0
        self.acked: list[int] = []
        self.acked_event = asyncio.Event()

    async def _gen(self):
        self.calls += 1
        if self.calls == 1:
            yield {"type": "wake", "id": 1}  # no content: skipped, not fatal
            raise RuntimeError("boom")
        yield self.good
        await asyncio.Event().wait()

    def __call__(self):
        return self._gen()

    def delivered(self, wake_id):
        self.acked.append(wake_id)
        self.acked_event.set()


async def test_channel_pump_survives_malformed_wakes_and_errors(api, owner):
    await _save(owner, [])
    good = {"type": "wake", "id": 9, "content": "Wake: ...", "meta": {"wake_id": "9"}}
    channel = FlakyChannel(good)
    async with Session(HarnessMcp(api, "flow", channel, channel_retry_s=0.01, channel_grace_s=0)) as s:
        await s.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        await s.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        msg = await s.recv()
        assert msg["params"] == {"content": "Wake: ...", "meta": {"wake_id": "9"}}
        await asyncio.wait_for(channel.acked_event.wait(), 5)
    assert channel.acked == [9] and channel.calls == 2


WAKE = {"type": "wake", "id": 7, "content": "Wake: workflow flow ...", "meta": {"wake_id": "7"}}


async def _initialized(s):
    await s.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
    await s.send({"jsonrpc": "2.0", "method": "notifications/initialized"})


async def test_channel_waits_the_grace_before_the_first_wake(api, owner):
    # A relaunched Claude Code drops a channel notification that arrives while it is starting.
    await _save(owner, [])
    channel = FakeChannel([WAKE])
    async with Session(HarnessMcp(api, "flow", channel, channel_grace_s=0.5)) as s:
        await _initialized(s)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(s.reader.readline(), 0.3)
        assert channel.acked == []
        msg = await s.recv()
        assert msg["method"] == "notifications/claude/channel"
        assert msg["params"] == {"content": WAKE["content"], "meta": WAKE["meta"]}
        await asyncio.wait_for(channel.acked_event.wait(), 5)
        assert channel.acked == [7]


async def test_tools_answer_during_channel_grace(api, owner):
    await _save(owner, [])
    channel = FakeChannel([WAKE])
    async with Session(HarnessMcp(api, "flow", channel, channel_grace_s=5)) as s:
        await _initialized(s)
        res = await s.call("get_workflow")
        assert not res.get("isError")
        assert channel.acked == []


async def test_channel_session_closed_during_grace_writes_nothing(api, owner):
    await _save(owner, [])
    channel = FakeChannel([WAKE])
    async with Session(HarnessMcp(api, "flow", channel, channel_grace_s=5)) as s:
        await _initialized(s)
    assert channel.acked == []


async def test_channel_feed_opens_at_once_during_the_grace(api, owner):
    # WsChannel sends the session report when the feed connects; the backend's resumable flag
    # and its stop fallback need that report, so only the writing of wakes waits.
    await _save(owner, [])
    channel = FakeChannel([WAKE])
    async with Session(HarnessMcp(api, "flow", channel, channel_grace_s=5)) as s:
        await _initialized(s)
        for _ in range(50):
            if channel.calls:
                break
            await asyncio.sleep(0.01)
        assert channel.calls == 1 and channel.acked == []


def test_channel_grace_defaults_to_eight_seconds():
    assert inspect.signature(HarnessMcp).parameters["channel_grace_s"].default == 8.0


def test_channel_url_maps_http_to_ws():
    assert channel_url("http://127.0.0.1:7440", "flow") == "ws://127.0.0.1:7440/ws/operator/flow/channel"
    assert channel_url("https://h.example/", "a b") == "wss://h.example/ws/operator/a%20b/channel"


async def test_ws_channel_acks_delivery_and_reconnects():
    from websockets.asyncio.server import serve

    connections: list[str | None] = []
    acks: asyncio.Queue = asyncio.Queue()

    async def handler(ws):
        connections.append(ws.request.headers.get("Authorization"))
        n = len(connections)
        await ws.send(b"binary is ignored")
        await ws.send("not json")
        await ws.send(json.dumps({"type": "other"}))
        await ws.send(json.dumps({"type": "wake", "id": n, "content": f"w{n}", "meta": {}}))
        try:
            await acks.put(json.loads(await ws.recv()))
        except Exception:  # noqa: BLE001 - the client went away
            return
        if n == 1:
            await ws.close()  # the backend restarts: the channel must come back
        else:
            await ws.wait_closed()

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        channel = WsChannel(f"ws://127.0.0.1:{port}/ws", "tok", retry_s=0.01)
        wakes = channel()
        try:
            first = await asyncio.wait_for(anext(wakes), 5)
            assert first["id"] == 1 and first["content"] == "w1"
            await channel.delivered(1)
            assert await asyncio.wait_for(acks.get(), 5) == {"type": "delivered", "id": 1}
            second = await asyncio.wait_for(anext(wakes), 5)
            assert second["id"] == 2
            await channel.delivered(2)
            assert await asyncio.wait_for(acks.get(), 5) == {"type": "delivered", "id": 2}
        finally:
            await wakes.aclose()
    assert connections == ["Bearer tok", "Bearer tok"]


async def test_update_node_retries_once_on_conflict(app, api, owner):
    await _save(owner, [{"id": "txt", "type": "text", "config": {"text": "x"}}])
    puts = []

    async def concurrent_put(request: httpx.Request):
        if request.method == "PUT" and request.url.path == "/api/workflows/flow":
            puts.append(request)
            if len(puts) == 1:  # the owner saves between the tool's GET and its PUT
                wf = (await owner.get("/api/workflows/flow")).json()["workflow"]
                wf["name"] = "Renamed"
                assert (await owner.put("/api/workflows/flow", json=wf)).status_code == 200

    api.event_hooks["request"].append(concurrent_put)
    async with Session(HarnessMcp(api, "flow", None)) as s:
        res = await s.call("update_node", id="txt", title="Shout", config={"text": "y"})
        assert not res.get("isError"), res
    assert len(puts) == 2
    wf = (await owner.get("/api/workflows/flow")).json()["workflow"]
    assert wf["name"] == "Renamed"  # the owner's change survived
    [txt] = [n for n in wf["nodes"] if n["id"] == "txt"]
    assert txt["title"] == "Shout" and txt["config"] == {"text": "y"}


async def test_notify_is_listed_in_monitor_and_posts_to_notify(api, owner, app, monkeypatch):
    await _save(owner, [])
    await _monitor(owner)
    sent = []

    async def send(text, **kw):
        sent.append((text, kw["slug"]))
        return 7

    monkeypatch.setattr(app.state.telegram, "send", send)
    monkeypatch.setattr(app.state.telegram, "status", lambda: {"paired": True})
    async with Session(HarnessMcp(api, "flow", None)) as s:
        names = {t["name"] for t in (await s.request("tools/list"))["result"]["tools"]}
        assert "notify" in names
        assert _text(await s.call("notify", text="ping")) == {"message_id": 7}
        assert sent == [("ping", "flow")]
        assert _text(await s.call("notify", text="page me", escalate=True)) == {"escalation_id": 1}


async def test_relay_is_listed_in_monitor_and_posts_to_relay(api, owner, app):
    await _save(owner, [])
    await _monitor(owner)
    async with Session(HarnessMcp(api, "flow", None)) as s:
        names = {t["name"] for t in (await s.request("tools/list"))["result"]["tools"]}
        assert "relay" in names
        res = await s.call("relay", run_id="nope", node_id="ask", message_id=1)
        assert res["isError"] and "404" in json.dumps(res)  # an unknown run, but the call reached the API


def test_find_session_file_walks_up_the_ancestors(tmp_path):
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "10.json").write_text("{}")
    chain = {30: 20, 20: 10, 10: 1}
    assert find_session_file(tmp_path, 30, parent_of=chain.get) == tmp_path / "sessions" / "10.json"
    assert find_session_file(tmp_path, 30, parent_of=chain.get, depth=2) is None
    assert find_session_file(tmp_path, 99, parent_of=chain.get) is None


def test_report_is_resumable_only_with_a_transcript(tmp_path):
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "10.json").write_text(json.dumps({"sessionId": "s1", "status": "idle"}))
    assert session_report(tmp_path, 10) == {
        "type": "session", "pid": 10, "session_id": "s1", "status": "idle", "resumable": False,
    }
    (tmp_path / "projects" / "proj").mkdir(parents=True)
    (tmp_path / "projects" / "proj" / "s1.jsonl").write_text("{}\n")
    assert session_report(tmp_path, 10)["resumable"] is True
    (tmp_path / "sessions" / "10.json").write_text("not json")
    assert session_report(tmp_path, 10) is None


async def test_ws_channel_reports_on_connect_and_on_change(tmp_path):
    from websockets.asyncio.server import serve

    (tmp_path / "sessions").mkdir()
    session = tmp_path / "sessions" / "10.json"
    session.write_text(json.dumps({"sessionId": "s1", "status": "idle"}))
    frames: asyncio.Queue = asyncio.Queue()

    async def handler(ws):
        async for frame in ws:
            await frames.put(json.loads(frame))

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        channel = WsChannel(f"ws://127.0.0.1:{port}/ws", "tok", retry_s=0.01,
                            claude_dir=tmp_path, start_pid=10, report_s=0.02)
        wakes = channel()
        pump = asyncio.create_task(anext(wakes))
        try:
            first = await asyncio.wait_for(frames.get(), 5)
            assert first == {"type": "session", "pid": 10, "session_id": "s1", "status": "idle",
                             "resumable": False}
            await asyncio.sleep(0.15)
            assert frames.empty()  # unchanged: not repeated
            session.write_text(json.dumps({"sessionId": "s1", "status": "busy"}))
            assert (await asyncio.wait_for(frames.get(), 5))["status"] == "busy"
        finally:
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)
            await wakes.aclose()


async def test_report_loop_survives_a_read_error(tmp_path, monkeypatch):
    from websockets.asyncio.server import serve

    calls = []

    def flaky(claude_dir, pid):
        calls.append(1)
        if len(calls) == 1:
            raise PermissionError("denied")
        return {"type": "session", "pid": 1, "session_id": "x", "status": "idle", "resumable": False}

    monkeypatch.setattr("app.operator.mcp_server.session_report", flaky)
    frames: asyncio.Queue = asyncio.Queue()

    async def handler(ws):
        async for frame in ws:
            await frames.put(json.loads(frame))

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        channel = WsChannel(f"ws://127.0.0.1:{port}/ws", "tok", claude_dir=tmp_path,
                            start_pid=10, report_s=0.02)
        wakes = channel()
        pump = asyncio.create_task(anext(wakes))
        try:
            assert (await asyncio.wait_for(frames.get(), 5))["session_id"] == "x"
        finally:
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)
            await wakes.aclose()


SID = "11111111-2222-3333-4444-555555555555"


def _line(uuid, text):
    """One line of Claude Code's session file: a typed message (made up)."""
    return json.dumps({"type": "user", "uuid": uuid, "parentUuid": None, "isSidechain": False,
                       "timestamp": "2027-01-15T08:00:00.000Z", "origin": {"kind": "human"},
                       "message": {"role": "user", "content": text}}) + "\n"


@contextlib.asynccontextmanager
async def _conversation(tmp_path, first=None, **kw):
    """A channel to a backend that sends wake 1, 2, ... on each connection: (the frames it got but the
    reports, its sockets, the wakes that arrived, the session's file, the channel)."""
    from websockets.asyncio.server import serve

    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "10.json").write_text(json.dumps({"sessionId": SID, "status": "idle"}))
    file = tmp_path / "projects" / "-made-up" / f"{SID}.jsonl"
    file.parent.mkdir(parents=True)
    file.write_text(_line("u1", "Hello") if first is None else first)
    frames, sockets, wakes = asyncio.Queue(), [], asyncio.Queue()

    async def handler(ws):
        sockets.append(ws)
        await ws.send(json.dumps({"type": "wake", "id": len(sockets), "content": "w", "meta": {}}))
        async for raw in ws:
            frame = json.loads(raw)
            if frame["type"] != "session":
                await frames.put(frame)

    async with serve(handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        channel = WsChannel(f"ws://127.0.0.1:{port}/ws", "tok", claude_dir=tmp_path, start_pid=10,
                            **{"retry_s": 0.01, "report_s": 0.02, **kw})
        feed = channel()

        async def drain():
            async for wake in feed:
                await wakes.put(wake)

        pump = asyncio.create_task(drain())
        try:
            yield frames, sockets, wakes, file, channel
        finally:
            pump.cancel()
            await asyncio.gather(pump, return_exceptions=True)
            await feed.aclose()


async def _take(queue, timeout=5):
    return await asyncio.wait_for(queue.get(), timeout)


START = {"type": "transcript_start", "session_id": SID}


async def test_ws_channel_sends_the_conversation_and_what_is_added(tmp_path):
    async with _conversation(tmp_path) as (frames, _, _, file, _):
        assert await _take(frames) == START
        assert [e["id"] for e in (await _take(frames))["put"]] == ["u1"]
        with file.open("a") as f:
            f.write(_line("u2", "And this").replace("null", '"u1"'))
        added = await _take(frames, 1)
        assert [e["text"] for e in added["put"]] == ["And this"] and added["drop_from"] is None


async def test_ws_channel_sends_the_conversation_again_after_a_reconnect(tmp_path):
    async with _conversation(tmp_path) as (frames, sockets, wakes, _, _):
        assert [await _take(frames), [e["id"] for e in (await _take(frames))["put"]]] == [START, ["u1"]]
        await sockets[0].close()
        assert [await _take(frames), [e["id"] for e in (await _take(frames))["put"]]] == [START, ["u1"]]
        assert [(await _take(wakes))["id"], (await _take(wakes))["id"]] == [1, 2]


async def test_an_unreadable_conversation_does_not_stop_the_wakes(tmp_path, monkeypatch, caplog):
    def fail(self, session_id):
        raise RuntimeError("the words of a conversation")

    monkeypatch.setattr("app.transcript.claude.Follower.read", fail)
    async with _conversation(tmp_path) as (frames, sockets, wakes, _, _):
        assert await _take(frames) == {"type": "transcript_broken"}
        assert (await _take(wakes))["id"] == 1
        await sockets[0].send(json.dumps({"type": "wake", "id": 7, "content": "w", "meta": {}}))
        assert (await _take(wakes))["id"] == 7
        assert len(sockets) == 1
    assert "RuntimeError" in caplog.text and "the words" not in caplog.text


async def test_a_missing_conversation_file_is_only_an_empty_list(tmp_path):
    async with _conversation(tmp_path) as (frames, sockets, wakes, file, _):
        await _take(frames), await _take(frames)
        file.unlink()
        await asyncio.sleep(0.7)
        await sockets[0].send(json.dumps({"type": "wake", "id": 7, "content": "w", "meta": {}}))
        assert [(await _take(wakes))["id"], (await _take(wakes))["id"]] == [1, 7]
        assert frames.empty() and len(sockets) == 1


async def test_one_read_at_a_time_and_a_slow_one_holds_up_no_wake(tmp_path, monkeypatch):
    from app.transcript.claude import Follower

    real, gate, running, most = Follower.read, threading.Event(), [], []

    def slow(self, session_id):
        running.append(1)
        most.append(len(running))
        try:
            assert threading.current_thread() is not threading.main_thread()
            gate.wait(5)
            return real(self, session_id)
        finally:
            running.pop()

    monkeypatch.setattr(Follower, "read", slow)
    async with _conversation(tmp_path) as (frames, sockets, wakes, _, _):
        try:
            assert (await _take(wakes))["id"] == 1
            async with asyncio.timeout(5):
                while not running:
                    await asyncio.sleep(0.01)
            await sockets[0].close()  # the read goes on in its thread while the channel comes back
            assert (await _take(wakes))["id"] == 2
            await asyncio.sleep(0.1)
            assert frames.empty()
        finally:
            gate.set()
        assert await _take(frames) == START  # the new connection's own read, from the beginning
        assert [e["id"] for e in (await _take(frames))["put"]] == ["u1"]
        assert max(most) == 1


async def test_an_ack_gets_between_the_frames_of_a_big_conversation(tmp_path):
    lines = [json.loads(_line(f"u{n}", "x" * 90_000)) for n in range(60)]
    for before, line in zip(lines, lines[1:]):
        line["parentUuid"] = before["uuid"]
    big = "".join(json.dumps(line) + "\n" for line in lines)
    async with _conversation(tmp_path, big) as (frames, _, _, _, channel):
        got = [await _take(frames)]
        await channel.delivered(1)
        while sum(len(f.get("put", ())) for f in got) < 60:
            got.append(await _take(frames))
        kinds = [f["type"] for f in got]
        assert kinds.index("delivered") < len(kinds) - 1
        assert [e["id"] for f in got for e in f.get("put", ())] == [f"u{n}" for n in range(60)]


CASE = {"why": "w" * 200, "reach": "reads one public page", "effect": "read"}
NODE_ARGS = {
    "name": "fetch-page", "title": "Fetch page", "description": "Fetch a page.",
    "inputs": [{"name": "url", "type": "text", "description": "the page"}],
    "outputs": [{"name": "body", "type": "text"}], "code": "body = inputs['url']", "effect": "read",
    "why": CASE["why"], "reach": CASE["reach"], "test_id": 7,
}
REG = {"family": "page-fetch", "variant": "plain", "family_description": "Fetches web pages."}


async def test_propose_tools_are_absent_in_monitor(api, owner):
    await _save(owner, [])
    async with Session(HarnessMcp(api, "flow", None)) as s:
        names = {t["name"] for t in (await s.request("tools/list"))["result"]["tools"]}
        assert {"propose_code", "propose_node", "propose_sites", "propose_group", "get_library", "get_proposal"} <= names
        await _monitor(owner)
        names = {t["name"] for t in (await s.request("tools/list"))["result"]["tools"]}
        assert not {"propose_code", "propose_node", "propose_sites", "propose_group"} & names
        assert {"get_library", "get_proposal"} <= names


class _Recorder:
    def __init__(self):
        self.calls = []

    async def request(self, method, path, **kw):
        self.calls.append((method, path, kw.get("json")))
        return httpx.Response(201, json={"id": 1, "status": "pending"})


async def test_propose_node_posts_the_spec_and_case():
    rec = _Recorder()
    mcp = HarnessMcp(rec, "flow", None)
    out = await mcp.tool_propose_node(**NODE_ARGS, secrets=["API_KEY"], packages=["httpx==0.27.0"], replaces=2, **REG)
    assert out == {"id": 1, "status": "pending"}
    [(method, path, body)] = rec.calls
    assert (method, path) == ("POST", "/api/workflows/flow/proposals")
    assert body["kind"] == "node" and body["replaces"] == 2 and body["test_id"] == 7
    assert body["case"] == CASE
    assert {k: body[k] for k in REG} == REG
    spec = body["spec"]
    assert spec["name"] == "fetch-page" and spec["code"] == "body = inputs['url']"
    assert spec["secrets"] == ["API_KEY"] and spec["packages"] == ["httpx==0.27.0"]
    assert spec["effect"] == "read" and "why" not in spec
    assert "config_schema" not in spec  # left to the API default
    await mcp.tool_propose_code("py-1", CASE["why"], CASE["reach"], "read")
    assert rec.calls[1][2] == {"kind": "code", "node_id": "py-1", "case": CASE}
    await mcp.tool_propose_sites("search", ["api.example.com"], "the API moved")
    assert rec.calls[2][2] == {"kind": "sites", "service": "search", "sites": ["api.example.com"],
                               "reason": "the API moved"}
    await mcp.tool_propose_group(["a", "b"], "Stills", "the canvas is crowded")
    assert rec.calls[3][2] == {"kind": "group", "nodes": ["a", "b"], "title": "Stills",
                               "why": "the canvas is crowded"}


async def test_the_operator_tool_posts_a_service_stop_proposal(api, owner):
    rec = _Recorder()
    out = await HarnessMcp(rec, "flow", None).tool_propose_service_stop("r1", "web", 30, "nobody uses it")
    assert out == {"id": 1, "status": "pending"}
    assert rec.calls == [("POST", "/api/workflows/flow/proposals", {
        "kind": "service_stop", "run_id": "r1", "node_id": "web", "minutes": 30, "why": "nobody uses it"})]
    await _save(owner, [])
    async with Session(HarnessMcp(api, "flow", None)) as s:
        tools = {t["name"]: t for t in (await s.request("tools/list"))["result"]["tools"]}
        schema = tools["propose_service_stop"]["inputSchema"]
        assert set(schema["required"]) == {"run_id", "node_id", "minutes", "why"}
        assert schema["properties"]["minutes"]["type"] == "integer"
        await _monitor(owner)
        names = {t["name"] for t in (await s.request("tools/list"))["result"]["tools"]}
        assert "propose_service_stop" not in names


async def test_get_library_and_get_proposal_are_reads(api, owner, app):
    await _save(owner, [])
    async with Session(HarnessMcp(api, "flow", None)) as s:
        assert _text(await s.call("get_library")) == []
        res = await s.call("get_proposal", id=999)
        assert res["isError"] and "404" in json.dumps(res)
        async def propose(**args):
            return (await s.request("tools/call", {"name": "propose_node", "arguments": args}))["result"]

        res = await propose(**{**NODE_ARGS, "why": "short"})
        assert res["isError"] and "422" in json.dumps(res)
        res = await propose(**NODE_ARGS, **REG)  # test 7 does not exist
        assert res["isError"] and "is not a passing test of this code" in json.dumps(res)
        spec = {k: NODE_ARGS[k] for k in ("name", "title", "description", "inputs", "outputs", "code", "effect")}
        tested = await passed_test(app.state.run_store, "flow", spec)
        got = await propose(**{**NODE_ARGS, "test_id": tested}, **REG)
        assert not got.get("isError"), got
        pid = _text(got)["id"]
        assert _text(await s.call("get_proposal", id=pid))["status"] == "pending"


async def test_ticket_tools_are_listed_in_monitor(api, owner):
    await _save(owner, [])
    await _monitor(owner)
    async with Session(HarnessMcp(api, "flow", None)) as s:
        names = {t["name"] for t in (await s.request("tools/list"))["result"]["tools"]}
        assert {"file_ticket", "list_tickets", "get_ticket"} <= names
        out = _text(await s.call("file_ticket", title="Wrong line", kind="bug", body="b", run_id="r1"))
        assert out["id"] == 1 and out["run_id"] == "r1"
        assert [t["id"] for t in _text(await s.call("list_tickets"))] == [1]
        assert _text(await s.call("get_ticket", id=1))["body"] == "b"


async def test_file_ticket_kind_enum_includes_plan(api, owner):
    await _save(owner, [])
    async with Session(HarnessMcp(api, "flow", None)) as s:
        tools = (await s.request("tools/list"))["result"]["tools"]
        tool = next(t for t in tools if t["name"] == "file_ticket")
        assert tool["inputSchema"]["properties"]["kind"]["enum"] == ["bug", "capability", "plan"]


async def test_file_ticket_posts_to_the_workflow_path():
    rec = _Recorder()
    await HarnessMcp(rec, "flow", None).tool_file_ticket("t", "bug", "b")
    assert rec.calls == [("POST", "/api/workflows/flow/tickets", {"title": "t", "kind": "bug", "body": "b"})]


async def test_revise_ticket_is_listed_in_monitor(api, owner):
    await _save(owner, [])
    await _monitor(owner)
    async with Session(HarnessMcp(api, "flow", None)) as s:
        names = {t["name"] for t in (await s.request("tools/list"))["result"]["tools"]}
        assert "revise_ticket" in names


async def test_revise_ticket_posts_to_the_workflow_path():
    rec = _Recorder()
    await HarnessMcp(rec, "flow", None).tool_revise_ticket(3, "t", "b")
    assert rec.calls == [("POST", "/api/workflows/flow/tickets/3/revise", {"title": "t", "body": "b"})]


async def test_returned_ticket_is_revised_and_comes_back_open(api, owner):
    await _save(owner, [])
    async with Session(HarnessMcp(api, "flow", None)) as s:
        await s.call("file_ticket", title="Wrong line", kind="bug", body="b")
        res = await s.call("revise_ticket", id=1, title="Better", body="b2")
        assert res["isError"] and "409" in json.dumps(res)  # still open
        r = await owner.post("/api/tickets/1/return", json={"notes": "be specific"})
        assert r.status_code == 200, r.text
        got = _text(await s.call("get_ticket", id=1))
        assert got["status"] == "returned" and got["returns"]
        out = _text(await s.call("revise_ticket", id=1, title="Better", body="b2"))
        assert out["status"] == "open" and out["title"] == "Better"
        assert _text(await s.call("get_ticket", id=1))["body"] == "b2"


async def test_list_storage_tool(api, owner):
    await _save(owner, [{"id": "files", "type": "storage", "config": {}}])
    folder = owner._transport.app.state.settings.data_dir / "storage" / "flow" / "files"
    folder.mkdir(parents=True)
    (folder / "a.txt").write_text("hello")
    async with Session(HarnessMcp(api, "flow", None)) as s:
        listing = _text(await s.call("list_storage", node_id="files"))
        assert [f["name"] for f in listing["files"]] == ["a.txt"]
        assert listing["files"][0]["size"] == 5
        assert "hello" not in json.dumps(listing)
        missing = await s.call("list_storage", node_id="nope")
        assert missing["isError"] and "404" in json.dumps(missing)
        await _monitor(owner)
        assert "list_storage" in {t["name"] for t in (await s.request("tools/list"))["result"]["tools"]}


async def test_plain_initialize_has_no_claude_channel(api, owner):
    await _save(owner, [])
    async with Session(HarnessMcp(api, "flow", None, claude=False)) as s:
        r = (await s.request("initialize", {"protocolVersion": "2026-07-28"}))["result"]
        assert r["protocolVersion"] == "2026-07-28"
        assert r["capabilities"] == {"tools": {"listChanged": True}}
        assert "channel" not in r["instructions"] and "[harness wake]" in r["instructions"]


async def test_claude_initialize_unchanged(api, owner):
    await _save(owner, [])
    async with Session(HarnessMcp(api, "flow", None)) as s:
        r = (await s.request("initialize", {"protocolVersion": "2025-11-25"}))["result"]
        assert "claude/channel" in r["capabilities"]["experimental"]


async def test_plain_tools_list_works(api, owner):
    await _save(owner, [])
    async with Session(HarnessMcp(api, "flow", None, claude=False)) as s:
        names = {t["name"] for t in (await s.request("tools/list"))["result"]["tools"]}
        assert {"emit", "done", "add_node", "get_workflow", "get_mode"} <= names


def test_main_picks_plain_mode_for_opencode():
    assert _harness_kwargs({"HARNESS_AGENT": "opencode"}) == {"claude": False, "channel": False}
    assert _harness_kwargs({}) == {"claude": True, "channel": True}


async def test_mcp_propose_node_passes_services():
    rec = _Recorder()
    mcp = HarnessMcp(rec, "flow", None)
    new = {"pdf-parse": {"title": "PDF", "charge": "unit", "unit": "page", "price": 1.5}}
    await mcp.tool_propose_node(**NODE_ARGS, services=["pdf-parse"], new_services=new)
    [(_, _, body)] = rec.calls
    assert body["spec"]["services"] == ["pdf-parse"] and body["new_services"] == new
    await mcp.tool_propose_node(**NODE_ARGS)
    assert "services" not in rec.calls[1][2]["spec"] and "new_services" not in rec.calls[1][2]
    from app.operator.mcp_server import TOOLS
    desc, schema, _ = TOOLS["propose_node"]
    assert {"services", "new_services"} <= set(schema["properties"])
    assert "new_services" in desc and "spend(" in desc


async def test_mcp_propose_node_passes_providers_and_time_limit():
    rec = _Recorder()
    mcp = HarnessMcp(rec, "flow", None)
    providers = {"runpod": {"title": "RunPod", "kind": "runpod", "key": "RUNPOD_API_KEY"}}
    new = {"runpod-4090": {"title": "RTX 4090", "charge": "hour", "price": 0.69, "provider": "runpod",
                           "gpu": {"type": "NVIDIA GeForce RTX 4090", "count": 1}}}
    await mcp.tool_propose_node(**NODE_ARGS, services=["runpod-4090"], new_services=new,
                                new_providers=providers, timeout_minutes=180)
    [(_, _, body)] = rec.calls
    assert body["new_providers"] == providers and body["new_services"] == new
    assert body["spec"]["timeout_minutes"] == 180
    await mcp.tool_propose_node(**NODE_ARGS)
    assert "new_providers" not in rec.calls[1][2] and "timeout_minutes" not in rec.calls[1][2]["spec"]
    from app.operator.mcp_server import TOOLS
    desc, schema, _ = TOOLS["propose_node"]
    assert {"new_providers", "timeout_minutes"} <= set(schema["properties"])
    assert {"provider", "gpu"} <= set(schema["properties"]["new_services"]["additionalProperties"]["properties"])
    assert "new_providers" in desc and "timeout_minutes" in desc


async def test_stop_run_passes_the_reason(api, owner):
    await _save(owner, [{"id": "ask", "type": "human_input", "config": {"prompt": "?"}}],
                [{"id": "e1", "source": "ask", "source_port": "value", "target": "goal",
                  "target_port": "result"}])
    run_id = (await owner.post("/api/workflows/flow/runs", json={})).json()["id"]
    async with asyncio.timeout(5):
        while (await owner.get(f"/api/runs/{run_id}")).json()["run"]["status"] != "waiting":
            await asyncio.sleep(0.02)
    async with Session(HarnessMcp(api, "flow", None)) as s:
        stopped = await s.call("stop_run", run_id=run_id, reason="looping")
        assert not stopped.get("isError"), stopped
    async with asyncio.timeout(5):
        while (run := (await owner.get(f"/api/runs/{run_id}")).json()["run"])["status"] != "stopped":
            await asyncio.sleep(0.02)
    assert run["stop_reason"] == "stopped by the Operator: looping"


async def test_mcp_propose_registry_posts_kind_registry():
    rec = _Recorder()
    mcp = HarnessMcp(rec, "flow", None)
    assign = {"runpod": {"family": "image-render", "variant": "comfyui"}}
    out = await mcp.tool_propose_registry(assign, {"image-render": "Renders images."}, "grouping")
    assert out == {"id": 1, "status": "pending"}
    [(method, path, body)] = rec.calls
    assert (method, path) == ("POST", "/api/workflows/flow/proposals")
    assert body == {"kind": "registry", "assign": assign,
                    "families": {"image-render": "Renders images."}, "reason": "grouping"}
    from app.operator.mcp_server import TOOLS
    desc, schema, write = TOOLS["propose_registry"]
    assert write and set(schema["required"]) == {"assign", "families", "reason"}
    assert desc.startswith("Sort existing library nodes into registry families and variants; the owner approves.")


def _lib_spec(name):
    return {"name": name, "title": name.title(), "description": f"{name} node", "effect": "read",
            "inputs": [], "outputs": [{"name": "out", "type": "text"}], "code": "out = 'x'"}


class _NoEnvs:
    async def ensure(self, packages):
        import sys
        return sys.executable

    def purge(self, keep):
        pass


async def _library(app, owner, name, versions=1):
    from app.library.registry_index import Entry
    app.state.library_envs = _NoEnvs()
    for _ in range(versions):
        assert (await owner.post("/api/library", json=_lib_spec(name))).status_code == 201
    app.state.registry_index.apply({name: Entry(family="image-render", variant="comfyui")},
                                   {"image-render": "Renders images."})


async def test_mcp_list_families(app, api, owner):
    await _library(app, owner, "comfy", versions=2)
    async with Session(HarnessMcp(api, "flow", None)) as s:
        fams = _text(await s.call("list_families"))
        assert fams == [{"family": "image-render", "description": "Renders images.",
                         "variants": [{"variant": "comfyui", "latest_version": 2, "title": "Comfy"}]}]
        full = _text(await s.call("get_family", family="image-render"))
        assert full["variants"][0]["versions"][0]["registry_name"] == "image-render[comfyui][v2]"


async def test_mcp_get_family_unknown(api):
    async with Session(HarnessMcp(api, "flow", None)) as s:
        res = await s.call("get_family", family="nope")
        assert res["isError"] and "no family nope" in json.dumps(res)


async def test_mcp_use_version_retypes_node(app, api, owner):
    await _library(app, owner, "comfy", versions=2)
    await _save(owner, [{"id": "c", "type": "lib:comfy@1", "config": {}}])
    async with Session(HarnessMcp(api, "flow", None)) as s:
        res = await s.call("use_version", id="c", version=2)
        assert not res.get("isError"), res
    wf = (await owner.get("/api/workflows/flow")).json()["workflow"]
    assert [n["type"] for n in wf["nodes"] if n["id"] == "c"] == ["lib:comfy@2"]


async def test_mcp_use_version_refuses_missing_version(app, api, owner):
    await _library(app, owner, "comfy")
    await _save(owner, [{"id": "c", "type": "lib:comfy@1", "config": {}}])
    async with Session(HarnessMcp(api, "flow", None)) as s:
        res = await s.call("use_version", id="c", version=9)
        assert res["isError"] and "no version 9" in json.dumps(res)
    wf = (await owner.get("/api/workflows/flow")).json()["workflow"]
    assert [n["type"] for n in wf["nodes"] if n["id"] == "c"] == ["lib:comfy@1"]


async def test_mcp_use_version_refuses_builtin_node(api, owner):
    await _save(owner, [{"id": "t", "type": "text", "config": {"text": "x"}}])
    async with Session(HarnessMcp(api, "flow", None)) as s:
        res = await s.call("use_version", id="t", version=1)
        assert res["isError"] and "not a library node" in json.dumps(res)


async def test_mcp_use_version_refuses_a_non_integer_version(app, api, owner):
    await _library(app, owner, "comfy")
    await _save(owner, [{"id": "c", "type": "lib:comfy@1", "config": {}}])
    async with Session(HarnessMcp(api, "flow", None)) as s:
        for bad in ("two", None, 1.5, True):
            res = await s.call("use_version", id="c", version=bad)
            assert res["isError"] and "version must be an integer" in json.dumps(res), (bad, res)
    wf = (await owner.get("/api/workflows/flow")).json()["workflow"]
    assert [n["type"] for n in wf["nodes"] if n["id"] == "c"] == ["lib:comfy@1"]


def test_mcp_family_description_has_its_own_description():
    from app.operator.mcp_server import TOOLS
    props = TOOLS["propose_node"][1]["properties"]
    assert props["family_description"]["description"] == "One line on what the family does; only for a new family."
    assert "family_description" not in props["family"]["description"]


async def test_list_local_services_gets_the_route():
    api = _Recorder()
    await HarnessMcp(api, "flow", None).tool_list_local_services()
    assert api.calls == [("GET", "/api/library/local-services", None)]


async def test_get_library_version_reads_one_version_with_its_code():
    from app.operator.mcp_server import TOOLS
    api = _Recorder()
    await HarnessMcp(api, "flow", None).tool_get_library_version("image-render", 1)
    assert api.calls == [("GET", "/api/library/image-render/1", None)]
    assert TOOLS["get_library_version"][2] is False  # a read: there in monitor mode too
    assert "code" in TOOLS["get_library_version"][0]
