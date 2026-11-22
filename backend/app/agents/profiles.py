import asyncio
import re

from pydantic import BaseModel, field_validator

ACTIONS: tuple[str, ...] = ("rerun_step", "run_tests", "restart_service", "stop_service")
# The Claude Code built-in tools a profile may give its agent, by the name the owner ticks.
TOOLS: tuple[str, ...] = ("web", "files")
CLAUDE_TOOLS: dict[str, tuple[str, ...]] = {
    "web": ("WebSearch", "WebFetch"),
    "files": ("Read", "Write", "Edit", "Glob", "Grep"),
}
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,23}$")


class Profile(BaseModel):
    name: str
    actions: list[str]
    tools: list[str] = []

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not NAME_RE.match(v):
            raise ValueError("a profile name is a lowercase letter then up to 23 lowercase letters, digits or dashes")
        return v

    @field_validator("actions")
    @classmethod
    def _actions(cls, v: list[str]) -> list[str]:
        unknown = sorted(set(v) - set(ACTIONS))
        if unknown:
            raise ValueError(f"unknown actions: {', '.join(unknown)}")
        return sorted(set(v))

    @field_validator("tools")
    @classmethod
    def _tools(cls, v: list[str]) -> list[str]:
        unknown = sorted(set(v) - set(TOOLS))
        if unknown:
            raise ValueError(f"unknown tools: {', '.join(unknown)}")
        return sorted(set(v))


def box_agent_uses(store, name: str) -> list[tuple[str, str]]:
    """(slug, box path) of every box agent with this profile in the stored workflows (`store` is
    the WorkflowStore), inner boxes included."""
    from app.engine.boxes import box_agents

    uses = []
    for row in store.list():
        try:
            wf = store.load(row["slug"])
        except (OSError, ValueError):
            continue  # a file that does not load holds no agent anyone can use
        uses.extend((row["slug"], path) for path, agent in box_agents(wf).items() if agent.profile == name)
    return uses


def agent_step_uses(store, name: str, registry) -> list[tuple[str, str]]:
    """(slug, step path) of every agent step whose configured profile is `name` in the stored
    workflows, inside groups and published masters (whose inner steps run too)."""
    from app.engine.boxes import agent_steps

    uses = []
    for row in store.list():
        try:
            wf = store.load(row["slug"])
        except (OSError, ValueError):
            continue
        uses.extend((row["slug"], path) for path, node in agent_steps(wf, registry).items()
                    if isinstance(node.config, dict) and node.config.get("profile") == name)
    return uses


async def sync_profile_users(store, name: str, sync, registry=None) -> None:
    """After a change to profile `name`, `sync(slug, wf)` (async) for every stored workflow whose
    box agents, or (with a `registry`) agent steps, use it, so their files follow the profile."""
    slugs = {slug for slug, _ in box_agent_uses(store, name)}
    if registry is not None:
        slugs |= {slug for slug, _ in agent_step_uses(store, name, registry)}
    for slug in sorted(slugs):
        try:
            wf = store.load(slug)
        except (OSError, ValueError):
            continue
        await sync(slug, wf)


class ProfileStore:
    def __init__(self, runs):
        self.runs = runs
        # Held by every change, from the read it is judged against to its write: the owner's
        # save and delete, a proposal's narrowing and an approval.
        self.lock = asyncio.Lock()

    async def get(self, name: str) -> Profile | None:
        return await self.runs.agent_profile_get(name)

    async def list(self) -> list[Profile]:
        return await self.runs.agent_profiles_list()

    async def put(self, profile: Profile) -> None:
        await self.runs.agent_profile_put(profile)

    async def delete(self, name: str) -> None:
        await self.runs.agent_profile_delete(name)

    @staticmethod
    def widens(old: Profile | None, new: Profile) -> bool:
        """True when this save needs the owner's approval: a new profile, or one with an action or a tool it lacked."""
        return (old is None or bool(set(new.actions) - set(old.actions))
                or bool(set(new.tools) - set(old.tools)))
