"""Dogs out: the switch, and which approval requests it takes from the owner."""

import asyncio
import time
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.engine.events import RunEvent
from app.engine.graph import Node, Workflow
from app.engine.runner import RunNotLive
from app.library.proposals import ProposalDecided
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
    """What a stored test asks of the owner, as Tester._asked answers it; `decide` as Tester.decide does."""

    def __init__(self):
        self.need = None
        self.services = FakeCatalog({"ollama"})
        self.calls = []
        self.asked = []  # what a proposal's spec was checked as

    def _asked(self, slug, request):
        return None, self.need, "text"

    def approval_needed(self, spec, *, draft=False, reads=(), new=None):
        self.asked.append(("node", spec.name, draft))
        return self.need

    def approval_needed_box(self, spec, *, reads=(), new=None):
        self.asked.append(("master", spec.name))
        return self.need

    async def decide(self, id, approved, via, reason=None):
        self.calls.append({"id": id, "approved": approved, "via": via, "reason": reason})
        row = await self.store.test_get(id)
        if row is None or row["status"] != "waiting":
            return False
        await self.store.test_update(id, status="running" if approved else "rejected", via=via,
                                     **({"error": reason} if reason else {}))
        await self.esc.close_ref("test", id, via)
        return True


class FakeProposals:
    """ProposalService.decide as far as a review sees it: single winner, closes the page."""

    def __init__(self):
        self.extra_kinds = {"deploy": object(), "update": object()}
        self.services = None  # the service catalog: a sites proposal reads it
        self.calls = []
        self.answer = None  # a dict returned instead of deciding
        self.raises = None
        self.during = None  # awaited inside decide (a re-page, a step that fails after storing)

    async def decide(self, id, approved, reason, via, *, versions=None, **kw):
        self.calls.append({"id": id, "approved": approved, "reason": reason, "via": via, "versions": versions})
        if self.during is not None:
            await self.during(id)
        if self.raises is not None:
            raise self.raises
        if self.answer is not None:
            return {"id": id, **self.answer}
        status = "approved" if approved else "rejected"
        if not await self.store.proposal_decide(id, status, reason=reason, error=None, via=via, result=None):
            raise ProposalDecided(id)
        await self.esc.close_ref("proposal", id, via)
        return await self.store.proposal_get(id)


TEST_BODY = {"target": {"library": {"name": "x", "version": 1}}, "expected": {"out": {"present": True}}}


class FakeManager:
    def __init__(self):
        self.lives = {}
        self.catalog = SimpleNamespace(find=lambda provider, model: None)
        self.services = None
        self.calls = []

    def live_run(self, run_id):
        return self.lives.get(run_id)

    async def decide_write(self, run_id, approval_id, approved, reason, via):
        """As RunManager.decide_write: KeyError when not pending; the page is closed later, by the gate."""
        self.calls.append({"run_id": run_id, "id": approval_id, "approved": approved, "reason": reason, "via": via})
        if run_id not in self.lives:
            raise RunNotLive(run_id)
        row = await self.store.write_approval_get(approval_id)
        if row is None or row["status"] != "pending":
            raise KeyError(approval_id)
        await self.store.write_approval_decide(approval_id, approved, reason, via)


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


