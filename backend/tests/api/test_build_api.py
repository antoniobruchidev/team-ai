import asyncio
import json
from datetime import UTC, datetime

import pytest
from runs_helpers import save

from app.build.launch import LaunchFailed, LaunchUnknown
from app.github.service import GitHubError

TODAY = datetime.now(UTC).strftime("%Y-%m-%d")
DESIGN = f"docs/superpowers/specs/{TODAY}-codespaces-node-design.md"
PLAN = f"docs/superpowers/plans/{TODAY}-codespaces-node.md"
MAIN = "c" * 40


class FakeGitHub:
    def __init__(self):
        self.calls = []
        self.fail_put = False
        self.configured, self.exposed = True, False
        self.branches = {"main": MAIN}
        self.commits = 0

    async def status(self):
        return {"configured": self.configured, "exposed": self.exposed, "default_auth": "subscription"}

    async def create_branch(self, base):
        self.calls.append(("create_branch", base))
        self.branches[base] = MAIN
        return base

    async def put_file(self, branch, path, text, message):
        self.calls.append(("put_file", branch, path, text, message))
        if self.fail_put:
            raise GitHubError("boom")
        self.commits += 1
        sha = f"{self.commits:x}" * 40  # each commit gets its own sha
        self.branches[branch] = sha
        return sha

    async def branch_sha(self, branch):
        return self.branches.get(branch)


class FakeRoutine:
    def __init__(self):
        self.saved = None

    def status(self):
        return {"configured": self.saved is not None, "routine_id": self.saved and self.saved[0]}

    def configure(self, routine_id, token):
        if not routine_id.startswith("trig_"):
            raise ValueError("routine id must look like trig_...")
        self.saved = (routine_id, token)
        return self.status()

    def forget(self):
        self.saved = None


class FakeTelegram:
    def __init__(self):
        self.sent = []

    async def send(self, text, slug=None, **kw):
        self.sent.append((text, slug))
        return 1


@pytest.fixture
def fakes(client):
    s = client.app.state
    real = s.github, s.telegram
    s.github, s.routine, s.telegram = FakeGitHub(), FakeRoutine(), FakeTelegram()
    yield s
    s.github, s.telegram = real  # the app's shutdown stops the real bot


def _plan_ticket(client, operator, fakes):
    save(client, "Flow", [], [])
    t = asyncio.run(fakes.tickets.file("flow", "Codespaces node", "plan", "# Design", None))
    assert t["kind"] == "plan"


def _approved(client, operator, fakes):
    """A plan ticket whose design and plan are both approved."""
    _plan_ticket(client, operator, fakes)
    assert client.post("/api/tickets/1/approve", json={"revision": 1}).status_code == 200
    assert operator.post("/api/workflows/flow/tickets/1/revise", json={"title": "Codespaces node", "body": "# Plan"}).status_code == 200
    rev = client.get("/api/tickets/1").json()["revisions"][-1]["n"]
    r = client.post("/api/tickets/1/approve", json={"revision": rev})
    assert r.status_code == 200
    return r.json()


def test_approve_design_creates_the_branch_commits_and_wakes(client, operator, fakes):
    _plan_ticket(client, operator, fakes)
    r = client.post("/api/tickets/1/approve", json={"revision": 1})
    assert r.status_code == 200
    assert r.json()["status"] == "returned" and r.json()["stage"] == "plan"
    assert r.json()["branch"] == "feat/codespaces-node"
    assert fakes.github.calls == [
        ("create_branch", "feat/codespaces-node"),
        ("put_file", "feat/codespaces-node", DESIGN, "# Design\n", "docs: Codespaces node design"),
    ]
    [row] = asyncio.run(fakes.run_store.wakes_open("flow"))
    assert row["port"] == "ticket"
    assert json.loads(row["value_json"]) == {
        "id": 1, "event": "design_approved", "branch": "feat/codespaces-node", "path": DESIGN,
    }


def test_approval_preview_names_the_branch_and_path(client, operator, fakes):
    _plan_ticket(client, operator, fakes)
    r = client.get("/api/tickets/1/approval")
    assert r.json() == {"stage": "design", "branch": "feat/codespaces-node", "path": DESIGN, "revision": 1}


