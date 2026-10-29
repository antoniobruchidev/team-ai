import asyncio
import json

import pytest

from app.github.service import GitHubError
from app.github.watch import Watcher, live_check, poll_once, startup_head
from app.store.tickets import TicketStore

PR = "https://github.com/acme/widgets/pull/7"
COMMIT = "abc1234def5678"
HEAD = "f00dfacef00dface"  # the checkout the backend started from


async def _sent(store, n):
    await store.file("flow", f"T{n}", "bug", "b", None)
    await store.begin_send(n)
    await store.finish_send(n, f"https://github.com/acme/widgets/issues/{n + 10}", "api")


class FakeGitHub:
    def __init__(self, answers, configured=True):
        self.answers, self.asked, self.configured = answers, [], configured

    async def status(self):
        return {"configured": self.configured}

    async def branch_pull(self, branch):
        self.asked.append(branch)
        return self.answers.get(branch)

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
        assert await live_check(store, fake_git(0, seen), wake, FakeRuns(), HEAD) == [1]
    asyncio.run(go())
    assert seen == [["merge-base", "--is-ancestor", COMMIT, HEAD]]
    t = store.get(1)
    assert t["status"] == "closed" and t["closed_by"] == COMMIT
    [(slug, run_id, port, node, value, mode)] = wake.calls
    assert (slug, run_id, node, mode) == ("flow", "", None, "active") and port == "ticket"
    assert value == {"id": 1, "event": "live", "pr_title": "Fix the thing", "commit": COMMIT}


def test_live_check_leaves_merged_when_not_an_ancestor(store):
    wake = FakeWake()

    async def go():
        await _merged(store)
        assert await live_check(store, fake_git(1), wake, FakeRuns(), HEAD) == []
    asyncio.run(go())
    assert store.get(1)["status"] == "merged" and wake.calls == []


def test_live_check_without_git_changes_nothing(store):
    async def git(args):
        raise FileNotFoundError("git")

    wake = FakeWake()

    async def go():
        await _merged(store)
        assert await live_check(store, git, wake, FakeRuns(), HEAD) == []
    asyncio.run(go())
    assert store.get(1)["status"] == "merged" and wake.calls == []


def test_live_check_logs_one_line_without_a_startup_head(store, caplog):
    wake, seen = FakeWake(), []

    async def go():
        await _merged(store, 1)
        await _merged(store, 2)
        assert await live_check(store, fake_git(0, seen), wake, FakeRuns(), None) == []  # not a checkout
    with caplog.at_level("INFO", logger="app.github.watch"):
        asyncio.run(go())
    assert [r for r in caplog.records if "live check skipped" in r.getMessage()].__len__() == 1
    assert seen == [] and wake.calls == []
    assert store.get(1)["status"] == "merged" and store.get(2)["status"] == "merged"


def test_an_unknown_commit_does_not_stop_the_next_ticket(store, caplog):
    wake = FakeWake()

    async def git(args):
        return (128 if args[2] == "0000000deadbeef" else 0), ""

    async def go():
        await _sent(store, 1)
        await store.mark_merged(1, PR, "Not fetched", "0000000deadbeef")
        await _sent(store, 2)
        await store.mark_merged(2, PR, "Fix the thing", COMMIT)
        assert await live_check(store, git, wake, FakeRuns(), HEAD) == [2]
    with caplog.at_level("INFO", logger="app.github.watch"):
        asyncio.run(go())
    assert store.get(1)["status"] == "merged" and store.get(2)["status"] == "closed"
    assert [c[4]["id"] for c in wake.calls] == [2]
    assert "ticket 1" in caplog.text


def test_startup_head_is_the_checked_out_commit_or_none():
    async def git(args):
        assert args == ["rev-parse", "HEAD"]
        return 0, f"{HEAD}\n"

    async def missing(args):
        raise FileNotFoundError("git")

    assert asyncio.run(startup_head(git)) == HEAD
    assert asyncio.run(startup_head(fake_git(128))) is None
    assert asyncio.run(startup_head(missing)) is None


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
        assert await live_check(store, fake_git(0), wake, FakeRuns(), HEAD) == [2]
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


