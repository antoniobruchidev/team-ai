import asyncio
import contextlib

import pytest

from app.engine.graph import Node, Workflow
from app.operator.escalation import EscalationService, escalation_text
from app.operator.telegram import NotPaired, TelegramError
from app.store.runs import RunStore
from app.store.workflows import WorkflowStore


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class FakeTg:
    def __init__(self):
        self.sent = []
        self.fail: Exception | None = None

    async def send(self, text, *, slug=None, escalation_id=None, run_id=None, buttons=None):
        if self.fail is not None:
            raise self.fail
        self.sent.append({"text": text, "slug": slug, "escalation_id": escalation_id, "run_id": run_id,
                          "buttons": buttons})
        return len(self.sent)


async def noop_event(run_id, type_, payload):
    pass


@pytest.fixture
async def run_store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


@pytest.fixture
def wf_store(tmp_path):
    return WorkflowStore(tmp_path / "wf")


@pytest.fixture
def tg():
    return FakeTg()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def events():
    return []


@pytest.fixture
def esc(run_store, tg, wf_store, clock, events):
    async def record(run_id, type_, payload):
        events.append((run_id, type_, payload))

    return EscalationService(run_store, tg, wf_store, record, clock=clock)


def test_text_is_exact():
    assert escalation_text("flow", "boom", "r1", 1) == (
        "[flow] boom\nRun r1.\nI will keep messaging until you reply or tap Acknowledge.")
    assert escalation_text("flow", "boom", None, 3) == (
        "[flow] boom\nReminder 3: I will keep messaging until you acknowledge.")
    assert escalation_text("flow", "go?", None, 1, "write") == (
        "[flow] go?\nI will keep messaging until you tap Approve or Reject.")
    assert escalation_text("flow", "go?", "r1", 2, "proposal") == (
        "[flow] go?\nRun r1.\nReminder 2: I will keep messaging until you tap Approve or Reject.")


async def test_sends_at_once_then_backs_off(esc, tg, clock):
    await esc.open("flow", "losses piling up", "r1")
    assert tg.sent[0]["buttons"] == [("Acknowledge", "ack:1")]
    assert tg.sent[0]["text"].startswith("[flow] losses piling up\nRun r1.")
    for t, expected in [(299, 1), (300, 2), (899, 2), (900, 3), (2100, 4), (3900, 5), (5700, 6)]:
        clock.t = t
        await esc.tick()
        assert len(tg.sent) == expected, t
    assert tg.sent[1]["text"].endswith("Reminder 2: I will keep messaging until you acknowledge.")


async def test_restart_resumes_the_stored_schedule(run_store, tg, clock, wf_store):
    first = EscalationService(run_store, tg, wf_store, noop_event, clock=clock)
    await first.open("flow", "x")  # send 1 at t=0, next at 300, gap then 600
    clock.t = 10_000  # overdue when the backend comes back
    second = EscalationService(run_store, tg, wf_store, noop_event, clock=clock)
    await second.tick()
    assert len(tg.sent) == 2
    row = await run_store.esc_get(1)
    assert row["next_send"] == 10_600  # the back-off continued, it did not restart at 300


async def test_ack_stops_the_resends(esc, tg, clock, events):
    await esc.open("flow", "x", "r1")
    assert await esc.ack(1, "canvas") is True
    assert await esc.ack(1, "canvas") is False
    clock.t = 5000
    await esc.tick()
    assert len(tg.sent) == 1
    assert (await esc.run_store.esc_open()) == []
    assert (await esc.run_store.esc_get(1))["acked_via"] == "canvas"
    assert events[-1] == ("r1", "acknowledged", {"escalation_id": 1, "via": "canvas"})
    assert events[0] == ("r1", "notified", {"escalation_id": 1, "text": "x", "escalate": True})


async def test_ack_workflow_acks_only_that_workflow(esc):
    await esc.open("flow", "a")
    await esc.open("flow", "b")
    await esc.open("other", "c")
    assert await esc.ack_workflow("flow", "remote") == 2
    assert [r["workflow_slug"] for r in await esc.run_store.esc_open()] == ["other"]


