"""Which TeamAI Codespaces may live, and the loop that deletes the rest."""

import asyncio
import logging
import re
from collections.abc import Callable

from app.codespaces.service import CodespaceError, CodespaceService

log = logging.getLogger(__name__)
TICK_S = 60
KEEP_AWAKE_EVERY = 20  # ticks

_TICKET_JOB = re.compile(r"^ticket-(\d+)-(preview|build)$")


def make_alive(tickets, codespaces: CodespaceService | None = None, since: float | None = None) -> Callable[[str], bool]:
    """True for a job whose ticket still needs it. A node job (run-...) lives only if this process
    started it (record created at or after `since`); with no `since` (the startup sweep) none does."""
    rows = {r.get("id"): r for r in tickets.list()}

    def alive(job: str) -> bool:
        m = _TICKET_JOB.match(job)
        if m is None:
            if since is None or codespaces is None or not job.startswith("run-"):
                return False
            rec = codespaces.record(job)
            return rec is not None and rec.get("created_at", 0) >= since
        t = rows.get(int(m.group(1)))
        if t is None:
            return False
        if m.group(2) == "preview":
            return (t.get("preview_status") in ("starting", "ready") and t.get("status") == "building"
                    and bool(t.get("pr"))
                    and not t.get("pr_closed_unmerged") and not t.get("merge_commit")
                    and t.get("status") != "merged")
        if t.get("pr"):
            return False
        # `launching`: begin_launch has run but finish_launch (which sets the route) has not, and the
        # Codespace is being created. A restart turns it into launch_unknown, so the startup sweep reaps it.
        return t.get("status") == "launching" or (t.get("status") == "building" and t.get("route") == "codespace")

    return alive


INTERRUPTED = "preview interrupted by a restart"


async def fail_interrupted_previews(tickets, codespaces) -> list[int]:
    """At startup no preview task survives: a ticket still `starting` is failed and its Codespace deleted."""
    done = []
    for row in tickets.list():
        if row.get("preview_status") != "starting":
            continue
        try:
            await tickets.preview_failed(row["id"], INTERRUPTED)
        except Exception as e:  # noqa: BLE001
            log.warning("ticket %s: interrupted preview not marked (%s)", row["id"], type(e).__name__)
            continue
        try:
            await codespaces.finish(f"ticket-{row['id']}-preview")
        except Exception as e:  # noqa: BLE001 - the sweep retries
            log.warning("ticket %s: preview Codespace not deleted (%s)", row["id"], type(e).__name__)
        done.append(row["id"])
    return done


NO_PR = "Codespace build ended without a pull request"


async def note_ended_builds(tickets, gone: list[str]) -> None:
    """A build Codespace reaped while its ticket is still `building` with no pull request ran out of time."""
    for job in gone:
        m = _TICKET_JOB.match(job)
        if m is None or m.group(2) != "build":
            continue
        try:
            row = tickets.get(int(m.group(1)))
            if row["status"] == "building" and row.get("route") == "codespace" and not row.get("pr"):
                await tickets.note_launch_error(row["id"], NO_PR)
        except Exception as e:  # noqa: BLE001
            log.warning("ticket %s: build end not noted (%s)", m.group(1), type(e).__name__)


async def note_ended_previews(tickets, gone: list[str]) -> None:
    """A preview Codespace reaped (deadline, closed ticket, new build) is no longer a live preview."""
    for job in gone:
        m = _TICKET_JOB.match(job)
        if m is None or m.group(2) != "preview":
            continue
        try:
            await tickets.stop_preview(int(m.group(1)))
        except Exception as e:  # noqa: BLE001
            log.warning("ticket %s: preview end not noted (%s)", m.group(1), type(e).__name__)


async def sweep(
    codespaces: CodespaceService, tickets, *, awake: bool = False, since: float | None = None,
) -> None:
    """One pass; a failure is logged by type only and never raised (messages may hold secrets)."""
    try:
        gone = await codespaces.reap(make_alive(tickets, codespaces, since))
    except Exception as e:  # noqa: BLE001
        log.warning("codespace reap failed (%s)", type(e).__name__)
        gone = []
    await note_ended_builds(tickets, gone)
    await note_ended_previews(tickets, gone)
    if awake:
        try:
            await codespaces.keep_awake()
        except Exception as e:  # noqa: BLE001
            log.warning("codespace keep-awake failed (%s)", type(e).__name__)


async def run_loop(
    codespaces: CodespaceService, tickets, *, since: float, tick_s: float = TICK_S,
) -> None:
    n = 0
    while True:
        await asyncio.sleep(tick_s)
        n += 1
        await sweep(codespaces, tickets, awake=n % KEEP_AWAKE_EVERY == 0, since=since)
