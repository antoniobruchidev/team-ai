"""Decides how an approved plan ticket becomes a cloud Claude Code session."""
from app.build.routine import RoutineRefused, RoutineUnknown
from app.github.service import GitHubError

BUILD_WORKFLOW = "claude-build.yml"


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
    if via == "auto" and routine.status()["configured"]:
        try:
            return "routine", await routine.fire(fire_text(ticket))
        except RoutineRefused:
            pass
        except RoutineUnknown as e:
            raise LaunchUnknown(str(e), route="routine") from None
    try:
        await github.dispatch(
            BUILD_WORKFLOW, "main",
            {"branch": ticket["branch"], "plan": ticket["plan_path"], "auth": auth},
        )
        return "actions", await github.actions_url(BUILD_WORKFLOW)
    except GitHubError as e:
        raise LaunchFailed(str(e)) from None