def make_reviews(store, superop, esc, manager, settings, clock, tester=None, proposals=None):
    proposals = proposals or FakeProposals()
    tester = tester or FakeTester()
    for fake in (proposals, manager, tester):
        fake.store, fake.esc = store, esc
    r = Reviews(store, superop, esc, proposals, manager, tester, esc.workflow_store, settings,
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




async def proposal(store, esc, slug="flow", kind="group", page_slug=None, body=None):
    """A held-or-paged proposal; `group` by default: a kind with no code and nothing to pay for."""
    pid = await store.proposal_add(slug, kind, body or {}, None)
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
    pid = await store.proposal_add("flow", "group", {}, None)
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


# -- review_request: running the review and applying its verdict -----------

from app.superop.packet import PacketError  # noqa: E402
from app.superop.reviewer import Verdict  # noqa: E402

GOOD = ["it does only what the workflow's goal asks"]
FLAGS = [{"id": 1, "rule": "network", "where": "code", "line": 2, "text": "httpx.get(URL)"}]


def packet(digest="d1", versions=None, cut=False):
    return SimpleNamespace(digest=digest, versions=versions, flags=FLAGS, cut=cut)


@pytest.fixture
def reviewer(monkeypatch):
    """The reviewer and the packet, patched: `verdict` is what it answers, `before` runs first,
    `packets` are what the two builds return (an exception is raised)."""
    st = SimpleNamespace(verdict=Verdict("approve", GOOD, "", "m-test", 0.02, "d1"), before=None, seen=[],
                         packets=[], built=0)

    async def fake_review(p, *, settings):
        st.seen.append(p)
        if st.before is not None:
            await st.before()
        return st.verdict

    async def fake_build(review, **kw):
        st.built += 1
        p = st.packets.pop(0) if st.packets else packet(versions={"shout": 2})
        if isinstance(p, Exception):
            raise p
        return p

    monkeypatch.setattr(reviews_mod, "review", fake_review)
    monkeypatch.setattr(reviews_mod, "build_packet", fake_build)
    return st


def verdict(word, reasons=GOOD, note="", digest="d1"):
    return Verdict(word, list(reasons), note, "m-test", 0.02, digest)


async def request(kind, store, esc, manager):
    """A held request of `kind` and its review."""
    if kind == "proposal":
        ref, page = await proposal(store, esc)
    elif kind == "write":
        ref, page = await write(store, esc, manager)
    else:
        ref, page = await a_test(store, esc)
    review = await store.review_for(kind, ref)
    assert review["state"] == "waiting" and await held(store, page)
    return ref, page, review["id"]


def calls(reviews, kind):
    return {"proposal": reviews.proposals, "write": reviews.manager, "test": reviews.tester}[kind].calls


async def closed(store, page):
    return (await store.esc_get(page))["acked_at"] is not None


@pytest.mark.parametrize("kind", ["proposal", "write", "test"])
async def test_approve_decides_with_via_super(reviews, store, esc, manager, tg, reviewer, kind):
    await reviews.turn_on()
    ref, page, rid = await request(kind, store, esc, manager)
    out = await reviews.run(rid)
    assert out["state"] == "approved" and out["verdict"] == "approve" and out["reasons"] == GOOD
    assert out["flags"] == FLAGS and out["model"] == "m-test" and out["cost"] == 0.02 and out["decided"]
    [call] = calls(reviews, kind)
    assert call["id"] == ref and call["approved"] is True and call["via"] == "super"
    if kind == "proposal":
        assert call["versions"] == {"shout": 2}
    # the held page ends closed, never sent
    assert await closed(store, page)
    assert (await store.esc_get(page))["sends"] == 0
    await esc.tick()
    assert tg.pages() == []


async def test_reject_carries_the_reasons_to_the_requester(reviews, store, esc, manager, tg, reviewer):
    await reviews.turn_on()
    reviewer.verdict = verdict("reject", ["it reads the owner's home", "x" * 600])
    ref, page, rid = await request("proposal", store, esc, manager)
    out = await reviews.run(rid)
    assert out["state"] == "rejected" and out["reasons"][0] == "it reads the owner's home"
    [call] = reviews.proposals.calls
    assert call["approved"] is False and call["via"] == "super"
    assert call["reason"].startswith("Rejected by the reviewer: it reads the owner's home; xxx")
    assert len(call["reason"]) == 500
    assert await closed(store, page)
    await esc.tick()
    assert tg.pages() == []

    # a write's reason too
    reviewer.verdict = verdict("reject", ["it mails a stranger"])
    ref, page, rid = await request("write", store, esc, manager)
    assert (await reviews.run(rid))["state"] == "rejected"
    assert reviews.manager.calls[-1]["reason"] == "Rejected by the reviewer: it mails a stranger"
    assert await closed(store, page)

    # and a test's
    reviewer.verdict = verdict("reject", ["it hands the draft a real key"])
    ref, page, rid = await request("test", store, esc, manager)
    assert (await reviews.run(rid))["state"] == "rejected"
    assert reviews.tester.calls[-1]["reason"] == "Rejected by the reviewer: it hands the draft a real key"
    assert (await store.test_get(ref))["error"] == "Rejected by the reviewer: it hands the draft a real key"


async def test_pass_releases_the_page_with_the_notes(reviews, store, esc, manager, tg, reviewer):
    await reviews.turn_on()
    reviewer.verdict = verdict("pass", ["it is unclear what the site serves", "ask the owner"])
    ref, page, rid = await request("test", store, esc, manager)
    out = await reviews.run(rid)
    assert out["state"] == "passed" and out["verdict"] == "pass"
    assert out["note"] == "left to you. it is unclear what the site serves; ask the owner"
    assert reviews.tester.calls == []
    [sent] = tg.pages()
    assert sent["text"].startswith("[flow] Reviewer: left to you. it is unclear what the site serves; ask the owner test?")
    assert not await held(store, page) and not await closed(store, page)


async def test_a_long_pass_note_is_cut(reviews, store, esc, manager, reviewer):
    await reviews.turn_on()
    reviewer.verdict = verdict("pass", ["y" * 500, "z" * 500])
    _, _, rid = await request("test", store, esc, manager)
    assert len((await reviews.run(rid))["note"]) == 600


async def test_an_approve_of_a_cut_packet_reaches_the_owner(reviews, store, esc, manager, tg, reviewer):
    # the reviewer turns it into pass (its note says why); that pass reaches the owner
    await reviews.turn_on()
    reviewer.packets = [packet(cut=True), packet(cut=True)]
    reviewer.verdict = verdict("pass", GOOD, note="the packet was too long to review whole")
    _, page, rid = await request("proposal", store, esc, manager)
    out = await reviews.run(rid)
    assert out["state"] == "passed" and reviews.proposals.calls == []
    assert "the packet was too long to review whole" in out["note"]
    assert "Reviewer: left to you. the packet was too long to review whole" in tg.pages()[0]["text"]


async def test_the_owner_decided_first_drops_the_verdict(reviews, store, esc, manager, tg, reviewer):
    await reviews.turn_on()
    ref, page, rid = await request("proposal", store, esc, manager)

    async def owner():
        await store.proposal_decide(ref, "approved", reason=None, error=None, via="owner", result=None)
        await esc.close_ref("proposal", ref, "owner")

    reviewer.before = owner
    out = await reviews.run(rid)
    assert out["state"] == "owner" and reviews.proposals.calls == []
    assert out["verdict"] == "approve" and out["reasons"] == GOOD  # kept for the record
    await esc.tick()
    assert tg.pages() == []


@pytest.mark.parametrize("kind", ["proposal", "write", "test"])
async def test_the_owner_winning_the_decide_itself_is_owner(reviews, store, esc, manager, tg, reviewer, monkeypatch,
                                                           kind):
    """The owner decides between the re-check and the decide: the decide's own refusal means owner."""
    await reviews.turn_on()
    ref, page, rid = await request(kind, store, esc, manager)
    real = reviews._still

    async def then_owner(review, *a, **kw):
        out = await real(review, *a, **kw)
        if reviewer.seen:  # the re-check after the review: the owner taps now
            if kind == "proposal":
                await store.proposal_decide(ref, "rejected", reason=None, error=None, via="owner", result=None)
            elif kind == "write":
                await store.write_approval_decide(ref, False, None, "owner")
            else:
                await store.test_update(ref, status="rejected", via="owner")
            await esc.close_ref(kind, ref, "owner")
        return out

    monkeypatch.setattr(reviews, "_still", then_owner)
    out = await reviews.run(rid)
    assert out["state"] == "owner" and len(calls(reviews, kind)) == 1
    await esc.tick()
    assert tg.pages() == []


async def test_a_write_whose_run_ended_meanwhile_is_returned_not_owner(reviews, store, esc, manager, reviewer,
                                                                      monkeypatch):
    await reviews.turn_on()
    ref, page, rid = await request("write", store, esc, manager)
    monkeypatch.setattr(reviews, "_still", _no_check)
    manager.lives.clear()  # decide_write: RunNotLive, the approval still pending
    out = await reviews.run(rid)
    assert out["state"] == "returned" and out["note"] == "the request ended before it was decided"


async def test_a_write_whose_run_stopped_is_returned_not_owner(reviews, store, esc, manager, tg, reviewer):
    await reviews.turn_on()
    ref, page, rid = await request("write", store, esc, manager)

    async def stopped():  # what the gate does when its run stops
        await store.write_approval_cancel(ref, "stopped")
        await esc.close_ref("write", ref, "stopped")
        manager.lives.clear()

    reviewer.before = stopped
    out = await reviews.run(rid)
    assert out["state"] == "returned" and out["note"] == "the request ended before it was decided"
    assert manager.calls == []


async def _no_check(review, *a, **kw):
    return None


async def test_the_switch_off_mid_review_applies_nothing(reviews, store, esc, manager, sup, tg, reviewer):
    await reviews.turn_on()
    ref, page, rid = await request("proposal", store, esc, manager)

    async def stop():
        sup.running = False

    reviewer.before = stop
    out = await reviews.run(rid)
    assert out["state"] == "returned" and out["note"] == "dogs are back in"
    assert reviews.proposals.calls == [] and out["verdict"] == "approve"
    assert not await held(store, page)
    assert "Reviewer: dogs are back in" in tg.pages()[0]["text"]


async def test_a_paid_write_now_over_budget_goes_to_the_owner(reviews, store, esc, manager, tg, reviewer):
    await reviews.turn_on()
    ref, page = await write(store, esc, manager, node_type="paid", price=1.0, budget=5.0)
    rid = (await store.review_for("write", ref))["id"]
    live = next(iter(manager.lives.values()))

    async def spend():
        live.cost = 4.5

    reviewer.before = spend
    out = await reviews.run(rid)
    assert out["state"] == "returned" and manager.calls == []
    assert out["note"] == reviews_mod.NOT_ELIGIBLE
    assert not await held(store, page) and tg.pages()


@pytest.mark.parametrize("answer, raises, said", [
    ({"status": "pending", "not_applied": "the numbers changed"}, None, "the numbers changed"),
    ({"status": "failed", "error": "pip broke"}, None, "pip broke"),
    (None, RuntimeError("boom"), "boom"),
])
async def test_an_approve_that_fails_to_apply_goes_to_the_owner(reviews, store, esc, manager, tg, reviewer,
                                                                answer, raises, said):
    await reviews.turn_on()
    reviews.proposals.answer, reviews.proposals.raises = answer, raises
    ref, page, rid = await request("proposal", store, esc, manager)
    out = await reviews.run(rid)
    assert out["state"] == "passed" and out["verdict"] == "approve"
    assert out["note"].startswith("approved by the reviewer but not applied: ") and said in out["note"]
    assert not await held(store, page)
    assert tg.pages()[0]["text"].startswith("[flow] Reviewer: approved by the reviewer but not applied")


async def test_a_second_run_of_the_same_review_is_refused(reviews, store, esc, manager, reviewer):
    await reviews.turn_on()
    _, _, rid = await request("test", store, esc, manager)
    await reviews.run(rid)
    with pytest.raises(ValueError, match="This request is not waiting for a review."):
        await reviews.run(rid)
    with pytest.raises(LookupError):
        await reviews.run(rid + 100)
    assert len(reviews.tester.calls) == 1


async def test_two_reviews_do_not_run_at_once(reviews, store, esc, manager, reviewer):
    await reviews.turn_on()
    _, _, a = await request("test", store, esc, manager)
    _, _, b = await request("proposal", store, esc, manager)
    entered, first, go = [], asyncio.Event(), asyncio.Event()

    async def held_open():
        entered.append(1)
        first.set()
        await go.wait()

    reviewer.before = held_open
    both = asyncio.gather(reviews.run(a), reviews.run(b))
    await asyncio.wait_for(first.wait(), 10)
    await asyncio.sleep(0.1)  # time for a second reviewer to start, were it allowed to
    assert len(entered) == 1
    go.set()
    one, two = await asyncio.wait_for(both, 10)
    assert len(entered) == 2 and one["state"] == two["state"] == "approved"


async def test_the_same_review_twice_at_once_runs_once(reviews, store, esc, manager, reviewer):
    await reviews.turn_on()
    _, _, rid = await request("test", store, esc, manager)
    out = await asyncio.gather(reviews.run(rid), reviews.run(rid), return_exceptions=True)
    assert sorted(type(o).__name__ for o in out) == ["ValueError", "dict"]
    assert len(reviews.tester.calls) == 1


async def test_the_switch_off_before_the_review_starts_returns_it(reviews, store, esc, manager, sup, tg, reviewer):
    await reviews.turn_on()
    _, page, rid = await request("test", store, esc, manager)
    sup.running = False
    out = await reviews.run(rid)
    assert out["state"] == "returned" and reviewer.seen == [] and reviewer.built == 0
    assert not await held(store, page)


async def test_a_request_decided_before_the_review_starts_is_owner(reviews, store, esc, manager, reviewer):
    await reviews.turn_on()
    ref, _, rid = await request("test", store, esc, manager)
    await store.test_update(ref, status="rejected", via="owner")
    out = await reviews.run(rid)
    assert out["state"] == "owner" and reviewer.seen == [] and reviews.tester.calls == []


async def _running(reviewer):
    """The reviewer sleeps until cancelled; returns (started, cancelled) events."""
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def hang():
        started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    reviewer.before = hang
    return started, cancelled


async def test_tick_returning_it_mid_review_cancels_the_reviewer_and_applies_nothing(reviews, store, esc, manager,
                                                                                    clock, reviewer):
    await reviews.turn_on()
    _, page, rid = await request("proposal", store, esc, manager)
    started, cancelled = await _running(reviewer)
    task = asyncio.create_task(reviews.run(rid))
    await asyncio.wait_for(started.wait(), 2)
    clock.t += REVIEWING_MAX_S + 1
    await reviews.tick()
    out = await asyncio.wait_for(task, 2)
    assert cancelled.is_set()
    assert out["state"] == "returned" and out["note"] == "the review took too long"
    assert reviews.proposals.calls == [] and not await held(store, page)


async def test_the_switch_going_off_mid_review_cancels_the_reviewer(reviews, store, esc, manager, reviewer):
    await reviews.turn_on()
    _, page, rid = await request("write", store, esc, manager)
    started, cancelled = await _running(reviewer)
    task = asyncio.create_task(reviews.run(rid))
    await asyncio.wait_for(started.wait(), 2)
    await asyncio.wait_for(reviews.turn_off("dogs are back in"), 2)
    out = await asyncio.wait_for(task, 2)
    assert cancelled.is_set() and out["state"] == "returned" and manager.calls == []
    assert not await held(store, page)


async def test_close_cancels_a_running_reviewer(reviews, store, esc, manager, reviewer):
    await reviews.turn_on()
    _, page, rid = await request("test", store, esc, manager)
    started, cancelled = await _running(reviewer)
    task = asyncio.create_task(reviews.run(rid))
    await asyncio.wait_for(started.wait(), 2)
    await asyncio.wait_for(reviews.close(), 3)
    out = await asyncio.wait_for(task, 2)
    assert cancelled.is_set() and out["state"] == "passed" and reviews.tester.calls == []
    assert not await held(store, page)


async def test_the_digest_changing_meanwhile_passes_it(reviews, store, esc, manager, tg, reviewer):
    await reviews.turn_on()
    reviewer.packets = [packet("d1"), packet("d2")]
    _, page, rid = await request("proposal", store, esc, manager)
    out = await reviews.run(rid)
    assert out["state"] == "passed" and out["note"] == "the request changed while it was reviewed"
    assert reviews.proposals.calls == [] and reviewer.built == 2
    assert "Reviewer: the request changed while it was reviewed" in tg.pages()[0]["text"]


@pytest.mark.parametrize("first", [True, False])
async def test_a_packet_that_cannot_be_built_passes_it(reviews, store, esc, manager, tg, reviewer, first):
    await reviews.turn_on()
    err = PacketError("the request could not be read: KeyError: 'x'")
    reviewer.packets = [err] if first else [packet(), PacketError("proposal 1 no longer reads " + "w" * 300)]
    _, page, rid = await request("proposal", store, esc, manager)
    out = await reviews.run(rid)
    assert out["state"] == "passed" and reviews.proposals.calls == []
    assert out["note"].startswith("the request could not be read: ") and len(out["note"]) <= 200
    assert out["note"].count("the request could not be read") == 1
    assert (reviewer.seen == []) is first
    assert not await held(store, page) and tg.pages()


async def test_any_failure_in_the_reviewer_call_passes_it(reviews, store, esc, manager, tg, reviewer):
    await reviews.turn_on()

    async def boom():
        raise RuntimeError("unexpected")

    reviewer.before = boom
    _, page, rid = await request("test", store, esc, manager)
    out = await reviews.run(rid)
    assert out["state"] == "passed" and out["note"] == "the review failed: RuntimeError"
    assert reviews.tester.calls == [] and not await held(store, page)
    await esc.tick()
    assert "Reviewer: the review failed: RuntimeError" in tg.pages()[0]["text"]


async def test_a_store_failure_while_deciding_passes_it(reviews, store, esc, manager, tg, reviewer, monkeypatch):
    await reviews.turn_on()
    _, page, rid = await request("write", store, esc, manager)

    async def broken(*a, **kw):
        raise OSError("disk gone")

    monkeypatch.setattr(store, "write_approval_get", broken)
    monkeypatch.setattr(reviews, "_still", _no_check)
    out = await reviews.run(rid)
    assert out["state"] == "passed" and out["note"] == "approved by the reviewer but not applied: disk gone"
    assert not await held(store, page) and manager.calls == []


async def test_any_failure_once_reviewing_passes_it(reviews, store, esc, manager, tg, reviewer, monkeypatch):
    await reviews.turn_on()
    _, page, rid = await request("proposal", store, esc, manager)

    async def broken(*a, **kw):
        raise KeyError("surprise")

    monkeypatch.setattr(reviews, "_apply", broken)
    out = await reviews.run(rid)  # not raised: a KeyError inside is not "unknown review"
    assert out["state"] == "passed" and out["note"] == "the review failed: KeyError"
    assert not await held(store, page)


async def test_take_is_not_blocked_while_a_review_runs(reviews, store, esc, manager, reviewer):
    await reviews.turn_on()
    _, _, rid = await request("test", store, esc, manager)
    started, go = asyncio.Event(), asyncio.Event()

    async def until_released():
        started.set()
        await go.wait()

    reviewer.before = until_released
    task = asyncio.create_task(reviews.run(rid))
    await asyncio.wait_for(started.wait(), 10)
    # the reviewer cannot end until these do: a take or tick waiting on it would never return
    tid, page = await asyncio.wait_for(a_test(store, esc), 10)
    assert await held(store, page)
    await asyncio.wait_for(reviews.tick(), 10)
    go.set()
    await asyncio.wait_for(task, 10)


async def test_the_caller_going_away_does_not_cancel_the_review(reviews, store, esc, manager, reviewer):
    from app.api.superop import agent_review

    await reviews.turn_on()
    _, page, rid = await request("test", store, esc, manager)
    started, go = asyncio.Event(), asyncio.Event()

    async def until_released():
        started.set()
        await go.wait()

    reviewer.before = until_released
    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(reviews=reviews)))
    call = asyncio.create_task(agent_review(rid, req))
    await asyncio.wait_for(started.wait(), 10)
    call.cancel()  # the HTTP client dropped the connection
    with pytest.raises(asyncio.CancelledError):
        await call
    [run] = list(reviews._runs)
    go.set()
    await asyncio.wait_for(asyncio.shield(run), 10)
    assert (await store.review_get(rid))["state"] == "approved" and len(reviews.tester.calls) == 1
    assert await closed(store, page)