async def test_a_failed_send_keeps_the_schedule_and_records_the_error(esc, tg, clock):
    error = TelegramError("boom")
    tg.fail = error
    await esc.open("flow", "x")  # does not raise
    row = await esc.run_store.esc_get(1)
    assert row["last_error"] == str(error) and row["sends"] == 0
    assert row["next_send"] == 300 and row["interval_s"] == 600 and row["acked_at"] is None
    clock.t = 300
    await esc.tick()  # still failing, still does not raise
    assert (await esc.run_store.esc_get(1))["next_send"] == 900
    tg.fail = None
    clock.t = 900
    await esc.tick()
    row = await esc.run_store.esc_get(1)
    assert row["sends"] == 1 and row["last_error"] is None and len(tg.sent) == 1
    assert tg.sent[0]["text"].endswith("tap Acknowledge.")  # still the first message that landed


async def test_interval_and_cap_come_from_the_operator_node(esc, tg, clock, wf_store):
    wf_store.save(Workflow(name="Flow", slug="flow", nodes=[Node(
        id="operator", type="operator", config={"escalation_interval_s": 10, "escalation_cap_s": 25})], edges=[]))
    await esc.open("flow", "x")
    for t, expected in [(9, 1), (10, 2), (29, 2), (30, 3), (54, 3), (55, 4), (80, 5)]:
        clock.t = t
        await esc.tick()
        assert len(tg.sent) == expected, t


async def test_callback_acks(esc):
    await esc.open("flow", "x")
    await esc.on_callback("ack:x")
    await esc.on_callback("other:1")
    assert len(await esc.run_store.esc_open()) == 1
    await esc.on_callback("ack:1")
    assert (await esc.run_store.esc_get(1))["acked_via"] == "telegram"


async def test_guard_trip_opens_an_escalation(esc, tg):
    class Live:
        slug, run_id = "flow", "r1"

    class Event:
        payload = {"message": "stop-loss"}

    await esc.on_guard_tripped(Live, Event)
    await asyncio.gather(*esc._background)
    assert tg.sent[0]["text"].startswith("[flow] Guard tripped: stop-loss\nRun r1.")


async def test_run_loop_survives_a_failing_tick(esc, monkeypatch):
    calls = []

    async def tick():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("db hiccup")

    esc.tick = tick
    esc.tick_s = 0.001
    task = asyncio.create_task(esc.run_loop())
    while len(calls) < 3:
        await asyncio.sleep(0.001)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def test_open_and_a_concurrent_tick_send_once(esc, tg):
    gate = asyncio.Event()
    real = tg.send

    async def slow(*a, **kw):
        await gate.wait()
        return await real(*a, **kw)

    tg.send = slow
    opening = asyncio.create_task(esc.open("flow", "x"))
    while not (await esc.run_store.esc_get(1) or {}).get("next_send", 0) > 0:
        await asyncio.sleep(0.001)  # claimed: the row's slot has moved on
    await esc.tick()  # the timer fires while the opener is still in flight
    gate.set()
    await opening
    assert len(tg.sent) == 1


async def test_an_ack_before_a_rows_turn_in_the_same_tick_prevents_its_send(esc, tg, clock):
    await esc.open("flow", "a")
    await esc.open("flow", "b")
    clock.t = 300
    real = tg.send

    async def send_then_ack_other(text, **kw):
        await esc.ack(2, "canvas")  # lands while row 1 is being sent, before row 2's turn
        return await real(text, **kw)

    tg.send = send_then_ack_other
    await esc.tick()
    assert [m["escalation_id"] for m in tg.sent] == [1, 2, 1]


