import asyncio
import hashlib
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

FAKE = Path(__file__).parent / "fake_codex.py"
TOKEN = "cap-token-1"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start(tmp_path, *extra, **env):
    log = tmp_path / "log.jsonl"
    port = free_port()
    (tmp_path / "tok").write_text(TOKEN)
    full = {**os.environ, "FAKE_CODEX_LOG": str(log), "CODEX_HOME": str(tmp_path / "home"),
            "FAKE_CODEX_TURN_S": "0.2", **env}
    proc = subprocess.Popen(
        [sys.executable, str(FAKE), "app-server", "--listen", f"ws://127.0.0.1:{port}",
         "--ws-auth", "capability-token", *(extra or ("--ws-token-file", str(tmp_path / "tok")))],
        env=full, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    assert "listening" in proc.stdout.readline()
    return proc, f"ws://127.0.0.1:{port}", log


@pytest.fixture
def server(tmp_path):
    proc, url, log = start(tmp_path)
    yield url, log
    proc.kill()
    proc.wait()


class Rpc:
    def __init__(self, ws):
        self.ws, self.n, self.events = ws, 0, []

    async def call(self, method, params=None):
        self.n += 1
        await self.ws.send(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}))
        while True:
            msg = json.loads(await asyncio.wait_for(self.ws.recv(), 5))
            if msg.get("id") == self.n:
                return msg
            self.events.append(msg)

    async def until(self, method, status=None):
        while True:
            for i, e in enumerate(self.events):
                if e.get("method") == method and (status is None or e["params"].get("turn", {}).get("status") == status):
                    return self.events.pop(i)
            self.events.append(json.loads(await asyncio.wait_for(self.ws.recv(), 5)))


async def open_rpc(url, token=TOKEN):
    ws = await connect(url, additional_headers={"Authorization": f"Bearer {token}"})
    rpc = Rpc(ws)
    await rpc.call("initialize", {"clientInfo": {"name": "harness", "version": "1"}})
    await ws.send(json.dumps({"jsonrpc": "2.0", "method": "initialized"}))
    return rpc


async def test_refuses_without_or_with_wrong_token(server):
    url, _ = server
    for headers in ({}, {"Authorization": "Bearer nope"}):
        with pytest.raises(InvalidStatus) as e:
            await connect(url, additional_headers=headers)
        assert e.value.response.status_code == 401


async def test_sha256_token_form(tmp_path):
    digest = hashlib.sha256(TOKEN.encode()).hexdigest()
    proc, url, _ = start(tmp_path, "--ws-token-sha256", digest)
    try:
        rpc = await open_rpc(url)
        init = await rpc.call("initialize", {"clientInfo": {"name": "harness"}})
        assert init["result"]["userAgent"] == "harness/0.169.1 (fake)"
        with pytest.raises(InvalidStatus):
            await connect(url, additional_headers={"Authorization": "Bearer wrong"})
    finally:
        proc.kill()
        proc.wait()


async def test_turn_event_sequence(server):
    url, log = server
    rpc = await open_rpc(url)
    acct = await rpc.call("account/read")
    assert acct["result"] == {"account": {"type": "chatgpt", "planType": "plus"}, "requiresOpenaiAuth": True}
    tid = (await rpc.call("thread/start"))["result"]["thread"]["id"]
    res = (await rpc.call("turn/start", {"threadId": tid, "input": [{"type": "text", "text": "hi"}]}))["result"]
    assert res["turn"]["status"] == "inProgress"
    rpc.events.append(await rpc.until("turn/completed"))
    while True:
        try:
            rpc.events.append(json.loads(await asyncio.wait_for(rpc.ws.recv(), 0.3)))
        except TimeoutError:
            break
    seq = [(e["method"], (e["params"].get("item") or {}).get("phase") or
            (e["params"].get("status") or {}).get("type") or e["params"].get("turn", {}).get("status"))
           for e in rpc.events if e["params"].get("threadId") == tid or e["method"] != "account/updated"]
    seq = [s for s in seq if s[0] != "account/updated"]
    assert seq == [("thread/status/changed", "active"), ("turn/started", "inProgress"),
                   ("item/started", None), ("item/completed", None),  # the user's message
                   ("item/started", "commentary"), ("item/completed", "commentary"),
                   ("item/started", "final_answer"), ("item/completed", "final_answer"),
                   ("turn/completed", "completed"), ("thread/status/changed", "idle")]
    items = [e["params"]["item"] for e in rpc.events if e["method"] == "item/completed"]
    assert items[0]["content"] == [{"type": "text", "text": "hi"}]
    assert [i["text"] for i in items[1:]] == ["working: hi", "echo: hi"]
    lines = [json.loads(x) for x in log.read_text().splitlines()]
    assert "argv" in lines[0] and "turn/start" in [x.get("method") for x in lines]