# -- end to end: a real sites proposal, a fake claude ------------------------

from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402

APPROVING_CLAUDE = """\
import json, re, sys
packet = sys.stdin.read()
ids = sorted({int(i) for i in re.findall(r"^flag (\\d+): ", packet, re.M)})
out = {"verdict": "approve", "reasons": ["it adds one site to a service the workflow already uses"],
       "flags": [{"id": i, "explanation": "this is the provider's own image host, which the goal needs"} for i in ids]}
print(json.dumps({"type": "result", "is_error": False, "result": "", "structured_output": out,
                  "total_cost_usd": 0.01, "model": "fake-model"}))
"""


def test_a_real_sites_proposal_is_approved_end_to_end(tmp_path, monkeypatch):
    import stat
    import sys

    fake = tmp_path / "bin" / "claude"
    fake.parent.mkdir()
    fake.write_text(f"#!{sys.executable}\n" + APPROVING_CLAUDE)
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    s = Settings(workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data", env_file=tmp_path / ".env",
                 tokens_dir=tmp_path / "tokens", local_models_yaml=tmp_path / "local-models.yaml",
                 local_services_yaml=tmp_path / "local-services.yaml", tickets_dir=tmp_path / "tickets",
                 claude_sessions_dir=tmp_path / "sessions", operator_hosts=["127.0.0.1", "::1", "testclient"],
                 super_claude=fake)
    with TestClient(create_app(s)) as c:
        c.headers["Authorization"] = f"Bearer {c.app.state.tokens.owner_token()}"
        state = c.app.state
        assert c.post("/api/workflows", json={"name": "Flow"}).json()["slug"] == "flow"
        state.service_store.add_if_missing("have", {"title": "Have", "charge": "hour", "price": 2.0,
                                                    "sites": ["api.example.com"]})
        monkeypatch.setattr(state.superop, "is_running", lambda: True)
        # a paid service: new sites for it are reviewed only with a budget (the money rule)
        c.portal.call(state.run_store.set_limits, "flow", 5.0, None, "test")
        c.portal.call(state.reviews.turn_on)
        pid = c.portal.call(state.proposals.submit, "flow", "sites",
                            {"service": "have", "sites": ["api.example.com", "cdn.example.com"],
                             "reason": "images"})["id"]
        review = c.portal.call(state.run_store.review_for, "proposal", pid)
        assert review is not None and review["state"] == "waiting"
        out = c.portal.call(state.reviews.run, review["id"])
        assert out["state"] == "approved", out
        assert out["model"] == "fake-model" and out["cost"] == 0.01
        row = c.portal.call(state.run_store.proposal_get, pid)
        assert row["status"] == "approved" and row["via"] == "super"
        assert "cdn.example.com" in state.proposals.services.find("have").sites

        async def pages():
            async with state.run_store.db.execute(
                    "SELECT * FROM escalations WHERE kind = 'proposal' AND ref = ?", (pid,)) as cur:
                return [dict(x) for x in await cur.fetchall()]

        rows = c.portal.call(pages)
        assert rows and all(p["acked_at"] is not None and p["sends"] == 0 and p["last_error"] is None
                            for p in rows)