async def test_guard_trip_does_not_wait_on_the_network(esc, tg):
    gate = asyncio.Event()
    real = tg.send

    async def blocked(*a, **kw):
        await gate.wait()
        return await real(*a, **kw)

    tg.send = blocked

    class Live:
        slug, run_id = "flow", "r1"

    class Event:
        payload = {"message": "stop-loss"}

    await asyncio.wait_for(esc.on_guard_tripped(Live, Event), 1)
    assert tg.sent == []
    gate.set()
    await asyncio.gather(*esc._background)
    assert tg.sent[0]["text"].startswith("[flow] Guard tripped: stop-loss")
    await esc.close()


async def test_one_bad_row_does_not_starve_the_others(esc, tg, clock):
    await esc.open("flow", "a")
    await esc.open("flow", "b")
    clock.t = 300
    real = tg.send

    async def flaky(text, **kw):
        if kw["escalation_id"] == 1:
            raise RuntimeError("bug")
        return await real(text, **kw)

    tg.send = flaky
    await esc.tick()
    assert [m["escalation_id"] for m in tg.sent] == [1, 2, 2]
    assert (await esc.run_store.esc_get(1))["next_send"] == 900


async def test_not_paired_keeps_the_gap_so_the_first_page_after_pairing_is_prompt(esc, tg, clock):
    tg.fail = NotPaired("not paired")
    await esc.open("flow", "x")
    for t in (0, 300, 600, 900):
        clock.t = t
        await esc.tick()
        row = await esc.run_store.esc_get(1)
        assert row["interval_s"] == 300, t  # no doubling while nobody can be paged
        assert row["next_send"] == t + 300 and row["last_error"] == "not paired"
    tg.fail = None
    clock.t = 1200
    await esc.tick()
    assert len(tg.sent) == 1
    assert (await esc.run_store.esc_get(1))["interval_s"] == 600  # a real send backs off again


async def test_pairing_pages_the_undelivered_escalations_at_once(esc, tg, clock):
    tg.fail = NotPaired("not paired")
    await esc.open("flow", "x", "r1")
    tg.fail = None
    await esc.open("flow", "delivered")  # landed: keeps its own schedule
    clock.t = 120
    await esc.on_paired()
    assert [m["text"].split("\n")[0] for m in tg.sent] == ["[flow] delivered", "[flow] x"]
    row = await esc.run_store.esc_get(1)
    assert row["sends"] == 1 and row["next_send"] == 420


async def test_a_proposal_page_has_approve_and_reject_buttons(esc, tg):
    id = await esc.open("flow", "Approve node X?", kind="proposal", ref=7)
    assert tg.sent[0]["buttons"] == [("Approve", f"prop:a:7:{id}"), ("Reject", f"prop:r:7:{id}")]
    assert "Approve node X?" in tg.sent[0]["text"]
    row = await esc.run_store.esc_get(id)
    assert (row["kind"], row["ref"]) == ("proposal", 7)
    await esc.open("flow", "Write?", kind="write", ref=9)
    assert tg.sent[1]["buttons"] == [("Approve", "wr:a:9"), ("Reject", "wr:r:9")]
    await esc.open("flow", "plain")
    assert tg.sent[2]["buttons"] == [("Acknowledge", "ack:3")]


async def test_a_tap_on_a_closed_proposal_page_decides_nothing(esc, tg):
    calls = []

    async def decide(kind, ref, approved, page=None):
        calls.append((kind, ref, approved))
        return True

    esc.on_decision = decide
    old = await esc.open("flow", "Approve v2?", kind="proposal", ref=7)
    await esc.close_ref("proposal", 7, "superseded")
    new = await esc.open("flow", "Approve v3?", kind="proposal", ref=7)
    assert await esc.on_callback(f"prop:a:7:{old}") == "Already decided"
    assert calls == []
    assert await esc.on_callback(f"prop:a:7:{new}") == "Approving - installing packages if any..."
    assert calls == [("proposal", 7, True)]


