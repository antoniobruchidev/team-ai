"""An Operator's conversation, from its channel socket to the phone's. All text is made up."""

import asyncio
import contextlib
import json
import os
import shutil
import signal
import time
from pathlib import Path

import anyio
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.devices import public_id
from app.api.transcript import serve
from app.store.bus import Bus
from app.superop.key import KEY
from app.transcript.store import TranscriptStore
from conftest import OperatorClient, RemoteClient
from test_operator_api import S9, _recv_frame, _reporting, _start, _status, _wait, client, settings  # noqa: F401

CHANNEL = "/ws/operator/flow/channel"
FEED = "/ws/operator/flow/transcript"
PATHS = ("/ws/operator/flow/terminal", FEED)
REPO = Path(__file__).resolve().parents[3]


def say(id, text="Hello", **more):
    return {"id": id, "kind": "say", "at": 1.0, "text": text, **more}


def step(id, **more):
    return {"id": id, "kind": "step", "at": 1.0, "title": "Read a.py", "state": "done",
            "input": "in " + id, "output": "out " + id, **more}


def _next(ws) -> dict:
    return json.loads(_recv_frame(ws.receive_text))


def _ids(frame) -> list[str]:
    return [e["id"] for e in frame["entries"]]


def _store(client):
    return client.app.state.transcripts


def _in_store(client, slug="flow") -> list[str]:
    return _ids(_store(client).page(slug))


@contextlib.contextmanager
def _agent(client, slug="flow"):
    """The Operator's MCP server's end of the channel, with a list started."""
    with OperatorClient(client, slug).websocket_connect(f"/ws/operator/{slug}/channel") as ws:
        before = _store(client).epoch(slug)
        ws.send_json({"type": "transcript_start", "session_id": S9})
        _wait(lambda: _store(client).epoch(slug) not in (0, before))  # this start's list, not an older one
        yield ws


def _put(ws, *entries, drop_from=None):
    ws.send_json({"type": "transcript", "put": list(entries), "drop_from": drop_from})


# --- who may watch ---

def _closed_with(connect, url, **kw) -> int:
    with connect(url, **kw) as ws:
        message = _recv_frame(ws.receive)
    assert message["type"] == "websocket.close", message
    return message["code"]


@pytest.mark.parametrize("url", PATHS)
def test_only_the_owner_watches(client, url):
    state = client.app.state
    assert _closed_with(OperatorClient(client, "flow").websocket_connect, url) == 4403
    nobody = TestClient(client.app)
    assert _closed_with(nobody.websocket_connect, url) == 4401
    state.settings.workflows_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(REPO / "workflows" / "example-loop.json", state.settings.workflows_dir / "flow.json")
    tv, _ = state.tv_tokens.issue("flow")
    for token in (state.tokens.issue_box("flow", "box"), tv):
        assert _closed_with(nobody.websocket_connect, url, headers={"Authorization": f"Bearer {token}"}) == 4401
        assert _closed_with(nobody.websocket_connect, f"{url}?token={token}") == 4401


@pytest.mark.parametrize("url", PATHS)
def test_a_device_must_be_allowed(client, url):
    remote = RemoteClient(client)
    remote.get("/api/workflows")  # now it is known, and pending
    assert _closed_with(remote.websocket_connect, url) == 4409
    client.post(f"/api/devices/{public_id(remote.device)}/deny")
    assert _closed_with(remote.websocket_connect, url) == 4409
    client.post(f"/api/devices/{public_id(remote.device)}/allow", json={"name": "Phone"})
    assert _closed_with(remote.websocket_connect, url) == 4401  # Deny also signed it out
    remote.sign_in()
    with remote.websocket_connect(url) as ws:
        assert _recv_frame(ws.receive)["type"] == "websocket.send"
        client.post(f"/api/devices/{public_id(remote.device)}/deny")
        assert _recv_frame(ws.receive)["code"] == 4409


def test_without_a_session_the_owner_gets_an_empty_start(client):
    with client.websocket_connect(FEED) as ws:
        assert _next(ws) == {"type": "start", "epoch": 0, "available": False, "entries": [], "more": False,
                             "trimmed": False}


# --- from the Operator to the phone ---