# -- fix round 1 -------------------------------------------------------------


class SlowStop:
    """turn_off started, held at its first store call: the flag is already down."""

    def __init__(self, reviews, monkeypatch):
        self.reviews, self.gate, self.task = reviews, asyncio.Event(), None
        real = reviews._return_open

        async def slow(*a, **kw):
            await self.gate.wait()
            return await real(*a, **kw)

        monkeypatch.setattr(reviews, "_return_open", slow)

    def start(self):
        self.task = asyncio.get_running_loop().create_task(self.reviews.turn_off("dogs are back in"))

    async def finish(self):
        self.gate.set()
        await asyncio.wait_for(self.task, 10)


async def test_a_switch_off_during_the_second_build_applies_nothing(reviews, store, esc, manager, reviewer,
                                                                    monkeypatch):
    await reviews.turn_on()
    _, page, rid = await request("proposal", store, esc, manager)
    stop = SlowStop(reviews, monkeypatch)

    async def build(review, **kw):
        if reviewer.seen:  # the second build
            stop.start()
            await asyncio.sleep(0)  # turn_off runs up to its first await: the flag is down
        return packet()

    monkeypatch.setattr(reviews_mod, "build_packet", build)
    out = await reviews.run(rid)
    await stop.finish()
    assert out["state"] == "returned" and out["note"] == "dogs are back in"
    assert reviews.proposals.calls == [] and not await held(store, page)


