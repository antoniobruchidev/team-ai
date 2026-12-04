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
from app.superop.reviews import REVIEW_WAIT_S, REVIEWING_MAX_S, Reviews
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
        return {"paid": PaidType, "free": FreeType}[name]  # KeyError for any other type


class FakeCatalog:
    def __init__(self, local=()):
        self.local = set(local)

    def find_local(self, sid):
        return object() if sid in self.local else None


class FakeTester:
    """What a stored test asks of the owner, as Tester._asked answers it."""

    def __init__(self):
        self.need = None
        self.services = FakeCatalog({"ollama"})

    def _asked(self, slug, request):
        return None, self.need, "text"


TEST_BODY = {"target": {"library": {"name": "x", "version": 1}}, "expected": {"out": {"present": True}}}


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
def wfs(tmp_path):
    w = WorkflowStore(tmp_path / "wf")
    for slug in ("flow", "other"):
        w.save(Workflow(name=slug, slug=slug, nodes=[], edges=[]))
    return w


@pytest.fixture
def esc(store, tg, wfs, clock):
    return EscalationService(store, tg, wfs, noop_event, clock=clock)


@pytest.fixture
def tester():
    return FakeTester()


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


def make_reviews(store, superop, esc, manager, settings, clock, tester=None):
    proposals = SimpleNamespace(extra_kinds={"deploy": object(), "update": object()})
    r = Reviews(store, superop, esc, proposals, manager, tester or FakeTester(), esc.workflow_store, settings,
                clock=clock)
    esc.take = r.take
    return r


@pytest.fixture
async def reviews(store, sup, esc, manager, settings, clock, tester):
    r = make_reviews(store, sup, esc, manager, settings, clock, tester)
    yield r
    await r.close()


async def a_test(store, esc, slug="flow"):
    tid = await store.test_add(slug, TEST_BODY, None, "waiting")
    page = await esc.open(slug, "test?", kind="test", ref=tid)
    return tid, page




async def proposal(store, esc, slug="flow", kind="node", page_slug=None):
    pid = await store.proposal_add(slug, kind, {}, None)
    page = await esc.open(page_slug or slug, f"proposal {pid}", kind="proposal", ref=pid)
    return pid, page


async def a_run(store, manager, *, nodes=(("n1", "free"),), cost=0.0, slug="flow", budget=None):
    if budget is not None:
        await store.set_limits(slug, budget, None, "test")
    wf = Workflow(name=slug, slug=slug, nodes=[Node(id=i, type=t) for i, t in nodes], edges=[])
    run = await store.create_run(wf)
    live = SimpleNamespace(run_id=run.id, slug=slug, cost=cost, workflow=wf, registry=FakeRegistry())
    manager.lives[run.id] = live
    return live


async def ask_write(store, esc, live, node_id="n1", price=None, iteration=None):
    aid = await store.write_approval_add(live.run_id, live.slug, node_id, iteration, {})
    payload = {"approval_id": aid, "inputs": {}, "config": {}}
    if price is not None:
        payload["quote"] = {"cost_usd": price, "lines": []}
    await store.append(RunEvent(seq=0, run_id=live.run_id, ts=1.0, type="write_approval_requested",
                                node_id=node_id, iteration=iteration, payload=payload))
    page = await esc.open(live.slug, "write?", live.run_id, kind="write", ref=aid)
    return aid, page


async def write(store, esc, manager, *, node_type="free", price=None, cost=0.0, slug="flow", budget=None):
    live = await a_run(store, manager, nodes=(("n1", node_type),), cost=cost, slug=slug, budget=budget)
    return await ask_write(store, esc, live, price=price)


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
    await reviews.settle()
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
    await reviews.settle()
    assert reviews.on is True
    assert tg.lines() == ["[TeamAI] Dogs out: approvals in edit workflows go to the reviewer."]


# -- what it takes -----------------------------------------------------------


async def test_on_takes_an_edit_workflow_proposal(reviews, store, esc, tg, sup, clock):
    await reviews.turn_on()
    pid, page = await proposal(store, esc)
    assert await held(store, page) and tg.pages() == []
    review = await store.review_for("proposal", pid)
    assert review["state"] == "waiting" and review["slug"] == "flow"
    assert review["created"] == clock.t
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
    notice = NOTICE.format(id=first["id"], kind="proposal", slug="flow")
    assert [n[1] for n in sup.notices] == [notice, notice]  # still waiting: told again
    assert tg.pages() == []


