import asyncio
import json
import sys

import pytest

import app.library.node as node_mod
from sandbox_fake import _keys
from app.config import Settings
from app.engine.runner import RunManager
from app.library.node import DraftNodeType, LibraryNodeType
from app.library.node_tests import SITES_CHECK, TestRequest
from app.library.store import LibraryStore
from app.library.tester import TEST_END, UNREVIEWED, Tester, TestError
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.services.catalog import ServiceCatalog
from app.services.sites import PYPI_SITES
from app.store.runs import RunStore
from app.store.secrets import SecretStore
from test_spec import make

SERVICES = """services:
  free-api: {charge: unit, unit: call, sites: [example.com]}
  paid-api: {title: Paid API, charge: unit, unit: call, price: 0.5, sites: [api.example.com]}
  keyed-api: {charge: unit, unit: call, key: API_KEY, sites: [example.com]}
"""
SLUG = "wf"


class FakeEnvs:
    def __init__(self):
        self.asked = []

    async def ensure(self, packages, *, hosts=None):
        self.asked.append((packages, hosts))
        return sys.executable


class FakeEscalations:
    def __init__(self):
        self.opened, self.closed = [], []

    async def open(self, slug, text, run_id=None, *, kind="page", ref=None, interval_s=None):
        self.opened.append({"slug": slug, "text": text, "kind": kind, "ref": ref})
        return len(self.opened)

    async def close_ref(self, kind, ref, via):
        self.closed.append((kind, ref, via))


class FakeWake:
    def __init__(self):
        self.woken = []

    async def enqueue(self, slug, run_id, port, iteration, value, mode):
        self.woken.append({"slug": slug, "run_id": run_id, "port": port, "iteration": iteration,
                           "value": value, "mode": mode})
        return len(self.woken)


class World:
    async def open(self, tmp_path):
        path = tmp_path / "services.yaml"
        path.write_text(SERVICES)
        self.services = ServiceCatalog(path, tmp_path / "none.yaml")
        self.store = RunStore(tmp_path / "runs.sqlite")
        await self.store.open()
        self.registry = Registry()
        self.secrets = SecretStore(tmp_path / "secrets.json")
        self.envs = FakeEnvs()
        self.library = LibraryStore(tmp_path / "lib")
        self.manager = RunManager(self.registry, self.store, Catalog(Settings().models_yaml), _keys(), self.services)
        self.escalations = FakeEscalations()
        self.manager.escalations = self.escalations
        self.wake = FakeWake()
        self.tester = Tester(self.store, self.manager, self.registry, self.library, self.envs, self.secrets,
                             self.services, self.escalations, self.wake)
        return self

    async def close(self):
        await self.manager.shutdown()
        await self.tester.settle()
        await self.store.close()


@pytest.fixture
async def w(tmp_path):
    world = await World().open(tmp_path)
    try:
        yield world
    finally:
        await world.close()


def spec(**over):
    base = dict(name="probe", title="Probe", inputs=[{"name": "x", "description": "a number"}],
                outputs=[{"name": "y"}], code="y = inputs['x'] * 2")
    return make(**{**base, **over})


def request(target=None, inputs=None, expected=None, **over):
    return TestRequest.model_validate({
        "target": target or {"spec": spec().model_dump()}, "inputs": {"x": 2} if inputs is None else inputs,
        "expected": expected or {"y": {"equals": 4}}, **over,
    })


def draft(**over):
    return {"spec": spec(**over).model_dump()}


async def done(w, id):
    await w.tester.settle()
    return await w.tester.get(id)


async def test_free_draft_runs_at_once_and_passes(w):
    started = await w.tester.submit(SLUG, request())
    assert started == {"id": started["id"], "status": "running"}
    row = await done(w, started["id"])
    assert row["status"] == "passed"
    assert row["outputs"] == {"y": 4}
    assert row["checks"] == [{"output": "y", "expected": {"equals": 4}, "actual": 4, "ok": True, "note": ""}]
    assert row["reached"] == [] and row["error"] is None and row["finished_at"] is not None
    run = await w.store.get_run(row["run_id"])
    assert run.kind == "test" and run.status == "completed"
    assert [n["id"] for n in run.workflow_snapshot["nodes"]] == ["test"]
    assert run.workflow_snapshot["nodes"][0]["type"] == f"draft:{started['id']}"
    assert w.wake.woken == [{"slug": SLUG, "run_id": row["run_id"], "port": TEST_END, "iteration": None,
                             "value": {"test_id": started["id"], "status": "passed"}, "mode": "edit"}]
    assert w.escalations.opened == []
    assert w.envs.asked == [([], list(PYPI_SITES))]  # a draft's packages come only from PyPI


async def test_free_draft_with_wrong_output_fails_with_checks(w):
    started = await w.tester.submit(SLUG, request(expected={"y": {"equals": 5}}))
    row = await done(w, started["id"])
    assert row["status"] == "failed"
    assert row["checks"] == [{"output": "y", "expected": {"equals": 5}, "actual": 4, "ok": False,
                              "note": "not equal"}]
    assert w.wake.woken[0]["value"] == {"test_id": started["id"], "status": "failed"}


async def test_keyed_draft_waits_for_approval(w):
    started = await w.tester.submit(SLUG, request(target=draft(secrets=["TOKEN"])))
    assert started["status"] == "waiting"
    row = await w.tester.get(started["id"])
    assert row["status"] == "waiting" and row["run_id"] is None
    [page] = w.escalations.opened
    assert page["kind"] == "test" and page["ref"] == started["id"] and page["slug"] == SLUG
    assert "Probe" in page["text"] and "Keys: TOKEN." in page["text"]
    assert page["text"].endswith(f"Budget and ceiling of {SLUG} apply.")
    assert await w.store.list_runs(SLUG) == [] and w.wake.woken == []


