import asyncio
import json
import logging
from types import SimpleNamespace

import pytest

from app.devices import ALLOWED, DENIED
from app.engine.graph import Workflow
from app.push.expo import PushError
from app.push.notifier import PhoneNotifier, compose_hooks
from app.store.runs import RunStore

PROMPT = "Launch the secret rocket?"


class FakeSender:
    def __init__(self, tickets=None, error=None, hang=None):
        self.sent, self.tickets, self.error, self.hang = [], tickets, error, hang
        self.done = asyncio.Event()

    async def send(self, messages):
        if self.hang is not None:
            await self.hang.wait()
        if self.error:
            self.done.set()
            raise self.error
        self.sent.append(messages)
        self.done.set()
        return self.tickets or [{"status": "ok", "id": "x"} for _ in messages]


class FakeDevices:
    def __init__(self, rows):
        self.rows = rows

    def get(self, device_id):
        return self.rows.get(device_id)


@pytest.fixture
async def store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


def live(node_type="picker", slug="scan"):
    wf = Workflow(name="Scan", slug=slug, nodes=[{"id": "n1", "type": node_type, "config": {"prompt": PROMPT}}],
                  edges=[])
    return SimpleNamespace(slug=slug, run_id="r1", workflow=wf)


def event(node_id="n1"):
    return SimpleNamespace(node_id=node_id, type="node_waiting_input", payload={"prompt": PROMPT})


async def make(store, sender, devices=None, switch=True):
    if switch:
        await store.set_notify_phone("scan", True, "test")
    n = PhoneNotifier(store, devices or FakeDevices({}), lambda slug: "Hazard scan", sender)
    return n


async def settle(n):
    await asyncio.gather(*list(n._tasks))


async def test_no_push_when_switch_off(store):
    await store.push_token_add("ExponentPushToken[a]", None)
    s = FakeSender()
    n = await make(store, s, switch=False)
    await n.on_waiting_input(live(), event())
    await settle(n)
    assert s.sent == []


async def test_push_for_picker_carries_only_name_and_kind(store):
    await store.push_token_add("ExponentPushToken[a]", None)
    s = FakeSender()
    n = await make(store, s)
    await n.on_waiting_input(live(), event())
    await settle(n)
    [[msg]] = s.sent
    assert msg == {"to": "ExponentPushToken[a]", "title": "Hazard scan", "body": "Picker is waiting for you",
                   "sound": "default", "channelId": "waits", "priority": "high",
                   "data": {"slug": "scan", "run_id": "r1", "node_id": "n1"}}
    assert PROMPT not in json.dumps(msg)


async def test_other_node_types_are_skipped(store):
    await store.push_token_add("ExponentPushToken[a]", None)
    s = FakeSender()
    n = await make(store, s)
    await n.on_waiting_input(live("llm"), event())
    await settle(n)
    assert s.sent == []


async def test_device_not_registered_drops_token(store):
    await store.push_token_add("ExponentPushToken[a]", None)
    await store.push_token_add("ExponentPushToken[b]", None)
    s = FakeSender(tickets=[{"status": "error", "details": {"error": "DeviceNotRegistered"}},
                            {"status": "ok", "id": "1"}])
    n = await make(store, s)
    await n.on_waiting_input(live(), event())
    await settle(n)
    assert [r["token"] for r in await store.push_tokens()] == ["ExponentPushToken[b]"]


async def test_token_of_denied_or_forgotten_device_is_dropped_unsent(store):
    await store.push_token_add("ExponentPushToken[denied]", "d1")
    await store.push_token_add("ExponentPushToken[gone]", "d2")
    await store.push_token_add("ExponentPushToken[ok]", "d3")
    devices = FakeDevices({"d1": {"status": DENIED}, "d3": {"status": ALLOWED}})
    s = FakeSender()
    n = await make(store, s, devices)
    await n.on_waiting_input(live(), event())
    await settle(n)
    assert [m["to"] for m in s.sent[0]] == ["ExponentPushToken[ok]"]
    assert [r["token"] for r in await store.push_tokens()] == ["ExponentPushToken[ok]"]


async def test_token_without_device_is_sent(store):
    await store.push_token_add("ExponentPushToken[a]", None)
    s = FakeSender()
    n = await make(store, s)
    await n.on_waiting_input(live(), event())
    await settle(n)
    assert len(s.sent[0]) == 1


async def test_hook_returns_before_a_hanging_send(store):
    await store.push_token_add("ExponentPushToken[a]", None)
    s = FakeSender(hang=asyncio.Event())
    n = await make(store, s)
    await asyncio.wait_for(n.on_waiting_input(live(), event()), 0.5)
    await n.aclose()
    assert not n._tasks


async def test_failing_send_is_logged_without_token(store, caplog):
    await store.push_token_add("ExponentPushToken[a]", None)
    s = FakeSender(error=PushError("expo answered 500"))
    n = await make(store, s)
    with caplog.at_level(logging.DEBUG):
        await n.on_waiting_input(live(), event())
        await settle(n)
    assert "ExponentPushToken" not in caplog.text
    assert "push" in caplog.text.lower()


async def test_waiting_input_reaches_wake_and_notifier():
    calls = []

    async def wake(live, event):
        calls.append("wake")
        raise RuntimeError("wake broke")

    async def notifier(live, event):
        calls.append("notifier")

    await compose_hooks(wake, notifier)(live(), event())
    assert calls == ["wake", "notifier"]
