import asyncio
import json

import pytest

from app.github.service import GitHubError
from app.github.watch import Watcher, live_check, poll_once
from app.store.tickets import TicketStore

PR = "https://github.com/acme/widgets/pull/7"
COMMIT = "abc1234def5678"


async def _sent(store, n):
    await store.file("flow", f"T{n}", "bug", "b", None)
    await store.begin_send(n)
    await store.finish_send(n, f"https://github.com/acme/widgets/issues/{n + 10}", "api")


class FakeGitHub:
    def __init__(self, answers, configured=True):
        self.answers, self.asked, self.configured = answers, [], configured

    async def status(self):
        return {"configured": self.configured}

    async def closing_pull_request(self, number):
        self.asked.append(number)
        answer = self.answers.get(number)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def store(tmp_path):
    return TicketStore(tmp_path / "tickets")


def merged(commit=COMMIT):
    return {"url": PR, "title": "Fix the thing", "merged": True, "merge_commit": commit}


def test_poll_marks_merged_with_the_pull_request_fields(store):
    async def go():
        await _sent(store, 1)
        assert await poll_once(store, FakeGitHub({11: merged()})) == [1]
        t = store.get(1)
        assert (t["status"], t["pr"], t["pr_title"], t["merge_commit"]) == ("merged", PR, "Fix the thing", COMMIT)
        assert await poll_once(store, FakeGitHub({11: merged()})) == []  # no longer sent
    asyncio.run(go())


def test_poll_records_an_unmerged_close_once(store):
    closed = {"url": PR, "title": "x", "merged": False, "merge_commit": None}

    async def go():
        await _sent(store, 1)
        gh = FakeGitHub({11: closed})
        assert await poll_once(store, gh) == [1]
        t = store.get(1)
        assert t["status"] == "sent" and t["pr_closed_unmerged"] and t["pr"] == PR
        assert await poll_once(store, gh) == []
        # a later merge is still picked up
        assert await poll_once(store, FakeGitHub({11: merged()})) == [1]
        assert store.get(1)["status"] == "merged"
    asyncio.run(go())


def test_poll_ignores_tickets_without_a_pull_request(store):
    async def go():
        await _sent(store, 1)
        assert await poll_once(store, FakeGitHub({})) == []
        assert store.get(1)["status"] == "sent"
    asyncio.run(go())


def test_one_github_error_does_not_block_the_others(store, caplog):
    async def go():
        await _sent(store, 1)
        await _sent(store, 2)
        gh = FakeGitHub({11: GitHubError("boom"), 12: merged()})
        assert await poll_once(store, gh) == [2]
        assert store.get(1)["status"] == "sent" and store.get(2)["status"] == "merged"
    asyncio.run(go())
    assert "boom" in caplog.text


class FakeWake:
    def __init__(self):
        self.calls = []

    async def enqueue(self, *args):
        self.calls.append(args)


class FakeRuns:
    async def get_workflow_settings(self, slug):
        return {"operator_mode": "active"}


def fake_git(code, seen=None):
    async def git(args):
        if seen is not None:
            seen.append(args)
        return code, ""
    return git


async def _merged(store, n=1):
    await _sent(store, n)
    await store.mark_merged(n, PR, "Fix the thing", COMMIT)


def test_live_check_closes_and_wakes_when_the_commit_is_in_head(store):
    wake, seen = FakeWake(), []

    async def go():
        await _merged(store)
        assert await live_check(store, fake_git(0, seen), wake, FakeRuns()) == [1]
    asyncio.run(go())
    assert seen == [["merge-base", "--is-ancestor", COMMIT, "HEAD"]]
    t = store.get(1)
    assert t["status"] == "closed" and t["closed_by"] == COMMIT
    [(slug, run_id, port, node, value, mode)] = wake.calls
    assert (slug, run_id, node, mode) == ("flow", "", None, "active") and port == "ticket"
    assert value == {"id": 1, "event": "live", "pr_title": "Fix the thing", "commit": COMMIT}