def test_an_operators_entries_reach_the_phone(client):
    _start(client)
    with _agent(client) as agent, client.websocket_connect(FEED) as phone:
        first = _next(phone)
        assert first["type"] == "start" and first["available"] and first["entries"] == []
        _put(agent, say("a"), step("b"))
        frame = _next(phone)
        assert frame["type"] == "put" and frame["epoch"] == first["epoch"] and _ids(frame) == ["a", "b"]
        assert "input" not in frame["entries"][1]
        _put(agent, say("c"), drop_from="b")
        again = _next(phone)
        assert again["type"] == "start" and again["epoch"] > first["epoch"] and _ids(again) == ["a", "c"]
        agent.send_json({"type": "transcript_broken"})
        broken = _next(phone)
        assert broken["type"] == "start" and broken["available"] is False and broken["entries"] == []


def test_frames_are_ignored_while_no_session_is_live(client):
    with OperatorClient(client, "flow").websocket_connect(CHANNEL) as ws:
        ws.send_json({"type": "transcript_start", "session_id": S9})
        _put(ws, say("a"))
        time.sleep(0.3)
    assert _store(client).epoch("flow") == 0


def test_a_frame_cannot_reach_another_workflow(client):
    _start(client)
    assert client.post("/api/workflows/other/operator/start").status_code == 202
    with _agent(client) as mine, _agent(client, "other") as other:
        other.send_json({"type": "transcript", "slug": "flow", "key": "flow", "put": [say("x")], "drop_from": None})
        _wait(lambda: _in_store(client, "other") == ["x"])
        _put(mine, say("a"))
        _wait(lambda: _in_store(client) == ["a"])


def test_malformed_frames_leave_the_entries_and_the_socket(client):
    _start(client)
    with _agent(client) as ws:
        _put(ws, say("good"))
        for put in ("text", None, 7, {"id": "x"}, [None, 3, {"id": "n", "kind": "nope", "at": 1, "text": "x"},
                                                   {"kind": "say"}, say("t", text=5)]):
            ws.send_json({"type": "transcript", "put": put})
        ws.send_json({"type": "transcript"})
        ws.send_text("[" * 100_000)  # too deep for the JSON reader
        ws.send_text(json.dumps({"type": "transcript", "put": [say("big", "x" * 2_000_000)]}))
        _put(ws, say("last"))
        _wait(lambda: _in_store(client) == ["good", "last"])


def test_a_frame_holds_at_most_2000_entries(client):
    _start(client)
    with _agent(client) as ws:
        _put(ws, *(say(str(n), "x") for n in range(10_000)))
        _wait(lambda: _in_store(client))
        _put(ws, say("last"))
        _wait(lambda: _in_store(client)[-1] == "last")
        assert _in_store(client)[-2] == "1999"


def test_the_wakes_still_arrive_beside_the_conversation(client):
    _start(client)
    wake = client.app.state.wake
    with _agent(client) as ws:
        _put(ws, *(say(str(n)) for n in range(50)))
        wid = client.portal.call(wake.enqueue, "flow", "r1", "brief", 1, "x", "edit")
        assert _next(ws)["id"] == wid


# --- the end of a session ---

def test_stop_forgets_the_conversation(client):
    _start(client)
    with _agent(client) as ws:
        _put(ws, say("a"))
        _wait(lambda: _in_store(client))
        client.post("/api/workflows/flow/operator/stop")
        assert _store(client).epoch("flow") == 0 and _in_store(client) == []
        ws.send_json({"type": "transcript_start", "session_id": S9})  # its MCP server outlives it a moment
        _start(client)
        ws.send_json({"type": "transcript_start", "session_id": S9})  # nor may it fill the next session's list
        _put(ws, say("old"))
        time.sleep(0.3)
        assert _store(client).epoch("flow") == 0


def test_a_watching_phone_is_told_when_the_session_stops(client):
    _start(client)
    with _agent(client) as agent, client.websocket_connect(FEED) as phone:
        _put(agent, say("a"))
        _wait(lambda: _in_store(client))
        client.post("/api/workflows/flow/operator/stop")
        frame = _next(phone)
        while frame["epoch"]:
            frame = _next(phone)
        assert frame["type"] == "start" and not frame["available"] and frame["entries"] == []


def test_only_the_newest_channel_feeds_the_list(client):
    _start(client)
    with _agent(client) as old, _agent(client) as new:
        epoch = _store(client).epoch("flow")
        _put(old, say("late"))
        old.send_json({"type": "transcript_start", "session_id": S9})
        old.send_json({"type": "session", "pid": 1, "session_id": S9, "status": "busy", "resumable": True})
        _wait(lambda: _status(client)["state"] == "busy")  # its report still counts
        _put(new, say("a"))
        _wait(lambda: _in_store(client))
        assert _in_store(client) == ["a"] and _store(client).epoch("flow") == epoch


