import asyncio
import stat

import pytest

from app.config import Settings
from app.operator.telegram import NotPaired, TelegramService
from app.store.runs import RunStore
from fake_telegram import FakeTelegram


@pytest.fixture
def settings(tmp_path):
    return Settings(data_dir=tmp_path / "data", tokens_dir=tmp_path / "tokens", env_file=tmp_path / ".env")


@pytest.fixture
async def run_store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


@pytest.fixture
def fake():
    return FakeTelegram()


def make_service(settings, run_store, fake, **kw):
    return TelegramService(settings, run_store, api_factory=fake.factory(), backoff_s=0.001, autostart=False, **kw)


@pytest.fixture
async def svc(settings, run_store, fake):
    s = make_service(settings, run_store, fake)
    yield s
    await s.stop()


async def pair(svc, fake, chat_id=42):
    await svc.configure("123:abc")
    fake.push_message(chat_id=chat_id, text=f"/pair {svc.status()['pairing_code']}", username="owner")
    await fake.drain(svc)


async def test_pairing_with_the_right_code(svc, fake):
    await svc.configure("123:abc")
    code = svc.status()["pairing_code"]
    assert len(code) == 6 and code.isdigit()
    fake.push_message(chat_id=42, text=f"/pair {code}", username="owner")
    await fake.drain(svc)
    assert svc.status()["paired"] and svc.status()["chat"] == "owner"
    assert svc.status()["pairing_code"] is None
    assert fake.sent[-1] == (42, "Paired with Harness. Messages here reach your workflows' operators.")


async def test_strangers_and_wrong_codes_are_ignored(svc, fake, run_store):
    got = []

    async def on_message(row):
        got.append(row)

    svc.on_message = on_message
    await svc.configure("123:abc")
    fake.push_message(chat_id=42, text="/pair 000000")
    fake.push_message(chat_id=42, text="hello before pairing")
    fake.push_callback(chat_id=42, data="x")
    await fake.drain(svc)
    assert not svc.status()["paired"] and fake.sent == [] and fake.answered == []
    assert await run_store.tg_state_get("offset") == "4"  # consumed, not stuck
    await pair(svc, fake)
    sent_before = len(fake.sent)
    fake.push_message(chat_id=99, text="/pair 123456")
    fake.push_message(chat_id=99, text="let me in")
    fake.push_callback(chat_id=99, data="ack:1")
    await fake.drain(svc)
    assert got == [] and len(fake.sent) == sent_before and fake.answered == []
    assert await run_store.tg_get(1) is None


async def test_configure_rejects_a_bad_token(svc, fake, settings):
    fake.me = None
    with pytest.raises(ValueError, match="Unauthorized"):
        await svc.configure("123:abc")
    assert not (settings.tokens_dir / "telegram_bot_token").exists()
    assert not svc.status()["configured"]


async def test_token_file_is_mode_600(svc, settings):
    await svc.configure("123:abc")
    f = settings.tokens_dir / "telegram_bot_token"
    assert stat.S_IMODE(f.stat().st_mode) == 0o600 and f.read_text() == "123:abc"
    assert "123:abc" not in repr(svc.status())


async def test_forget_removes_the_token_and_pairing_but_keeps_the_offset(svc, fake, settings, run_store):
    await pair(svc, fake)
    await svc.forget()
    assert not (settings.tokens_dir / "telegram_bot_token").exists()
    assert svc.status() == {
        "configured": False, "paired": False, "bot": None, "chat": None, "pairing_code": None, "error": None,
    }
    assert await run_store.tg_state_get("offset") == "2"


async def test_paired_message_is_stored_and_handed_on(svc, fake, run_store):
    got = []

    async def on_message(row):
        got.append(row)

    svc.on_message = on_message
    await pair(svc, fake)
    sent = await svc.send("question?")
    out = await run_store.tg_get(sent)
    fake.push_message(chat_id=42, text="my answer", reply_to=out["tg_message_id"])
    await fake.drain(svc)
    assert len(got) == 1
    row = await run_store.tg_get(got[0]["id"])
    assert row["direction"] == "in" and row["text"] == "my answer" and row["chat_id"] == 42
    assert row["reply_to_tg"] == out["tg_message_id"] and got[0] == row
    assert (await run_store.tg_out_by_tg_id(out["tg_message_id"]))["id"] == sent


async def test_offset_survives_a_restart(settings, run_store, fake):
    first = make_service(settings, run_store, fake)
    await pair(first, fake)
    fake.push_message(chat_id=42, text="a")
    fake.push_message(chat_id=42, text="b")
    await fake.drain(first)
    await first.stop()
    assert await run_store.tg_state_get("offset") == "4"
    second = make_service(settings, run_store, fake)
    try:
        await second.start()  # token exists; autostart is off, so no task
        fake.offsets.clear()
        await second.poll_once()
        assert fake.offsets == [4]
        assert second.status()["paired"]
    finally:
        await second.stop()


async def test_send_needs_pairing(svc):
    with pytest.raises(NotPaired):
        await svc.send("hello")