def test_approve_plan_commits_to_the_same_branch(client, operator, fakes):
    row = _approved(client, operator, fakes)
    assert row["status"] == "approved" and row["plan_path"] == PLAN
    assert [c[0] for c in fakes.github.calls] == ["create_branch", "put_file", "put_file"]
    assert fakes.github.calls[-1] == ("put_file", "feat/codespaces-node", PLAN, "# Plan\n", "docs: Codespaces node plan")


def test_approve_is_refused_while_exposed(client, operator, fakes):
    _plan_ticket(client, operator, fakes)
    fakes.github.exposed = True
    r = client.post("/api/tickets/1/approve", json={"revision": 1})
    assert r.status_code == 409
    assert client.get("/api/tickets/1").json()["status"] == "open"
    fakes.github.configured = False
    assert client.post("/api/tickets/1/approve", json={"revision": 1}).json()["detail"] == "GitHub is not set up"


def test_approve_github_failure_reopens(client, operator, fakes):
    _plan_ticket(client, operator, fakes)
    fakes.github.fail_put = True
    r = client.post("/api/tickets/1/approve", json={"revision": 1})
    assert r.status_code == 502 and r.json()["detail"]["error"] == "github_failed"
    assert client.get("/api/tickets/1").json()["status"] == "open"


def test_reopen_design_returns_to_the_design_stage(client, operator, fakes):
    _plan_ticket(client, operator, fakes)
    client.post("/api/tickets/1/approve", json={"revision": 1})
    r = client.post("/api/tickets/1/reopen-design")
    assert r.status_code == 200 and r.json()["stage"] == "design"


def test_operator_cannot_approve_or_build(client, operator, fakes):
    _plan_ticket(client, operator, fakes)
    assert operator.post("/api/tickets/1/approve", json={"revision": 1}).status_code == 403
    assert operator.post("/api/tickets/1/build", json={"auth": "api"}).status_code == 403
    assert operator.post("/api/tickets/1/reopen-design").status_code == 403
    assert operator.put("/api/build/routine", json={"routine_id": "trig_1", "token": "t"}).status_code == 403


@pytest.fixture
def launcher(monkeypatch):
    calls = []
    outcome = {"result": ("routine", "https://claude.ai/code/s1")}

    async def fake(ticket, github, routine, auth, *, via="auto", codespaces=None, claude=None):
        calls.append((ticket["id"], auth, via))
        if isinstance(outcome["result"], Exception):
            raise outcome["result"]
        return outcome["result"]

    monkeypatch.setattr("app.api.tickets.launch", fake)
    return calls, outcome


def test_build_fires_and_records(client, operator, fakes, launcher):
    _approved(client, operator, fakes)
    r = client.post("/api/tickets/1/build", json={"auth": "subscription"})
    assert r.status_code == 200
    assert r.json()["status"] == "building" and r.json()["route"] == "routine"
    assert r.json()["session_url"] == "https://claude.ai/code/s1"
    assert fakes.telegram.sent == [("Build started for ticket 1: Codespaces node\nhttps://claude.ai/code/s1", "flow")]
    assert launcher[0] == [(1, "subscription", "auto")]


def test_build_succeeds_when_telegram_is_not_paired(client, operator, fakes, launcher):
    from app.operator.telegram import NotPaired

    async def send(text, slug=None, **kw):
        raise NotPaired("no")

    fakes.telegram.send = send
    _approved(client, operator, fakes)
    assert client.post("/api/tickets/1/build", json={"auth": "api"}).json()["status"] == "building"


def test_build_refuses_a_moved_branch(client, operator, fakes, launcher):
    _approved(client, operator, fakes)
    fakes.github.branches["feat/codespaces-node"] = "b" * 40
    r = client.post("/api/tickets/1/build", json={"auth": "api"})
    assert r.status_code == 409 and r.json()["detail"] == "the branch moved since the plan was approved"
    assert client.get("/api/tickets/1").json()["status"] == "approved"
    assert launcher[0] == []


def test_build_launch_unknown_records_the_error(client, operator, fakes, launcher):
    _approved(client, operator, fakes)
    launcher[1]["result"] = LaunchUnknown("timed out", route="routine")
    r = client.post("/api/tickets/1/build", json={"auth": "api"})
    assert r.status_code == 502 and r.json()["detail"]["error"] == "launch_unknown"
    t = client.get("/api/tickets/1").json()
    assert t["status"] == "launch_unknown" and t["launch_error"] == "timed out"