async def test_stale_steer_and_unknown_method(server):
    url, _ = server
    rpc = await open_rpc(url)
    tid = (await rpc.call("thread/start"))["result"]["thread"]["id"]
    r = await rpc.call("turn/steer", {"threadId": tid, "expectedTurnId": "x", "input": []})
    assert r["error"] == {"code": -32600, "message": "no active turn to steer"}
    assert (await rpc.call("nope"))["error"]["code"] == -32601
    assert (await rpc.call("thread/resume", {"threadId": "unknown"}))["error"]
    assert (await rpc.call("thread/resume", {"threadId": tid}))["error"]["message"].startswith("no rollout found")
    assert (await rpc.call("thread/name/set", {"threadId": tid, "name": "n"}))["result"] == {}
    assert (await rpc.call("thread/resume", {"threadId": tid}))["result"]["thread"]["id"] == tid
    assert (await rpc.call("skills/extraRoots/set", {}))["result"] == {}


async def test_steer_folds_into_reply_and_wrong_id_fails(tmp_path):
    # A long turn, so both steers land before it ends on a loaded worker.
    proc, url, _ = start(tmp_path, FAKE_CODEX_TURN_S="3")
    try:
        await _steer_folds(url)
    finally:
        proc.kill()
        proc.wait()


async def _steer_folds(url):
    rpc = await open_rpc(url)
    tid = (await rpc.call("thread/start"))["result"]["thread"]["id"]
    turn = (await rpc.call("turn/start", {"threadId": tid, "input": [{"type": "text", "text": "a"}]}))["result"]["turn"]["id"]
    bad = await rpc.call("turn/steer", {"threadId": tid, "expectedTurnId": "other", "input": []})
    assert bad["error"]["code"] == -32600
    ok = await rpc.call("turn/steer", {"threadId": tid, "expectedTurnId": turn, "input": [{"type": "text", "text": "b"}]})
    assert ok["result"] == {"turnId": turn}
    await rpc.until("turn/completed")
    finals = [e["params"]["item"]["text"] for e in rpc.events
              if e["method"] == "item/completed" and e["params"]["item"].get("phase") == "final_answer"]
    assert finals == ["echo: a | b"]


async def test_interrupt(server):
    url, _ = server
    rpc = await open_rpc(url)
    tid = (await rpc.call("thread/start"))["result"]["thread"]["id"]
    turn = (await rpc.call("turn/start", {"threadId": tid, "input": [{"type": "text", "text": "a"}]}))["result"]["turn"]["id"]
    await rpc.call("turn/interrupt", {"threadId": tid, "turnId": turn})
    done = await rpc.until("turn/completed")
    assert done["params"]["turn"]["status"] == "interrupted"


async def test_usage_limit(tmp_path):
    proc, url, _ = start(tmp_path, FAKE_CODEX_LIMIT="1")
    try:
        rpc = await open_rpc(url)
        tid = (await rpc.call("thread/start"))["result"]["thread"]["id"]
        r = await rpc.call("turn/start", {"threadId": tid, "input": [{"type": "text", "text": "a"}]})
        assert "result" in r
        err = await rpc.until("error")
        assert err["params"]["error"]["codexErrorInfo"] == "usageLimitExceeded"
        assert err["params"]["willRetry"] is False
        done = await rpc.until("turn/completed")
        assert done["params"]["turn"]["status"] == "failed"
        assert done["params"]["turn"]["error"] == err["params"]["error"]
        assert [e["params"]["item"]["type"] for e in rpc.events if e["method"] == "item/completed"] == ["userMessage"]
    finally:
        proc.kill()
        proc.wait()


async def test_tool_only_signed_out_and_side_thread(tmp_path):
    proc, url, _ = start(tmp_path, FAKE_CODEX_TOOL_ONLY="1", FAKE_CODEX_SIGNED_OUT="1", FAKE_CODEX_SIDE_THREAD="1")
    try:
        rpc = await open_rpc(url)
        assert (await rpc.call("account/read"))["result"] == {"account": None, "requiresOpenaiAuth": True}
        tid = (await rpc.call("thread/start"))["result"]["thread"]["id"]
        await rpc.call("turn/start", {"threadId": tid, "input": [{"type": "text", "text": "a"}]})
        await rpc.until("turn/completed")
        items = [e["params"]["item"] for e in rpc.events if e["method"] == "item/completed"]
        assert [i["type"] for i in items] == ["userMessage", "agentMessage", "commandExecution"]
        assert items[1]["phase"] == "commentary"
        others = {e["params"]["threadId"] for e in rpc.events if e["method"] == "thread/status/changed"} - {tid}
        assert len(others) == 1
    finally:
        proc.kill()
        proc.wait()


