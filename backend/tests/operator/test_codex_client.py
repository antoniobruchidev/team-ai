import asyncio
import json

import pytest

from app.operator.agents.codex_client import CodexClient, CodexError, error_kind
from tests.operator.test_fake_codex import TOKEN, start


@pytest.fixture
def server(tmp_path):
    proc, url, log = start(tmp_path)
    yield url, log, proc
    proc.kill()
    proc.wait()


async def test_connect_version_and_call(server):
    url, log, _ = server
    c = await CodexClient.connect(url, TOKEN, 5)
    try:
        assert c.version == "0.169.0"
        res = await c.call("thread/start", {})
        assert res["thread"]["id"]
        methods = [json.loads(line).get("method") for line in log.read_text().splitlines()]
        assert methods[methods.index("initialize") + 1] == "initialized"
    finally:
        await c.aclose()
    assert c.closed.is_set()


async def test_bad_token_raises(server):
    url, _, _ = server
    with pytest.raises(Exception):
        await CodexClient.connect(url, "wrong", 5)


async def test_events_in_order(server):
    url, _, _ = server
    c = await CodexClient.connect(url, TOKEN, 5)
    try:
        tid = (await c.call("thread/start", {}))["thread"]["id"]
        await c.call("turn/start", {"threadId": tid, "input": [{"type": "text", "text": "a"}]})
        seen = []
        while "turn/completed" not in seen:
            ev = await asyncio.wait_for(c.events().get(), 5)
            assert set(ev) == {"method", "params"}
            seen.append(ev["method"])
        assert seen.index("turn/started") < seen.index("item/completed") < seen.index("turn/completed")
    finally:
        await c.aclose()


async def test_error_reply_raises_codex_error(server):
    url, _, _ = server
    c = await CodexClient.connect(url, TOKEN, 5)
    try:
        with pytest.raises(CodexError) as e:
            await c.call("turn/steer", {"threadId": "t", "expectedTurnId": "x", "input": []})
        assert e.value.code == -32600 and e.value.kind == "stale_turn"
        assert "no active turn" in e.value.message
        with pytest.raises(CodexError) as e:
            await c.call("nope", {})
        assert e.value.code == -32601 and e.value.kind is None
    finally:
        await c.aclose()


async def test_server_request_answered_with_error(tmp_path):
    proc, url, log = start(tmp_path, FAKE_CODEX_SERVER_REQUEST="1")
    try:
        c = await CodexClient.connect(url, TOKEN, 5)
        try:
            tid = (await c.call("thread/start", {}))["thread"]["id"]
            await c.call("turn/start", {"threadId": tid, "input": [{"type": "text", "text": "a"}]})
            while (await asyncio.wait_for(c.events().get(), 5))["method"] != "turn/completed":
                pass
        finally:
            await c.aclose()
        replies = [e for e in map(json.loads, log.read_text().splitlines()) if "reply_to" in e]
        assert len(replies) == 1 and replies[0]["reply_to"] == "srv-1"
        assert replies[0]["result"] is None and replies[0]["error"]["code"] == -32601
    finally:
        proc.kill()
        proc.wait()


async def test_closed_server_fails_pending_call(server):
    url, _, proc = server
    c = await CodexClient.connect(url, TOKEN, 5)
    try:
        tid = (await c.call("thread/start", {}))["thread"]["id"]
        proc.kill()
        proc.wait()
        with pytest.raises(CodexError):
            await asyncio.wait_for(c.call("thread/resume", {"threadId": tid}), 5)
        await asyncio.wait_for(c.closed.wait(), 5)
        with pytest.raises(CodexError):
            await c.call("thread/start", {})
    finally:
        await c.aclose()


class _Frames:
    """A connection that yields these raw frames, then ends."""

    def __init__(self, frames):
        self.frames = frames

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for f in self.frames:
            yield f


async def test_a_malformed_frame_is_skipped_not_the_end_of_the_reader():
    c = CodexClient(_Frames(['[1, 2]', '"text"', 'not json', '{"id": 1, "error": "boom"}',
                             '{"method": "after", "params": {}}']))
    fut = asyncio.get_running_loop().create_future()
    c._pending[1] = fut
    await c._read()
    assert (await asyncio.wait_for(c.events().get(), 1))["method"] == "after"
    with pytest.raises(CodexError) as e:
        fut.result()
    assert "malformed" in e.value.message  # failed by its own reply, not by the connection's end


def test_error_kind():
    assert error_kind({"message": "x", "codexErrorInfo": "usageLimitExceeded"}) == "limit"
    assert error_kind({"code": -32000, "message": "x", "data": {"codexErrorInfo": "usageLimitExceeded"}}) == "limit"
    assert error_kind({"code": -32600, "message": "no active turn to steer"}) == "stale_turn"
    assert error_kind({"code": -32600, "message": "other"}) is None
    assert error_kind(None) is None