def test_watcher_runs_the_live_check_after_a_poll_that_changed_something(store):
    checks = []

    async def check_live():
        checks.append(store.get(1)["status"])

    async def go():
        await _sent(store, 1)
        w = Watcher(store, FakeGitHub({11: merged()}), interval=0.01, on_changed=check_live)
        w.start()
        await asyncio.sleep(0.1)
        await w.stop()
    asyncio.run(go())
    assert checks == ["merged"]  # once: later polls change nothing


BRANCH = "feat/x"


async def _building(store):
    await store.file("flow", "Plan", "plan", "body", None)
    await store.begin_approve(1, 1)
    await store.finish_design(1, BRANCH, "docs/superpowers/specs/d.md", "a" * 40)
    await store.revise("flow", 1, "Plan", "# Plan")
    await store.begin_approve(1, 2)
    await store.finish_plan(1, "docs/superpowers/plans/p.md", "b" * 40)
    await store.begin_launch(1)
    await store.finish_launch(1, "routine", "https://claude.ai/code/s1")


def _notifier(calls, fail=False):
    async def notify(text, slug):
        calls.append((text, slug))
        if fail:
            raise RuntimeError("telegram down")
    return notify


def _open():
    return {"url": PR, "title": "Plan", "open": True, "merged": False, "merge_commit": None}


def test_poll_records_an_open_plan_pull_once_and_notifies(store):
    calls = []

    async def go():
        await _building(store)
        gh = FakeGitHub({BRANCH: _open()})
        assert await poll_once(store, gh, _notifier(calls)) == [1]
        assert await poll_once(store, gh, _notifier(calls)) == []
    asyncio.run(go())
    assert store.get(1)["pr"] == PR
    assert calls == [(f"Pull request ready for ticket 1: Plan\n{PR}", "flow")]


def test_poll_marks_a_plan_ticket_merged(store):
    wake = FakeWake()

    async def go():
        await _building(store)
        pull = {**merged(), "open": False}
        assert await poll_once(store, FakeGitHub({BRANCH: pull})) == [1]
        assert store.get(1)["status"] == "merged"
        assert await live_check(store, fake_git(0, []), wake, FakeRuns(), HEAD) == [1]
    asyncio.run(go())
    assert store.get(1)["status"] == "closed"
    assert wake.calls[0][4]["event"] == "live"


def test_poll_records_a_closed_plan_pull(store):
    closed = {"url": PR, "title": "x", "open": False, "merged": False, "merge_commit": None}

    async def go():
        await _building(store)
        gh = FakeGitHub({BRANCH: closed})
        assert await poll_once(store, gh) == [1]
        assert await poll_once(store, gh) == []
    asyncio.run(go())
    t = store.get(1)
    assert t["status"] == "building" and t["pr_closed_unmerged"]


def test_a_notify_failure_does_not_stop_the_poll(store, caplog):
    async def go():
        await _building(store)
        await _sent(store, 2)
        gh = FakeGitHub({BRANCH: _open(), 12: merged()})
        assert await poll_once(store, gh, _notifier([], fail=True)) == [2, 1]
    asyncio.run(go())
    assert "notify" in caplog.text


def test_the_plan_poll_skips_an_unreadable_ticket_file(store, tmp_path):
    calls = []

    async def go():
        await _building(store)
        (tmp_path / "tickets" / "0099.md").write_text("\x00 garbage, no front matter")
        assert any(r.get("unreadable") for r in store.list())
        assert await poll_once(store, FakeGitHub({BRANCH: _open()}), _notifier(calls)) == [1]
    asyncio.run(go())
    assert store.get(1)["pr"] == PR
    assert calls == [(f"Pull request ready for ticket 1: Plan\n{PR}", "flow")]
