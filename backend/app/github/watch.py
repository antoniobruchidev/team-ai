"""Watching GitHub for the pull request of each sent ticket, and closing tickets once their work is in this checkout."""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable

from app.github.service import GitHubError
from app.nodes.builtin.operator import TICKET

log = logging.getLogger(__name__)

INTERVAL = 300.0  # seconds between polls
_ISSUE = re.compile(r"/issues/(\d+)/?$")

Git = Callable[[list[str]], Awaitable[tuple[int, str]]]


async def poll_once(tickets, github) -> list[int]:
    """Record the merged (or closed-unmerged) pull request of every sent ticket; the ids that changed."""
    changed = []
    for row in tickets.list():
        if row["status"] != "sent":
            continue
        match = _ISSUE.search(row.get("issue") or "")
        if not match:
            continue
        try:
            pull = await github.closing_pull_request(int(match.group(1)))
            if pull is None:
                continue
            if pull["merged"]:
                await tickets.mark_merged(row["id"], pull["url"], pull["title"], pull["merge_commit"])
            elif not row["pr_closed_unmerged"]:
                await tickets.mark_pr_closed(row["id"], pull["url"])
            else:
                continue
            changed.append(row["id"])
        except GitHubError as exc:
            log.warning("ticket %s: GitHub check failed: %s", row["id"], exc)
        except Exception:  # noqa: BLE001 - one bad ticket must not stop the others
            log.exception("ticket %s: poll failed", row["id"])
    return changed


async def live_check(tickets, git: Git, wake, run_store) -> list[int]:
    """Close the merged tickets whose merge commit is in the running checkout and wake their operators."""
    closed = []
    for row in tickets.list():
        if row["status"] != "merged" or not row.get("merge_commit"):
            continue
        commit = row["merge_commit"]
        try:
            code, _ = await git(["merge-base", "--is-ancestor", commit, "HEAD"])
        except OSError as exc:
            log.info("live check skipped: git is not available (%s)", type(exc).__name__)
            return closed
        if code != 0:  # 1 is "not an ancestor"; anything else (not a checkout, unknown commit) leaves it merged
            continue
        ticket = await tickets.close_live(row["id"], commit)
        slug = row["workflow"]
        mode = (await run_store.get_workflow_settings(slug))["operator_mode"]
        value = {"id": row["id"], "event": "live", "pr_title": ticket.get("pr_title") or "", "commit": commit}
        await wake.enqueue(slug, "", TICKET, None, value, mode)
        closed.append(row["id"])
    return closed


class Watcher:
    """Polls GitHub every `interval` seconds while it is configured; never raises out of its loop."""

    def __init__(self, tickets, github, interval: float = INTERVAL):
        self._tickets, self._github, self._interval = tickets, github, interval
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _run(self) -> None:
        while True:
            try:
                if (await self._github.status())["configured"]:
                    await poll_once(self._tickets, self._github)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("ticket poll failed")
            await asyncio.sleep(self._interval)
