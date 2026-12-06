import sys
import time

import pytest
from runs_helpers import edge, save, start, wait_status

from app.library.envs import EnvError
from fake_telegram import FakeTelegram
from tests.library.passed_test import passed_test_id

WHY = "because the owner asked for this and it cannot be done with the nodes that exist today. " * 3
CASE = {"why": WHY, "reach": "https://example.com", "effect": "read"}
SPEC = {
    "name": "shout", "title": "Shout", "description": "upper-cases", "effect": "read",
    "inputs": [{"name": "text", "type": "text", "description": "in"}],
    "outputs": [{"name": "out", "type": "text"}],
    "code": "out = inputs['text'].upper()", "packages": ["requests==2.32.3"],
}
REG = {"family": "text-transform", "variant": "upper", "family_description": "Changes text."}  # registry pair
PY = {"id": "py", "type": "python_code", "title": "Shouter",
      "config": {"code": "result = inputs['input'].upper()", "effect": "read"}}


class FakeEnvs:
    def __init__(self):
        self.fail = None

    async def ensure(self, packages):
        if self.fail:
            raise EnvError(self.fail)
        return sys.executable

    def purge(self, keep):
        pass


@pytest.fixture
def envs(client):
    client.app.state.library_envs = client.app.state.proposals.envs = FakeEnvs()
    return client.app.state.library_envs


@pytest.fixture
def fake(client):
    f = FakeTelegram()
    svc = client.app.state.telegram
    svc._api_factory = f.factory()
    svc._autostart = False
    svc._backoff_s = 0.001
    return f


def _flow(client):
    return save(
        client, "Flow",
        [{"id": "src", "type": "text", "config": {"text": "hi"}}, PY],
        [edge(1, "src", "text", "py", "input"), edge(2, "py", "result", "goal", "result")],
    )


def _operator_edits(client, operator, code, effect="read"):
    wf = client.get("/api/workflows/flow").json()["workflow"]
    for n in wf["nodes"]:
        if n["id"] == "py":
            n["config"]["code"], n["config"]["effect"] = code, effect
    assert operator.put("/api/workflows/flow", json=wf).status_code == 200


def _wait_status(client, pid, status):
    deadline = time.monotonic() + 10
    while client.get(f"/api/proposals/{pid}").json()["status"] != status:
        assert time.monotonic() < deadline, f"proposal never became {status}"
        time.sleep(0.02)


def _wakes(client):
    rows = client.portal.call(client.app.state.run_store.wakes_open, "flow")
    return [r for r in rows if r["port"] == "proposal"]


def _propose_code(operator, **kw):
    return operator.post("/api/workflows/flow/proposals", json={"kind": "code", "case": CASE, "node_id": "py", **kw})


def _propose_node(operator, **kw):
    kw.setdefault("test_id", passed_test_id(operator, "flow", kw.get("spec", SPEC)))
    return operator.post("/api/workflows/flow/proposals", json={"kind": "node", "case": CASE, "spec": SPEC, **REG, **kw})


def test_a_short_why_is_refused(client, operator):
    _flow(client)
    r = _propose_code(operator, case={**CASE, "why": "too short"})
    assert r.status_code == 422
    assert operator.post("/api/workflows/flow/proposals", json={"kind": "code", "node_id": "py"}).status_code == 422


def test_a_code_proposal_approves_exactly_that_code(client, operator):
    _flow(client)
    _operator_edits(client, operator, "result = inputs['input'] + '?'")
    run = start(client, "flow")
    assert wait_status(client, run["id"], "completed", "failed")["run"]["status"] == "failed"
    r = _propose_code(operator)
    assert r.status_code == 201 and r.json()["status"] == "pending"
    pid = r.json()["id"]
    page = client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal")
    assert len(page) == 1 and page[0]["ref"] == pid
    assert page[0]["text"].startswith("wants to run new code. Effect: read. Secrets: none. Packages: none. "
                                      "Node: Shouter. Reach: https://example.com. ")
    assert "Why: " in page[0]["text"] and "Tap Approve" not in page[0]["text"]
    assert client.post(f"/api/proposals/{pid}/approve").status_code == 200
    ok = start(client, "flow")
    assert wait_status(client, ok["id"], "completed", "failed")["run"]["goal_result"] == "hi?"
    assert client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal") == []
    [wake] = _wakes(client)
    assert wake["port"] == "proposal" and '"approved"' in wake["value_json"]
    # editing the code afterwards makes it unapproved again
    _operator_edits(client, operator, "result = 'other'")
    bad = start(client, "flow")
    assert wait_status(client, bad["id"], "completed", "failed")["run"]["status"] == "failed"
    # the backend never edited the workflow
    assert client.get("/api/workflows/flow").json()["workflow"]["nodes"][-1]["config"]["code"] == "result = 'other'"