async def test_send_stores_an_out_row(svc, fake, run_store):
    await pair(svc, fake)
    mid = await svc.send("stuck", slug="flow", escalation_id=7, run_id="r1", buttons=[("Ack", "ack:7"), ("Mute", "mute:7")])
    assert fake.sent[-1] == (42, "stuck")
    assert fake.sent_markup[-1] == {
        "inline_keyboard": [[{"text": "Ack", "callback_data": "ack:7"}, {"text": "Mute", "callback_data": "mute:7"}]]
    }
    row = await run_store.tg_get(mid)
    assert row["direction"] == "out" and row["workflow_slug"] == "flow" and row["escalation_id"] == 7
    assert row["run_id"] == "r1" and row["chat_id"] == 42 and row["tg_message_id"] is not None
    await run_store.tg_route(mid, "other", None, "r2")
    row = await run_store.tg_get(mid)
    assert (row["workflow_slug"], row["escalation_id"], row["run_id"]) == ("other", None, "r2")


async def test_poller_survives_api_errors(svc, fake):
    await pair(svc, fake)
    fake.fail_next.append((502, {"ok": False, "description": "Bad Gateway"}))
    task = asyncio.create_task(svc.run_poller())
    try:
        for _ in range(500):
            if svc.status()["error"] == "Bad Gateway" or fake.fail_next == []:
                break
            await asyncio.sleep(0.001)
        seen_error = svc.status()["error"]
        for _ in range(500):
            if svc.status()["error"] is None and not task.done():
                n = len(fake.offsets)
                await asyncio.sleep(0.02)
                if len(fake.offsets) > n:
                    break
            await asyncio.sleep(0.001)
        assert seen_error == "Bad Gateway"
        assert svc.status()["error"] is None and not task.done()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_revoked_token_reports_an_error_without_leaking_it(svc, fake):
    await pair(svc, fake)
    fake.fail_next.append((401, {"ok": False, "description": "Unauthorized"}))
    assert await svc.poll_once() == 0
    assert svc.status()["error"] == "Unauthorized" and "123:abc" not in svc.status()["error"]
    await svc.poll_once()
    assert svc.status()["error"] is None


async def test_unreachable_telegram_does_not_raise(svc, fake):
    import httpx

    await pair(svc, fake)

    def boom(request):
        raise httpx.ConnectError("no route to https://x/bot123:abc/getUpdates")

    svc._current_api()._client._transport = httpx.MockTransport(boom)
    assert await svc.poll_once() == 0
    err = svc.status()["error"]
    assert err and "123:abc" not in err


async def test_callback_is_answered_and_handed_on(svc, fake):
    got = []

    async def on_callback(data):
        got.append(data)

    svc.on_callback = on_callback
    await pair(svc, fake)
    fake.push_callback(chat_id=42, data="ack:7", callback_id="cbq")
    await fake.drain(svc)
    assert fake.answered == [("cbq", "Acknowledged")] and got == ["ack:7"]


async def test_callback_data_survives_a_failed_answer(svc, fake):
    got = []

    async def on_callback(data):
        got.append(data)

    svc.on_callback = on_callback
    await pair(svc, fake)
    fake.fail_answer = True
    fake.push_callback(chat_id=42, data="ack:7")
    await fake.drain(svc)
    assert got == ["ack:7"]


async def test_run_poller_survives_an_unexpected_exception(svc, fake):
    await pair(svc, fake)
    calls = {"n": 0}
    real = svc.poll_once

    async def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("disk went away")
        return await real()

    svc.poll_once = flaky
    task = asyncio.create_task(svc.run_poller())
    try:
        for _ in range(500):
            if calls["n"] >= 3:
                break
            await asyncio.sleep(0.002)
        assert calls["n"] >= 3 and not task.done()
        assert svc.status()["error"] is None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_malformed_updates_do_not_stall_the_poller(svc, fake):
    await pair(svc, fake)
    fake.updates.append({"message": {"text": "no id"}})
    fake.push_message(chat_id=42, text="after")
    await fake.drain(svc)
    assert svc.status()["error"] is None


async def test_only_a_private_chat_can_pair(svc, fake):
    await svc.configure("123:abc")
    fake.push_message(chat_id=-5, text=f"/pair {svc.status()['pairing_code']}", chat_type="group")
    await fake.drain(svc)
    assert not svc.status()["paired"] and fake.sent == []


async def test_ten_wrong_codes_close_the_pairing_window(svc, fake):
    await svc.configure("123:abc")
    code = svc.status()["pairing_code"]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(10):
        fake.push_message(chat_id=42, text=f"/pair {wrong}")
    await fake.drain(svc)
    assert svc.status()["pairing_code"] is None
    fake.push_message(chat_id=42, text=f"/pair {code}")
    await fake.drain(svc)
    assert not svc.status()["paired"] and fake.sent == []
    await svc.configure("123:abc")  # a fresh code reopens it
    assert svc.status()["pairing_code"] is not None


async def test_send_racing_a_stop_raises_only_telegram_error(svc, fake):
    from app.operator.telegram import TelegramError

    await pair(svc, fake)
    api = svc._current_api()
    await api.aclose()
    with pytest.raises(TelegramError):
        await svc.send("late")


async def test_pairing_calls_the_on_paired_hook(svc, fake):
    got = []

    async def hook():
        got.append(svc.status()["paired"])

    svc.on_paired = hook
    await pair(svc, fake)
    await svc.settle()
    assert got == [True]


async def test_a_slow_on_paired_hook_does_not_hold_up_polling(svc, fake):
    release = asyncio.Event()
    seen = []

    async def slow():
        await release.wait()

    async def on_message(row):
        seen.append(row["text"])

    svc.on_paired, svc.on_message = slow, on_message
    await asyncio.wait_for(pair(svc, fake), 2)
    fake.push_message(chat_id=42, text="hello", username="owner")
    await asyncio.wait_for(fake.drain(svc), 2)
    assert seen == ["hello"]
    release.set()
    await svc.settle()