async def test_a_page_reopened_under_review_sends_no_second_notice(reviews, store, esc, sup):
    await reviews.turn_on()
    pid, _ = await proposal(store, esc)
    await store.review_set((await store.review_for("proposal", pid))["id"], state="reviewing")
    await esc.close_ref("proposal", pid, "superseded")
    await esc.open("flow", "new numbers", kind="proposal", ref=pid)
    assert len(sup.notices) == 1 and len(await store.reviews_open()) == 1


async def test_a_proposal_whose_slug_differs_from_its_page_is_not_taken(reviews, store, esc, tg):
    await reviews.turn_on()
    pid, page = await proposal(store, esc, slug="other", page_slug="flow")
    assert not await held(store, page) and await store.review_for("proposal", pid) is None


async def test_a_workflow_that_does_not_exist_is_not_taken(reviews, store, esc, tg):
    await reviews.turn_on()
    pid, page = await proposal(store, esc, slug="gone")
    assert not await held(store, page) and len(tg.pages()) == 1
    assert await store.review_for("proposal", pid) is None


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


async def test_a_write_of_an_unknown_node_type_is_not_taken(reviews, store, esc, manager, tg):
    await reviews.turn_on()
    aid, page = await write(store, esc, manager, node_type="mystery")
    assert not await held(store, page) and await store.review_for("write", aid) is None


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


async def test_a_paid_write_with_no_price_within_the_budget_is_taken(reviews, store, esc, manager, tg):
    await reviews.turn_on()
    aid, page = await write(store, esc, manager, node_type="paid", cost=4.99, budget=5.0)
    assert await held(store, page) and tg.pages() == []
    assert (await store.review_for("write", aid))["state"] == "waiting"


async def test_a_paid_write_with_no_price_and_no_budget_is_not(reviews, store, esc, manager, tg):
    await reviews.turn_on()
    aid, page = await write(store, esc, manager, node_type="paid")
    assert not await held(store, page) and len(tg.pages()) == 1
    assert await store.review_for("write", aid) is None


@pytest.mark.parametrize("cost", [5.0, 6.0])
async def test_a_paid_write_with_no_price_at_or_over_the_budget_is_not(reviews, store, esc, manager, tg, cost):
    await reviews.turn_on()
    aid, page = await write(store, esc, manager, node_type="paid", cost=cost, budget=5.0)
    assert not await held(store, page) and len(tg.pages()) == 1
    assert await store.review_for("write", aid) is None


async def test_an_unpriced_write_counts_reserved_prices_of_the_others(reviews, store, esc, manager):
    await reviews.turn_on()
    live = await a_run(store, manager, nodes=(("a", "paid"), ("b", "paid")), cost=1.0, budget=10.0)
    _, p1 = await ask_write(store, esc, live, "a", price=9.0)
    _, p2 = await ask_write(store, esc, live, "b")  # 1 + 9 + 0 is not strictly below 10
    assert await held(store, p1) and not await held(store, p2)


async def test_parallel_paid_writes_share_one_budget(reviews, store, esc, manager):
    await reviews.turn_on()
    live = await a_run(store, manager, nodes=(("a", "paid"), ("b", "paid"), ("c", "paid")), budget=10.0)
    first, p1 = await ask_write(store, esc, live, "a", price=6.0)
    second, p2 = await ask_write(store, esc, live, "b", price=6.0)
    assert await held(store, p1) and not await held(store, p2)
    assert await store.review_for("write", second) is None
    # a's node runs and its cost is reported: it no longer counts as still to come
    live.cost = 6.0
    await store.append(RunEvent(seq=0, run_id=live.run_id, ts=2.0, type="node_finished", node_id="a", payload={}))
    third, p3 = await ask_write(store, esc, live, "c", price=3.0)
    assert not await held(store, p3)  # b, paged to the owner and still pending, is reserved: 6 + 3 + 6 > 10
    await store.write_approval_decide(second, False, None, "telegram")  # the owner rejects b
    await store.write_approval_decide(third, False, None, "telegram")  # and that first c
    third, p3 = await ask_write(store, esc, live, "c", price=3.0)
    assert await held(store, p3)  # 6 + 3 <= 10
    assert (await store.review_for("write", third))["state"] == "waiting"


