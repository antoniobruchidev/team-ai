import asyncio
import time

import pytest

from app.github.watch import poll_once

PR = "https://github.com/o/r/pull/7"
SHA = "b" * 40
NAME = "teamai-x"


class FakeGitHub:
    def __init__(self):
        self.pull = None

    async def status(self):
        return {"configured": True, "exposed": False, "default_auth": "subscription"}

    async def branch_pull(self, branch):
        return self.pull


class FakeService:
    def __init__(self):
        self.starts, self.finished, self.records = [], [], {}

    async def start(self, job, ref, **kw):
        self.starts.append(job)
        self.records[job] = {"extra": {}}
        return NAME

    async def run(self, name, command, *, stdin=None, **kw):
        return 0, SHA if "rev-parse" in command else ""

    def set_extra(self, job, **values):
        self.records[job]["extra"].update(values)

    def record(self, job):
        return self.records.get(job)

    async def finish(self, job):
        self.finished.append(job)
        self.records.pop(job, None)


@pytest.fixture
def svc(client):
    fake = FakeService()
    client.app.state.codespaces = fake
    client.app.state.github = FakeGitHub()
    return fake


def plan(client, status="building", pr=PR):
    store = client.app.state.tickets
    asyncio.run(store.file("flow", "Add a thing", "plan", "body", None))
    t = store.get(1)
    t["status"], t["branch"], t["pr"] = status, "feat/add-a-thing", pr
    store._save(t)


def wait_ready(client):
    for _ in range(200):
        if client.get("/api/tickets/1/preview").json()["status"] != "starting":
            return
        time.sleep(0.02)


def test_preview_routes_owner_only(client, operator, svc):
    plan(client)
    op = operator
    for method, path in (("post", "/api/tickets/1/preview"), ("get", "/api/tickets/1/preview"),
                         ("post", "/api/tickets/1/preview/stop")):
        assert getattr(op, method)(path).status_code == 403
    assert svc.starts == []


def test_second_preview_press_returns_existing(client, svc):
    plan(client)
    first = client.post("/api/tickets/1/preview")
    assert first.status_code == 202 and first.json()["preview_status"] in ("starting", "ready")
    second = client.post("/api/tickets/1/preview")
    assert second.status_code == 200
    assert second.json()["preview_status"] in ("starting", "ready")
    assert svc.starts == ["ticket-1-preview"]


def test_preview_needs_open_pr(client, svc):
    plan(client, pr=None)
    assert client.post("/api/tickets/1/preview").status_code == 409


def test_get_preview_has_login_url_from_registry(client, svc):
    plan(client)
    client.post("/api/tickets/1/preview")
    wait_ready(client)
    body = client.get("/api/tickets/1/preview").json()
    assert set(body) == {"status", "url", "login_url", "commit", "tests"}
    assert body["status"] == "ready" and body["url"] == f"https://{NAME}-7441.app.github.dev"
    assert body["login_url"].startswith(body["url"] + "/login?token=")
    assert body["commit"] == SHA
    ticket_text = (client.app.state.settings.tickets_dir / "0001.md").read_text()
    assert "token=" not in ticket_text and body["login_url"].split("token=")[1] not in ticket_text


def test_stop_preview_deletes(client, svc):
    plan(client)
    client.post("/api/tickets/1/preview")
    wait_ready(client)
    r = client.post("/api/tickets/1/preview/stop")
    assert r.status_code == 200 and r.json()["preview_status"] == "stopped"
    assert svc.finished == ["ticket-1-preview"]
    assert client.get("/api/tickets/1/preview").json()["login_url"] is None


@pytest.mark.parametrize("pull", [
    {"merged": True, "merge_commit": SHA, "url": PR, "title": "t", "open": False},
    {"merged": False, "open": False, "url": PR, "title": "t"},
])
def test_merge_or_close_stops_preview(client, svc, pull):
    plan(client)
    client.post("/api/tickets/1/preview")
    wait_ready(client)
    client.app.state.github.pull = pull

    async def go():
        return await poll_once(client.app.state.tickets, client.app.state.github, None, svc)

    assert asyncio.run(go()) == [1]
    assert svc.finished == ["ticket-1-preview"]
    assert client.app.state.tickets.get(1)["preview_status"] == "stopped"


def test_login_url_null_before_ready_and_after_finish(client, svc):
    plan(client)
    assert client.get("/api/tickets/1/preview").json()["login_url"] is None
    client.post("/api/tickets/1/preview")
    wait_ready(client)
    assert client.get("/api/tickets/1/preview").json()["login_url"] is not None
    svc.records.clear()  # the reaper or a merge deleted the Codespace
    assert client.get("/api/tickets/1/preview").json()["login_url"] is None


def test_exposed_github_refuses_preview(client, svc):
    plan(client)

    async def exposed():
        return {"configured": True, "exposed": True, "default_auth": "subscription"}

    client.app.state.github.status = exposed
    assert client.post("/api/tickets/1/preview").status_code == 409
    assert svc.starts == []


def test_unsent_notice_never_logs_the_token(client, caplog):
    import logging

    from app.operator.telegram import NotPaired

    async def boom(text, slug=None):
        raise NotPaired()

    client.app.state.telegram.send = boom
    caplog.set_level(logging.DEBUG)
    asyncio.run(client.app.state.ticket_notify("Preview ready for ticket 1: https://x/login?token=SECRETTOKEN", "flow"))
    assert "SECRETTOKEN" not in caplog.text and "not sent" in caplog.text


def test_stop_preview_awaits_the_cancelled_task_before_finish(client, svc):
    plan(client)
    order = []
    release = asyncio.Event()

    async def slow_start(job, ref, **kw):
        try:
            await release.wait()
        except asyncio.CancelledError:
            svc.records[job] = {"extra": {}}  # the Codespace gets registered while cancelling
            order.append("registered")
            raise
        return NAME

    real_finish = svc.finish

    async def finish(job):
        order.append(("finish", job in svc.records))
        await real_finish(job)

    svc.start, svc.finish = slow_start, finish
    client.post("/api/tickets/1/preview")
    r = client.post("/api/tickets/1/preview/stop")
    assert r.status_code == 200
    assert order == ["registered", ("finish", True)] and svc.records == {}


def test_dismiss_cancels_and_stops_the_preview(client, svc):
    plan(client)
    client.post("/api/tickets/1/preview")
    wait_ready(client)
    r = client.post("/api/tickets/1/dismiss", json={"reason": "not wanted"})
    assert r.status_code == 200
    assert "ticket-1-preview" in svc.finished
    assert client.app.state.tickets.get(1)["preview_status"] == "stopped"


def test_dismiss_during_starting_preview_cancels_task(client, svc):
    plan(client)
    release = asyncio.Event()
    cancelled = []

    async def slow_start(job, ref, **kw):
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.append(job)
            raise

    svc.start = slow_start
    client.post("/api/tickets/1/preview")
    assert client.post("/api/tickets/1/dismiss", json={"reason": "no"}).status_code == 200
    assert cancelled == ["ticket-1-preview"]
    assert client.app.state.tickets.get(1)["preview_status"] == "stopped"