async def test_paid_service_waits_for_approval(w):
    started = await w.tester.submit(SLUG, request(target=draft(services=["paid-api"], network=True)))
    assert started["status"] == "waiting"
    assert w.tester.approval_needed(spec(services=["paid-api"])) == {"keys": [], "services": ["paid-api"]}
    assert w.tester.approval_needed(spec(services=["free-api"])) is None
    assert w.tester.approval_needed(spec(services=["keyed-api"])) == {"keys": ["API_KEY"], "services": ["keyed-api"]}
    [page] = w.escalations.opened
    assert "Paid API, $0.50 per call, sites: api.example.com" in page["text"]
    assert "Keys: none." in page["text"]
    assert await w.store.list_runs(SLUG) == []


async def test_approval_text_fits_the_phone_page(w):
    from app.library.proposals import PAGE_RESERVE
    from app.operator.escalation import MAX_TEXT
    many = spec(secrets=[f"K{i:03}_" + "X" * 40 for i in range(60)], title="T" * 500)
    need = w.tester.approval_needed(many)
    text = w.tester._approval_text(SLUG, many, need)
    assert len(f"[{SLUG}] {text}") + PAGE_RESERVE <= MAX_TEXT
    assert text.endswith(f"Budget and ceiling of {SLUG} apply.")
    assert UNREVIEWED in text and f"Keys: {', '.join(many.secrets)}. " in text  # never clipped


async def test_approval_text_says_the_code_is_unreviewed_and_what_returns(w):
    assert UNREVIEWED == "Unreviewed code. Its outputs and log go back to the Operator."
    await w.tester.submit(SLUG, request(target=draft(secrets=["TOKEN"])))
    [page] = w.escalations.opened
    assert UNREVIEWED in page["text"]


async def test_approval_text_clips_services_never_the_warning_or_the_keys(w):
    from app.library.proposals import PAGE_RESERVE
    from app.operator.escalation import MAX_TEXT
    keys = [f"K{i:03}_" + "X" * 58 for i in range(50)]  # about 3200 characters of key names
    many = spec(secrets=keys, services=["paid-api"] * 1 + ["keyed-api", "free-api"], title="T" * 500)
    text = w.tester._approval_text(SLUG, many, w.tester.approval_needed(many))
    assert len(f"[{SLUG}] {text}") + PAGE_RESERVE <= MAX_TEXT
    assert UNREVIEWED in text and all(k in text for k in [*keys, "API_KEY"])
    assert text.endswith(f"Budget and ceiling of {SLUG} apply.")


async def test_a_test_whose_keys_cannot_fit_the_page_is_refused(w):
    keys = [f"K{i:03}_" + "X" * 58 for i in range(70)]
    with pytest.raises(TestError, match="too many keys or ports to show on one page"):
        await w.tester.submit(SLUG, request(target=draft(secrets=keys)))
    assert await w.store.test_list(SLUG) == [] and w.escalations.opened == []


async def test_approved_test_gets_its_keys(w):
    w.secrets.set("TOKEN", "tok-123456")
    code = "y = secrets['TOKEN'] == 'tok-123456'"
    started = await w.tester.submit(SLUG, request(target=draft(secrets=["TOKEN"], code=code),
                                                  expected={"y": {"equals": True}}))
    assert await w.tester.decide(started["id"], True, "telegram") is True
    row = await done(w, started["id"])
    assert row["status"] == "passed" and row["via"] == "telegram" and row["decided_at"] is not None
    assert w.escalations.closed == [("test", started["id"], "telegram")]
    assert [x["value"]["status"] for x in w.wake.woken] == ["passed"]


async def test_rejected_test_never_runs(w):
    started = await w.tester.submit(SLUG, request(target=draft(secrets=["TOKEN"])))
    assert await w.tester.decide(started["id"], False, "telegram") is True
    row = await done(w, started["id"])
    assert row["status"] == "rejected" and row["run_id"] is None and row["finished_at"] is not None
    assert await w.store.list_runs(SLUG) == []
    assert w.escalations.closed == [("test", started["id"], "telegram")]
    assert w.wake.woken == [{"slug": SLUG, "run_id": "", "port": TEST_END, "iteration": None,
                             "value": {"test_id": started["id"], "status": "rejected"}, "mode": "edit"}]


async def test_a_reviewers_reject_reason_is_stored_and_reaches_the_operator(w):
    started = await w.tester.submit(SLUG, request(target=draft(secrets=["TOKEN"])))
    why = "Rejected by the reviewer: it sends the key to a site the goal never names"
    assert await w.tester.decide(started["id"], False, "super", why) is True
    row = await done(w, started["id"])
    assert row["status"] == "rejected" and row["via"] == "super" and row["error"] == why
    assert w.wake.woken[0]["value"] == {"test_id": started["id"], "status": "rejected", "reason": why}


async def test_stale_decision_is_ignored(w):
    started = await w.tester.submit(SLUG, request(target=draft(secrets=["TOKEN"])))
    assert await w.tester.decide(started["id"], False, "telegram") is True
    before = await w.tester.get(started["id"])
    assert await w.tester.decide(started["id"], True, "owner") is False
    assert await w.tester.decide(started["id"], False, "owner") is False
    assert await w.tester.decide(9999, True, "owner") is False
    assert await done(w, started["id"]) == before
    assert await w.store.list_runs(SLUG) == [] and len(w.wake.woken) == 1


async def test_unapproved_draft_never_sees_a_key(w, monkeypatch):
    monkeypatch.delenv("API_KEY", raising=False)
    w.secrets.set("API_KEY", "key-abcdef")
    code = "import os\ny = [sorted(globals().get('secrets') or {}), os.environ.get('API_KEY')]"
    started = await w.tester.submit(SLUG, request(target=draft(code=code), expected={"y": {"equals": [[], None]}}))
    assert (await done(w, started["id"]))["status"] == "passed"

    # Built without keys, even a draft of a keyed service gets none (and does not ask for one).
    t = DraftNodeType(spec(code=code, services=["keyed-api"]), 99, w.envs, w.secrets, w.services, keys=False)

    class Ctx:
        goal = None
        node_id = "test"

        def log(self, msg, level="info"):
            pass

        def warn(self, msg):
            pass

        def cancelled(self):
            return False

    assert await t.run(Ctx(), {"x": 1}, t.Config()) == {"y": [[], None]}
    keyed = DraftNodeType(spec(code=code, services=["keyed-api"]), 98, w.envs, w.secrets, w.services, keys=True)
    assert (await keyed.run(Ctx(), {"x": 1}, keyed.Config()))["y"][0] == ["API_KEY"]