async def test_a_paid_write_the_owner_approved_is_still_reserved(reviews, store, esc, manager):
    await reviews.turn_on()
    live = await a_run(store, manager, nodes=(("a", "paid"), ("b", "paid")), budget=10.0)
    first, p1 = await ask_write(store, esc, live, "a", price=6.0)
    assert await held(store, p1)
    await reviews.turn_off("dogs are back in")  # returned to the owner, who approves it
    await store.write_approval_decide(first, True, None, "telegram")
    await reviews.turn_on()
    second, p2 = await ask_write(store, esc, live, "b", price=6.0)  # node a still running
    assert not await held(store, p2) and await store.review_for("write", second) is None


async def test_a_write_never_reviewed_is_reserved_too(reviews, store, esc, manager):
    live = await a_run(store, manager, nodes=(("a", "paid"), ("b", "paid")), budget=10.0)
    await ask_write(store, esc, live, "a", price=6.0)  # off: paged to the owner, still pending
    await reviews.turn_on()
    _, p2 = await ask_write(store, esc, live, "b", price=6.0)
    assert not await held(store, p2)


@pytest.mark.parametrize("decide", ["rejected", "cancelled"])
async def test_a_rejected_or_cancelled_write_is_not_reserved(reviews, store, esc, manager, decide):
    await reviews.turn_on()
    live = await a_run(store, manager, nodes=(("a", "paid"), ("b", "paid")), budget=10.0)
    first, _ = await ask_write(store, esc, live, "a", price=6.0)
    if decide == "rejected":
        await store.write_approval_decide(first, False, None, "telegram")
    else:
        await store.write_approval_cancel(first, "interrupted")
    _, p2 = await ask_write(store, esc, live, "b", price=6.0)
    assert await held(store, p2)


async def test_a_tool_call_answered_ends_its_write(reviews, store, esc, manager):
    await reviews.turn_on()
    live = await a_run(store, manager, nodes=(("llm", "free"), ("t", "paid"), ("b", "paid")), budget=10.0)
    _, p1 = await ask_write(store, esc, live, "t", price=6.0)
    assert await held(store, p1)
    live.cost = 6.0
    await store.append(RunEvent(seq=0, run_id=live.run_id, ts=2.0, type="tool_result", node_id="llm",
                                payload={"tool": "t", "node_id": "t", "iteration": None, "outputs": {}}))
    _, p2 = await ask_write(store, esc, live, "b", price=3.0)
    assert await held(store, p2)


async def test_an_earlier_iteration_that_finished_is_not_reserved(reviews, store, esc, manager):
    await reviews.turn_on()
    live = await a_run(store, manager, nodes=(("a", "paid"),), budget=10.0)
    _, p0 = await ask_write(store, esc, live, "a", price=6.0, iteration=0)
    assert await held(store, p0)
    live.cost = 6.0
    await store.append(RunEvent(seq=0, run_id=live.run_id, ts=2.0, type="node_finished", node_id="a",
                                iteration=0, payload={}))
    _, p1 = await ask_write(store, esc, live, "a", price=3.0, iteration=1)
    assert await held(store, p1)


async def test_the_price_is_read_without_loading_every_event(reviews, store, esc, manager, monkeypatch):
    await reviews.turn_on()

    async def everything(*a, **kw):
        raise AssertionError("every event of the run was loaded")

    monkeypatch.setattr(store, "events", everything)
    aid, page = await write(store, esc, manager, node_type="paid", price=2.0, budget=5.0)
    assert await held(store, page)


async def test_write_request_event_finds_the_one_for_the_approval(store):
    run = await store.create_run(Workflow(name="flow", slug="flow", nodes=[], edges=[]))
    for aid in (1, 2):
        await store.append(RunEvent(seq=0, run_id=run.id, ts=1.0, type="write_approval_requested", node_id="n",
                                    payload={"approval_id": aid, "quote": {"cost_usd": aid}}))
    await store.append(RunEvent(seq=0, run_id=run.id, ts=1.0, type="node_finished", node_id="n",
                                payload={"approval_id": 2}))
    assert (await store.write_request_event(run.id, 2)).payload["quote"]["cost_usd"] == 2
    assert await store.write_request_event(run.id, 3) is None


async def test_a_test_approval_is_taken(reviews, store, esc, tg, sup, tester):
    tester.need = {"keys": [], "services": ["ollama"], "lan": True, "host_ports": [8080],
                   "storage": [{"port": "in"}]}
    await reviews.turn_on()
    tid, page = await a_test(store, esc)
    assert await held(store, page) and tg.pages() == []
    review = await store.review_for("test", tid)
    assert review["state"] == "waiting"
    assert sup.notices[0][1] == NOTICE.format(id=review["id"], kind="test", slug="flow")