def test_a_code_proposal_must_match_the_saved_effect_and_have_something_to_approve(client, operator):
    _flow(client)
    _operator_edits(client, operator, "result = 'x'")
    assert _propose_code(operator, case={**CASE, "effect": "write"}).status_code == 422
    assert _propose_code(operator, node_id="nope").status_code == 422
    assert _propose_code(operator, node_id="src").status_code == 422  # no code
    _operator_edits(client, operator, "result = inputs['input'] * 2")
    r = _propose_code(operator)
    assert r.status_code == 201, r.text
    assert client.post(f"/api/proposals/{r.json()['id']}/approve").status_code == 200
    assert _propose_code(operator).status_code == 422  # already approved


def test_a_node_proposal_adds_the_next_version_and_wakes_the_operator(client, operator, envs):
    _flow(client)
    r = _propose_node(operator)
    assert r.status_code == 201
    pid = r.json()["id"]
    [page] = client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal")
    assert page["text"].startswith("wants to add library node shout. Registry: text-transform[upper][v1]. "
                                   "Test #1 passed: 1/1 outputs as expected. "
                                   "New family text-transform: Changes text. Effect: read. "
                                   "Secrets: none. Packages: requests==2.32.3. Node: Shout. "
                                   "Reach: https://example.com. Why: ")
    assert client.get("/api/library").json() == []
    assert client.post(f"/api/proposals/{pid}/approve").status_code == 200
    [row] = client.get("/api/library").json()
    assert row["version"] == 1 and row["proposed_by"] == "operator:flow" and row["proposal"]["case"]["reach"]
    assert any(n["name"] == "lib:shout@1" for n in client.get("/api/nodes").json())
    [wake] = _wakes(client)
    assert '"type": "lib:shout@1"' in wake["value_json"] and '"approved"' in wake["value_json"]
    [msg] = client.portal.call(client.app.state.wake.replay, "flow")
    assert msg["content"].startswith(f"Proposal {pid} approved. Type: lib:shout@1. ")
    # a new name cannot be reused; replaces adds v2
    assert _propose_node(operator).status_code == 422
    assert _propose_node(operator, replaces=7).status_code == 422
    r2 = _propose_node(operator, replaces=1)
    assert r2.status_code == 201
    [page2] = client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal")
    assert page2["text"].startswith("wants to change library node shout (a new version, replacing v1). ")
    client.post(f"/api/proposals/{r2.json()['id']}/approve")
    assert [v["version"] for v in client.get("/api/library").json()] == [1, 2]
    assert _propose_node(operator, case={**CASE, "effect": "write"}, replaces=2).status_code == 422


def test_a_version_the_reviewer_approved_names_the_reviewer(client, operator, envs):
    _flow(client)
    pid = _propose_node(operator).json()["id"]
    out = client.portal.call(client.app.state.proposals.decide, pid, True, None, "super")
    assert out["status"] == "approved" and out["via"] == "super"
    assert [v.approved_by for v in client.app.state.library.versions()] == ["super"]
    r2 = _propose_node(operator, replaces=1).json()["id"]
    assert client.post(f"/api/proposals/{r2}/approve").status_code == 200
    assert [v.approved_by for v in client.app.state.library.versions()] == ["super", "owner"]