def test_a_channel_from_before_the_session_feeds_nothing(client):
    with OperatorClient(client, "flow").websocket_connect(CHANNEL) as early:
        early.send_json({"type": "seen_run", "run_id": "x"})
        time.sleep(0.2)  # its handler runs, with no session live
        _start(client)
        early.send_json({"type": "transcript_start", "session_id": S9})
        _put(early, say("a"))
        time.sleep(0.3)
        assert _store(client).epoch("flow") == 0


def test_a_session_that_ends_by_itself_leaves_nothing(client):
    pid = _start(client)["pid"]
    with _agent(client) as ws:
        _put(ws, say("a"))
        _wait(lambda: _in_store(client))
        os.kill(pid, signal.SIGKILL)
        _wait(lambda: _store(client).epoch("flow") == 0)


def test_super_has_a_store_of_its_own(client):
    assert client.app.state.super_transcript is not client.app.state.transcripts
    client.portal.call(client.app.state.super_transcript.start, KEY)
    with client.websocket_connect(f"/ws/operator/{KEY}/transcript") as ws:
        assert _next(ws)["epoch"] == 0


# --- the feed ---

def _seed(client, *entries, key="flow"):
    client.portal.call(_store(client).start, key)
    client.portal.call(_store(client).put, key, list(entries))


def test_older_and_step_are_answered_for_the_current_list_only(client):
    _seed(client, *(step(f"s{n}") for n in range(250)))
    with client.websocket_connect(FEED) as ws:
        first = _next(ws)
        epoch = first["epoch"]
        assert _ids(first)[0] == "s150" and first["more"]
        for odd in ("not json", "7", "[]", "{}", json.dumps({"older": "s150"}), json.dumps({"older": 3, "epoch": epoch}),
                    json.dumps({"older": "s150", "epoch": epoch - 1}), json.dumps({"step": "s1", "epoch": epoch - 1}),
                    json.dumps({"step": "s1", "epoch": str(epoch)}), "[" * 100_000,
                    json.dumps({"step": "x" * 129, "epoch": epoch}), json.dumps({"older": "x" * 129, "epoch": epoch}),
                    json.dumps({"step": "\ud800", "epoch": epoch}), json.dumps({"older": "\ud800", "epoch": epoch})):
            ws.send_text(odd)
        ws.send_bytes(b"{}")
        ws.send_json({"older": "s150", "epoch": epoch})  # the first one that gets an answer
        older = _next(ws)
        assert older["type"] == "older" and older["epoch"] == epoch and older["before"] == "s150" and older["more"] and not older["trimmed"]
        assert _ids(older) == [f"s{n}" for n in range(50, 150)] and "output" not in older["entries"][0]
        ws.send_json({"step": "s7", "epoch": epoch})
        assert _next(ws) == {"type": "step", "epoch": epoch, "id": "s7", "input": "in s7", "output": "out s7"}
        ws.send_json({"step": "gone", "epoch": epoch})
        assert _next(ws) == {"type": "step", "epoch": epoch, "id": "gone", "input": "", "output": ""}


class FakeSocket:
    """The server's end of a socket whose sends can be held."""

    def __init__(self, on_send=None):
        self.sent, self.closed, self.inbox, self.on_send = [], None, asyncio.Queue(), on_send

    async def receive(self):
        return await self.inbox.get()

    async def send_json(self, frame):
        if self.on_send:
            await self.on_send(frame)
        self.sent.append(frame)

    async def close(self, code=1000):
        self.closed = code

    def leave(self):
        self.inbox.put_nowait({"type": "websocket.disconnect"})


async def _until(pred):
    async with asyncio.timeout(5):
        while not pred():
            await asyncio.sleep(0.005)


async def test_nothing_is_lost_or_doubled_after_the_start_frame():
    store = TranscriptStore(Bus())
    store.start("k")
    store.put("k", [say("a")])

    async def during_start(frame):
        if frame["type"] == "start":
            store.put("k", [say("b")])  # arrives while the first frame is on its way

    ws = FakeSocket(during_start)
    task = asyncio.create_task(serve(ws, store, "k"))
    await _until(lambda: len(ws.sent) == 2)
    store.put("k", [say("c")])
    await _until(lambda: len(ws.sent) == 3)
    assert [_ids(f) for f in ws.sent] == [["a"], ["b"], ["c"]]
    ws.leave()
    await asyncio.wait_for(task, 5)
    assert store.bus._subs == {}