@pytest.mark.parametrize("need", [
    {"keys": ["OPENAI_API_KEY"], "services": []},
    {"keys": [], "services": ["replicate"]},
    {"keys": [], "services": [], "new": {"x": {}}},
    {"nodes": {"inner": {"keys": ["K"], "services": []}}, "storage": []},
])
async def test_a_test_that_hands_out_real_keys_or_paid_services_is_not_taken(reviews, store, esc, tg, tester,
                                                                              need):
    tester.need = need
    await reviews.turn_on()
    tid, page = await a_test(store, esc)
    assert not await held(store, page) and await store.review_for("test", tid) is None


@pytest.mark.parametrize("need", [
    {"keys": ["OPENAI_API_KEY"], "services": []},
    {"keys": [], "services": ["replicate"]},
    {"nodes": {"inner": {"keys": ["K"], "services": ["replicate"]}}, "storage": []},
])
async def test_with_a_budget_a_test_with_real_keys_is_taken(reviews, store, esc, tg, tester, need):
    await store.set_limits("flow", 5.0, None, "test")  # its run is watched against these, like any run
    tester.need = need
    await reviews.turn_on()
    tid, page = await a_test(store, esc)
    assert await held(store, page) and (await store.review_for("test", tid))["state"] == "waiting"


async def test_with_a_budget_of_0_a_test_with_real_keys_is_not_taken(reviews, store, esc, tester):
    await store.set_limits("flow", 0.0, None, "test")
    tester.need = {"keys": ["OPENAI_API_KEY"], "services": []}
    await reviews.turn_on()
    tid, page = await a_test(store, esc)
    assert not await held(store, page) and await store.review_for("test", tid) is None


async def test_a_test_that_cannot_be_read_is_not_taken(reviews, store, esc, tester):
    await reviews.turn_on()
    tid = await store.test_add("flow", {"target": {}}, None, "waiting")
    page = await esc.open("flow", "test?", kind="test", ref=tid)
    assert not await held(store, page) and await store.review_for("test", tid) is None


async def test_a_lookup_that_raises_is_not_taken_and_the_page_is_sent(reviews, store, esc, tg, sup, monkeypatch):
    await reviews.turn_on()

    async def broken(slug):
        raise RuntimeError("store down")

    monkeypatch.setattr(store, "get_workflow_settings", broken)
    tid, page = await a_test(store, esc)
    assert not await held(store, page) and len(tg.pages()) == 1
    assert await store.review_for("test", tid) is None and sup.notices == []


async def test_a_take_cancelled_after_storing_its_review_leaves_none_waiting(reviews, store, esc, tg, sup,
                                                                             monkeypatch):
    await reviews.turn_on()
    stored = asyncio.Event()

    async def slow_notify(kind, text, slug=""):
        stored.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(sup, "notify", slow_notify)
    monkeypatch.setattr("app.operator.escalation.TAKE_TIMEOUT_S", 0.2)
    tid, page = await a_test(store, esc)
    assert stored.is_set()
    review = await store.review_for("test", tid)
    assert review is not None and review["state"] == "returned"
    assert await store.reviews_open() == []
    assert not await held(store, page)
    await esc.tick()
    assert len(tg.pages()) == 1


async def test_a_take_cancelled_while_storing_its_review_leaves_none_waiting(reviews, store, esc, monkeypatch):
    await reviews.turn_on()
    real = store.review_add

    async def slow_add(*a, **kw):
        row = await real(*a, **kw)
        await asyncio.sleep(60)
        return row

    monkeypatch.setattr(store, "review_add", slow_add)
    monkeypatch.setattr("app.operator.escalation.TAKE_TIMEOUT_S", 0.2)
    tid, page = await a_test(store, esc)
    assert not await held(store, page)
    assert await store.reviews_open() == []  # the row it stored but never got back ends returned
    assert (await store.review_for("test", tid))["state"] == "returned"


async def test_a_cancelled_take_never_strands_another_takes_page(reviews, store, esc, monkeypatch):
    await reviews.turn_on()
    pid = await store.proposal_add("flow", "node", {}, None)
    real = store.review_add
    first = asyncio.Event()

    async def slow_first(*a, **kw):
        if not first.is_set():
            first.set()
            await asyncio.sleep(60)  # cut off before it stores anything
        return await real(*a, **kw)

    monkeypatch.setattr(store, "review_add", slow_first)
    monkeypatch.setattr("app.operator.escalation.TAKE_TIMEOUT_S", 0.3)
    a = asyncio.create_task(esc.open("flow", "page a", kind="proposal", ref=pid))
    await first.wait()
    b = await esc.open("flow", "page b", kind="proposal", ref=pid)  # stores its review, held
    assert await held(store, b)
    a_page = await a  # A times out: its undo finds B's review and closes it
    assert await store.reviews_open() == []
    assert not await held(store, a_page) and not await held(store, b)