def test_exit_at_start_and_pane(tmp_path):
    r = subprocess.run([sys.executable, str(FAKE), "app-server"], env={**os.environ, "FAKE_CODEX_EXIT_AT_START": "1"},
                       capture_output=True, text=True, timeout=10)
    assert r.returncode == 1 and "fatal: bad config" in r.stderr
    p = subprocess.Popen([sys.executable, str(FAKE), "--remote", "ws://h:1", "resume", "T1"],
                         stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "pane: ws://h:1 T1"
    finally:
        p.kill()
        p.wait()


def test_pane_refuses_permission_overrides_only(tmp_path):
    refused = subprocess.run([sys.executable, str(FAKE), "-c", 'approval_policy="never"', "--remote", "ws://h:1",
                              "resume", "T1"], capture_output=True, text=True, timeout=10)
    assert refused.returncode == 1 and "Permission overrides are not supported" in refused.stdout
    p = subprocess.Popen([sys.executable, str(FAKE), "-c", 'tui.right_click_paste="off"', "--remote", "ws://h:1",
                          "resume", "T1"], stdout=subprocess.PIPE, text=True)
    try:
        assert p.stdout.readline().strip() == "pane: ws://h:1 T1"
    finally:
        p.kill()
        p.wait()


async def test_server_request_is_sent_and_reply_logged(tmp_path):
    proc, url, log = start(tmp_path, FAKE_CODEX_SERVER_REQUEST="1")
    try:
        async with connect(url, additional_headers={"Authorization": f"Bearer {TOKEN}"}) as ws:
            async def send(i, method, params):
                await ws.send(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}))

            async def recv():
                return json.loads(await asyncio.wait_for(ws.recv(), 5))

            await send(1, "thread/start", {})
            while (m := await recv()).get("id") != 1:
                pass
            tid = m["result"]["thread"]["id"]
            await send(2, "turn/start", {"threadId": tid, "input": [{"type": "text", "text": "a"}]})
            seen = []
            while True:
                m = await recv()
                seen.append(m)
                if m.get("id") == "srv-1":
                    assert m["method"] == "item/commandExecution/requestApproval"
                    assert m["params"]["command"] == "true" and m["params"]["threadId"] == tid
                    await ws.send(json.dumps({"jsonrpc": "2.0", "id": "srv-1",
                                              "error": {"code": -32000, "message": "denied"}}))
                if m.get("method") == "turn/completed":
                    break
        replies = [json.loads(x) for x in log.read_text().splitlines() if "reply_to" in x]
        assert replies == [{"reply_to": "srv-1", "result": None, "error": {"code": -32000, "message": "denied"}}]
    finally:
        proc.kill()
        proc.wait()


async def test_tool_only_is_a_count_and_stale_once_refuses_one_steer(tmp_path):
    proc, url, _ = start(tmp_path, FAKE_CODEX_TOOL_ONLY="1", FAKE_CODEX_STALE_ONCE="1")
    try:
        rpc = await open_rpc(url)
        tid = (await rpc.call("thread/start"))["result"]["thread"]["id"]
        finals = []
        for text in ("a", "b"):
            turn = (await rpc.call("turn/start", {"threadId": tid, "input": [{"type": "text", "text": text}]}))
            steer = {"threadId": tid, "expectedTurnId": turn["result"]["turn"]["id"],
                     "input": [{"type": "text", "text": "s"}]}
            if text == "a":  # refused once the turn is over, though it was active when sent
                assert (await rpc.call("turn/steer", steer))["error"]["message"] == "no active turn to steer"
            await rpc.until("turn/completed")
            finals += [e["params"]["item"]["text"] for e in rpc.events
                       if e["method"] == "item/completed" and e["params"]["item"].get("phase") == "final_answer"]
            rpc.events.clear()
        assert finals == ["echo: b"]  # only the first turn was tool-only
    finally:
        proc.kill()
        proc.wait()


async def test_a_resume_answers_the_turns_and_their_items(tmp_path):
    proc, url, _ = start(tmp_path)
    try:
        rpc = await open_rpc(url)
        tid = (await rpc.call("thread/start"))["result"]["thread"]["id"]
        await rpc.call("turn/start", {"threadId": tid, "input": [{"type": "text", "text": "a"}]})
        told = [(await rpc.until("item/completed"))["params"]["item"] for _ in range(3)]
        await rpc.until("turn/completed")
        second = (await rpc.call("turn/start", {"threadId": tid, "input": [{"type": "text", "text": "b"}]}))["result"]
        await rpc.until("item/completed")
        await rpc.call("turn/interrupt", {"threadId": tid, "turnId": second["turn"]["id"]})
        await rpc.until("turn/completed", "interrupted")
        turns = (await rpc.call("thread/resume", {"threadId": tid}))["result"]["thread"]["turns"]
        assert [t["status"] for t in turns] == ["completed", "interrupted"]
        assert turns[0]["items"] == told and turns[1]["items"][0]["type"] == "userMessage"
    finally:
        proc.kill()
        proc.wait()