@pytest.mark.parametrize("steps", range(8))
async def test_a_cancel_during_the_sockets_cleanup_stays_the_cancellers_own(steps):
    """The test client cancels the handler right after the disconnect, so also in its cleanup. The scope
    that cancelled must know its own cancel again, and the list must lose its subscriber."""
    store = TranscriptStore(Bus())
    ws, loop = FakeSocket(), asyncio.get_running_loop()

    async def host():
        with anyio.CancelScope() as scope:
            def later(n):
                if n:
                    loop.call_soon(later, n - 1)
                else:
                    scope.cancel()

            async def receive():
                message = await ws.inbox.get()
                later(steps)
                return message

            ws.receive = receive
            await serve(ws, store, "k")
            await anyio.sleep_forever()

    task = asyncio.create_task(host())
    await _until(lambda: ws.sent)
    ws.leave()
    await asyncio.wait({task}, timeout=5)
    assert task.done() and not task.cancelled()
    assert store.bus._subs == {}


async def test_a_phone_that_fell_behind_gets_the_newest_page_not_the_backlog():
    store = TranscriptStore(Bus())
    store.start("k")
    go = asyncio.Event()
    ws = FakeSocket(lambda frame: go.wait())
    task = asyncio.create_task(serve(ws, store, "k"))
    await asyncio.sleep(0.01)
    for n in range(500):
        store.put("k", [say(str(n))])
    go.set()
    await _until(lambda: len(ws.sent) == 2)
    assert ws.sent[1]["type"] == "start" and ws.sent[1]["more"]
    assert _ids(ws.sent[1]) == [str(n) for n in range(400, 500)]
    store.put("k", [say(f"r{n}") for n in range(1000)])  # a whole conversation sent again
    await _until(lambda: len(ws.sent) == 3)
    assert ws.sent[2]["type"] == "start" and len(ws.sent[2]["entries"]) == 100
    ws.leave()
    await asyncio.wait_for(task, 5)


def _ask(ws, store, **asked):
    ws.inbox.put_nowait({"type": "websocket.receive", "text": json.dumps({**asked, "epoch": store.epoch("k")})})


async def test_a_late_older_answer_names_what_was_asked():
    store = TranscriptStore(Bus())
    store.start("k")
    store.put("k", [say(str(n)) for n in range(200)])

    async def during(frame):
        if frame["type"] == "start" and _ids(frame)[-1] == "499":  # on its way: the phone hasn't seen it
            _ask(ws, store, older="100")

    ws = FakeSocket(during)
    task = asyncio.create_task(serve(ws, store, "k"))
    await _until(lambda: len(ws.sent) == 1)
    store.put("k", [say(str(n)) for n in range(200, 500)])
    await _until(lambda: len(ws.sent) == 3)
    assert [f["type"] for f in ws.sent] == ["start", "start", "older"]
    assert _ids(ws.sent[1])[0] == "400"
    assert ws.sent[2]["before"] == "100"  # not the phone's oldest entry any more, so the phone drops it
    ws.leave()
    await asyncio.wait_for(task, 5)


async def test_an_older_request_is_dropped_when_a_new_first_page_goes_out_for_it():
    store = TranscriptStore(Bus())
    store.start("k")
    store.put("k", [say(str(n)) for n in range(200)])
    ws = FakeSocket()
    task = asyncio.create_task(serve(ws, store, "k"))
    await _until(lambda: len(ws.sent) == 1)
    await asyncio.sleep(0.01)
    _ask(ws, store, older="100")  # both are there when the server looks
    store.put("k", [say(str(n)) for n in range(200, 500)])
    await _until(lambda: len(ws.sent) == 2)
    _ask(ws, store, older="400")
    await _until(lambda: len(ws.sent) == 3)
    assert [f["type"] for f in ws.sent] == ["start", "start", "older"]
    assert ws.sent[2]["before"] == "400" and _ids(ws.sent[2])[0] == "300"
    ws.leave()
    await asyncio.wait_for(task, 5)


async def test_allowed_is_checked_before_the_first_frame():
    store = TranscriptStore(Bus())
    store.start("k")
    ws = FakeSocket()
    await asyncio.wait_for(serve(ws, store, "k", lambda: False), 5)
    assert ws.sent == [] and ws.closed == 4423 and store.bus._subs == {}