async def test_a_switch_off_after_the_last_check_applies_nothing(reviews, store, esc, manager, reviewer,
                                                                 monkeypatch):
    await reviews.turn_on()
    _, page, rid = await request("write", store, esc, manager)
    stop = SlowStop(reviews, monkeypatch)
    real = reviews._still

    async def then_off(rev):
        out = await real(rev)
        if reviewer.seen:  # the last check passed; the switch goes off before the claim lands
            stop.start()
        return out

    monkeypatch.setattr(reviews, "_still", then_off)
    out = await reviews.run(rid)
    await stop.finish()
    assert out["state"] == "returned" and out["note"] == "dogs are back in"
    assert manager.calls == [] and not await held(store, page)


async def reviews_of(store, kind, ref):
    return [r for r in await store.reviews_recent() if r["kind"] == kind and r["ref"] == ref]


async def test_after_a_pass_a_new_page_for_the_request_goes_to_the_owner(reviews, store, esc, manager, reviewer):
    await reviews.turn_on()
    reviewer.verdict = verdict("pass", ["the owner should look"])
    ref, page, rid = await request("proposal", store, esc, manager)
    assert (await reviews.run(rid))["state"] == "passed"
    again = await esc.open("flow", "proposal again", kind="proposal", ref=ref)
    assert not await held(store, again)
    assert len(await reviews_of(store, "proposal", ref)) == 1


async def test_a_re_page_inside_an_unapplied_approve_goes_to_the_owner(reviews, store, esc, manager, tg,
                                                                       reviewer):
    await reviews.turn_on()
    ref, page, rid = await request("proposal", store, esc, manager)
    repaged = []

    async def new_page(id):  # as _new_page does when the numbers changed
        await esc.close_ref("proposal", id, "superseded")
        repaged.append(await esc.open("flow", "proposal with new numbers", kind="proposal", ref=id))

    reviews.proposals.during = new_page
    reviews.proposals.answer = {"status": "pending", "not_applied": "the numbers changed"}
    out = await reviews.run(rid)
    assert out["state"] == "passed" and out["note"].startswith("approved by the reviewer but not applied")
    assert not await held(store, repaged[0])
    assert len(await reviews_of(store, "proposal", ref)) == 1


async def test_an_approve_that_can_never_apply_tells_the_owner(reviews, store, esc, manager, tg, reviewer):
    await reviews.turn_on()
    reviews.proposals.answer = {"status": "rejected", "reason": "service have no longer exists"}
    ref, page, rid = await request("proposal", store, esc, manager)
    out = await reviews.run(rid)
    said = (f"proposal {ref}: approved by the reviewer, but it can no longer be applied: "
            "service have no longer exists. It is rejected.")
    assert out["state"] == "passed" and out["note"] == said
    assert f"[flow] {said}" in tg.lines()