def test_build_failure_restores_the_status(client, operator, fakes, launcher):
    _approved(client, operator, fakes)
    launcher[1]["result"] = LaunchFailed("nope")
    r = client.post("/api/tickets/1/build", json={"auth": "api"})
    assert r.status_code == 502 and r.json()["detail"]["error"] == "launch_failed"
    assert client.get("/api/tickets/1").json()["status"] == "approved"


def test_build_via_actions_from_launch_unknown(client, operator, fakes, launcher):
    _approved(client, operator, fakes)
    launcher[1]["result"] = LaunchUnknown("timed out", route="routine")
    client.post("/api/tickets/1/build", json={"auth": "api"})
    launcher[1]["result"] = ("actions", "https://github.com/acme/widgets/actions/workflows/claude-build.yml")
    r = client.post("/api/tickets/1/build", json={"auth": "api", "via": "actions"})
    assert r.status_code == 200 and r.json()["route"] == "actions" and r.json()["status"] == "building"
    assert launcher[0][-1] == (1, "api", "actions")


def test_routine_setup_never_returns_the_token(client, fakes):
    assert client.get("/api/build/routine").json() == {"configured": False, "routine_id": None}
    r = client.put("/api/build/routine", json={"routine_id": "trig_1", "token": "SECRETTOKEN"})
    assert r.status_code == 200 and r.json() == {"configured": True, "routine_id": "trig_1"}
    assert "SECRETTOKEN" not in r.text and "SECRETTOKEN" not in client.get("/api/build/routine").text
    assert client.put("/api/build/routine", json={"routine_id": "bad", "token": "t"}).status_code == 422
    fakes.github.exposed = True
    assert client.put("/api/build/routine", json={"routine_id": "trig_1", "token": "t"}).status_code == 409
    assert client.delete("/api/build/routine").status_code == 204
    assert client.get("/api/build/routine").json()["configured"] is False


def test_slug_and_doc_paths():
    from app.build.launch import doc_paths, slug_for
    assert slug_for("  Codespaces: Node!! ") == "codespaces-node"
    assert slug_for("???") == "feature"
    assert slug_for("a" * 39 + " b" * 5) == "a" * 39
    assert doc_paths("X y", "2026-10-29") == (
        "docs/superpowers/specs/2026-10-29-x-y-design.md", "docs/superpowers/plans/2026-10-29-x-y.md")


def test_routine_setup_with_a_malformed_body_does_not_echo_the_token(client, fakes):
    r = client.put("/api/build/routine", json={"token": "SECRETTOKEN"})
    assert r.status_code == 422
    assert "SECRETTOKEN" not in r.text
    r = client.put("/api/build/routine", json={"routine_id": 5, "token": "SECRETTOKEN"})
    assert r.status_code == 422 and "SECRETTOKEN" not in r.text
    r = client.put("/api/build/routine", content='["SECRETTOKEN"]', headers={"Content-Type": "application/json"})
    assert r.status_code == 422 and "SECRETTOKEN" not in r.text


def test_a_retried_design_approval_keeps_its_branch(client, operator, fakes):
    _plan_ticket(client, operator, fakes)
    fakes.github.fail_put = True
    assert client.post("/api/tickets/1/approve", json={"revision": 1}).status_code == 502
    fakes.github.fail_put = False
    r = client.post("/api/tickets/1/approve", json={"revision": 1})
    assert r.status_code == 200 and r.json()["branch"] == "feat/codespaces-node"
    assert [c for c in fakes.github.calls if c[0] == "create_branch"] == [("create_branch", "feat/codespaces-node")]


MOVED = "the branch moved since the last approval"


def _designed(client, operator, fakes):
    _plan_ticket(client, operator, fakes)
    assert client.post("/api/tickets/1/approve", json={"revision": 1}).status_code == 200
    assert operator.post("/api/workflows/flow/tickets/1/revise", json={"title": "Codespaces node", "body": "# Plan"}).status_code == 200
    return client.get("/api/tickets/1").json()


def test_approve_plan_refuses_a_foreign_push(client, operator, fakes):
    t = _designed(client, operator, fakes)
    fakes.github.branches["feat/codespaces-node"] = "f" * 40
    r = client.post("/api/tickets/1/approve", json={"revision": t["revisions"][-1]["n"]})
    assert r.status_code == 409 and r.json()["detail"] == MOVED
    got = client.get("/api/tickets/1").json()
    assert got["status"] == "open" and got["plan_commit"] is None
    assert [c[0] for c in fakes.github.calls] == ["create_branch", "put_file"]


