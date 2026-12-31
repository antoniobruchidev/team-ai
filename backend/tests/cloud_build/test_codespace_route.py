"""Codespace builds started by TeamAI 0.4.0 or older: still followed, and their Codespaces deleted."""

from app.codespaces import lifecycle
from app.github import watch
from app.store.tickets import TicketStore


class FakeService:
    def __init__(self):
        self.finished = []

    async def finish(self, job):
        self.finished.append(job)


async def _building(tmp_path, **extra):
    store = TicketStore(tmp_path)
    await store.file("flow", "T", "plan", "b", None)
    t = store.get(1)
    t.update(status="building", route="codespace", branch="feat/x", **extra)
    store._save(t)
    return store


async def test_pr_open_finishes_build_codespace(tmp_path):
    store = await _building(tmp_path)
    svc = FakeService()

    class GH:
        async def status(self):
            return {"configured": True}

        async def branch_pull(self, branch):
            return {"merged": False, "open": True, "url": "https://github.com/o/r/pull/9"}

    t = store.get(1)
    t["kind"] = "plan"
    store._save(t)
    assert await watch.poll_once(store, GH(), None, svc) == [1]
    assert svc.finished == ["ticket-1-build"]


async def test_deadline_notes_ticket(tmp_path):
    store = await _building(tmp_path)
    await lifecycle.note_ended_builds(store, ["ticket-1-build", "run-x"])
    t = store.get(1)
    assert t["launch_error"] == "Codespace build ended without a pull request"
    assert t["status"] == "building"
    assert await store.begin_launch(1) == "building"  # Start build stays offered


async def test_deadline_spares_a_ticket_with_a_pr(tmp_path):
    store = await _building(tmp_path, pr="https://github.com/o/r/pull/9")
    await lifecycle.note_ended_builds(store, ["ticket-1-build"])
    assert store.get(1)["launch_error"] is None


async def test_sweep_notes_expired_build(tmp_path):
    store = await _building(tmp_path)

    class Svc:
        async def reap(self, alive):
            assert alive("ticket-1-build")  # alive, so only the deadline took it
            return ["ticket-1-build"]

    await lifecycle.sweep(Svc(), store)
    assert store.get(1)["launch_error"] == "Codespace build ended without a pull request"


async def test_dismiss_finishes_both_jobs(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import tickets as api

    store = await _building(tmp_path)
    svc = FakeService()
    app = FastAPI()
    app.state.tickets, app.state.codespaces, app.state.preview_tasks = store, svc, {}
    app.include_router(api.router)
    app.dependency_overrides[api.require_owner] = lambda: None
    r = TestClient(app).post("/tickets/1/dismiss", json={"reason": "no"})
    assert r.status_code == 200, r.text
    assert sorted(svc.finished) == ["ticket-1-build", "ticket-1-preview"]


async def test_failed_delete_after_pr_is_retried_by_the_reaper(tmp_path):
    store = await _building(tmp_path)
    t = store.get(1)
    t["kind"] = "plan"
    store._save(t)
    calls = []

    class Svc(FakeService):
        async def finish(self, job):
            calls.append(job)
            raise RuntimeError("delete failed")

    class GH:
        async def status(self):
            return {"configured": True}

        async def branch_pull(self, branch):
            return {"merged": False, "open": True, "url": "https://github.com/o/r/pull/9"}

    assert await watch.poll_once(store, GH(), None, Svc()) == [1]
    assert calls == ["ticket-1-build"]
    assert store.get(1)["pr"]
    assert lifecycle.make_alive(store)("ticket-1-build") is False  # the reaper deletes it next tick

    class Reaper:
        async def reap(self, alive):
            assert not alive("ticket-1-build")
            return ["ticket-1-build"]

    await lifecycle.sweep(Reaper(), store)
    assert store.get(1)["launch_error"] is None
