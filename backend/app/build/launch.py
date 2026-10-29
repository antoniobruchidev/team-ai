"""Decides how an approved plan ticket becomes a cloud Claude Code session."""
import asyncio
import functools
import logging
import re
import shlex
from pathlib import Path

from app.build.routine import RoutineRefused, RoutineUnknown
from app.codespaces.service import CodespaceError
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


PROMPT_FILE = Path(__file__).resolve().parents[3] / "docs" / "guide" / "routine-prompt.md"
NO_PR = "Codespace build ended without a pull request"
CODESPACES_URL = "https://github.com/codespaces"
# Copied from .github/workflows/claude-build.yml (a test compares them); {branch} is the validated feat/ branch.
ALLOWED_TOOLS = (
    "Bash(scripts/test.sh:*),Bash(scripts/test-web.sh:*),Bash(gh pr create:*),Bash(git status:*),"
    "Bash(git diff:*),Bash(git log:*),Bash(git add:*),Bash(git commit:*),Bash(git push origin HEAD:{branch}),"
    "Agent,Read,Edit,Write,Glob,Grep"
)
DISALLOWED_TOOLS = "Edit(.github/**),Write(.github/**)"


@functools.cache
def routine_prompt() -> str:
    """The single fenced block of docs/guide/routine-prompt.md."""
    blocks = re.findall(r"^```[^\n]*\n(.*?)^```", PROMPT_FILE.read_text(encoding="utf-8"), re.S | re.M)
    if len(blocks) != 1:
        raise RuntimeError("docs/guide/routine-prompt.md must hold exactly one fenced block")
    return blocks[0].strip()


async def _codespace_launch(ticket: dict, codespaces, claude) -> tuple[str, str]:
    if claude is None or codespaces is None or not claude.configured():
        raise LaunchFailed("no Claude token for the Codespace route: set it in Codespaces")
    token = claude.token()
    job, branch = f"ticket-{ticket['id']}-build", ticket["branch"]
    try:
        name = await codespaces.start(job, branch, machine="standardLinux32gb", minutes=360)
    except CodespaceError as e:
        raise LaunchFailed(str(e)) from None
    try:
        code, out = await codespaces.run(name, "git rev-parse HEAD")
        if code != 0:
            await _drop(codespaces, job)
            raise LaunchFailed("could not read the branch head in the Codespace")
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        if not lines or lines[-1] != ticket["plan_commit"]:  # ssh may print noise before the sha
            await _drop(codespaces, job)
            raise LaunchFailed("the branch moved since the plan was approved")
        text = f"{routine_prompt()}\n\n<routine-fire-payload>\n{fire_text(ticket)}\n</routine-fire-payload>\n"
        code, _ = await codespaces.run(name, "cat > /tmp/build-prompt.txt", stdin=text)
        if code != 0:
            raise CodespaceError("could not write the build prompt")
        command = (
            "read -r CLAUDE_CODE_OAUTH_TOKEN; export CLAUDE_CODE_OAUTH_TOKEN; "
            'nohup claude -p "$(cat /tmp/build-prompt.txt)" '
            f'--allowedTools "{ALLOWED_TOOLS.format(branch=shlex.quote(branch))}" '
            f'--disallowedTools "{DISALLOWED_TOOLS}" >/tmp/build.log 2>&1 &'
        )
        code, _ = await codespaces.run(name, command, stdin=token + "\n")
        if code != 0:
            raise CodespaceError("could not start Claude")
    except LaunchFailed:
        raise
    except CodespaceError as e:
        await _drop(codespaces, job)
        raise LaunchFailed(str(e)) from None
    except BaseException:
        await _drop(codespaces, job)
        raise
    return "codespace", CODESPACES_URL


async def _drop(codespaces, job: str) -> None:
    try:
        await asyncio.shield(codespaces.finish(job))
    except (Exception, asyncio.CancelledError):
        pass  # the reaper retries; never mask the original error


async def launch(
    ticket: dict, github, routine, auth: str, *, via: str = "auto", codespaces=None, claude=None,
) -> tuple[str, str]:
    if via == "codespace":
        return await _codespace_launch(ticket, codespaces, claude)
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