@pytest.mark.parametrize("what", ["put", "older", "step", "nothing"])
async def test_a_lapsed_allowed_closes_before_anything_more(what):
    store = TranscriptStore(Bus())
    store.start("k")
    store.put("k", [say("a"), step("b")])
    ok = True
    ws = FakeSocket()
    task = asyncio.create_task(serve(ws, store, "k", lambda: ok, every_s=0.05 if what == "nothing" else 60))
    await _until(lambda: ws.sent)
    await asyncio.sleep(0.12)
    assert ws.closed is None
    ok = False
    if what == "put":
        store.put("k", [say("secret")])
    elif what != "nothing":
        ws.inbox.put_nowait({"type": "websocket.receive",
                             "text": json.dumps({what: "b", "epoch": store.epoch("k")})})
    await asyncio.wait_for(task, 5)
    assert ws.closed == 4423 and len(ws.sent) == 1


# --- the check on a reply ---

REPLY = "/api/workflows/flow/operator/reply"


def _reply(client, text):
    assert OperatorClient(client, "flow").post(REPLY, json={"text": text}).status_code == 204


def _available(client):
    return _store(client).head("flow")["available"]


def test_a_reply_missing_from_the_entries_marks_it_broken(client):
    assert client.app.state.replies.checker.wait_s == 5.0
    client.app.state.replies.checker.wait_s = 0.2
    _start(client)
    with _agent(client) as ws:
        _put(ws, say("a", "All  done:\n\nthe run passed."))
        _wait(lambda: _in_store(client))
        _reply(client, "First this.\n\nAll done: the run\npassed.")  # spaces differ, and it holds more
        time.sleep(0.5)
        assert _available(client)
        _reply(client, "Something the entries never held")
        _wait(lambda: not _available(client))


def test_a_reply_is_found_though_the_next_turn_has_begun(client):
    client.app.state.replies.checker.wait_s = 0.3
    _start(client)
    with _agent(client) as ws:
        _reply(client, "The first answer")
        _put(ws, say("a", "The first answer"), say("b", "Already on the next one"))
        time.sleep(0.6)
        assert _available(client)


def test_a_late_conversation_is_not_broken(client):
    client.app.state.replies.checker.wait_s = 0.2
    _start(client)
    with OperatorClient(client, "flow").websocket_connect(CHANNEL) as ws:
        _reply(client, "The answer")  # no list yet: the first read is still under way
        time.sleep(0.4)
        assert _store(client).epoch("flow") == 0
        _reply(client, "The answer")
        ws.send_json({"type": "transcript_start", "session_id": S9})  # it starts before the check
        time.sleep(0.4)
        assert _available(client)


def test_only_claude_codes_replies_are_checked(client):
    client.app.state.replies.checker.wait_s = 0.1
    _start(client)
    with _agent(client) as ws:
        _put(ws, say("a", "Other words"))
        _wait(lambda: _in_store(client))
        client.portal.call(client.app.state.replies.add, "flow", "As the other agents' adapters post it")
        client.app.state.operator.session_for("flow").agent.name = "opencode"
        _reply(client, "Not in the entries")
        time.sleep(0.4)
        assert _available(client)


# --- waiting, in the Operator's status ---

def test_status_says_when_the_agent_waits_for_an_answer(client, settings):
    assert _status(client)["waiting"] is False
    pid = _start(client)["pid"]
    assert _status(client)["waiting"] is False
    settings.claude_sessions_dir.mkdir(parents=True, exist_ok=True)
    for status, waiting in (("waiting", True), ("idle", False), ("busy", False), ("odd", False), (None, False)):
        (settings.claude_sessions_dir / f"{pid}.json").write_text(json.dumps({"sessionId": "s1", "status": status}))
        assert _status(client)["waiting"] is waiting, status
    for status, waiting in (("idle", False), ("busy", False), ("", False), ("waiting", True)):
        with _reporting(client, "flow", session_id=S9, status=status, resumable=True):
            body = _status(client)
            assert body["waiting"] is waiting, status
            assert body["state"] == (status if status in ("idle", "busy") else "starting")
    _wait(lambda: _status(client)["state"] == "disconnected")  # its last report is stale by now
    assert _status(client)["waiting"] is False
    client.post("/api/workflows/flow/operator/stop")
    assert _status(client)["waiting"] is False
