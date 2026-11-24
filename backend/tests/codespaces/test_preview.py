import asyncio

import pytest

from app.codespaces.preview import run_preview
from app.codespaces.service import CodespaceError
from app.store.tickets import TicketStore

PR = "https://github.com/o/r/pull/7"
SHA = "b" * 40
NAME = "teamai-ticket-1-preview-x1y2"


class FakeService:
    def __init__(self, test_codes=(0, 0), fail_on=None):
        self.calls, self.extra, self.finished = [], {}, []
        self.test_codes, self.fail_on = list(test_codes), fail_on

    async def start(self, job, ref, *, machine, minutes, **kw):
        self.calls.append(("start", job, ref, machine, minutes))
        if self.fail_on == "start":
            raise CodespaceError("no quota")
        return NAME

    async def run(self, name, command, *, stdin=None, timeout_s=3600, push=True):
        self.calls.append(("run", command, stdin, push))
        if self.fail_on and self.fail_on in command:
            return 1, "bad"
        if command == "git rev-parse HEAD":
            return 0, SHA + "\n"
        if command == "scripts/test.sh":
            return self.test_codes[0], ""
        if command == "scripts/test-web.sh":
            return self.test_codes[1], ""
        return 0, ""

    def set_extra(self, job, **values):
        self.extra[job] = values

    async def finish(self, job):
        self.finished.append(job)


async def make(tmp_path):
    store = TicketStore(tmp_path)
    await store.file("flow", "Add a thing", "plan", "body", None)
    t = store.get(1)
    t["status"], t["branch"], t["pr"] = "building", "feat/add-a-thing", PR
    store._save(t)
    await store.begin_preview(1)
    return store


async def go(store, svc):
    sent = []

    async def notify(text, slug):
        sent.append((text, slug))

    await run_preview(1, store, svc, notify)
    return sent


async def test_preview_happy_path(tmp_path):
    store, svc = await make(tmp_path), FakeService()
    sent = await go(store, svc)
    cmds = [c[1] for c in svc.calls if c[0] == "run"]
    assert svc.calls[0] == ("start", "ticket-1-preview", "feat/add-a-thing", "basicLinux32gb", 60)
    assert cmds[:3] == ["git rev-parse HEAD", "scripts/test.sh", "scripts/test-web.sh"]
    assert "HARNESS_TICKETS_DIR=/tmp/preview-tickets" in cmds[4] and "7440" in cmds[4]
    assert "HARNESS_DEVICE_APPROVAL=false" in cmds[4]  # nobody is at that TeamAI to press Allow
    assert "curl -s localhost:7441" in cmds[5]
    row = store.get(1)
    assert row["preview_status"] == "ready" and row["preview_commit"] == SHA
    assert row["preview_tests"] == "backend: pass · web: pass"
    assert row["preview_url"] == f"https://{NAME}-7441.app.github.dev"
    login = svc.extra["ticket-1-preview"]["login"]
    assert login.startswith(row["preview_url"] + "/login?token=")
    assert sent == [(f"Preview ready for ticket 1: {login}", "flow")]
    assert not svc.finished


async def test_preview_starts_even_when_tests_fail(tmp_path):
    store, svc = await make(tmp_path), FakeService(test_codes=(1, 1))
    await go(store, svc)
    row = store.get(1)
    assert row["preview_status"] == "ready" and row["preview_tests"] == "backend: fail · web: fail"


@pytest.mark.parametrize("fail_on", ["start", "npm run dev", "curl"])
async def test_preview_failure_deletes_and_marks_failed(tmp_path, fail_on):
    store, svc = await make(tmp_path), FakeService(fail_on=fail_on)
    sent = await go(store, svc)
    row = store.get(1)
    assert row["preview_status"] == "failed" and row["preview_url"] is None
    assert svc.finished == ["ticket-1-preview"] and sent == []


async def test_preview_runs_without_push(tmp_path):
    store, svc = await make(tmp_path), FakeService()
    await go(store, svc)
    runs = [c for c in svc.calls if c[0] == "run"]
    assert runs and all(c[3] is False for c in runs)


async def test_owner_token_only_on_stdin(tmp_path):
    store, svc = await make(tmp_path), FakeService()
    await go(store, svc)
    token = svc.extra["ticket-1-preview"]["login"].split("token=")[1]
    assert len(token) >= 32
    stdins = [c[2] for c in svc.calls if c[0] == "run" and c[2] is not None]
    assert stdins == [token]
    assert all(token not in str(c[:2]) + str(c[3:]) for c in svc.calls if c[0] == "run")
    assert token not in (tmp_path / "0001.md").read_text()


async def test_stopped_meanwhile_still_cleans_up(tmp_path):
    store, svc = await make(tmp_path), FakeService()
    await store.stop_preview(1)
    await go(store, svc)
    assert store.get(1)["preview_status"] == "stopped" and svc.finished == ["ticket-1-preview"]
