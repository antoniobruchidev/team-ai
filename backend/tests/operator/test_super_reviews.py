"""Dogs out: the switch, and which approval requests it takes from the owner."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.engine.events import RunEvent
from app.engine.graph import Node, Workflow
from app.operator.escalation import EscalationService
from app.store.runs import RunStore
from app.store.workflows import WorkflowStore
from app.superop import reviews as reviews_mod
from app.superop.reviews import REVIEW_WAIT_S, Reviews
from app.superop.service import SuperService
from app.tokens import TokenStore

NOTICE = ('Review request #{id}: a {kind} approval for workflow "{slug}" is waiting.\n'
          "Call review_request({id}). You cannot approve or reject it yourself.")


class Clock:
    def __init__(self):
        self.t = time.time()

    def __call__(self):
        return self.t


class FakeTg:
    def __init__(self):
        self.sent = []

    async def send(self, text, *, slug=None, escalation_id=None, run_id=None, buttons=None):
        self.sent.append({"text": text, "slug": slug, "escalation_id": escalation_id})
        return len(self.sent)

    def pages(self):
        return [m for m in self.sent if m["escalation_id"] is not None]

    def lines(self):
        return [m["text"] for m in self.sent if m["escalation_id"] is None]


class FakeSuper:
    def __init__(self, running=True):
        self.running = running
        self.notices = []

    def is_running(self):
        return self.running

    async def notify(self, kind, text, slug=""):
        self.notices.append((kind, text, slug))
        return {"id": len(self.notices)}


class PaidType:
    spends_money = True
    services: list = []


class FreeType:
    spends_money = False
    services: list = []


class FakeRegistry:
    def get(self, name):
        return {"paid": PaidType, "free": FreeType}[name]


class FakeManager:
    def __init__(self):
        self.lives = {}
        self.catalog = SimpleNamespace(find=lambda provider, model: None)
        self.services = None

    def live_run(self, run_id):
        return self.lives.get(run_id)


async def noop_event(run_id, type_, payload):
    pass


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
def clock():
    return Clock()


@pytest.fixture
def esc(store, tg, tmp_path, clock):
    return EscalationService(store, tg, WorkflowStore(tmp_path / "wf"), noop_event, clock=clock)


@pytest.fixture
def sup():
    return FakeSuper()


@pytest.fixture
def manager():
    return FakeManager()


@pytest.fixture
def settings(tmp_path):
    return Settings(workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data", env_file=tmp_path / ".env",
                    tokens_dir=tmp_path / "tokens", claude_sessions_dir=tmp_path / "sessions",
                    super_claude=tmp_path / "bin" / "claude")


def make_reviews(store, superop, esc, manager, settings, clock):
    proposals = SimpleNamespace(extra_kinds={"deploy": object(), "update": object()})
    r = Reviews(store, superop, esc, proposals, manager, SimpleNamespace(), SimpleNamespace(), settings, clock=clock)
    esc.take = r.take
    return r


@pytest.fixture
def reviews(store, sup, esc, manager, settings, clock):
    return make_reviews(store, sup, esc, manager, settings, clock)


async def proposal(store, esc, slug="flow", kind="node"):
    pid = await store.proposal_add(slug, kind, {}, None)
    page = await esc.open(slug, f"proposal {pid}", kind="proposal", ref=pid)
    return pid, page


async def write(store, esc, manager, *, node_type="free", price=None, cost=0.0, slug="flow", budget=None):
    if budget is not None:
        await store.set_limits(slug, budget, None, "test")
    wf = Workflow(name=slug, slug=slug, nodes=[Node(id="n1", type=node_type)], edges=[])
    run = await store.create_run(wf)
    manager.lives[run.id] = SimpleNamespace(run_id=run.id, slug=slug, cost=cost, workflow=wf,
                                            registry=FakeRegistry())
    aid = await store.write_approval_add(run.id, slug, "n1", None, {})
    payload = {"approval_id": aid, "inputs": {}, "config": {}}
    if price is not None:
        payload["quote"] = {"cost_usd": price, "lines": []}
    await store.append(RunEvent(seq=0, run_id=run.id, ts=1.0, type="write_approval_requested", node_id="n1",
                                payload=payload))
    page = await esc.open(slug, "write?", run.id, kind="write", ref=aid)
    return aid, page


async def held(store, page):
    return (await store.esc_get(page))["held"] == 1


# -- the switch ------------------------------------------------------------


async def test_off_by_default_and_takes_nothing(reviews, store, esc, tg, sup):
    assert reviews.on is False
    pid, page = await proposal(store, esc)
    assert not await held(store, page) and len(tg.pages()) == 1
    assert await store.review_for("proposal", pid) is None
    assert sup.notices == []


async def test_cannot_turn_on_without_the_super_operator(reviews, sup, tg):
    sup.running = False
    assert reviews.can_turn_on() == "Start the super-operator first."
    with pytest.raises(ValueError, match="^Start the super-operator first.$"):
        await reviews.turn_on()
    assert reviews.on is False and tg.sent == []


async def test_cannot_turn_on_without_claude(store, sup, esc, manager, tmp_path, clock, monkeypatch, tg):
    s = Settings(workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data", env_file=tmp_path / ".env",
                 tokens_dir=tmp_path / "tokens", super_claude=None)
    monkeypatch.setattr(reviews_mod.shutil, "which", lambda name: None)
    r = make_reviews(store, sup, esc, manager, s, clock)
    reason = "The claude command was not found: the reviewer cannot run."
    assert r.can_turn_on() == reason
    with pytest.raises(ValueError, match=reason):
        await r.turn_on()
    assert r.on is False and tg.sent == []


async def test_turning_on_says_so_once(reviews, tg):
    assert reviews.can_turn_on() is None
    await reviews.turn_on()
    await reviews.turn_on()
    assert reviews.on is True
    assert tg.lines() == ["[TeamAI] Dogs out: approvals in edit workflows go to the reviewer."]


# -- what it takes -----------------------------------------------------------


async def test_on_takes_an_edit_workflow_proposal(reviews, store, esc, tg, sup):
    await reviews.turn_on()
    pid, page = await proposal(store, esc)
    assert await held(store, page) and tg.pages() == []
    review = await store.review_for("proposal", pid)
    assert review["state"] == "waiting" and review["slug"] == "flow"
    assert sup.notices == [("review", NOTICE.format(id=review["id"], kind="proposal", slug="flow"), "flow")]


async def test_a_second_page_for_the_same_proposal_reuses_the_review(reviews, store, esc, tg, sup):
    await reviews.turn_on()
    pid, page = await proposal(store, esc)
    first = await store.review_for("proposal", pid)
    await esc.close_ref("proposal", pid, "superseded")
    again = await esc.open("flow", "new numbers", kind="proposal", ref=pid)
    assert again != page and await held(store, again)
    assert (await store.review_for("proposal", pid))["id"] == first["id"]
    assert len(await store.reviews_open()) == 1
    assert len(sup.notices) == 1 and tg.pages() == []


async def test_a_monitor_workflow_is_never_taken(reviews, store, esc, tg, sup):
    await store.set_operator_mode("flow", "monitor", "test")
    await reviews.turn_on()
    pid, page = await proposal(store, esc)
    assert not await held(store, page) and len(tg.pages()) == 1
    assert await store.review_for("proposal", pid) is None and sup.notices == []


@pytest.mark.parametrize("kind", ["limits", "deploy", "update"])
async def test_limits_and_deploy_kinds_are_never_taken(reviews, store, esc, tg, sup, kind):
    await reviews.turn_on()
    pid, page = await proposal(store, esc, kind=kind)
    assert not await held(store, page) and len(tg.pages()) == 1
    assert await store.review_for("proposal", pid) is None and sup.notices == []


async def test_a_free_write_is_taken(reviews, store, esc, manager, tg, sup):
    await reviews.turn_on()
    aid, page = await write(store, esc, manager, node_type="free")
    assert await held(store, page) and tg.pages() == []
    review = await store.review_for("write", aid)
    assert review["state"] == "waiting"
    assert sup.notices[0][1] == NOTICE.format(id=review["id"], kind="write", slug="flow")


async def test_a_paid_write_within_budget_is_taken(reviews, store, esc, manager, tg):
    await reviews.turn_on()
    aid, page = await write(store, esc, manager, node_type="paid", price=2.0, cost=3.0, budget=5.0)
    assert await held(store, page) and tg.pages() == []
    assert (await store.review_for("write", aid))["state"] == "waiting"


async def test_a_paid_write_over_budget_is_not(reviews, store, esc, manager, tg):
    await reviews.turn_on()
    aid, page = await write(store, esc, manager, node_type="paid", price=2.01, cost=3.0, budget=5.0)
    assert not await held(store, page) and len(tg.pages()) == 1
    assert await store.review_for("write", aid) is None


async def test_a_paid_write_with_no_budget_is_not(reviews, store, esc, manager, tg):
    await reviews.turn_on()
    aid, page = await write(store, esc, manager, node_type="paid", price=0.5)
    assert not await held(store, page) and len(tg.pages()) == 1
    assert await store.review_for("write", aid) is None


async def test_a_paid_write_with_no_price_is_not(reviews, store, esc, manager, tg):
    await reviews.turn_on()
    aid, page = await write(store, esc, manager, node_type="paid", budget=5.0)
    assert not await held(store, page) and len(tg.pages()) == 1
    assert await store.review_for("write", aid) is None


async def test_a_test_approval_is_taken(reviews, store, esc, tg, sup):
    await reviews.turn_on()
    page = await esc.open("flow", "test?", kind="test", ref=7)
    assert await held(store, page) and tg.pages() == []
    review = await store.review_for("test", 7)
    assert review["state"] == "waiting"
    assert sup.notices[0][1] == NOTICE.format(id=review["id"], kind="test", slug="flow")


async def test_a_lookup_that_raises_is_not_taken_and_the_page_is_sent(reviews, store, esc, tg, sup, monkeypatch):
    await reviews.turn_on()

    async def broken(slug):
        raise RuntimeError("store down")

    monkeypatch.setattr(store, "get_workflow_settings", broken)
    page = await esc.open("flow", "test?", kind="test", ref=7)
    assert not await held(store, page) and len(tg.pages()) == 1
    assert await store.review_for("test", 7) is None and sup.notices == []


async def test_a_take_cancelled_after_storing_its_review_leaves_none_waiting(reviews, store, esc, tg, sup,
                                                                             monkeypatch):
    await reviews.turn_on()
    stored = asyncio.Event()

    async def slow_notify(kind, text, slug=""):
        stored.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(sup, "notify", slow_notify)
    monkeypatch.setattr("app.operator.escalation.TAKE_TIMEOUT_S", 0.2)
    page = await esc.open("flow", "test?", kind="test", ref=7)
    assert stored.is_set()
    review = await store.review_for("test", 7)
    assert review is not None and review["state"] != "waiting"
    assert await store.reviews_open() == []
    assert not await held(store, page)
    await esc.tick()
    assert len(tg.pages()) == 1


# -- giving it back ----------------------------------------------------------


async def test_turning_off_returns_every_undecided_review(reviews, store, esc, tg):
    await reviews.turn_on()
    p1, page1 = await proposal(store, esc)
    page2 = await esc.open("flow", "test?", kind="test", ref=7)
    assert await reviews.turn_off("dogs are back in") == 2
    assert reviews.on is False
    for kind, ref in (("proposal", p1), ("test", 7)):
        r = await store.review_for(kind, ref)
        assert r["state"] == "returned" and r["note"] == "dogs are back in"
    pages = tg.pages()
    assert sorted(p["escalation_id"] for p in pages) == sorted([page1, page2])
    assert all("Reviewer: dogs are back in" in p["text"] for p in pages)
    assert tg.lines() == ["[TeamAI] Dogs out: approvals in edit workflows go to the reviewer.",
                          "[TeamAI] Dogs are back in (dogs are back in). 2 requests returned to you."]
    assert await reviews.turn_off("dogs are back in") == 0
    assert len(tg.lines()) == 2


async def test_the_super_operator_stopping_turns_it_off(reviews, store, esc, tg, sup):
    await reviews.turn_on()
    page = await esc.open("flow", "test?", kind="test", ref=7)
    sup.running = False
    assert reviews.on is False
    later = await esc.open("flow", "test?", kind="test", ref=8)
    assert not await held(store, later)  # off everywhere at once
    await reviews.tick()
    r = await store.review_for("test", 7)
    assert r["state"] == "returned" and r["note"] == "the super-operator stopped"
    assert not await held(store, page)
    assert tg.lines()[-1] == "[TeamAI] Dogs are back in (the super-operator stopped). 1 requests returned to you."


async def test_an_overdue_review_returns_to_the_owner(reviews, store, esc, tg, clock):
    await reviews.turn_on()
    page = await esc.open("flow", "test?", kind="test", ref=7)
    clock.t += REVIEW_WAIT_S - 5
    await reviews.tick()
    assert await held(store, page)
    clock.t += 6
    await reviews.tick()
    r = await store.review_for("test", 7)
    assert r["state"] == "returned" and r["note"] == "nobody reviewed it within 10 minutes"
    assert not await held(store, page)
    assert "Reviewer: nobody reviewed it within 10 minutes" in tg.pages()[0]["text"]
    assert reviews.on is True


async def test_startup_releases_what_a_restart_left_held(store, esc, tg, sup, manager, settings, clock):
    pid = await store.proposal_add("flow", "node", {}, None)
    page = await store.esc_add("flow", None, "left held", 300, 1800, clock(), "proposal", pid, True)
    r = await store.review_add("proposal", pid, "flow")
    await store.review_set(r["id"], state="reviewing")
    stray = await store.esc_add("flow", None, "no review", 300, 1800, clock(), "test", 9, True)
    reviews = make_reviews(store, sup, esc, manager, settings, clock)
    await reviews.startup()
    r = await store.review_get(r["id"])
    assert r["state"] == "returned" and r["note"] == "TeamAI restarted"
    assert not await held(store, page) and not await held(store, stray)
    sent = {p["escalation_id"]: p["text"] for p in tg.pages()}
    assert set(sent) == {page, stray}
    assert "Reviewer: TeamAI restarted left held" in sent[page]
    assert reviews.on is False


# -- the super-operator's own session ending ----------------------------------


class FakeProc:
    pid = 4242

    def __init__(self):
        self._alive = True
        self._chunks: asyncio.Queue = asyncio.Queue()

    def alive(self):
        return self._alive

    async def read(self):
        return await self._chunks.get()

    def write(self, data):
        pass

    def die(self):
        self._alive = False
        self._chunks.put_nowait(b"")

    async def terminate(self, grace_s=5.0, kill=None):
        self.die()


class FakeLauncher:
    def __init__(self):
        self.procs = []

    def spawn(self, spec):
        p = FakeProc()
        self.procs.append(p)
        return p


@pytest.fixture
def real_super(settings, store, tmp_path):
    settings.super_claude.parent.mkdir(parents=True, exist_ok=True)
    return SuperService(settings, TokenStore(settings.tokens_dir), store, FakeLauncher(), None, None,
                        WorkflowStore(tmp_path / "wf"))


async def _until(pred, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not met in time")


async def test_on_stopped_is_awaited_once_when_the_owner_stops_it(real_super):
    calls = []

    async def stopped():
        calls.append(1)

    real_super.on_stopped = stopped
    await real_super.start()
    await real_super.stop()
    assert calls == [1]
    await real_super.stop()
    assert calls == [1]


async def test_on_stopped_is_awaited_when_the_process_dies_by_itself(real_super):
    calls = []

    async def stopped():
        calls.append(1)

    real_super.on_stopped = stopped
    await real_super.start()
    real_super.launcher.procs[0].die()
    await _until(lambda: calls == [1])
    await real_super.shutdown()
    assert calls == [1]


async def test_a_failing_on_stopped_does_not_break_the_stop(real_super):
    async def boom():
        raise RuntimeError("boom")

    real_super.on_stopped = boom
    await real_super.start()
    await real_super.stop()
    assert not real_super.is_running()


async def test_on_is_false_again_after_the_super_operator_restarts(real_super, store, esc, manager, settings,
                                                                   clock, tg):
    reviews = make_reviews(store, real_super, esc, manager, settings, clock)
    real_super.on_stopped = lambda: reviews.turn_off("the super-operator stopped")
    await real_super.start()
    await reviews.turn_on()
    assert reviews.on is True
    await real_super.stop()
    assert reviews.on is False
    await real_super.start()
    assert reviews.on is False
    assert tg.lines()[-1] == "[TeamAI] Dogs are back in (the super-operator stopped). 0 requests returned to you."
    await real_super.stop()