def _capture(monkeypatch, out=None):
    calls = []

    async def fake_run_python(code, inputs, outputs, timeout_s, **kw):
        calls.append(kw)
        return out or {"y": 4}

    monkeypatch.setattr(node_mod, "run_python", fake_run_python)
    return calls


async def test_a_draft_asking_for_this_machines_ports_waits_and_names_them(w, monkeypatch):
    calls = _capture(monkeypatch)
    started = await w.tester.submit(SLUG, request(target=draft(network=True, host_ports=[11434, 6379])))
    assert started["status"] == "waiting"
    [page] = w.escalations.opened
    assert page["kind"] == "test" and page["ref"] == started["id"]
    assert "This machine's ports: 6379, 11434. " in page["text"] and UNREVIEWED in page["text"]
    assert "Home network" not in page["text"]
    await w.tester.settle()
    assert calls == [] and await w.store.list_runs(SLUG) == []
    assert w.tester.approval_needed(spec(network=True, lan=True), draft=True) == {
        "keys": [], "services": [], "lan": True, "host_ports": []}
    # A library version was approved with its grants: they need no approval again.
    assert w.tester.approval_needed(spec(network=True, lan=True)) is None


async def test_a_draft_asking_for_the_home_network_names_it(w):
    await w.tester.submit(SLUG, request(target=draft(network=True, lan=True)))
    [page] = w.escalations.opened
    assert "Home network. " in page["text"] and "This machine's ports" not in page["text"]


async def test_a_draft_given_ports_or_home_network_says_its_internet_is_open(w):
    await w.tester.submit(SLUG, request(target=draft(network=True, host_ports=[8188])))
    [page] = w.escalations.opened
    assert "Open internet, not only its sites. " in page["text"]


async def test_a_sites_only_draft_does_not_claim_open_internet(w):
    await w.tester.submit(SLUG, request(target=draft(network=True, secrets=["TOKEN"])))
    [page] = w.escalations.opened
    assert "Open internet" not in page["text"]


async def test_the_ports_and_home_network_lines_are_never_clipped(w):
    from app.library.proposals import PAGE_RESERVE
    from app.operator.escalation import MAX_TEXT
    ports = list(range(20000, 20300))
    asks = spec(network=True, lan=True, host_ports=ports, secrets=["TOKEN"], services=["paid-api", "keyed-api"])
    text = w.tester._approval_text(SLUG, asks, w.tester.approval_needed(asks, draft=True))
    assert len(f"[{SLUG}] {text}") + PAGE_RESERVE <= MAX_TEXT
    assert "Home network. " in text and f"This machine's ports: {', '.join(map(str, ports))}. " in text
    assert UNREVIEWED in text and "TOKEN" in text and "API_KEY" in text
    with pytest.raises(TestError, match="too many keys or ports to show on one page"):
        await w.tester.submit(SLUG, request(target=draft(network=True, host_ports=list(range(20000, 21000)))))
    assert await w.store.test_list(SLUG) == []


async def test_an_approved_draft_runs_with_exactly_what_it_asked_for(w, monkeypatch):
    from app.library.node_tests import spec_hash
    calls = _capture(monkeypatch)
    asks = spec(network=True, lan=True, host_ports=[11434])
    started = await w.tester.submit(SLUG, request(target={"spec": asks.model_dump()}))
    assert await w.tester.decide(started["id"], True, "canvas") is True
    row = await done(w, started["id"])
    assert row["status"] == "passed", row
    [kw] = calls
    assert kw["network"] is True and kw["lan"] is True and kw["host_ports"] == [11434]
    assert "hosts" not in kw and "on_reach" not in kw  # the approved-node path, not the sites proxy
    assert kw["secrets"] == {}  # only keys it declared: none
    assert row["reached"] is None and row["granted"] == {"lan": True, "host_ports": [11434]}
    assert [c["output"] for c in row["checks"]] == ["y"]  # no (sites) check
    assert row["spec_hash"] == spec_hash(asks)  # over the spec as asked: propose_node accepts it


async def test_a_rejected_draft_with_ports_never_runs(w, monkeypatch):
    calls = _capture(monkeypatch)
    started = await w.tester.submit(SLUG, request(target=draft(network=True, host_ports=[11434])))
    assert await w.tester.decide(started["id"], False, "telegram") is True
    assert await w.tester.decide(started["id"], True, "canvas") is False  # a stale tap does nothing
    await w.tester.settle()
    row = await w.tester.get(started["id"])
    assert row["status"] == "rejected" and row["run_id"] is None and row["granted"] is None
    assert calls == [] and await w.store.list_runs(SLUG) == []


async def test_a_draft_with_ports_cannot_have_its_sites_checked(w):
    with pytest.raises(TestError, match="sites"):
        await w.tester.submit(SLUG, request(target=draft(network=True, host_ports=[11434]), sites=["example.com"]))
    assert await w.store.test_list(SLUG) == []


async def test_a_free_draft_that_asks_for_neither_stays_sites_only(w, monkeypatch):
    calls = _capture(monkeypatch)
    started = await w.tester.submit(SLUG, request(target=draft(network=True, services=["free-api"])))
    assert started["status"] == "running" and w.escalations.opened == []
    row = await done(w, started["id"])
    [kw] = calls
    assert kw["hosts"] == ["example.com"] and kw["lan"] is False and kw["host_ports"] == []
    assert row["reached"] == [] and row["granted"] is None