async def test_a_failure_after_the_decision_was_stored_keeps_it(reviews, store, esc, manager, tg, reviewer):
    await reviews.turn_on()
    ref, page, rid = await request("proposal", store, esc, manager)

    async def stored_then_boom(id):
        await store.proposal_decide(id, "approved", reason=None, error=None, via="super", result=None)
        await esc.close_ref("proposal", id, "super")
        raise RuntimeError("the wake failed")

    reviews.proposals.during = stored_then_boom
    out = await reviews.run(rid)
    assert out["state"] == "approved" and out["note"] == "applied; a later step failed: RuntimeError"
    await esc.tick()
    assert tg.pages() == []


async def test_a_page_left_held_by_a_failed_release_is_released_by_the_next_tick(reviews, store, esc, manager,
                                                                                tg, clock, reviewer,
                                                                                monkeypatch):
    await reviews.turn_on()
    reviewer.verdict = verdict("pass", ["the owner should look"])
    _, page, rid = await request("test", store, esc, manager)
    real = esc.release

    async def once(*a, **kw):
        monkeypatch.setattr(esc, "release", real)
        raise RuntimeError("store busy")

    monkeypatch.setattr(esc, "release", once)
    assert (await reviews.run(rid))["state"] == "passed"
    assert await held(store, page)
    await reviews.tick()
    assert await held(store, page)  # too new: it may still be on its way into a review
    clock.t += reviews_mod.HELD_GRACE_S + 1
    await reviews.tick()
    assert not await held(store, page)
    await esc.tick()
    assert "Reviewer: it could not be held for review" in tg.pages()[0]["text"]


async def test_close_cancels_runs_still_going_after_its_grace(reviews, store, esc, manager, reviewer,
                                                               monkeypatch):
    await reviews.turn_on()
    _, page, rid = await request("test", store, esc, manager)
    started = asyncio.Event()

    async def stuck(review, **kw):  # stuck before the reviewer: nothing for _cancel_reviewer to stop
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(reviews_mod, "build_packet", stuck)
    task = reviews.start(rid)
    await asyncio.wait_for(started.wait(), 10)
    await asyncio.wait_for(reviews.close(grace_s=0.05), 10)
    assert task.done()
    r = await store.review_get(rid)
    assert r["state"] == "passed" and r["note"] == "the review failed: CancelledError"
    assert not await held(store, page)


async def test_startup_passes_a_claimed_decision_that_never_landed(store, esc, tg, sup, manager, settings, clock):
    pid = await store.proposal_add("flow", "node", {}, None)
    page = await store.esc_add("flow", None, "held", 300, 1800, clock(), "proposal", pid, True)
    r = await store.review_add("proposal", pid, "flow")
    await store.review_set(r["id"], state="approved")
    done_pid = await store.proposal_add("flow", "node", {}, None)
    await store.proposal_decide(done_pid, "approved", reason=None, error=None, via="super", result=None)
    d = await store.review_add("proposal", done_pid, "flow")
    await store.review_set(d["id"], state="approved")
    reviews = make_reviews(store, sup, esc, manager, settings, clock)
    await reviews.startup()
    r = await store.review_get(r["id"])
    assert r["state"] == "passed" and r["note"] == "the backend restarted before the decision was applied"
    assert (await store.review_get(d["id"]))["state"] == "approved"
    assert not await held(store, page)
    await esc.tick()
    assert "Reviewer: the backend restarted before the decision was applied" in tg.pages()[0]["text"]


async def test_start_refuses_while_another_review_runs(reviews, store, esc, manager, reviewer):
    await reviews.turn_on()
    _, _, a = await request("test", store, esc, manager)
    _, _, b = await request("proposal", store, esc, manager)
    started, go = asyncio.Event(), asyncio.Event()

    async def until_released():
        started.set()
        await go.wait()

    reviewer.before = until_released
    first = reviews.start(a)
    with pytest.raises(ValueError, match="Another review is running. Try this one again when it ends."):
        reviews.start(b)  # at once, before it even started
    await asyncio.wait_for(started.wait(), 10)
    with pytest.raises(ValueError, match="Another review is running"):
        reviews.start(b)
    with pytest.raises(ValueError, match="This request is not waiting for a review."):
        reviews.start(a)
    go.set()
    assert (await asyncio.wait_for(first, 10))["state"] == "approved"
    assert (await asyncio.wait_for(reviews.start(b), 10))["state"] == "approved"


# -- fix round 2 -------------------------------------------------------------


async def test_a_switch_off_while_the_write_is_read_decides_nothing(reviews, store, esc, manager, reviewer,
                                                                    monkeypatch):
    await reviews.turn_on()
    _, page, rid = await request("write", store, esc, manager)
    stop = SlowStop(reviews, monkeypatch)
    real = store.write_approval_get
    claimed = []

    async def read(id):
        if (await store.review_get(rid))["state"] == "approved":  # the read inside the decide
            claimed.append(id)
            stop.start()
            await asyncio.sleep(0)  # turn_off runs up to its first await: the flag is down
        return await real(id)

    monkeypatch.setattr(store, "write_approval_get", read)
    out = await reviews.run(rid)
    await stop.finish()
    assert claimed and manager.calls == []
    assert out["state"] == "returned" and out["note"] == "dogs are back in" and not await held(store, page)


async def test_tick_leaves_the_page_of_a_request_being_applied_held(reviews, store, esc, manager, clock):
    await reviews.turn_on()
    ref, page = await proposal(store, esc)
    r = await store.review_for("proposal", ref)
    await store.review_set(r["id"], state="approved")  # claimed: its decision is being applied
    clock.t += reviews_mod.HELD_GRACE_S + 1
    await reviews.tick()
    assert await held(store, page)


async def test_a_note_that_cannot_be_stored_after_the_decision_releases_nothing(reviews, store, esc, manager, tg,
                                                                                reviewer, monkeypatch):
    await reviews.turn_on()
    ref, page, rid = await request("proposal", store, esc, manager)
    released = []
    real_release = esc.release

    async def watch(*a, **kw):
        released.append(a)
        return await real_release(*a, **kw)

    async def stored_then_boom(id):
        await store.proposal_decide(id, "approved", reason=None, error=None, via="super", result=None)
        real_set = store.review_set

        async def no_note(review_id, **fields):
            if "note" in fields:
                raise OSError("disk full")
            return await real_set(review_id, **fields)

        monkeypatch.setattr(store, "review_set", no_note)
        raise RuntimeError("the wake failed")

    monkeypatch.setattr(esc, "release", watch)
    reviews.proposals.during = stored_then_boom
    out = await reviews.run(rid)
    assert out["state"] == "approved" and released == []
    assert await held(store, page)  # nothing released: the request is decided


