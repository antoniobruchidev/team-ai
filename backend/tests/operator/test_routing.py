import json

import pytest

from app.operator.escalation import EscalationService
from app.operator.routing import NO_ROUTE, Router
from app.operator.telegram import NotPaired, TelegramError
from app.operator.wake import WakeService
from app.store.bus import Bus
from app.store.runs import RunStore
from app.store.workflows import WorkflowStore


class FakeTg:
    def __init__(self):
        self.sent = []
        self.fail: Exception | None = None

    async def send(self, text, *, slug=None, escalation_id=None, run_id=None, buttons=None):
        if self.fail is not None:
            raise self.fail
        self.sent.append(text)
        return len(self.sent)


@pytest.fixture
async def store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


@pytest.fixture
def tg():
    return FakeTg()


@pytest.fixture
def wf_store(tmp_path):
    s = WorkflowStore(tmp_path / "wf")
    s.create("Flow")
    s.create("Other")
    return s


@pytest.fixture
def wake(store):
    return WakeService(store, Bus())


@pytest.fixture
def esc(store, tg, wf_store):
    async def record(run_id, type_, payload):
        pass

    return EscalationService(store, tg, wf_store, record)


@pytest.fixture
def router(store, tg, esc, wake, wf_store):
    return Router(store, tg, esc, wake, wf_store)


async def inbound(store, text="ok", reply_to_tg=None):
    id = await store.tg_add("in", text, chat_id=7, reply_to_tg=reply_to_tg)
    return await store.tg_get(id)


async def open_esc(store, slug, run_id=None):
    return await store.esc_add(slug, run_id, "boom", 300, 1800, 0.0)


async def test_a_reply_routes_to_the_replied_messages_workflow_and_acks(router, store, tg, esc):
    older = await open_esc(store, "flow", "r1")
    await open_esc(store, "other", "r2")  # the newest open one, but not what the reply names
    await store.tg_add("out", "[flow] boom", tg_message_id=555, slug="flow", escalation_id=older, run_id="r1")
    row = await inbound(store, "on it", reply_to_tg=555)
    assert await router.route(row) == "flow"
    routed = await store.tg_get(row["id"])
    assert (routed["workflow_slug"], routed["escalation_id"], routed["run_id"]) == ("flow", older, "r1")
    assert (await store.esc_get(older))["acked_via"] == "telegram"
    assert [e["workflow_slug"] for e in await store.esc_open()] == ["other"]
    [w] = await store.wakes_open("flow")
    assert w["run_id"] == "r1"
    assert json.loads(w["value_json"]) == {"message_id": row["id"], "text": "on it", "escalation_id": older}


async def test_a_reply_to_a_message_without_an_escalation_routes_by_slug_only(router, store):
    await store.tg_add("out", "hello", tg_message_id=9, slug="flow")
    row = await inbound(store, "hi", reply_to_tg=9)
    assert await router.route(row) == "flow"
    [w] = await store.wakes_open("flow")
    assert w["run_id"] == "" and json.loads(w["value_json"])["escalation_id"] is None


async def test_a_reply_to_a_run_message_without_an_escalation_keeps_its_run(router, store):
    await store.tg_add("out", "[flow] run finished", tg_message_id=11, slug="flow", run_id="r9")
    row = await inbound(store, "start another", reply_to_tg=11)
    assert await router.route(row) == "flow"
    routed = await store.tg_get(row["id"])
    assert (routed["workflow_slug"], routed["escalation_id"], routed["run_id"]) == ("flow", None, "r9")
    [w] = await store.wakes_open("flow")
    assert w["run_id"] == "r9"


async def test_a_bare_message_goes_to_the_newest_open_escalation(router, store, esc):
    await open_esc(store, "other", "r2")
    newest = await open_esc(store, "flow", "r1")
    row = await inbound(store)
    assert await router.route(row) == "flow"
    assert (await store.esc_get(newest))["acked_via"] == "telegram"
    assert [e["workflow_slug"] for e in await store.esc_open()] == ["other"]


