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


def make_alive(tickets) -> Callable[[str], bool]:
    """True for a job whose ticket still needs it. Node jobs (run-...) never survive a restart."""
    rows = {r.get("id"): r for r in tickets.list()}

    def alive(job: str) -> bool:
        m = _TICKET_JOB.match(job)
        if m is None:
            return False
        t = rows.get(int(m.group(1)))
        if t is None:
            return False
        if m.group(2) == "preview":
            return (t.get("preview_status") in ("starting", "ready") and bool(t.get("pr"))
                    and not t.get("pr_closed_unmerged") and not t.get("merge_commit")
                    and t.get("status") != "merged")
        return t.get("status") == "building" and t.get("route") == "codespace"

    return alive


async def sweep(codespaces: CodespaceService, tickets, *, awake: bool = False) -> None:
    """One pass; a failure is logged by type only and never raised (messages may hold secrets)."""
    try:
        await codespaces.reap(make_alive(tickets))
    except CodespaceError as e:
        log.warning("codespace reap failed (%s)", type(e).__name__)
    except Exception as e:  # noqa: BLE001
        log.warning("codespace reap failed (%s)", type(e).__name__)
    if awake:
        try:
            await codespaces.keep_awake()
        except Exception as e:  # noqa: BLE001
            log.warning("codespace keep-awake failed (%s)", type(e).__name__)


async def run_loop(codespaces: CodespaceService, tickets, *, tick_s: float = TICK_S) -> None:
    n = 0
    while True:
        await asyncio.sleep(tick_s)
        n += 1
        await sweep(codespaces, tickets, awake=n % KEEP_AWAKE_EVERY == 0)