@pytest.mark.real_sandbox
async def test_an_approved_draft_reaches_a_port_of_this_machine(w, tmp_path):
    import secrets as secrets_mod
    import subprocess

    import app.sandbox
    from app.sandbox import get_sandbox, set_sandbox
    tag = secrets_mod.token_hex(4)
    settings = Settings(data_dir=tmp_path / "data", sandbox_slice=f"teamai-sbxtest-{tag}.slice",
                        sandbox_unit_prefix=f"teamai-sbxtest-{tag}-")
    sb = await app.sandbox.start_sandbox(settings)
    if not sb.available:
        pytest.skip(f"sandbox unavailable: {sb.reason}")

    async def greet(reader, writer):
        writer.write(b"hello from the host")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(greet, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    code = ("import socket\n"
            f"s = socket.create_connection(('127.0.0.1', {port}), timeout=10)\n"
            "y = s.recv(100).decode()\n")
    previous = get_sandbox()
    set_sandbox(sb)
    try:
        started = await w.tester.submit(SLUG, request(
            target=draft(network=True, host_ports=[port], code=code), inputs={},
            expected={"y": {"equals": "hello from the host"}}))
        assert started["status"] == "waiting"
        assert await w.tester.decide(started["id"], True, "canvas") is True
        row = await done(w, started["id"])
    finally:
        set_sandbox(previous)
        server.close()
        await server.wait_closed()
        await sb.sweep()
        subprocess.run(["systemctl", "--user", "stop", sb.slice], capture_output=True)
    assert row["status"] == "passed", (row["error"], row["log"], row["checks"])


async def test_draft_network_gets_only_its_sites(w, monkeypatch):
    calls = []

    async def fake_run_python(code, inputs, outputs, timeout_s, **kw):
        calls.append(kw)
        return {"y": 4}

    monkeypatch.setattr(node_mod, "run_python", fake_run_python)
    started = await w.tester.submit(SLUG, request(target=draft(network=True, services=["free-api"])))
    assert (await done(w, started["id"]))["status"] == "passed"
    [kw] = calls
    assert kw["hosts"] == ["example.com"]
    assert kw["network"] is False and kw["lan"] is False and kw["host_ports"] == []
    # A draft without network has none at all, and no proxy.
    started = await w.tester.submit(SLUG, request())
    await done(w, started["id"])
    assert "hosts" not in calls[1] and calls[1]["network"] is False


async def test_reached_is_recorded_and_unexpected_site_fails(w, monkeypatch):
    reached = [{"host": "example.org", "connections": 1, "bytes_up": 10, "bytes_down": 20}]

    async def fake_run_python(code, inputs, outputs, timeout_s, **kw):
        kw["on_reach"](reached)
        return {"y": 4}

    monkeypatch.setattr(node_mod, "run_python", fake_run_python)
    started = await w.tester.submit(SLUG, request(target=draft(network=True, services=["free-api"]),
                                                  sites=["example.com"]))
    row = await done(w, started["id"])
    assert row["status"] == "failed" and row["reached"] == reached
    y, sites = row["checks"]
    assert y["ok"] is True
    assert sites["output"] == SITES_CHECK and sites["ok"] is False and sites["actual"] == ["example.org"]


async def test_node_failure_ends_the_test_as_error(w):
    started = await w.tester.submit(SLUG, request(target=draft(code="print('working')\nraise RuntimeError('boom')")))
    row = await done(w, started["id"])
    assert row["status"] == "error" and "boom" in row["error"]
    assert row["checks"] is None and row["outputs"] is None
    assert "working" in row["log"]
    assert [x["value"] for x in w.wake.woken] == [{"test_id": started["id"], "status": "error"}]
    assert (await w.store.get_run(row["run_id"])).status == "failed"


async def test_fourth_open_test_is_refused(w):
    for _ in range(3):
        assert (await w.tester.submit(SLUG, request(target=draft(secrets=["TOKEN"]))))["status"] == "waiting"
    with pytest.raises(TestError, match="3 tests"):
        await w.tester.submit(SLUG, request())
    assert (await w.tester.submit("other", request()))["status"] == "running"  # per workflow


async def test_bad_inputs_and_expected_are_refused(w):
    with pytest.raises(TestError, match="no input z"):
        await w.tester.submit(SLUG, request(inputs={"z": 1}))
    with pytest.raises(TestError, match="no output nope"):
        await w.tester.submit(SLUG, request(expected={"nope": {"present": True}}))
    with pytest.raises(TestError, match="256 KB"):
        await w.tester.submit(SLUG, request(inputs={"x": "a" * (256 * 1024)}))
    with pytest.raises(TestError, match="no version 3"):
        await w.tester.submit(SLUG, request(target={"library": {"name": "probe", "version": 3}}))
    assert await w.store.test_list(SLUG) == []


async def test_big_outputs_are_stored_clipped_after_matching(w):
    code = "y = 'a' * (300 * 1024)"
    started = await w.tester.submit(SLUG, request(target=draft(code=code),
                                                  expected={"y": {"matches": "a+"}}))
    row = await done(w, started["id"])
    assert row["status"] == "passed"
    assert len(json.dumps(row["outputs"])) <= 256 * 1024 and row["outputs"]["y"]["size"] > 300 * 1024
    assert len(json.dumps(row["checks"])) <= 256 * 1024


async def test_library_version_test_runs_the_approved_type(w):
    version = w.library.add(spec(code="y = inputs['x'] + 100"), proposal=None, proposed_by="o",
                            proposed_at=1.0, approved_by="o")
    w.registry.register_library(LibraryNodeType(version, w.envs, w.secrets, w.services))
    started = await w.tester.submit(SLUG, request(target={"library": {"name": "probe", "version": 1}},
                                                  expected={"y": {"equals": 102}}, sites=["example.com"]))
    row = await done(w, started["id"])
    assert row["status"] == "passed" and row["reached"] is None
    assert [c["output"] for c in row["checks"]] == ["y"]  # an approved network is not recorded
    run = await w.store.get_run(row["run_id"])
    assert run.workflow_snapshot["nodes"][0]["type"] == "lib:probe@1"
    assert w.envs.asked == [([], None)]  # its approved environment, as in a workflow run


async def test_test_runs_show_in_history_as_tests(w):
    started = await w.tester.submit(SLUG, request())
    row = await done(w, started["id"])
    [run] = await w.store.list_runs(SLUG)
    assert run.id == row["run_id"] and run.kind == "test"
    assert row["cost"] == 0.0
    with pytest.raises(KeyError):
        w.registry.get(f"draft:{started['id']}")  # the draft was this run's alone


async def test_prune_keeps_recent_and_proposed_tests(w, tmp_path):
    old = await w.store.test_add(SLUG, {"a": 1}, None, "passed")
    proposed = await w.store.test_add(SLUG, {"a": 2}, None, "passed")
    await w.store.proposal_add(SLUG, "node", {"test_id": proposed}, None)
    await w.store.proposal_add(SLUG, "node", {"spec": {}}, None)  # a proposal without a test
    w.tester.clock = lambda: 10 ** 12  # long after both were made
    assert await w.tester.prune() == 1
    assert await w.store.test_get(old) is None and await w.store.test_get(proposed) is not None


def test_the_app_routes_a_test_tap_to_the_tester(client):
    tester, esc = client.app.state.tester, client.app.state.escalations

    async def submit():
        return await tester.submit(SLUG, request(target=draft(secrets=["TOKEN"])))

    started = client.portal.call(submit)
    assert started["status"] == "waiting"
    assert client.portal.call(esc.on_callback, f"tst:r:{started['id']}") == "Rejected"
    assert client.portal.call(tester.get, started["id"])["status"] == "rejected"
    assert client.portal.call(esc.on_callback, f"tst:a:{started['id']}") == "Already decided"


async def test_a_test_left_running_by_a_restart_ends_as_an_error(w):
    stuck = await w.store.test_add(SLUG, {"a": 1}, None, "running")
    await w.store.test_update(stuck, run_id="r1")
    waiting = await w.store.test_add(SLUG, {"a": 2}, None, "waiting")
    assert await w.store.test_open_count(SLUG) == 2
    assert await w.tester.recover() == 1
    row = await w.tester.get(stuck)
    assert row["status"] == "error" and row["error"] == "TeamAI restarted before the test ended"
    assert row["finished_at"] is not None
    assert (await w.tester.get(waiting))["status"] == "waiting"  # its decision still stands
    assert await w.store.test_open_count(SLUG) == 1
    assert w.wake.woken == [{"slug": SLUG, "run_id": "r1", "port": TEST_END, "iteration": None,
                             "value": {"test_id": stuck, "status": "error"}, "mode": "edit"}]
    assert await w.tester.recover() == 0 and len(w.wake.woken) == 1


async def test_a_failing_page_close_does_not_strand_an_approved_test(w):
    async def broken(kind, ref, via):
        raise RuntimeError("bot down")

    w.escalations.close_ref = broken
    started = await w.tester.submit(SLUG, request(target=draft(secrets=["TOKEN"], code="y = 4")))
    w.secrets.set("TOKEN", "tok-123456")
    assert await w.tester.decide(started["id"], True, "telegram") is True
    row = await done(w, started["id"])
    assert row["status"] == "passed" and row["run_id"] is not None


# --- local services ------------------------------------------------------------


def _local(w, tmp_path, body):
    """Give the world's catalog these local services (the body of a local_services section)."""
    path = tmp_path / "local-services.yaml"
    path.write_text("local_services:\n" + body)
    w.services = ServiceCatalog(tmp_path / "services.yaml", path)
    w.tester.services = w.services
    assert w.services.errors == []


async def test_a_test_of_a_local_service_without_a_test_key_is_refused(w, tmp_path):
    _local(w, tmp_path, "  redis: {address: '127.0.0.1:6379'}\n")
    with pytest.raises(TestError, match="redis has no test key: add one in Settings → Services, or mark it open"):
        await w.tester.submit(SLUG, request(target=draft(services=["redis"])))
    assert await w.store.test_list(SLUG) == [] and w.escalations.opened == []


async def test_a_free_draft_using_a_ready_local_service_starts_at_once(w, tmp_path):
    _local(w, tmp_path, "  redis: {address: '127.0.0.1:6379', tests: open}\n")
    started = await w.tester.submit(SLUG, request(target=draft(services=["redis"])))
    assert started["status"] == "running" and w.escalations.opened == []
    assert (await done(w, started["id"]))["status"] == "passed"
    assert w.tester.approval_needed(spec(services=["redis"]), draft=True) is None


async def test_a_library_version_test_gets_the_test_side(w, tmp_path, monkeypatch):
    _local(w, tmp_path, "  redis: {address: '127.0.0.1:6379', tests: open}\n")
    version = w.library.add(spec(services=["redis"]), proposal=None, proposed_by="o", proposed_at=1.0,
                            approved_by="o")
    w.registry.register_library(LibraryNodeType(version, w.envs, w.secrets, w.services))
    seen = []
    real = w.manager.start

    async def start(wf, **kw):
        seen.append(kw.get("types"))
        return await real(wf, **kw)

    monkeypatch.setattr(w.manager, "start", start)
    started = await w.tester.submit(SLUG, request(target={"library": {"name": "probe", "version": 1}}))
    assert (await done(w, started["id"]))["status"] == "passed"
    [types] = seen
    assert list(types) == ["lib:probe@1"] and types["lib:probe@1"].test is True
    assert w.registry.get("lib:probe@1").test is False  # the registered type is untouched


async def test_a_library_test_without_local_services_uses_the_registered_type(w):
    version = w.library.add(spec(), proposal=None, proposed_by="o", proposed_at=1.0, approved_by="o")
    w.registry.register_library(LibraryNodeType(version, w.envs, w.secrets, w.services))
    seen = []
    real = w.manager.start

    async def start(wf, **kw):
        seen.append(kw.get("types"))
        return await real(wf, **kw)

    w.manager.start = start
    await w.tester.submit(SLUG, request(target={"library": {"name": "probe", "version": 1}}))
    await w.tester.settle()
    assert seen == [None]


async def test_the_approval_page_names_a_port_that_is_a_local_service(w, tmp_path):
    _local(w, tmp_path, "  redis: {title: Cache, address: '127.0.0.1:6379', tests: open}\n")
    await w.tester.submit(SLUG, request(target=draft(network=True, host_ports=[6379, 8188])))
    [page] = w.escalations.opened
    assert "port 6379 is Cache; this test reaches it directly, without its test settings. " in page["text"]
    assert "port 8188 is" not in page["text"]
    assert "local service" not in page["text"]  # not listed: the draft did not ask for it


async def test_the_approval_page_names_the_home_network_services(w, tmp_path):
    _local(w, tmp_path, "  nas: {address: '192.168.1.20:2049', tests: open}\n"
                        "  redis: {address: '127.0.0.1:6379', tests: open}\n")
    await w.tester.submit(SLUG, request(target=draft(network=True, lan=True)))
    [page] = w.escalations.opened
    assert "the home network includes nas; this test reaches it directly, without its test settings. " in page["text"]
    assert "includes redis" not in page["text"]


async def test_the_approval_page_names_a_local_run_key_in_secrets(w, tmp_path):
    _local(w, tmp_path, "  redis: {title: Cache, address: '127.0.0.1:6379', key: REDIS_KEY, test_key: REDIS_TEST, "
                        "tests: key}\n")
    w.secrets.set("REDIS_TEST", "x")
    await w.tester.submit(SLUG, request(target=draft(network=True, secrets=["REDIS_KEY", "OTHER"])))
    [page] = w.escalations.opened
    assert "REDIS_KEY is the key of Cache, not its test key. " in page["text"]
    assert "OTHER is the key" not in page["text"]


async def test_a_local_service_adds_nothing_to_the_approval_but_is_described(w, tmp_path):
    _local(w, tmp_path, "  redis: {title: Cache, address: '127.0.0.1:6379', tests: open}\n")
    assert w.tester._service_text("redis") == "Cache, local service on this machine, tests use its test settings"
    assert w.tester._service_text("nas") .startswith("nas, not in the catalog")


async def test_the_local_overlap_lines_are_never_clipped(w, tmp_path):
    from app.library.proposals import PAGE_RESERVE
    from app.operator.escalation import MAX_TEXT
    _local(w, tmp_path, "  redis: {address: '127.0.0.1:6379', tests: open}\n")
    asks = spec(network=True, host_ports=[6379], secrets=["TOKEN"], services=["paid-api", "keyed-api", "redis"])
    text = w.tester._approval_text(SLUG, asks, w.tester.approval_needed(asks, draft=True))
    assert len(f"[{SLUG}] {text}") + PAGE_RESERVE <= MAX_TEXT
    assert "port 6379 is redis; this test reaches it directly, without its test settings. " in text


async def test_a_waiting_test_carries_its_local_overlaps_for_the_canvas(w, tmp_path):
    _local(w, tmp_path, "  redis: {title: Cache, address: '127.0.0.1:6379', key: REDIS_KEY, test_key: REDIS_TEST, "
                        "tests: key}\n"
                        "  nas: {address: '192.168.1.20:2049', tests: open}\n")
    w.secrets.set("REDIS_TEST", "x")
    sent = await w.tester.submit(SLUG, request(target=draft(network=True, lan=True, host_ports=[6379],
                                                            secrets=["REDIS_KEY"])))
    row = await w.tester.get(sent["id"])
    assert w.tester.overlaps(row["body"]) == [
        "port 6379 is Cache; this test reaches it directly, without its test settings.",
        "REDIS_KEY is the key of Cache, not its test key.",
        "the home network includes nas; this test reaches it directly, without its test settings.",
    ]
    [page] = w.escalations.opened
    assert all(line in page["text"] for line in w.tester.overlaps(row["body"]))


async def test_a_waiting_test_that_cannot_be_read_has_no_overlaps(w):
    assert w.tester.overlaps({"target": {}}) == []
    assert w.tester.overlaps({"target": {"library": {"name": "gone", "version": 3}}}) == []


async def test_a_waiting_test_that_names_no_storage_reads_none(w):
    assert w.tester.storage_reads(SLUG, {"target": {}}) == []


# --- storage -------------------------------------------------------------------


class Gate:
    def __init__(self, texts):
        self.texts = set(texts)

    def is_approved(self, text):
        return text in self.texts


class Workflows:
    def __init__(self, wfs):
        self.wfs = wfs

    def load(self, slug):
        return self.wfs[slug]


def _storage(w, tmp_path, nodes=()):
    """Give the world settings, the builtin Storage type, a workflow of these nodes and a gate approving them."""
    from app.engine.graph import Workflow
    from app.nodes.builtin import register_builtin

    (tmp_path / "tokens").mkdir(exist_ok=True)
    settings = Settings(data_dir=tmp_path / "data", tokens_dir=tmp_path / "tokens")
    register_builtin(w.registry)
    w.manager.settings = settings
    texts = [t for n in nodes for t in w.registry.get(n.type).code_texts(w.registry.parse_config(n.type, n.config))]
    w.manager.code_gate = Gate(texts)
    w.tester.workflows = Workflows({SLUG: Workflow(name="W", slug=SLUG, nodes=list(nodes), edges=[])})
    return settings.data_dir / "test-scratch"


def _photos(tmp_path):
    from app.engine.graph import Node

    media = tmp_path / "media"
    media.mkdir()
    (media / "a.txt").write_text("hello")
    return Node(id="s1", type="storage", title="Photos", config={"kind": "folder", "path": str(media),
                                                                  "access": "read-write"})


def stored(code, ports=("frames",), **over):
    inputs = [{"name": "x", "description": "a number"}] + [
        {"name": p, "type": "storage", "description": "a folder"} for p in ports]
    return spec(inputs=inputs, code=code, **over)


WRITES = "open(inputs['frames'] + '/out.png', 'wb').write(b'png')\ny = inputs['x'] * 2"


async def test_a_test_with_unnamed_storage_runs_at_once_and_lists_what_it_wrote(w, tmp_path):
    scratch = _storage(w, tmp_path)
    started = await w.tester.submit(SLUG, request(target={"spec": stored(WRITES).model_dump()}))
    assert started["status"] == "running" and w.escalations.opened == []
    row = await done(w, started["id"])
    assert row["status"] == "passed", row["error"]
    assert row["written"] == {"frames": [{"name": "out.png", "size": 3}]}
    assert not (scratch / str(started["id"])).exists()
    assert list(scratch.iterdir()) == []  # nor the folder submit checked with


async def test_a_test_without_storage_records_nothing_written(w):
    row = await done(w, (await w.tester.submit(SLUG, request()))["id"])
    assert row["status"] == "passed" and row["written"] is None


async def test_a_test_reading_real_storage_waits_and_the_page_names_it(w, tmp_path):
    photos = _photos(tmp_path)
    _storage(w, tmp_path, [photos])
    code = "y = open(inputs['media'] + '/a.txt').read()"
    req = request(target={"spec": stored(code, ports=("media",)).model_dump()}, expected={"y": {"equals": "hello"}},
                  storage={"media": "s1"})
    started = await w.tester.submit(SLUG, req)
    assert started["status"] == "waiting"
    [page] = w.escalations.opened
    assert "Reads your files: media ← Photos (a folder you chose), read-only. " in page["text"]
    assert str(tmp_path) not in page["text"]  # the path itself is never shown
    assert w.tester.storage_reads(SLUG, req.model_dump(mode="json", by_alias=True, exclude_unset=True)) == [
        {"port": "media", "storage_id": "s1", "title": "Photos", "kind": "folder"}]
    assert await w.tester.decide(started["id"], True, "telegram") is True
    row = await done(w, started["id"])
    assert row["status"] == "passed", row["error"]
    assert row["written"] == {}  # the real folder is read-only: nothing is listed from it


async def test_a_waiting_reads_card_still_names_a_folder_that_can_no_longer_be_given(w, tmp_path):
    from app.engine.graph import Workflow

    _storage(w, tmp_path, [_photos(tmp_path)])
    req = request(target={"spec": stored("y = 1", ports=("media",)).model_dump()}, storage={"media": "s1"})
    body = req.model_dump(mode="json", by_alias=True, exclude_unset=True)
    started = await w.tester.submit(SLUG, req)
    assert started["status"] == "waiting"
    w.tester.workflows = Workflows({SLUG: Workflow(name="W", slug=SLUG, nodes=[], edges=[])})  # node removed
    [read] = w.tester.storage_reads(SLUG, body)
    assert (read["port"], read["storage_id"], read["title"], read["kind"]) == ("media", "s1", "s1", "")
    assert read["problem"] and str(tmp_path) not in read["problem"]


async def test_the_page_says_a_managed_folder_and_the_need_lists_the_reads(w):
    from app.library.test_storage import StorageRead

    s = stored("y = 1", ports=("media",))
    need = w.tester.approval_needed(s, draft=True, reads=[StorageRead("media", "s2", "s2", "managed")])
    assert need["storage"] == [{"port": "media", "storage_id": "s2", "title": "s2", "kind": "managed"}]
    assert "Reads your files: media ← s2 (managed folder), read-only. " in w.tester._approval_text(SLUG, s, need)
    assert w.tester.approval_needed(s, draft=True, reads=[]) is None


async def test_the_scratch_folder_goes_when_the_test_errors(w, tmp_path):
    scratch = _storage(w, tmp_path)
    code = "open(inputs['frames'] + '/half.png', 'wb').write(b'pn')\nraise RuntimeError('boom')"
    started = await w.tester.submit(SLUG, request(target={"spec": stored(code).model_dump()}))
    row = await done(w, started["id"])
    assert row["status"] == "error" and "boom" in row["error"]
    assert row["written"] == {"frames": [{"name": "half.png", "size": 2}]}
    assert not (scratch / str(started["id"])).exists()


async def test_the_scratch_folder_goes_when_the_test_is_stopped(w, tmp_path):
    scratch = _storage(w, tmp_path)
    code = "import time\nopen(inputs['frames'] + '/a', 'w').write('1')\ntime.sleep(30)\ny = 4"
    started = await w.tester.submit(SLUG, request(target={"spec": stored(code).model_dump()}))
    folder = scratch / str(started["id"]) / "frames"
    for _ in range(200):
        if (folder / "a").exists():
            break
        await asyncio.sleep(0.05)
    row = await w.tester.get(started["id"])
    await w.manager.stop(row["run_id"])
    row = await done(w, started["id"])
    assert row["status"] == "error" and row["written"] == {"frames": [{"name": "a", "size": 1}]}
    assert not (scratch / str(started["id"])).exists()


async def test_the_scratch_folder_goes_when_a_test_cannot_start(w, tmp_path, monkeypatch):
    scratch = _storage(w, tmp_path)

    async def broken(wf, **kw):
        raise RuntimeError("no runs today")

    monkeypatch.setattr(w.manager, "start", broken)
    started = await w.tester.submit(SLUG, request(target={"spec": stored(WRITES).model_dump()}))
    assert started["status"] == "error"
    row = await w.tester.get(started["id"])
    assert row["written"] == {"frames": []}
    assert list(scratch.iterdir()) == []


async def test_recover_removes_leftover_scratch(w, tmp_path):
    scratch = _storage(w, tmp_path)
    (scratch / "99" / "frames").mkdir(parents=True)
    (scratch / "99" / "frames" / "left.png").write_bytes(b"x")
    await w.tester.recover()
    assert not scratch.exists()


async def test_a_library_version_test_gets_its_storage(w, tmp_path):
    scratch = _storage(w, tmp_path)
    version = w.library.add(stored(WRITES), proposal=None, proposed_by="o", proposed_at=1.0, approved_by="o")
    w.registry.register_library(LibraryNodeType(version, w.envs, w.secrets, w.services))
    started = await w.tester.submit(SLUG, request(target={"library": {"name": "probe", "version": 1}}))
    row = await done(w, started["id"])
    assert row["status"] == "passed", row["error"]
    assert row["written"] == {"frames": [{"name": "out.png", "size": 3}]}
    assert not (scratch / str(started["id"])).exists()
    assert w.registry.get("lib:probe@1").storage_override is None  # the registered type is untouched


async def test_unknown_storage_port_is_refused_before_storing(w, tmp_path):
    scratch = _storage(w, tmp_path, [_photos(tmp_path)])
    target = {"spec": stored(WRITES).model_dump()}
    with pytest.raises(TestError) as e:
        await w.tester.submit(SLUG, request(target=target, storage={"nope": "s1"}))
    assert str(e.value) == "Probe has no Storage port nope"
    with pytest.raises(TestError) as e:
        await w.tester.submit(SLUG, request(target=target, storage={"frames": "zz"}))
    assert str(e.value) == "zz is not a Storage node of this workflow"
    assert await w.store.test_list(SLUG) == [] and w.escalations.opened == []
    assert not scratch.exists() or list(scratch.iterdir()) == []


async def test_a_workflow_that_cannot_be_read_is_not_called_missing(w, tmp_path):
    _storage(w, tmp_path, [_photos(tmp_path)])
    target = {"spec": stored("y = 1", ports=("media",)).model_dump()}

    class Broken:
        def load(self, slug):
            raise ValueError("corrupt json")

    w.tester.workflows = Broken()
    with pytest.raises(TestError) as e:
        await w.tester.submit(SLUG, request(target=target, storage={"media": "s1"}))
    assert str(e.value) == "the workflow could not be read"

    class Missing:
        def load(self, slug):
            raise FileNotFoundError(slug)

    w.tester.workflows = Missing()
    with pytest.raises(TestError) as e:
        await w.tester.submit(SLUG, request(target=target, storage={"media": "s1"}))
    assert str(e.value) == "s1 is not a Storage node of this workflow"
    w.tester.workflows = None
    with pytest.raises(TestError) as e:
        await w.tester.submit(SLUG, request(target=target, storage={"media": "s1"}))
    assert str(e.value) == "the workflow could not be read"


async def test_a_scratch_folder_the_node_locked_goes_with_the_test(w, tmp_path):
    scratch = _storage(w, tmp_path)
    code = ("import os\nd = inputs['frames'] + '/locked'\nos.mkdir(d)\nopen(d + '/a', 'w').write('1')\n"
            "os.chmod(d, 0)\ny = inputs['x'] * 2")
    started = await w.tester.submit(SLUG, request(target={"spec": stored(code).model_dump()}))
    row = await done(w, started["id"])
    assert row["status"] == "passed", row["error"]
    assert not (scratch / str(started["id"])).exists()


async def test_a_scratch_folder_that_cannot_be_made_refuses_the_test(w, tmp_path):
    base = _storage(w, tmp_path)
    base.parent.mkdir(parents=True, exist_ok=True)
    base.write_text("a file in the way")
    with pytest.raises(TestError, match="storage frames: the scratch folder cannot be made"):
        await w.tester.submit(SLUG, request(target={"spec": stored("y = 1").model_dump()}))


async def test_reading_the_card_makes_no_scratch_and_survives_any_error(w, tmp_path, monkeypatch):
    base = _storage(w, tmp_path, [_photos(tmp_path)])
    s = stored("y = 1", ports=("media", "frames"))
    body = request(target={"spec": s.model_dump()}, storage={"media": "s1"}).model_dump(
        mode="json", by_alias=True, exclude_unset=True)
    assert [r["port"] for r in w.tester.storage_reads(SLUG, body)] == ["media"]
    assert not base.exists()  # the unnamed port got no scratch

    def boom(*a, **k):
        raise OSError("disk on fire")

    monkeypatch.setattr(w.tester, "_resolve_storage", boom)
    [read] = w.tester.storage_reads(SLUG, body)
    assert read["port"] == "media" and "disk on fire" in read["problem"]


async def test_a_test_reading_a_server_storage_fetches_its_copy_first(w, tmp_path):
    import json

    from app.deployer.folders import snapshot_dir
    from app.engine.graph import Node

    node = Node(id="s1", type="storage", title="Embargo",
                config={"kind": "server", "server": "srv", "folder": "c", "cap_gb": 1})
    _storage(w, tmp_path, [node])
    calls = []

    class Folders:
        async def ensure(self, server, folder, cap):
            calls.append((server, folder, cap))
            snap = snapshot_dir(w.manager.settings, server, folder)
            (snap / "v-1").mkdir(parents=True, exist_ok=True)
            (snap / "v-1" / "a.txt").write_text("hello")
            (snap / "state.json").write_text(json.dumps({"fingerprint": {}, "version": "v-1"}))

    w.manager.server_folders = Folders()
    code = "y = open(inputs['media'] + '/a.txt').read()"
    req = request(target={"spec": stored(code, ports=("media",)).model_dump()}, expected={"y": {"equals": "hello"}},
                  storage={"media": "s1"})
    started = await w.tester.submit(SLUG, req)
    assert started["status"] == "waiting"
    assert calls == [("srv", "c", 1024 ** 3)]
    assert await w.tester.decide(started["id"], True, "telegram") is True
    row = await done(w, started["id"])
    assert row["status"] == "passed", row["error"]
    assert len(calls) == 2  # brought up to date again when it starts
