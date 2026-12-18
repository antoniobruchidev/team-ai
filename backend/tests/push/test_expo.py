import json

import httpx
import pytest

from app.push.expo import EXPO_PUSH_URL, ExpoPush, PushError


def sender(handler):
    return ExpoPush(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_send_posts_to_expo_and_returns_tickets():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"data": [{"status": "ok", "id": "t1"}]})

    msgs = [{"to": "ExponentPushToken[a]", "title": "x"}]
    assert await sender(handler).send(msgs) == [{"status": "ok", "id": "t1"}]
    assert str(seen[0].url) == EXPO_PUSH_URL
    assert json.loads(seen[0].content) == msgs


async def test_send_chunks_by_100():
    sizes = []

    def handler(request):
        body = json.loads(request.content)
        sizes.append(len(body))
        return httpx.Response(200, json={"data": [{"status": "ok", "id": m["to"]} for m in body]})

    msgs = [{"to": f"t{i}"} for i in range(150)]
    tickets = await sender(handler).send(msgs)
    assert sizes == [100, 50]
    assert [t["id"] for t in tickets] == [f"t{i}" for i in range(150)]


async def test_send_raises_push_error_on_500():
    with pytest.raises(PushError):
        await sender(lambda r: httpx.Response(500, text="boom")).send([{"to": "a"}])


async def test_send_raises_push_error_on_transport_error():
    def handler(request):
        raise httpx.ConnectError("down")

    with pytest.raises(PushError):
        await sender(handler).send([{"to": "a"}])