async def test_a_proposal_tap_without_a_valid_page_decides_nothing_for_a_master(esc, tg):
    from app.operator.escalation import OUT_OF_DATE
    calls = []

    async def decide(kind, ref, approved, page=None):
        calls.append((kind, ref, approved))
        return True

    esc.on_decision = decide
    master = await esc.run_store.proposal_add("flow", "master", {}, None)
    node = await esc.run_store.proposal_add("flow", "node", {}, None)
    page = await esc.open("flow", "Approve?", kind="proposal", ref=master)
    assert await esc.on_callback(f"prop:a:{master}:zz") == "Already decided"
    assert await esc.on_callback(f"prop:a:{node}:{page}") == "Already decided"  # another proposal's page
    assert await esc.on_callback(f"prop:a:{master}") == OUT_OF_DATE  # sent before pages carried their id
    assert calls == []
    assert await esc.on_callback(f"prop:a:{node}") == "Approving - installing packages if any..."
    assert calls == [("proposal", node, True)]


async def test_an_approve_button_calls_on_decision_and_stops_paging(esc, tg, clock, events):
    calls = []

    async def decide(kind, ref, approved, page=None):
        calls.append((kind, ref, approved))
        await esc.close_ref(kind, ref, "telegram")
        return ref != 3

    esc.on_decision = decide
    id = await esc.open("flow", "Approve?", run_id="r1", kind="proposal", ref=7)
    assert await esc.on_callback("prop:a:7") == "Approving - installing packages if any..."
    assert calls == [("proposal", 7, True)]
    assert (await esc.run_store.esc_get(id))["acked_via"] == "telegram"
    assert ("r1", "acknowledged", {"escalation_id": id, "via": "telegram"}) in events
    clock.t = 10_000
    await esc.tick()
    assert len(tg.sent) == 1
    wid = await esc.open("flow", "Write?", kind="write", ref=2)
    assert await esc.on_callback("wr:r:2") == "Rejected"
    assert calls[-1] == ("write", 2, False)
    assert await esc.on_callback("wr:a:3") == "Already decided"  # the decision did not take effect
    assert (await esc.run_store.esc_get(wid))["acked_via"] == "telegram"


async def test_close_ref_only_touches_that_kind_and_ref(esc):
    a = await esc.open("flow", "a", kind="proposal", ref=1)
    b = await esc.open("flow", "b", kind="write", ref=1)
    c = await esc.open("flow", "c", kind="proposal", ref=2)
    await esc.close_ref("proposal", 1, "canvas")
    assert [r["id"] for r in await esc.run_store.esc_open()] == [c, b]
    assert (await esc.run_store.esc_get(a))["acked_via"] == "canvas"


async def test_decision_data_without_a_handler_or_malformed_is_ignored(esc):
    await esc.open("flow", "a", kind="proposal", ref=1)
    await esc.on_callback("prop:a:1")  # no handler set
    await esc.on_callback("prop:x:1")
    await esc.on_callback("prop:a:zz")
    assert len(await esc.run_store.esc_open()) == 1


async def test_old_escalation_rows_migrate_to_kind_page(tmp_path):
    import aiosqlite

    path = tmp_path / "old.sqlite"
    async with aiosqlite.connect(path) as db:
        await db.execute(
            "CREATE TABLE escalations (id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_slug TEXT NOT NULL,"
            " run_id TEXT, text TEXT NOT NULL, created REAL NOT NULL, next_send REAL NOT NULL,"
            " interval_s REAL NOT NULL, cap_s REAL NOT NULL, sends INTEGER NOT NULL DEFAULT 0,"
            " acked_at REAL, acked_via TEXT, last_error TEXT)"
        )
        await db.execute(
            "INSERT INTO escalations (workflow_slug, text, created, next_send, interval_s, cap_s)"
            " VALUES ('flow', 'old', 1, 1, 300, 1800)"
        )
        await db.commit()
    store = RunStore(path)
    await store.open()
    try:
        row = await store.esc_get(1)
        assert row["kind"] == "page" and row["ref"] is None
    finally:
        await store.close()
    again = RunStore(path)
    await again.open()
    await again.close()