# -- whole-branch review: what the money rule keeps for the owner -------------

CASE = {"why": "because the workflow needs it and nothing that exists does it. " * 4, "reach": "one site",
        "effect": "read"}
SPEC = {"name": "shout", "title": "Shout", "description": "upper-cases", "effect": "read",
        "inputs": [{"name": "text", "type": "text", "description": "in"}],
        "outputs": [{"name": "out", "type": "text"}], "code": "out = inputs['text'].upper()"}
NODE_BODY = {"case": CASE, "spec": SPEC, "test_id": 1}
KEYED = {"keys": ["SHOUT_KEY"], "services": []}


def master_body():
    from tests.library.test_master_proposals import master, nested_graph

    spec = master(nested_graph(), drafts={"louder": {**SPEC, "code": "out = inputs['text'].upper() + '!'"}})
    return {"case": CASE, "spec": spec.model_dump(mode="json"), "test_id": 1,
            "draft_names": {"louder": {"name": "shout"}}}


@pytest.mark.parametrize("need", [KEYED, {"keys": [], "services": ["replicate"]},
                                  {"keys": [], "services": [], "new": {"x": {}}}])
async def test_a_node_proposal_handing_out_keys_needs_a_budget(reviews, store, esc, tester, need):
    tester.need = need
    await reviews.turn_on()
    pid, page = await proposal(store, esc, kind="node", body=NODE_BODY)
    assert not await held(store, page) and await store.review_for("proposal", pid) is None
    assert tester.asked == [("node", "shout", True)]  # checked as new code, as a test of it would be
    await store.set_limits("flow", 5.0, None, "test")
    pid, page = await proposal(store, esc, kind="node", body=NODE_BODY)
    assert await held(store, page)


async def test_a_node_proposal_asking_nothing_paid_is_taken(reviews, store, esc, tester):
    tester.need = {"keys": [], "services": ["ollama"], "lan": True, "host_ports": [8080]}
    await reviews.turn_on()
    _, page = await proposal(store, esc, kind="node", body=NODE_BODY)
    assert await held(store, page)


async def test_a_budget_of_0_keeps_a_keyed_node_proposal_for_the_owner(reviews, store, esc, tester):
    await store.set_limits("flow", 0.0, None, "test")
    tester.need = KEYED
    await reviews.turn_on()
    _, page = await proposal(store, esc, kind="node", body=NODE_BODY)
    assert not await held(store, page)


async def test_a_master_proposal_handing_out_keys_needs_a_budget(reviews, store, esc, tester):
    tester.need = {"nodes": {"up": KEYED}, "storage": []}
    await reviews.turn_on()
    _, page = await proposal(store, esc, kind="master", body=master_body())
    assert not await held(store, page)
    assert tester.asked == [("master", "loud")]
    await store.set_limits("flow", 5.0, None, "test")
    _, page = await proposal(store, esc, kind="master", body=master_body())
    assert await held(store, page)


@pytest.mark.parametrize("kind", ["node", "master"])
async def test_a_code_proposal_that_cannot_be_read_is_not_taken(reviews, store, esc, kind):
    await reviews.turn_on()
    pid, page = await proposal(store, esc, kind=kind, body={"spec": "not one"})
    assert not await held(store, page) and await store.review_for("proposal", pid) is None


async def test_an_unknown_proposal_kind_is_not_taken(reviews, store, esc):
    await reviews.turn_on()
    pid, page = await proposal(store, esc, kind="mystery")
    assert not await held(store, page) and await store.review_for("proposal", pid) is None


async def test_a_card_with_a_price_is_paid_whatever_the_live_node_says(reviews, store, esc, manager):
    await reviews.turn_on()
    aid, page = await write(store, esc, manager, node_type="free", price=1.0)  # no budget
    assert not await held(store, page) and await store.review_for("write", aid) is None
    aid, page = await write(store, esc, manager, node_type="free", price=1.0, budget=5.0)
    assert await held(store, page)


async def _write_then(store, esc, live, *, applied_before=False, applied_after=False, applied_running=False):
    aid = await store.write_approval_add(live.run_id, live.slug, "n1", None, {})

    async def applied():
        await store.append(RunEvent(seq=0, run_id=live.run_id, ts=1.0, type="workflow_applied", node_id=None,
                                    payload={"revision": 2, "by": "operator"}))

    if applied_before:
        await applied()
    await store.append(RunEvent(seq=0, run_id=live.run_id, ts=1.0, type="node_started", node_id="n1",
                                payload={"inputs": {}}))
    if applied_running:  # swapped while the node it launched runs, before that node asks
        await applied()
    await store.append(RunEvent(seq=0, run_id=live.run_id, ts=1.0, type="write_approval_requested", node_id="n1",
                                payload={"approval_id": aid, "inputs": {}, "config": {}}))
    if applied_after:
        await applied()
    return aid, await esc.open(live.slug, "write?", live.run_id, kind="write", ref=aid)


async def test_a_write_asked_before_a_live_apply_is_not_taken(reviews, store, esc, manager):
    await reviews.turn_on()
    live = await a_run(store, manager)  # a free node now: it may have been a paid one when it asked
    aid, page = await _write_then(store, esc, live, applied_after=True)
    assert not await held(store, page) and await store.review_for("write", aid) is None
    live = await a_run(store, manager)
    _, page = await _write_then(store, esc, live, applied_before=True)  # applied first: the card is current
    assert await held(store, page)


async def test_a_live_apply_while_waiting_returns_the_write(reviews, store, esc, manager, reviewer):
    await reviews.turn_on()
    live = await a_run(store, manager)
    aid, page = await _write_then(store, esc, live)
    rid = (await store.review_for("write", aid))["id"]
    await store.append(RunEvent(seq=0, run_id=live.run_id, ts=2.0, type="workflow_applied", node_id=None,
                                payload={"revision": 2, "by": "operator"}))
    out = await reviews.run(rid)
    assert out["state"] == "returned" and out["note"] == reviews_mod.NOT_ELIGIBLE
    assert manager.calls == []


async def _ended(store, slug, state, created, own=True):
    """A review that ended in `state`; a `passed` one on the reviewer's own pass unless `own` is False."""
    r = await store.review_add("proposal", 9000 + len(await store.reviews_recent()), slug, created=created)
    await store.review_set(r["id"], state=state, own_pass=int(own and state == "passed"))