def test_live_check_leaves_merged_when_not_an_ancestor(store):
    wake = FakeWake()

    async def go():
        await _merged(store)
        assert await live_check(store, fake_git(1), wake, FakeRuns()) == []
    asyncio.run(go())
    assert store.get(1)["status"] == "merged" and wake.calls == []


def test_live_check_without_git_changes_nothing(store):
    async def git(args):
        raise FileNotFoundError("git")

    wake = FakeWake()

    async def go():
        await _merged(store)
        assert await live_check(store, git, wake, FakeRuns()) == []
    asyncio.run(go())
    assert store.get(1)["status"] == "merged" and wake.calls == []


def test_live_check_logs_one_line_when_git_cannot_answer(store, caplog):
    wake = FakeWake()

    async def go():
        await _merged(store, 1)
        await _merged(store, 2)
        assert await live_check(store, fake_git(128), wake, FakeRuns()) == []  # not a checkout
    with caplog.at_level("INFO", logger="app.github.watch"):
        asyncio.run(go())
    assert [r for r in caplog.records if "live check skipped" in r.getMessage()].__len__() == 1
    assert store.get(1)["status"] == "merged" and store.get(2)["status"] == "merged" and wake.calls == []


def test_a_failing_wake_keeps_the_ticket_merged_and_the_next_one_closes(store, caplog):
    class Wake(FakeWake):
        async def enqueue(self, slug, run_id, port, node, value, mode):
            if value["id"] == 1:
                raise RuntimeError("no such workflow")
            await super().enqueue(slug, run_id, port, node, value, mode)

    wake = Wake()

    async def go():
        await _merged(store, 1)
        await _merged(store, 2)
        assert await live_check(store, fake_git(0), wake, FakeRuns()) == [2]
    asyncio.run(go())
    assert store.get(1)["status"] == "merged" and store.get(2)["status"] == "closed"
    assert [c[4]["id"] for c in wake.calls] == [2]
    assert "ticket 1" in caplog.text


def test_poll_skips_a_merged_pull_request_without_a_commit(store, caplog):
    async def go():
        await _sent(store, 1)
        assert await poll_once(store, FakeGitHub({11: merged(None)})) == []
    asyncio.run(go())
    assert store.get(1)["status"] == "sent"
    [record] = [r for r in caplog.records if r.levelname == "WARNING"]
    assert record.exc_info is None


def test_poll_is_quiet_when_a_concurrent_poll_got_there_first(store, caplog):
    class Racing(FakeGitHub):
        async def closing_pull_request(self, number):
            await store.mark_merged(1, PR, "x", COMMIT)  # the other poller wins between read and write
            return merged()

    async def go():
        await _sent(store, 1)
        assert await poll_once(store, Racing({})) == []
    asyncio.run(go())
    assert caplog.records == []


def test_poll_does_nothing_when_github_is_not_configured(store):
    async def go():
        await _sent(store, 1)
        gh = FakeGitHub({11: merged()}, configured=False)
        assert await poll_once(store, gh) == []
        assert gh.asked == []
    asyncio.run(go())


def test_watcher_sleeps_when_github_is_not_configured(store):
    async def go():
        await _sent(store, 1)
        gh = FakeGitHub({11: merged()}, configured=False)
        w = Watcher(store, gh, interval=0.01)
        w.start()
        await asyncio.sleep(0.1)
        await w.stop()
        assert gh.asked == [] and store.get(1)["status"] == "sent"
    asyncio.run(go())


def test_watcher_polls_and_survives_errors(store):
    class Flaky(FakeGitHub):
        async def status(self):
            self.n = getattr(self, "n", 0) + 1
            if self.n == 1:
                raise RuntimeError("transient")
            return await super().status()

    async def go():
        await _sent(store, 1)
        w = Watcher(store, Flaky({11: merged()}), interval=0.01)
        w.start()
        await asyncio.sleep(0.2)
        await w.stop()
        assert store.get(1)["status"] == "merged"
    asyncio.run(go())