async def test_only_approve_and_reject_end_a_write_page(esc, tg, clock):
    page = await esc.open("flow", "plain")
    write = await esc.open("flow", "Write?", kind="write", ref=4)
    prop = await esc.open("flow", "Node?", kind="proposal", ref=5)
    assert await esc.ack_workflow("flow", "canvas") == 1
    assert (await esc.run_store.esc_get(page))["acked_at"] is not None
    assert await esc.on_callback(f"ack:{write}") == "Acknowledged"
    assert [r["id"] for r in await esc.run_store.esc_open()] == [prop, write]
    clock.t = 10_000
    await esc.tick()
    assert len(tg.sent) == 5  # both decision pages still page


def test_escalation_text_stays_below_the_telegram_limit():
    for kind in ("page", "write", "proposal"):
        text = escalation_text("flow", "x" * 10_000, "r1", 3, kind)
        assert len(text) < 4096
        assert text.startswith("[flow] xxx") and "…" in text
        assert text.endswith("until you tap Approve or Reject.") or text.endswith("until you acknowledge.")
        assert "Run r1." in text


def _taker(tg_calls, result=True):
    async def take(kind, ref, slug, text):
        tg_calls.append((kind, ref, slug, text))
        if isinstance(result, Exception):
            raise result
        return result
    return take


async def test_a_taken_page_is_held_and_not_sent(esc, tg, clock, run_store):
    calls = []
    esc.take = _taker(calls)
    id = await esc.open("flow", "go?", "r1", kind="write", ref=4)
    assert calls == [("write", 4, "flow", "go?")]
    assert tg.sent == []
    row = await run_store.esc_get(id)
    assert row["held"] == 1 and row["acked_at"] is None
    assert [r["id"] for r in await run_store.esc_held()] == [id]
    clock.t = 10_000
    await esc.tick()
    assert tg.sent == []


async def test_release_sends_now_with_the_note(esc, tg, clock, run_store):
    esc.take = _taker([])
    id = await esc.open("flow", "go?", None, kind="proposal", ref=4)
    clock.t = 50
    assert await esc.release("proposal", 4, "looks odd") == 1
    assert len(tg.sent) == 1 and tg.sent[0]["escalation_id"] == id
    assert "Reviewer: looks odd go?" in tg.sent[0]["text"]
    row = await run_store.esc_get(id)
    assert row["held"] == 0 and row["next_send"] == 350
    assert await esc.release("proposal", 4, "again") == 0  # no longer held
    assert len(tg.sent) == 1
    clock.t = 350
    await esc.tick()
    assert len(tg.sent) == 2


async def test_release_without_a_note_keeps_the_text(esc, tg):
    esc.take = _taker([])
    await esc.open("flow", "go?", None, kind="test", ref=2)
    assert await esc.release("test", 2) == 1
    assert tg.sent[0]["text"].startswith("[flow] go?\n")
    assert "Reviewer" not in tg.sent[0]["text"]


async def test_release_all(esc, tg):
    esc.take = _taker([])
    await esc.open("flow", "a", None, kind="write", ref=1)
    await esc.open("flow", "b", None, kind="proposal", ref=2)
    assert await esc.release_all() == 2
    assert len(tg.sent) == 2
    assert await esc.release_all() == 0


async def test_a_take_that_raises_pages_as_usual(esc, tg):
    esc.take = _taker([], RuntimeError("boom"))
    await esc.open("flow", "go?", None, kind="write", ref=1)
    assert len(tg.sent) == 1


async def test_a_take_that_declines_pages_as_usual(esc, tg):
    esc.take = _taker([], False)
    await esc.open("flow", "go?", None, kind="write", ref=1)
    assert len(tg.sent) == 1


async def test_take_is_not_asked_for_a_plain_page(esc, tg):
    calls = []
    esc.take = _taker(calls)
    await esc.open("flow", "x", "r1")
    await esc.open("flow", "y", None, kind="budget", ref=3)
    await esc.open("flow", "z", None, kind="write")  # no ref
    assert calls == []
    assert len(tg.sent) == 3