# -- giving it back ----------------------------------------------------------


async def test_turning_off_returns_every_undecided_review(reviews, store, esc, tg):
    await reviews.turn_on()
    p1, page1 = await proposal(store, esc)
    tid, page2 = await a_test(store, esc)
    assert await reviews.turn_off("dogs are back in") == 2
    assert reviews.on is False
    for kind, ref in (("proposal", p1), ("test", tid)):
        r = await store.review_for(kind, ref)
        assert r["state"] == "returned" and r["note"] == "dogs are back in"
    assert not await held(store, page1) and not await held(store, page2)
    assert tg.pages() == []  # un-held, due now: the pager's timer sends them
    await esc.tick()
    pages = tg.pages()
    assert sorted(p["escalation_id"] for p in pages) == sorted([page1, page2])
    assert all("Reviewer: dogs are back in" in p["text"] for p in pages)
    await reviews.settle()
    assert tg.lines() == ["[TeamAI] Dogs out: approvals in edit workflows go to the reviewer.",
                          "[TeamAI] Dogs are back in (dogs are back in). 2 requests returned to you."]
    assert await reviews.turn_off("dogs are back in") == 0
    await reviews.settle()
    assert len(tg.lines()) == 2


async def test_turning_off_never_waits_on_the_bot(reviews, store, esc, tg, monkeypatch):
    await reviews.turn_on()
    await reviews.settle()
    tid, page = await a_test(store, esc)
    stuck = asyncio.Event()

    async def stalled(*a, **kw):
        await stuck.wait()

    monkeypatch.setattr(tg, "send", stalled)
    assert await asyncio.wait_for(reviews.turn_off("dogs are back in"), 1) == 1
    assert not await held(store, page)


async def test_turning_on_again_mid_turn_off_keeps_new_holds(reviews, store, esc, monkeypatch):
    await reviews.turn_on()
    real = reviews._return_open

    async def and_back_on(why, *a):
        n = await real(why, *a)
        await reviews.turn_on()
        await esc.open("flow", "test?", kind="test", ref=(await a_test_row(store)))
        return n

    monkeypatch.setattr(reviews, "_return_open", and_back_on)
    await reviews.turn_off("dogs are back in")
    assert len(await store.esc_held()) == 1


async def test_the_off_timer_keeps_holds_made_after_turning_on_again(reviews, store, esc, monkeypatch):
    real = reviews._return_open

    async def and_back_on(why, *a):
        n = await real(why, *a)
        await reviews.turn_on()
        await esc.open("flow", "test?", kind="test", ref=(await a_test_row(store)))
        return n

    monkeypatch.setattr(reviews, "_return_open", and_back_on)
    await reviews.tick()  # off, flag down: the off branch
    assert len(await store.esc_held()) == 1


async def a_test_row(store):
    return await store.test_add("flow", TEST_BODY, None, "waiting")


async def test_the_super_operator_stopping_turns_it_off(reviews, store, esc, tg, sup):
    await reviews.turn_on()
    tid, page = await a_test(store, esc)
    sup.running = False
    assert reviews.on is False
    tid2, later = await a_test(store, esc)
    assert not await held(store, later)  # off everywhere at once
    await reviews.tick()
    r = await store.review_for("test", tid)
    assert r["state"] == "returned" and r["note"] == "the super-operator stopped"
    assert not await held(store, page)
    await reviews.settle()
    assert tg.lines()[-1] == "[TeamAI] Dogs are back in (the super-operator stopped). 1 requests returned to you."


async def test_while_off_the_timer_leaves_nothing_held_or_under_review(reviews, store, esc, clock):
    pid = await store.proposal_add("flow", "node", {}, None)
    page = await store.esc_add("flow", None, "stranded", 300, 1800, clock(), "proposal", pid, True)
    r = await store.review_add("proposal", pid, "flow")
    stray = await store.esc_add("flow", None, "no review", 300, 1800, clock(), "test", 9, True)
    await reviews.tick()
    assert (await store.review_get(r["id"]))["state"] == "returned"
    assert not await held(store, page) and not await held(store, stray)


