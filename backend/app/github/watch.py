"""Watching GitHub for the pull request of each sent ticket, and closing tickets once their work is in this checkout."""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable

from app.github.service import GitHubError
from app.nodes.builtin.operator import TICKET
from app.store.tickets import TicketStateError

log = logging.getLogger(__name__)

INTERVAL = 300.0  # seconds between polls
_ISSUE = re.compile(r"/issues/(\d+)/?$")

Git = Callable[[list[str]], Awaitable[tuple[int, str]]]


Notify = Callable[[str, str], Awaitable[None]]


async def poll_once(tickets, github, notify: Notify | None = None, codespaces=None) -> list[int]:
    """Record the merged (or closed-unmerged) pull request of every sent ticket, and follow each building plan
    ticket by its branch (`notify` hears when its pull request opens); the ids that changed."""
    if not (await github.status())["configured"]:
        return []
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
                if not pull.get("merge_commit"):
                    log.warning("ticket %s: pull request is merged but GitHub gave no merge commit", row["id"])
                    continue
                await tickets.mark_merged(row["id"], pull["url"], pull["title"], pull["merge_commit"])
            elif not row["pr_closed_unmerged"]:
                await tickets.mark_pr_closed(row["id"], pull["url"])
            else:
                continue
            changed.append(row["id"])
        except TicketStateError:  # a concurrent poll recorded it first
            continue
        except GitHubError as exc:
            log.warning("ticket %s: GitHub check failed: %s", row["id"], exc)
        except Exception:  # noqa: BLE001 - one bad ticket must not stop the others
            log.exception("ticket %s: poll failed", row["id"])
    for row in tickets.list():
        if row.get("kind") != "plan" or row["status"] != "building" or not row.get("branch"):
            continue
        try:
            if await _follow_branch(tickets, github, row, notify):
                changed.append(row["id"])
                await _stop_preview(tickets, codespaces, row["id"])
                await _finish_build(tickets, codespaces, row["id"])
        except TicketStateError:  # a concurrent poll recorded it first
            continue
        except GitHubError as exc:
            log.warning("ticket %s: GitHub check failed: %s", row["id"], exc)
        except Exception:  # noqa: BLE001 - one bad ticket must not stop the others
            log.exception("ticket %s: poll failed", row["id"])
    return changed


async def _finish_build(tickets, codespaces, id: int) -> None:
    """Once a codespace-route build has its pull request, its Codespace is done."""
    if codespaces is None or tickets.get(id).get("route") != "codespace":
        return
    try:
        await codespaces.finish(f"ticket-{id}-build")
    except Exception as exc:  # noqa: BLE001 - the reaper retries
        log.warning("ticket %s: build Codespace not deleted (%s)", id, type(exc).__name__)


async def _stop_preview(tickets, codespaces, id: int) -> None:
    """After a merge or an unmerged close the pull request is no longer open: its preview goes."""
    if codespaces is None:
        return
    row = tickets.get(id)
    if row.get("pr_closed_unmerged") or row["status"] == "merged":
        try:
            await codespaces.finish(f"ticket-{id}-preview")
        except Exception as exc:  # noqa: BLE001 - the reaper retries
            log.warning("ticket %s: preview Codespace not deleted (%s)", id, type(exc).__name__)
        await tickets.stop_preview(id)


async def _follow_branch(tickets, github, row, notify: Notify | None) -> bool:
    """Record the pull request of a building plan ticket's branch; True when the ticket changed."""
    pull = await github.branch_pull(row["branch"])
    if pull is None:
        return False
    if pull["merged"]:
        if not pull.get("merge_commit"):
            log.warning("ticket %s: pull request is merged but GitHub gave no merge commit", row["id"])
            return False
        await tickets.mark_merged(row["id"], pull["url"], pull["title"], pull["merge_commit"])
    elif pull["open"]:
        if not await tickets.mark_pr_open(row["id"], pull["url"]):
            return False
        if notify is not None:
            try:
                await notify(f"Pull request ready for ticket {row['id']}: {row['title']}\n{pull['url']}", row["workflow"])
            except Exception:  # noqa: BLE001 - the owner missing a buzz must not stop the poll
                log.exception("ticket %s: notify failed", row["id"])
    elif not row["pr_closed_unmerged"]:
        await tickets.mark_pr_closed(row["id"], pull["url"])
    else:
        return False
    return True


async def startup_head(git: Git) -> str | None:
    """The commit the running code was started from; None when this is not a git checkout."""
    try:
        code, out = await git(["rev-parse", "HEAD"])
    except OSError:
        return None
    return (out.strip() or None) if code == 0 else None


async def live_check(tickets, git: Git, wake, run_store, head: str | None) -> list[int]:
    """Close the merged tickets whose merge commit is in `head`, the running checkout, and wake their operators."""
    if head is None:
        log.info("live check skipped: the backend did not start from a git checkout")
        return []
    closed = []
    for row in tickets.list():
        if row["status"] != "merged" or not row.get("merge_commit"):
            continue
        commit = row["merge_commit"]
        try:
            code, _ = await git(["merge-base", "--is-ancestor", commit, head])
        except OSError as exc:
            log.info("live check skipped: git is not available (%s)", type(exc).__name__)
            return closed
        if code == 1:  # not an ancestor: not live yet
            continue
        if code != 0:  # the commit is unknown here (not fetched yet): not live yet
            log.info("ticket %s: live check skipped, git exited %s", row["id"], code)
            continue
        try:
            slug = row["workflow"]
            mode = (await run_store.get_workflow_settings(slug))["operator_mode"]
            value = {"id": row["id"], "event": "live", "pr_title": row.get("pr_title") or "", "commit": commit}
            # Wake first: a failure leaves the ticket merged for the next start, never closed without a wake.
            await wake.enqueue(slug, "", TICKET, None, value, mode)
            await tickets.close_live(row["id"], commit)
        except Exception:  # noqa: BLE001 - one ticket must not stop the others
            log.exception("ticket %s: live wake failed", row["id"])
            continue
        closed.append(row["id"])
    return closed


class Watcher:
    """Polls GitHub every `interval` seconds while it is configured; never raises out of its loop.

    `on_changed` runs after a poll that changed a ticket: a pull request merged since startup may already be live.
    """

    def __init__(
        self, tickets, github, interval: float = INTERVAL, on_changed: Callable[[], Awaitable[None]] | None = None,
        notify: Notify | None = None, codespaces=None,
    ):
        self._tickets, self._github, self._interval = tickets, github, interval
        self._on_changed, self._notify, self._codespaces = on_changed, notify, codespaces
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
                    if await poll_once(self._tickets, self._github, self._notify, self._codespaces) and self._on_changed is not None:
                        await self._on_changed()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("ticket poll failed")
            await asyncio.sleep(self._interval)