async def test_without_escalations_it_goes_to_the_last_selected_workflow(router, store):
    await store.tg_state_set("last_selected", "other")
    row = await inbound(store)
    assert await router.route(row) == "other"
    assert (await store.tg_get(row["id"]))["workflow_slug"] == "other"
    [w] = await store.wakes_open("other")
    assert w["run_id"] == ""


async def test_a_last_selected_workflow_that_is_gone_does_not_route(router, store, tg):
    await store.tg_state_set("last_selected", "deleted")
    assert await router.route(await inbound(store)) is None
    assert tg.sent == [NO_ROUTE]


async def test_an_unroutable_message_gets_the_no_route_reply_and_no_wake(router, store, tg):
    assert await router.route(await inbound(store)) is None
    assert tg.sent == ["No workflow to route this to: reply to one of my messages, or open a workflow on the phone first."]
    assert await store.wake_slugs_open() == []


async def test_a_routed_message_wakes_the_operator_with_its_id(router, store, tg, wake):
    await store.tg_state_set("last_selected", "flow")
    row = await inbound(store, "hello")
    slug = await router.route(row)
    assert slug == "flow" and tg.sent[-1].endswith("Routed to flow.")
    [w] = await wake.run_store.wakes_open("flow")
    assert w["port"] == "telegram" and json.loads(w["value_json"])["message_id"] == row["id"]


@pytest.mark.parametrize("error", [NotPaired("no"), TelegramError("down")])
async def test_a_failing_reply_still_routes_acks_and_wakes(router, store, tg, error):
    esc_id = await open_esc(store, "flow", "r1")
    tg.fail = error
    assert await router.route(await inbound(store)) == "flow"
    assert (await store.esc_get(esc_id))["acked_via"] == "telegram"
    assert len(await store.wakes_open("flow")) == 1


async def test_a_failing_no_route_reply_is_swallowed(router, store, tg):
    tg.fail = TelegramError("down")
    assert await router.route(await inbound(store)) is None


async def test_owner_messages_never_ack_a_write_page(router, store, esc, wake):
    write = await store.esc_add("flow", "r1", "Write?", 300, 1800, 0.0, "write", 4)
    await store.tg_add("out", "[flow] Write?", tg_message_id=777, slug="flow", escalation_id=write, run_id="r1")
    # a plain message: no page of kind 'page' is open, so it does not route by the write page
    assert await router.route(await inbound(store, "hello")) is None
    # a reply to the write page routes to its workflow and run, as an ordinary message
    row = await inbound(store, "why?", reply_to_tg=777)
    assert await router.route(row) == "flow"
    routed = await store.tg_get(row["id"])
    assert (routed["workflow_slug"], routed["escalation_id"], routed["run_id"]) == ("flow", None, "r1")
    [w] = await store.wakes_open("flow")
    assert json.loads(w["value_json"])["escalation_id"] is None
    assert (await store.esc_get(write))["acked_at"] is None
    assert [r["id"] for r in await store.esc_due(10_000)] == [write]  # still paging


async def test_text_to_a_decision_page_says_text_does_not_decide(router, store, tg):
    from app.operator.routing import TEXT_DOES_NOT_DECIDE

    write = await store.esc_add("flow", "r1", "Write?", 300, 1800, 0.0, "write", 4)
    await store.tg_add("out", "[flow] Write?", tg_message_id=777, slug="flow", escalation_id=write, run_id="r1")
    assert await router.route(await inbound(store, "yes", reply_to_tg=777)) == "flow"
    assert tg.sent[-1] == f"Routed to flow. {TEXT_DOES_NOT_DECIDE}"
    # a plain message while only decision pages are open
    assert await router.route(await inbound(store, "yes")) is None
    assert tg.sent[-1] == f"{NO_ROUTE} {TEXT_DOES_NOT_DECIDE}"
    assert TEXT_DOES_NOT_DECIDE == "Approve or reject with the buttons; text does not decide."


async def test_a_plain_page_reply_gets_no_decision_hint(router, store, tg):
    await store.esc_add("flow", "r1", "Write?", 300, 1800, 0.0, "proposal", 4)
    await open_esc(store, "flow", "r2")
    assert await router.route(await inbound(store, "on it")) == "flow"
    assert tg.sent[-1] == "Routed to flow."
