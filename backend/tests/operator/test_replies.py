import asyncio

import pytest

from app.operator.replies import ReplyService
from app.operator.telegram import NotPaired, TelegramError
from app.store.bus import Bus


class FakeTelegram:
    def __init__(self, error=None):
        self.sent, self.error = [], error

    async def send(self, text, *, slug=None, **kw):
        if self.error:
            raise self.error
        self.sent.append((text, slug))
        return 1


@pytest.fixture
def parts():
    bus, tg = Bus(), FakeTelegram()
    return ReplyService(bus, tg), bus, tg


async def test_owner_cause_is_notable_and_buzzes(parts):
    svc, bus, tg = parts
    q = bus.subscribe("flow")
    svc.note_cause("flow", "owner")
    row = await svc.add("flow", "hello")
    await svc.drain()
    assert row["notable"] and row["causes"] == ["owner"] and row["text"] == "hello"
    assert q.get_nowait() == {"type": "operator_reply", "reply": row}
    assert tg.sent == [("Reply from flow", "flow")]


async def test_run_end_wake_is_silent_no_buzz_no_publish(parts):
    svc, bus, tg = parts
    q = bus.subscribe("flow")
    svc.note_wake("flow", "run_end", {"x": 1})
    row = await svc.add("flow", "done")
    await svc.drain()
    assert not row["notable"]
    assert q.empty() and tg.sent == []
    assert svc.list("flow") == [row]


async def test_ticket_live_notable_returned_silent(parts):
    svc, _, tg = parts
    svc.note_wake("flow", "ticket", {"event": "live"})
    assert (await svc.add("flow", "a"))["notable"]
    svc.note_wake("flow", "ticket", {"event": "returned"})
    assert not (await svc.add("flow", "b"))["notable"]
    await svc.drain()
    assert len(tg.sent) == 1


@pytest.mark.parametrize("port,cause", [("telegram", "owner"), ("guard", "guard"), ("waiting_input", "waiting_input")])
async def test_wake_ports_map_to_notable_causes(parts, port, cause):
    svc, *_ = parts
    svc.note_wake("flow", port, None)
    row = await svc.add("flow", "x")
    assert row["notable"] and row["causes"] == [cause]


async def test_causes_cleared_after_reply(parts):
    svc, *_ = parts
    svc.note_cause("flow", "owner")
    svc.note_cause("flow", "guard")
    assert (await svc.add("flow", "a"))["causes"] == ["guard", "owner"]
    row = await svc.add("flow", "b")
    assert row["causes"] == [] and not row["notable"]


async def test_keeps_last_20(parts):
    svc, *_ = parts
    for i in range(25):
        await svc.add("flow", str(i))
    texts = [r["text"] for r in svc.list("flow")]
    assert texts == [str(i) for i in range(5, 25)]


async def test_buzz_text_never_contains_reply(parts):
    svc, _, tg = parts
    svc.note_cause("flow", "owner")
    await svc.add("flow", "SECRET reply body")
    await svc.drain()
    assert tg.sent == [("Reply from flow", "flow")]


@pytest.mark.parametrize("error", [NotPaired("no"), TelegramError("down")])
async def test_telegram_failures_are_ignored(error):
    bus = Bus()
    svc = ReplyService(bus, FakeTelegram(error))
    q = bus.subscribe("flow")
    svc.note_cause("flow", "owner")
    row = await svc.add("flow", "hi")
    await svc.drain()
    assert row["notable"] and not q.empty()


async def test_not_paired_is_ignored():
    svc = ReplyService(Bus(), FakeTelegram(NotPaired("x")))
    svc.note_cause("flow", "owner")
    assert (await svc.add("flow", "hi"))["text"] == "hi"
    await svc.drain()


async def test_unexpected_send_error_never_fails_add(caplog):
    bus = Bus()
    svc = ReplyService(bus, FakeTelegram(RuntimeError("boom")))
    q = bus.subscribe("flow")
    svc.note_cause("flow", "owner")
    row = await svc.add("flow", "hi")
    await svc.drain()
    assert row["text"] == "hi" and not q.empty()
    assert "boom" in caplog.text


async def test_add_returns_before_a_slow_send_completes():
    class Slow(FakeTelegram):
        async def send(self, text, *, slug=None, **kw):
            await asyncio.sleep(0.2)
            await super().send(text, slug=slug)

    tg = Slow()
    svc = ReplyService(Bus(), tg)
    svc.note_cause("flow", "owner")
    await svc.add("flow", "hi")
    assert tg.sent == []
    await svc.drain()
    assert tg.sent == [("Reply from flow", "flow")]


def test_pending_causes_is_a_copy(parts):
    svc, *_ = parts
    svc.note_cause("flow", "owner")
    got = svc.pending_causes("flow")
    got.add("x")
    assert svc.pending_causes("flow") == {"owner"} and svc.pending_causes("none") == set()


async def test_rename_moves_replies_and_causes(parts):
    svc, _, _ = parts
    await svc.add("old", "a reply")
    svc.note_cause("old", "owner")
    svc.rename("old", "new")
    assert [r["text"] for r in svc.list("new")] == ["a reply"]
    assert svc.list("old") == []
    assert svc.pending_causes("new") == {"owner"}
