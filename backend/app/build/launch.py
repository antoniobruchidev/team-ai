"""Decides how an approved plan ticket becomes a cloud Claude Code session."""
import logging
import re

from app.build.routine import RoutineRefused, RoutineUnknown
from app.github.service import GitHubError

BUILD_WORKFLOW = "claude-build.yml"
log = logging.getLogger(__name__)


def slug_for(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40].strip("-")
    return slug or "feature"


def doc_paths(title: str, day: str) -> tuple[str, str]:
    slug = slug_for(title)
    return f"docs/superpowers/specs/{day}-{slug}-design.md", f"docs/superpowers/plans/{day}-{slug}.md"


class LaunchUnknown(Exception):
    """The launch may have started a session; do not retry blindly."""

    def __init__(self, message: str, route: str):
        super().__init__(message)
        self.route = route


class LaunchFailed(Exception):
    """Nothing was started."""


def fire_text(ticket: dict) -> str:
    return (
        f"Branch: {ticket['branch']}\n"
        f"Design: {ticket['design_path']}\n"
        f"Plan: {ticket['plan_path']}\n"
        f"Commit: {ticket['plan_commit']}"
    )


async def launch(ticket: dict, github, routine, auth: str, *, via: str = "auto") -> tuple[str, str]:
    refused = ""
    if via == "auto" and routine.status()["configured"]:
        try:
            return "routine", await routine.fire(fire_text(ticket))
        except RoutineRefused as e:
            # RoutineRefused carries only an HTTP status or an exception type, never the token.
            log.warning("routine refused the build launch (%s); falling back to Actions", e)
            refused = f"Routine refused ({e}); "
        except RoutineUnknown as e:
            raise LaunchUnknown(str(e), route="routine") from None
    try:
        await github.dispatch(
            BUILD_WORKFLOW, "main",
            {"branch": ticket["branch"], "plan": ticket["plan_path"], "auth": auth, "commit": ticket["plan_commit"]},
        )
        return "actions", await github.actions_url(BUILD_WORKFLOW)
    except GitHubError as e:
        raise LaunchFailed(f"{refused}{e}") from None