async def test_an_overdue_review_returns_to_the_owner(reviews, store, esc, tg, clock):
    await reviews.turn_on()
    tid, page = await a_test(store, esc)
    clock.t += REVIEW_WAIT_S - 5
    await reviews.tick()
    assert await held(store, page)
    clock.t += 6
    await reviews.tick()
    r = await store.review_for("test", tid)
    assert r["state"] == "returned" and r["note"] == "nobody reviewed it within 10 minutes"
    assert not await held(store, page)
    await esc.tick()
    assert "Reviewer: nobody reviewed it within 10 minutes" in tg.pages()[0]["text"]
    assert reviews.on is True


async def test_a_review_that_takes_too_long_returns_to_the_owner(reviews, store, esc, clock):
    await reviews.turn_on()
    tid, page = await a_test(store, esc)
    review = await store.review_for("test", tid)
    await store.review_set(review["id"], state="reviewing")
    clock.t += REVIEWING_MAX_S - 5
    await reviews.tick()
    assert await held(store, page)
    clock.t += 6
    await reviews.tick()
    r = await store.review_get(review["id"])
    assert r["state"] == "returned" and r["note"] == "the review took too long"
    assert not await held(store, page)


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
    assert tg.pages() == []
    await esc.tick()
    sent = {p["escalation_id"]: p["text"] for p in tg.pages()}
    assert set(sent) == {page, stray}
    assert "Reviewer: TeamAI restarted left held" in sent[page]
    assert reviews.on is False


async def test_startup_goes_on_past_a_row_that_raises(store, esc, sup, manager, settings, clock, monkeypatch):
    rows = []
    for _ in range(3):
        pid = await store.proposal_add("flow", "node", {}, None)
        page = await store.esc_add("flow", None, "held", 300, 1800, clock(), "proposal", pid, True)
        rows.append((pid, page, await store.review_add("proposal", pid, "flow")))
    real = esc.release

    async def flaky(kind, ref, note=None, **kw):
        if ref == rows[0][0]:
            raise RuntimeError("boom")
        return await real(kind, ref, note, **kw)

    monkeypatch.setattr(esc, "release", flaky)
    reviews = make_reviews(store, sup, esc, manager, settings, clock)
    await reviews.startup()
    for pid, page, r in rows[1:]:
        assert (await store.review_get(r["id"]))["state"] == "returned"
        assert not await held(store, page)
    # the one whose release raised stays undecided (release comes first); release_all still un-holds its page
    assert (await store.review_get(rows[0][2]["id"]))["state"] == "waiting"
    assert not await held(store, rows[0][1])


async def test_release_rows_goes_on_past_a_row_that_raises(store, esc, clock, monkeypatch):
    pages = [await store.esc_add("flow", None, f"p{i}", 300, 1800, clock(), "test", i, True) for i in range(3)]
    real = store.esc_release

    async def flaky(id, *a, **kw):
        if id == pages[0]:
            raise RuntimeError("boom")
        return await real(id, *a, **kw)

    monkeypatch.setattr(store, "esc_release", flaky)
    assert await esc.release_all(send=False) == 2
    assert await held(store, pages[0])
    assert [await held(store, p) for p in pages[1:]] == [False, False]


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
def real_super(settings, store, wfs):
    settings.super_claude.parent.mkdir(parents=True, exist_ok=True)
    return SuperService(settings, TokenStore(settings.tokens_dir), store, FakeLauncher(), None, None, wfs)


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
    await reviews.settle()
    assert tg.lines()[-1] == "[TeamAI] Dogs are back in (the super-operator stopped). 0 requests returned to you."
    await real_super.stop()
    await reviews.close()


async def test_stopping_the_super_operator_returns_a_waiting_review_without_a_send(real_super, store, esc,
                                                                                  manager, settings, clock, tg,
                                                                                  monkeypatch):
    reviews = make_reviews(store, real_super, esc, manager, settings, clock)
    real_super.on_stopped = lambda: reviews.turn_off("the super-operator stopped")
    await real_super.start()
    await reviews.turn_on()
    await reviews.settle()
    tid, page = await a_test(store, esc)
    assert await held(store, page)
    stuck = asyncio.Event()
    sends = []

    async def stalled(*a, **kw):
        sends.append(a)
        await stuck.wait()

    monkeypatch.setattr(tg, "send", stalled)
    await asyncio.wait_for(real_super.stop(), 2)
    r = await store.review_for("test", tid)
    assert r["state"] == "returned" and r["note"] == "the super-operator stopped"
    assert not await held(store, page)
    await reviews.close(grace_s=0)