async def test_pairing_does_not_send_a_held_page(esc, tg, clock):
    esc.take = _taker([])
    await esc.open("flow", "go?", None, kind="write", ref=1)
    await esc.on_paired()
    assert tg.sent == []


async def test_close_ref_ends_a_held_page_silently(esc, tg, clock, run_store):
    esc.take = _taker([])
    id = await esc.open("flow", "go?", None, kind="write", ref=1)
    await esc.close_ref("write", 1, "owner")
    assert (await run_store.esc_get(id))["acked_at"] is not None
    assert await esc.release("write", 1, "late") == 0
    clock.t = 10_000
    await esc.tick()
    assert tg.sent == []


async def test_retext_reaches_a_held_page(esc, tg, run_store):
    esc.take = _taker([])
    id = await esc.open("flow", "go?", None, kind="write", ref=1)
    await esc.retext("write", 1, "new text")
    assert (await run_store.esc_get(id))["text"] == "new text"


async def test_release_all_during_a_slow_take_sends_exactly_once(esc, tg, run_store):
    gate = asyncio.Event()

    async def slow(kind, ref, slug, text):
        gate.set()
        await asyncio.sleep(0.05)
        return False

    esc.take = slow
    opener = asyncio.create_task(esc.open("flow", "go?", None, kind="write", ref=1))
    await gate.wait()
    assert await esc.release_all() == 1
    await opener
    assert len(tg.sent) == 1


async def test_a_take_that_hangs_pages_after_the_timeout(esc, tg, monkeypatch):
    import app.operator.escalation as mod
    monkeypatch.setattr(mod, "TAKE_TIMEOUT_S", 0.05)

    async def hang(kind, ref, slug, text):
        await asyncio.sleep(60)

    esc.take = hang
    await esc.open("flow", "go?", None, kind="write", ref=1)
    assert len(tg.sent) == 1


async def test_a_take_that_raises_sends_once(esc, tg, run_store):
    esc.take = _taker([], RuntimeError("boom"))
    id = await esc.open("flow", "go?", None, kind="proposal", ref=1)
    assert len(tg.sent) == 1
    assert (await run_store.esc_get(id))["held"] == 0


async def test_note_is_one_line_and_first(esc, tg):
    esc.take = _taker([])
    await esc.open("flow", "go?", None, kind="write", ref=1)
    await esc.release("write", 1, "line one\nline\ttwo‮")
    assert tg.sent[0]["text"].startswith("[flow] Reviewer: line one line two go?")


async def test_note_survives_a_page_at_the_limit(esc, tg):
    esc.take = _taker([])
    await esc.open("flow", "x" * 4000, None, kind="write", ref=1)
    await esc.release("write", 1, "check the diff")
    assert "Reviewer: check the diff" in tg.sent[0]["text"]
    assert len(tg.sent[0]["text"]) <= 4096


async def test_held_page_records_notified_only_on_release(esc, tg, events):
    esc.take = _taker([])
    await esc.open("flow", "go?", "r1", kind="write", ref=1)
    assert events == []
    await esc.release("write", 1)
    assert [e[1] for e in events] == ["notified"]


async def test_a_declined_take_records_notified(esc, tg, events):
    esc.take = _taker([], False)
    await esc.open("flow", "go?", "r1", kind="write", ref=1)
    assert [e[1] for e in events] == ["notified"]


async def test_a_cancelled_open_leaves_the_page_unheld_for_the_timer(esc, tg, run_store):
    started = asyncio.Event()

    async def block(kind, ref, slug, text):
        started.set()
        await asyncio.sleep(60)

    esc.take = block
    task = asyncio.create_task(esc.open("flow", "go?", None, kind="write", ref=1))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    row = (await run_store.esc_open_ref("write", 1))[0]
    assert row["held"] == 0 and row["acked_at"] is None
    assert tg.sent == []
    await esc.tick()
    assert len(tg.sent) == 1