def test_approve_plan_moves_head_commit_to_its_commit(client, operator, fakes):
    t = _designed(client, operator, fakes)
    assert t["head_commit"] == t["design_commit"] == fakes.github.branches["feat/codespaces-node"]
    row = _approved_from(client, t)
    assert row["head_commit"] == row["plan_commit"] == fakes.github.branches["feat/codespaces-node"]
    assert row["head_commit"] != t["design_commit"]


def _approved_from(client, t):
    r = client.post("/api/tickets/1/approve", json={"revision": t["revisions"][-1]["n"]})
    assert r.status_code == 200
    return r.json()


def test_design_reapproval_after_reopen_checks_the_head(client, operator, fakes):
    _plan_ticket(client, operator, fakes)
    client.post("/api/tickets/1/approve", json={"revision": 1})
    t = client.post("/api/tickets/1/reopen-design").json()
    fakes.github.branches["feat/codespaces-node"] = "f" * 40
    r = client.post("/api/tickets/1/approve", json={"revision": t["revisions"][-1]["n"]})
    assert r.status_code == 409 and r.json()["detail"] == MOVED
    assert client.get("/api/tickets/1").json()["status"] == "open"
    fakes.github.branches["feat/codespaces-node"] = t["head_commit"]
    row = _approved_from(client, t)
    assert row["stage"] == "plan" and row["head_commit"] == fakes.github.branches["feat/codespaces-node"]
    assert [c[0] for c in fakes.github.calls] == ["create_branch", "put_file", "put_file"]


def test_approve_refuses_a_ticket_without_head_commit(client, operator, fakes):
    t = _designed(client, operator, fakes)
    path = fakes.tickets.dir / t["file"]
    path.write_text(path.read_text().replace(f"head_commit: {t['head_commit']}\n", ""))
    assert client.get("/api/tickets/1").json()["head_commit"] is None
    r = client.post("/api/tickets/1/approve", json={"revision": t["revisions"][-1]["n"]})
    assert r.status_code == 409 and r.json()["detail"] == MOVED
    assert client.get("/api/tickets/1").json()["status"] == "open"


def test_a_plan_ticket_is_never_sent_as_an_issue(client, operator, fakes):
    _plan_ticket(client, operator, fakes)
    assert client.get("/api/tickets/1/outgoing").status_code == 409
    r = client.post("/api/tickets/1/send", json={"auth": "api", "revision": 1})
    assert r.status_code == 409
    assert client.get("/api/tickets/1").json()["status"] == "open"


def test_startup_logs_what_happened_to_each_stranded_ticket(settings, caplog):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.store.tickets import TicketStore

    store = TicketStore(settings.tickets_dir)

    async def strand():
        await store.file("flow", "Bug", "bug", "x", None)
        await store.begin_send(1)
        await store.file("flow", "Plan", "plan", "# Design", None)
        await store.begin_approve(2, 1)
        await store.finish_design(2, "feat/plan", "docs/superpowers/specs/d.md", "a" * 40)
        await store.revise("flow", 2, "Plan", "# Plan")
        await store.begin_approve(2, 2)
        await store.finish_plan(2, "docs/superpowers/plans/p.md", "b" * 40)
        await store.begin_launch(2)
        await store.file("flow", "Other", "plan", "# Design", None)
        await store.begin_approve(3, 1)
    asyncio.run(strand())
    caplog.set_level("WARNING", logger="app.main")
    with TestClient(create_app(settings)):
        pass
    assert "ticket 1 was left sending by a crash; reopened" in caplog.text
    assert "ticket 2 was left launching by a crash; marked launch_unknown" in caplog.text
    assert "ticket 3 was left committing by a crash; reopened" in caplog.text


def test_build_via_codespace_without_a_claude_token_restores_status(client, operator, fakes):
    _approved(client, operator, fakes)
    r = client.post("/api/tickets/1/build", json={"auth": "subscription", "via": "codespace"})
    assert r.status_code == 502 and r.json()["detail"]["error"] == "launch_failed"
    assert "no Claude token" in r.json()["detail"]["message"]
    row = client.app.state.tickets.get(1)
    assert row["status"] == "approved" and row["route"] is None
    assert client.app.state.codespaces.jobs() == []