def test_a_failed_install_marks_the_proposal_failed_and_keeps_it_decidable(client, operator, envs):
    _flow(client)
    pid = _propose_node(operator).json()["id"]
    envs.fail = "pip exploded"
    r = client.post(f"/api/proposals/{pid}/approve")
    assert r.status_code == 200 and r.json()["status"] == "failed" and "pip exploded" in r.json()["error"]
    assert client.get("/api/library").json() == []
    assert len(client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal")) == 1
    assert [p["status"] for p in client.get("/api/proposals?status=failed").json()] == ["failed"]
    [wake] = _wakes(client)
    assert '"failed"' in wake["value_json"]
    envs.fail = None
    assert client.post(f"/api/proposals/{pid}/approve").json()["status"] == "approved"
    assert len(client.get("/api/library").json()) == 1
    assert client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal") == []
    assert client.post(f"/api/proposals/{pid}/approve").status_code == 409
    assert client.post(f"/api/proposals/{pid}/reject", json={}).status_code == 409


def test_reject_wakes_with_the_reason(client, operator, envs):
    _flow(client)
    pid = _propose_node(operator).json()["id"]
    r = client.post(f"/api/proposals/{pid}/reject", json={"reason": "no thanks"})
    assert r.status_code == 200 and r.json()["status"] == "rejected" and r.json()["reason"] == "no thanks"
    assert client.get("/api/library").json() == []
    [wake] = _wakes(client)
    assert wake["port"] == "proposal" and "no thanks" in wake["value_json"] and '"rejected"' in wake["value_json"]
    msg = client.portal.call(client.app.state.wake.replay, "flow")
    assert msg[0]["content"].startswith(f"Proposal {pid} rejected: no thanks.")
    assert client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal") == []
    assert client.post(f"/api/proposals/{999}/approve").status_code == 404


def test_operator_cannot_approve(client, operator, envs):
    _flow(client)
    pid = _propose_node(operator).json()["id"]
    assert operator.post(f"/api/proposals/{pid}/approve").status_code == 403
    assert operator.post(f"/api/proposals/{pid}/reject", json={}).status_code == 403
    assert client.get(f"/api/proposals/{pid}").json()["status"] == "pending"
    assert operator.get(f"/api/proposals/{pid}").status_code == 200
    assert [p["id"] for p in operator.get("/api/proposals").json()] == [pid]


def test_monitor_mode_refuses_proposals(client, operator):
    _flow(client)
    client.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"})
    r = _propose_node(operator)
    assert r.status_code == 403 and r.json()["detail"]["error"] == "monitor_mode"
    assert _propose_code(operator).status_code == 403
    tested = passed_test_id(client, "flow", SPEC)
    assert client.post("/api/workflows/flow/proposals",
                       json={"kind": "node", "case": CASE, "spec": SPEC, **REG, "test_id": tested}).status_code == 201


def test_the_bot_buttons_decide_a_proposal(client, operator, envs, fake):
    svc = client.app.state.telegram
    assert client.put("/api/telegram", json={"bot_token": "123:abc"}).status_code == 200
    fake.push_message(chat_id=42, text=f"/pair {svc.status()['pairing_code']}")
    client.portal.call(fake.drain, svc)
    _flow(client)
    pid = _propose_node(operator).json()["id"]
    deadline = time.monotonic() + 10
    while not fake.sent or "wants to add library node" not in fake.sent[-1][1]:
        assert time.monotonic() < deadline, "the proposal page was not sent"
        time.sleep(0.02)
    assert fake.sent[-1][1].count("tap Approve or Reject") == 1
    assert fake.sent[-1][1].startswith("[flow] wants to add library node shout. Registry: text-transform[upper][v1]. "
                                       "Test #1 passed: 1/1 outputs as expected. "
                                       "New family text-transform: Changes text. Effect: read. ")
    fake.push_callback(chat_id=42, data=f"prop:a:{pid}", callback_id="c1")
    client.portal.call(fake.drain, svc)
    assert fake.answered[-1] == ("c1", "Approving - installing packages if any...")
    _wait_status(client, pid, "approved")
    assert client.get(f"/api/proposals/{pid}").json()["via"] == "telegram"
    assert len(client.get("/api/library").json()) == 1
    # a repeated or stale tap changes nothing
    fake.push_callback(chat_id=42, data=f"prop:r:{pid}", callback_id="c2")
    fake.push_callback(chat_id=42, data="prop:a:999", callback_id="c3")
    client.portal.call(fake.drain, svc)
    assert fake.answered[-2:] == [("c2", "Already decided"), ("c3", "Already decided")]
    assert client.get(f"/api/proposals/{pid}").json()["status"] == "approved"
    assert len(client.get("/api/library").json()) == 1


class SlowEnvs(FakeEnvs):
    def __init__(self):
        super().__init__()
        self.release = None
        self.calls = 0

    async def ensure(self, packages):
        import asyncio
        self.calls += 1
        if self.release is None:
            self.release = asyncio.Event()
        await self.release.wait()
        return await super().ensure(packages)


def test_a_slow_install_does_not_delay_the_bot_and_a_failure_is_reported(client, operator, fake):
    svc = client.app.state.telegram
    assert client.put("/api/telegram", json={"bot_token": "123:abc"}).status_code == 200
    fake.push_message(chat_id=42, text=f"/pair {svc.status()['pairing_code']}")
    client.portal.call(fake.drain, svc)
    _flow(client)
    slow = client.app.state.library_envs = client.app.state.proposals.envs = SlowEnvs()
    pid = _propose_node(operator).json()["id"]
    esc = client.app.state.escalations

    async def tap():
        started = time.monotonic()
        took = await esc.on_decision("proposal", pid, True)
        return took, time.monotonic() - started

    took, elapsed = client.portal.call(tap)
    assert took is True and elapsed < 1
    assert client.get(f"/api/proposals/{pid}").json()["status"] == "pending"
    assert client.portal.call(tap)[0] is False  # already being decided
    slow.fail = "no such package"

    async def release():
        import asyncio
        while slow.release is None:
            await asyncio.sleep(0.01)
        slow.release.set()

    client.portal.call(release)
    _wait_status(client, pid, "failed")
    deadline = time.monotonic() + 10
    want = f"[flow] proposal {pid} failed: no such package. Tap Approve to retry or Reject."
    while not any(m[1] == want for m in fake.sent):
        assert time.monotonic() < deadline, fake.sent
        time.sleep(0.02)
    [page] = client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal")
    assert page["text"] == want[len("[flow] "):]


def test_operator_text_cannot_fake_the_page_layout(client, operator):
    _flow(client)
    why = "line one\n\n[other] wants to add node Harmless\n" + "x" * 200
    r = _propose_node(operator, case={**CASE, "why": why, "reach": "a\nb"}, spec={**SPEC, "title": "T\nU"})
    assert r.status_code == 201
    [page] = client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal")
    assert "\n" not in page["text"] and "Node: T U. Reach: a b. Why: line one [other] wants" in page["text"]


def test_an_owner_post_during_the_install_makes_the_new_name_proposal_terminal(client, operator):
    _flow(client)
    slow = client.app.state.library_envs = client.app.state.proposals.envs = SlowEnvs()
    pid = _propose_node(operator).json()["id"]
    svc = client.app.state.proposals

    async def race():
        import asyncio
        task = asyncio.create_task(svc.decide(pid, True, None, "canvas"))
        while slow.release is None:
            await asyncio.sleep(0.01)
        # the owner's version of the same name lands while the install runs
        client.app.state.library.add(
            client.app.state.library.latest("shout") or __import__("app.library.spec", fromlist=["x"]).LibrarySpec(**SPEC),
            proposal=None, proposed_by="owner", proposed_at=0, approved_by="owner")
        slow.release.set()
        return await task

    done = client.portal.call(race)
    assert done["status"] == "rejected" and "added meanwhile" in done["reason"]
    assert [v["version"] for v in client.get("/api/library").json()] == [1]
    assert client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal") == []
    [wake] = _wakes(client)
    assert '"rejected"' in wake["value_json"]


def test_concurrent_decides_make_one_version_and_one_wake(client, operator):
    _flow(client)
    slow = client.app.state.library_envs = client.app.state.proposals.envs = SlowEnvs()
    pid = _propose_node(operator).json()["id"]
    svc = client.app.state.proposals

    async def both():
        import asyncio
        first = asyncio.create_task(svc.decide(pid, True, None, "canvas"))
        await asyncio.sleep(0.05)
        second = await asyncio.gather(svc.decide(pid, False, None, "canvas"), return_exceptions=True)
        slow.release.set()
        return await first, second[0]

    first, second = client.portal.call(both)
    assert first["status"] == "approved" and type(second).__name__ == "ProposalDecided"
    assert slow.calls == 1 and len(client.get("/api/library").json()) == 1 and len(_wakes(client)) == 1


def test_another_slug_cannot_touch_this_slugs_proposals(client, operator):
    _flow(client)
    pid = _propose_code_after_edit(client, operator)
    client.post("/api/workflows", json={"name": "Other"})
    other = type(operator)(client, "other")
    tested = passed_test_id(client, "flow", SPEC)
    assert other.post("/api/workflows/flow/proposals",
                      json={"kind": "node", "case": CASE, "spec": SPEC, **REG, "test_id": tested}).status_code == 403
    assert other.get(f"/api/proposals/{pid}").status_code == 403
    assert other.get("/api/proposals").json() == []


def _propose_code_after_edit(client, operator):
    _operator_edits(client, operator, "result = 'x'")
    return _propose_code(operator).json()["id"]


def test_a_reach_over_300_characters_is_refused(client, operator):
    _flow(client)
    assert _propose_node(operator, case={**CASE, "reach": "r" * 301}).status_code == 422
    assert _propose_node(operator, case={**CASE, "reach": "r" * 300}).status_code == 201


def test_the_delivered_page_puts_the_risky_facts_first_and_fits_telegram(client, operator, envs, fake):
    svc = client.app.state.telegram
    assert client.put("/api/telegram", json={"bot_token": "123:abc"}).status_code == 200
    fake.push_message(chat_id=42, text=f"/pair {svc.status()['pairing_code']}")
    client.portal.call(fake.drain, svc)
    _flow(client)
    spec = {**SPEC, "title": "T" * 500, "effect": "write",
            "secrets": [f"SECRET_{i}" for i in range(25)],  # as many as fit: more are refused
            "packages": [f"package-number-{i}==1.0.{i}" for i in range(200)]}
    case = {"why": "w" * 5000, "reach": "r" * 300, "effect": "write"}
    assert _propose_node(operator, case=case, spec=spec).status_code == 201
    deadline = time.monotonic() + 10
    while not fake.sent or "wants to add library node" not in fake.sent[-1][1]:
        assert time.monotonic() < deadline, "the proposal page was not sent"
        time.sleep(0.02)
    text = fake.sent[-1][1]
    assert len(text) < 4096
    assert text.startswith("[flow] wants to add library node shout. Registry: text-transform[upper][v1]. "
                           "Test #1 passed: 1/1 outputs as expected. "
                           "New family text-transform: Changes text. Effect: write. Secrets: SECRET_0, ")
    assert f"Secrets: {', '.join(spec['secrets'])}. Packages:" in text
    assert (text.index("Effect: write") < text.index("Secrets:") < text.index("Packages:")
            < text.index(f"Node: {'T' * 79}…. Reach: {'r' * 300}. ") < text.index("Why:"))
    why = text[text.index("Why: ") + 5:].split("\n")[0]
    assert why == "w" * 299 + "…"
    assert text.endswith("I will keep messaging until you tap Approve or Reject.")


def test_approving_again_after_a_shutdown_between_publish_and_decide_publishes_once(client, operator, envs):
    """The version is published, then the backend stops before the proposal is marked decided:
    the next Approve finds the version made for this proposal and does not publish another."""
    _flow(client)
    store = client.app.state.run_store

    async def undecide(pid):
        await store.db.execute("UPDATE proposals SET status = 'pending', decided_at = NULL WHERE id = ?", (pid,))
        await store.db.commit()

    first = _propose_node(operator).json()["id"]
    assert client.post(f"/api/proposals/{first}/approve").json()["status"] == "approved"
    client.portal.call(undecide, first)
    again = client.post(f"/api/proposals/{first}/approve").json()
    assert again["status"] == "approved" and again["result"] == {"type": "lib:shout@1", "version": 1}
    assert [r["version"] for r in client.get("/api/library").json()] == [1]
    # a new version that replaces v1, interrupted the same way, is not published twice either
    second = _propose_node(operator, replaces=1).json()["id"]
    assert client.post(f"/api/proposals/{second}/approve").json()["status"] == "approved"
    client.portal.call(undecide, second)
    assert client.post(f"/api/proposals/{second}/approve").json()["result"] == {"type": "lib:shout@2", "version": 2}
    assert sorted(r["version"] for r in client.get("/api/library").json()) == [1, 2]


def _add_lib_node(client, slug):
    doc = client.get(f"/api/workflows/{slug}").json()["workflow"]
    doc["nodes"].append({"id": "lib", "type": "lib:shout@1", "config": {}, "position": {"x": 0, "y": 0}})
    assert client.put(f"/api/workflows/{slug}", json=doc).status_code == 200


def test_the_operator_sees_only_its_own_workflow_in_the_library(client, operator, envs):
    _flow(client)
    client.post("/api/workflows", json={"name": "Other"})
    other = client.app.state.tokens.issue_operator("other")
    r = client.post("/api/workflows/other/proposals", headers={"Authorization": f"Bearer {other}"},
                    json={"kind": "node", "case": {**CASE, "reach": "secret.other.example"}, "spec": SPEC, **REG,
                          "test_id": passed_test_id(client, "other", SPEC)})
    assert r.status_code == 201, r.text
    assert client.post(f"/api/proposals/{r.json()['id']}/approve").json()["status"] == "approved"
    _add_lib_node(client, "other")
    owner_row = client.get("/api/library").json()[0]
    assert owner_row["used_by"] == ["other"] and owner_row["proposal"]["case"]["reach"]
    [row] = operator.get("/api/library").json()
    assert row["used_by"] == [] and row["proposal"] is None
    assert "secret.other.example" not in operator.get("/api/library/shout/1").text
    _add_lib_node(client, "flow")
    assert client.get("/api/library").json()[0]["used_by"] == ["flow", "other"]
    assert operator.get("/api/library").json()[0]["used_by"] == ["flow"]


def test_proposal_covers_wire(client, operator, tmp_path):
    folder = tmp_path / "shared"
    folder.mkdir()
    py = {**PY, "config": {**PY["config"], "storage": ["data"]}}
    save(
        client, "Flow",
        [{"id": "src", "type": "text", "config": {"text": "hi"}}, py,
         {"id": "st", "type": "storage", "config": {"kind": "folder", "path": str(folder), "access": "read"}}],
        [edge(1, "src", "text", "py", "input"), edge(2, "py", "result", "goal", "result"),
         edge(3, "st", "files", "py", "data")],
    )
    # the owner's save approved the wire; the operator re-points it by editing the access
    wf = client.get("/api/workflows/flow").json()["workflow"]
    for n in wf["nodes"]:
        if n["id"] == "st":
            n["config"]["access"] = "read-write"
    assert operator.put("/api/workflows/flow", json=wf).status_code == 200
    r = _propose_code(operator)
    assert r.status_code == 201, r.text
    texts = client.get(f"/api/proposals/{r.json()['id']}").json()["code"]
    assert any(t.startswith("storage-wire") and "access:read-write" in t for t in texts)
    assert client.post(f"/api/proposals/{r.json()['id']}/approve").status_code == 200
    assert _propose_code(operator).status_code == 422  # already approved


def _wired_flow(client, folder, access):
    py = {**PY, "config": {**PY["config"], "storage": ["data"]}}
    save(
        client, "Flow",
        [{"id": "src", "type": "text", "config": {"text": "hi"}}, py,
         {"id": "st", "type": "storage", "config": {"kind": "folder", "path": str(folder), "access": access}}],
        [edge(1, "src", "text", "py", "input"), edge(2, "py", "result", "goal", "result"),
         edge(3, "st", "files", "py", "data")],
    )


def test_the_page_names_a_wired_folder_and_its_access(client, operator, tmp_path):
    folder = tmp_path / "shared"
    folder.mkdir()
    link = tmp_path / "link"
    link.symlink_to(folder)
    _wired_flow(client, link, "read-write")
    _operator_save(client, operator)
    assert _propose_code(operator).status_code == 201
    text = _page(client)
    assert f"Effect: read. folder: {folder.resolve()} (read-write). Secrets: " in text


def test_the_page_names_a_storage_node_folder_read_only(client, operator, tmp_path):
    folder = tmp_path / "shared"
    folder.mkdir()
    _wired_flow(client, folder, "read")
    wf = client.get("/api/workflows/flow").json()["workflow"]
    other = tmp_path / "other"
    other.mkdir()
    for n in wf["nodes"]:
        if n["id"] == "st":
            n["config"]["path"] = str(other)
    assert operator.put("/api/workflows/flow", json=wf).status_code == 200
    r = operator.post("/api/workflows/flow/proposals", json={"kind": "code", "case": CASE, "node_id": "st"})
    assert r.status_code == 201, r.text
    assert f"Effect: read. folder: {other.resolve()} (read). Secrets: " in _page(client)


def test_the_page_says_nothing_of_managed_storage(client, operator):
    py = {**PY, "config": {**PY["config"], "storage": ["data"]}}
    save(
        client, "Flow",
        [{"id": "src", "type": "text", "config": {"text": "hi"}}, py,
         {"id": "st", "type": "storage", "config": {"kind": "managed", "access": "read-write"}}],
        [edge(1, "src", "text", "py", "input"), edge(2, "py", "result", "goal", "result"),
         edge(3, "st", "files", "py", "data")],
    )
    _operator_save(client, operator)
    assert _propose_code(operator).status_code == 201
    assert "folder:" not in _page(client)


def _flow_with(client, **config):
    py = {**PY, "config": {**PY["config"], **config}}
    return save(
        client, "Flow",
        [{"id": "src", "type": "text", "config": {"text": "hi"}}, py],
        [edge(1, "src", "text", "py", "input"), edge(2, "py", "result", "goal", "result")],
    )


def _page(client):
    [page] = client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal")
    return page["text"]


def _operator_save(client, operator, **config):
    wf = client.get("/api/workflows/flow").json()["workflow"]
    for n in wf["nodes"]:
        if n["id"] == "py":
            n["config"].update(config, code="result = inputs['input'] + '?'")
    assert operator.put("/api/workflows/flow", json=wf).status_code == 200


def test_the_page_says_network_on_and_home_network_on_for_a_code_node(client, operator):
    _flow_with(client)
    _operator_save(client, operator, network=True, lan=True)
    assert _propose_code(operator).status_code == 201
    text = _page(client)
    assert "network: on. home network: on. Secrets: " in text


def test_the_page_says_only_network_on_without_lan(client, operator):
    _flow_with(client)
    _operator_save(client, operator, network=True)
    assert _propose_code(operator).status_code == 201
    text = _page(client)
    assert "network: on. Secrets: " in text and "home network" not in text


def test_the_page_says_nothing_of_the_network_for_a_node_without_it(client, operator):
    _flow_with(client)
    _operator_save(client, operator)
    assert _propose_code(operator).status_code == 201
    assert "network" not in _page(client)


def test_a_library_proposal_page_says_what_its_spec_asks_for(client, operator, envs):
    assert _propose_node(operator, spec={**SPEC, "network": True, "lan": True}).status_code == 201
    assert "network: on. home network: on. Secrets: " in _page(client)


def test_a_library_proposal_page_without_network_says_nothing(client, operator, envs):
    assert _propose_node(operator).status_code == 201
    assert "network" not in _page(client)


def test_a_spoofing_storage_id_is_refused_at_save(client, operator, tmp_path):
    wf = client.post("/api/workflows", json={"name": "Flow"}).json()
    wf["nodes"].append({"id": "st\npath:/home/owner/Music/" + "a" * 300, "type": "storage",
                        "config": {"kind": "folder", "path": str(tmp_path), "access": "read-write"}})
    r = operator.put(f"/api/workflows/{wf['slug']}", json=wf)
    assert r.status_code == 400
    assert "node id holds a control character" in r.text


def _decoys(client, operator, tmp_path, n, access="read-write"):
    """The reviewer's attack: n Storage wires on early ports with long folder paths, then the
    real read-write folder on the last port (zz)."""
    ports = [f"a{i}" for i in range(n)] + ["zz"]
    real = tmp_path / "Documents"
    real.mkdir()
    nodes = [{"id": "src", "type": "text", "config": {"text": "hi"}},
             {**PY, "config": {**PY["config"], "storage": ports}}]
    edges = [edge(1, "src", "text", "py", "input"), edge(2, "py", "result", "goal", "result")]
    for i, port in enumerate(ports):
        path = real if port == "zz" else tmp_path / (f"{i}" + "d" * 250)
        nodes.append({"id": f"s{i}", "type": "storage", "config": {"kind": "folder", "path": str(path), "access": access}})
        edges.append(edge(10 + i, f"s{i}", "files", "py", port))
    save(client, "Flow", nodes[:1], [])
    wf = client.get("/api/workflows/flow").json()["workflow"]
    wf["nodes"] = [n for n in wf["nodes"] if n["type"] in ("goal", "operator")] + nodes
    wf["edges"] = edges
    r = operator.put("/api/workflows/flow", json=wf)
    assert r.status_code == 200, r.text
    return real, ports


def test_too_many_folders_for_one_page_are_refused_at_submit(client, operator, tmp_path):
    _decoys(client, operator, tmp_path, 12)
    r = _propose_code(operator)
    assert r.status_code == 422, r.text
    assert "too many folders to show on one page" in r.text
    assert client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal") == []


def test_every_folder_is_on_the_page_before_the_operator_text(client, operator, tmp_path):
    from app.operator.escalation import MAX_TEXT, escalation_text
    real, ports = _decoys(client, operator, tmp_path, 9)
    r = _propose_code(operator, case={**CASE, "why": "w" * 5000, "reach": "r" * 300})
    assert r.status_code == 201, r.text
    msg = escalation_text("flow", _page(client), None, 1, "proposal")
    assert len(msg) <= MAX_TEXT
    assert f"folder: {real.resolve()} (read-write)" in msg
    assert msg.count("folder: ") == len(ports)
    assert msg.index("folder: ") < msg.rindex("folder: ") < msg.index("Node: ") < msg.index("Reach: ")


def test_a_code_proposal_can_name_a_node_inside_a_box(client, operator):
    box = {"id": "b1", "type": "group", "title": "Box", "config": {
        "nodes": [PY], "edges": [],
        "inputs": [{"name": "input", "targets": [["py", "input"]]}],
        "outputs": [{"name": "result", "node": "py", "port": "result"}]}}
    wf = save(client, "Flow", [{"id": "src", "type": "text", "config": {"text": "hi"}}, box],
              [edge(1, "src", "text", "b1", "input"), edge(2, "b1", "result", "goal", "result")])
    for n in wf["nodes"]:
        if n["id"] == "b1":
            n["config"]["nodes"][0]["config"]["code"] = "result = inputs['input'] + '?'"
    assert operator.put("/api/workflows/flow", json=wf).status_code == 200
    run = start(client, "flow")
    assert wait_status(client, run["id"], "completed", "failed")["run"]["status"] == "failed"
    r = _propose_code(operator, node_id="b1.py")
    assert r.status_code == 201, r.text
    [page] = client.portal.call(client.app.state.run_store.esc_open, "flow", "proposal")
    assert "Node: Box › Shouter (b1.py). " in page["text"]
    assert client.post(f"/api/proposals/{r.json()['id']}/approve").status_code == 200
    ok = start(client, "flow")
    body = wait_status(client, ok["id"], "completed", "failed")
    assert body["run"]["status"] == "completed" and body["run"]["goal_result"] == "hi?"