async def test_three_unapproved_reviews_send_the_workflow_to_the_owner(reviews, store, esc, clock, sup):
    await _ended(store, "flow", "rejected", clock.t - 10)  # before the switch went on: not counted
    await reviews.turn_on()
    for state in ("rejected", "passed"):
        await _ended(store, "flow", state, clock.t)
    _, page = await proposal(store, esc)
    assert await held(store, page)  # two so far
    await _ended(store, "flow", "approved", clock.t)  # an approval does not count
    await _ended(store, "flow", "passed", clock.t)
    pid, page = await proposal(store, esc)
    assert not await held(store, page) and await store.review_for("proposal", pid) is None
    _, other = await proposal(store, esc, slug="other")  # another workflow is still reviewed
    assert await held(store, other)
    await reviews.turn_off("dogs are back in")
    clock.t += 1
    await reviews.turn_on()  # a fresh start
    _, page = await proposal(store, esc)
    assert await held(store, page)


async def test_the_packet_is_told_the_earlier_endings(reviews, store, esc, manager, clock, reviewer, monkeypatch):
    seen = []

    async def build(review, **kw):
        seen.append(kw["earlier"])
        return packet()

    monkeypatch.setattr(reviews_mod, "build_packet", build)
    await reviews.turn_on()
    await _ended(store, "flow", "rejected", clock.t)
    _, _, rid = await request("test", store, esc, manager)
    reviewer.verdict = verdict("pass", ["unsure"])
    await reviews.run(rid)
    assert seen[0] == {"rejected": 1, "passed": 0}


async def test_a_waiting_review_the_owner_decided_ends_owner_at_once(reviews, store, esc, manager, clock, tg):
    await reviews.turn_on()
    tid, page = await a_test(store, esc)
    rid = (await store.review_for("test", tid))["id"]
    await store.test_update(tid, status="rejected", via="telegram")
    await reviews.tick()  # well within the ten minutes
    r = await store.review_get(rid)
    assert r["state"] == "owner" and r["note"] == "the owner decided first"
    # a request the system ended (not the owner) still waits for the timer
    tid, _ = await a_test(store, esc)
    await store.test_update(tid, status="error", via="system")
    await reviews.tick()
    assert (await store.review_for("test", tid))["state"] == "waiting"


# -- re-review: a swapped live node, a burst, what counts, sites ----------------


async def test_a_node_swapped_before_it_asks_is_not_taken(reviews, store, esc, manager):
    await reviews.turn_on()
    live = await a_run(store, manager)  # free now; the running instance launched before the apply
    aid, page = await _write_then(store, esc, live, applied_running=True)
    assert not await held(store, page) and await store.review_for("write", aid) is None


async def test_applied_since_launch_reads_the_launch_of_that_iteration(store):
    run = await store.create_run(Workflow(name="flow", slug="flow", nodes=[], edges=[]))

    async def ev(type_, node_id=None, iteration=None):
        await store.append(RunEvent(seq=0, run_id=run.id, ts=1.0, type=type_, node_id=node_id,
                                    iteration=iteration, payload={}))
        return (await store.events(run.id))[-1].seq

    await ev("node_started", "n", 0)
    await ev("workflow_applied")
    await ev("node_started", "n", 1)
    request = await ev("write_approval_requested", "n", 1)
    assert not await store.applied_since_launch(run.id, "n", 1, request)  # iteration 1 launched after it
    assert await store.applied_since_launch(run.id, "n", 0, request)
    assert await store.applied_since_launch(run.id, "tool", None, request)  # no launch on record


async def test_a_burst_taken_at_zero_still_stops_at_three(reviews, store, esc, manager, clock, reviewer):
    await reviews.turn_on()
    refs = [await request("test", store, esc, manager) for _ in range(2)]
    for state in ("rejected", "rejected"):
        await _ended(store, "flow", state, clock.t)
    await _ended(store, "flow", "passed", clock.t)
    await store.review_set((await store.reviews_recent(1))[0]["id"], own_pass=1)
    _, page, rid = refs[0]
    out = await reviews.run(rid)
    assert out["state"] == "returned" and out["note"] == reviews_mod.TOO_MANY
    assert not await held(store, page) and reviews.tester.calls == []


async def test_only_rejects_and_the_reviewers_own_passes_count(reviews, store, esc, manager, clock, reviewer):
    await reviews.turn_on()
    for _ in range(3):
        await _ended(store, "flow", "passed", clock.t, own=False)  # TeamAI's passes: a failure, a changed request
    assert await reviews.endings("flow") == {"rejected": 0, "passed": 0}
    reviewer.verdict = verdict("pass", ["unsure"])  # the reviewer's own pass
    _, _, rid = await request("test", store, esc, manager)
    assert (await reviews.run(rid))["own_pass"] == 1
    reviewer.verdict = verdict("pass", ["x"], note="the reviewer did not answer: boom")  # TeamAI's
    _, _, rid = await request("test", store, esc, manager)
    assert (await reviews.run(rid))["own_pass"] == 0
    assert await reviews.endings("flow") == {"rejected": 0, "passed": 1}


class FakeServices:
    def __init__(self):
        self.entries = {"free": SimpleNamespace(price=None), "paid": SimpleNamespace(price=0.5),
                        "keyed": SimpleNamespace(price=None)}

    def find_local(self, sid):
        return object() if sid == "ollama" else None

    def find(self, sid):
        return self.entries.get(sid)

    def key_of(self, sid):
        return "KEYED_KEY" if sid == "keyed" else None

    def provider_of(self, sid):
        return None


@pytest.mark.parametrize("service,taken", [("free", True), ("ollama", True), ("paid", False), ("keyed", False),
                                           ("missing", False)])
async def test_a_sites_proposal_follows_the_money_rule(reviews, store, esc, service, taken):
    reviews.proposals.services = FakeServices()
    await reviews.turn_on()
    _, page = await proposal(store, esc, kind="sites", body={"service": service, "sites": ["a.example"],
                                                               "reason": "r"})
    assert await held(store, page) is taken
    if service in ("paid", "keyed"):
        await store.set_limits("flow", 5.0, None, "test")
        _, page = await proposal(store, esc, kind="sites", body={"service": service, "sites": ["b.example"],
                                                                   "reason": "r"})
        assert await held(store, page)
