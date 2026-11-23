"""Deploy, update, settings push and remove as proposals: the Operator or the owner asks, the owner
approves, and only then does the Deployer run. The proposal's workflow is the package slug.

A stored body holds names only. Keys pasted at approval are an argument of `apply`: they go to the
Deployer and are dropped with the request, never written to the row, a log line or an answer."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, ValidationError, field_validator

from app.deployer.inputs import DeployRefused, deploy_inputs, running_keys, summary
from app.deployer.ops import NotDeployed, OperationRunning, update_plan
from app.deployer.transport import TransportError
from app.library.proposals import ApprovalRefused, MissingKeys

KINDS = ("deploy", "update", "settings_push", "remove")
KEY_NAME = re.compile(r"^(provider|secret):[A-Za-z0-9_.-]{1,64}$")
_PUSH_STATES = ("deployed", "stopped")


def needs_approval(op: str) -> bool:
    """The operations that wait for the owner: the one place a later loosening changes."""
    return op in {"deploy", "update", "settings_push", "remove"}


class AgentsChoice(BaseModel):
    provider: str = Field(min_length=1, max_length=100)
    model: str | None = Field(default=None, max_length=200)


class DeployProposal(BaseModel):
    server: str = Field(max_length=100)
    version: int = Field(ge=1)
    listen_tailnet: bool = False
    agents_provider: str | None = Field(default=None, max_length=100)
    agents_model: str | None = Field(default=None, max_length=200)


class UpdateProposal(BaseModel):
    server: str = Field(max_length=100)
    version: int = Field(ge=1)


class PushProposal(BaseModel):
    server: str = Field(max_length=100)
    keys: list[str] = Field(default_factory=list, max_length=50)  # names only
    destinations: bool = False
    rotate_hook: bool = False

    @field_validator("keys")
    @classmethod
    def _names(cls, v: list[str]) -> list[str]:
        for name in v:
            if not KEY_NAME.fullmatch(name):
                raise ValueError("a key is named provider:<name> or secret:<NAME>")
        return sorted(set(v))


class RemoveProposal(BaseModel):
    server: str = Field(max_length=100)


def refused(exc: Exception) -> ApprovalRefused:
    """The Deployer's refusals as the answer the owner or the Operator reads."""
    if isinstance(exc, ApprovalRefused):
        return exc
    if isinstance(exc, DeployRefused):
        return ApprovalRefused(422, {"problems": exc.problems})
    if isinstance(exc, OperationRunning):
        return ApprovalRefused(409, str(exc))
    if isinstance(exc, (NotDeployed, TransportError)):
        return ApprovalRefused(422, {"problems": [str(exc)]})
    raise exc


def _check_keys(keys: dict[str, str] | None, needed) -> dict[str, str]:
    """Only the keys `needed`; MissingKeys names those not given. From the phone `keys` is None."""
    keys = keys or {}
    missing = sorted(set(needed) - set(keys))
    if missing:
        raise MissingKeys(missing)
    return {k: v for k, v in keys.items() if k in set(needed)}


def _agents(choice: dict | None, body: DeployProposal) -> dict | None:
    if choice is not None:
        return AgentsChoice.model_validate(choice).model_dump()
    if body.agents_provider:
        return {"provider": body.agents_provider, "model": body.agents_model}
    return None


async def _deployment(state, server: str, slug: str) -> dict:
    row = await state.run_store.deployment_get(server, slug)
    if row is None:
        raise DeployRefused([f"{slug} is not deployed on {server}"])
    return row


async def _running(state, slug: str, row: dict) -> dict:
    record = await state.run_store.package_get(slug, row.get("healthy_version") or row["version"])
    return record["manifest"] if record is not None else {}


def _agents_provider(row: dict) -> str | None:
    agents = row.get("agents")
    return agents.get("provider") if isinstance(agents, dict) else None


async def deploy_plan(state, server: str, slug: str, version: int, agents_provider: str | None, *,
                      agents_on_approval: bool = False):
    """A deploy's inputs, refused ("use update") over a package that is deployed or stopped there:
    the Deployer would refuse it at approval, the owner hears it now. `agents_on_approval`: a
    proposal may leave the agents' provider to the approval page."""
    existing = await state.run_store.deployment_get(server, slug)
    if existing is not None and existing["state"] in ("deployed", "stopped"):
        raise DeployRefused([f"{slug} is already deployed on {server}: use update"])
    return await deploy_inputs(state, server, slug, version, agents_provider=agents_provider,
                               agents_on_approval=agents_on_approval)


class _Kind:
    def __init__(self, state) -> None:
        self.state = state


class DeployKind(_Kind):
    async def submit(self, slug: str, body: dict) -> tuple[dict, str]:
        b = DeployProposal.model_validate(body)
        inp = await deploy_plan(self.state, b.server, slug, b.version, b.agents_provider, agents_on_approval=True)
        agents = (f"{b.agents_provider}/{b.agents_model or 'default'}" if b.agents_provider
                  else (f"chosen on approval from {', '.join(inp.agent_providers)}, with its key"
                        if inp.agent_providers else "none"))
        facts = (f"wants to deploy {slug} v{b.version} to {b.server}. The keys are pasted in TeamAI.\n"
                 f"{summary(inp, None)}\nagents: {agents}\n"
                 f"tailnet address: {'yes' if b.listen_tailnet else 'no'}")
        return b.model_dump(mode="json"), facts

    async def apply(self, row: dict, *, keys: dict[str, str] | None, agents: dict | None) -> dict:
        b = DeployProposal.model_validate(row["body"])
        slug = row["workflow_slug"]
        try:
            choice = _agents(agents, b)
        except ValidationError:
            raise ApprovalRefused(422, "agents: a provider and a model") from None
        try:
            inp = await deploy_plan(self.state, b.server, slug, b.version, choice["provider"] if choice else None)
            if not inp.agent_providers:
                choice = None
            used = _check_keys(keys, inp.keys_needed)
            await self.state.deployer.deploy(inp, used, choice, listen_tailnet=b.listen_tailnet)
        except (DeployRefused, OperationRunning, NotDeployed, TransportError) as exc:
            raise refused(exc) from None
        return {"op": "deploy", "server": b.server, "slug": slug, "version": b.version, "agents": choice}


class UpdateKind(_Kind):
    async def submit(self, slug: str, body: dict) -> tuple[dict, str]:
        b = UpdateProposal.model_validate(body)
        try:
            _, text, ask = await update_plan(self.state, b.server, slug, b.version)
        except NotDeployed as exc:
            raise DeployRefused([str(exc)]) from None
        facts = (f"wants to update {slug} on {b.server} to v{b.version}.\n{text}\n"
                 f"keys to paste in TeamAI: {', '.join(ask) or 'none'}")
        return b.model_dump(mode="json"), facts

    async def apply(self, row: dict, *, keys: dict[str, str] | None, agents: dict | None) -> dict:
        b = UpdateProposal.model_validate(row["body"])
        slug = row["workflow_slug"]
        try:
            inp, _, ask = await update_plan(self.state, b.server, slug, b.version)
            await self.state.deployer.update(inp, _check_keys(keys, ask))
        except (DeployRefused, OperationRunning, NotDeployed, TransportError) as exc:
            raise refused(exc) from None
        return {"op": "update", "server": b.server, "slug": slug, "version": b.version}


class PushKind(_Kind):
    async def submit(self, slug: str, body: dict) -> tuple[dict, str]:
        b = PushProposal.model_validate(body)
        row = await _deployment(self.state, b.server, slug)
        if row["state"] not in _PUSH_STATES:
            raise DeployRefused([f"{b.server}/{slug} is {row['state']}"])
        uses = running_keys(await _running(self.state, slug, row), _agents_provider(row))
        unknown = [k for k in b.keys if k not in uses]
        if unknown:
            raise DeployRefused([f"key {k}: the package on {b.server} does not use it" for k in unknown])
        if not (b.keys or b.destinations or b.rotate_hook):
            raise DeployRefused(["nothing to push: name a key, the destinations or the webhook secret"])
        facts = (f"wants to push settings to {slug} on {b.server} and restart it.\n"
                 f"keys to paste in TeamAI: {', '.join(b.keys) or 'none'}\n"
                 f"destinations rewritten: {'yes' if b.destinations else 'no'}\n"
                 f"new webhook secret: {'yes' if b.rotate_hook else 'no'}")
        return b.model_dump(mode="json"), facts

    async def apply(self, row: dict, *, keys: dict[str, str] | None, agents: dict | None) -> dict:
        b = PushProposal.model_validate(row["body"])
        slug = row["workflow_slug"]
        try:
            used = _check_keys(keys, b.keys)
            await self.state.deployer.push(b.server, slug, keys=used, destinations=b.destinations,
                                           rotate_hook=b.rotate_hook)
        except (DeployRefused, OperationRunning, NotDeployed, TransportError) as exc:
            raise refused(exc) from None
        return {"op": "settings_push", "server": b.server, "slug": slug}


class RemoveKind(_Kind):
    async def submit(self, slug: str, body: dict) -> tuple[dict, str]:
        b = RemoveProposal.model_validate(body)
        row = await _deployment(self.state, b.server, slug)
        try:
            size = f"{await self.state.deployer.size(b.server, slug)} bytes"
        except (TransportError, NotDeployed, ValueError):
            size = "unknown (the server did not answer)"
        facts = (f"wants to remove {slug} v{row['version']} from {b.server}: the service, the package and "
                 f"its stored data ({size}), and its health instance.")
        return b.model_dump(mode="json"), facts

    async def apply(self, row: dict, *, keys: dict[str, str] | None, agents: dict | None) -> dict:
        b = RemoveProposal.model_validate(row["body"])
        slug = row["workflow_slug"]
        try:
            await self.state.deployer.remove(b.server, slug)
        except (DeployRefused, OperationRunning, NotDeployed, TransportError) as exc:
            raise refused(exc) from None
        return {"op": "remove", "server": b.server, "slug": slug}


def kinds(state) -> dict:
    """The handlers ProposalService.extra_kinds dispatches the four kinds to."""
    return {"deploy": DeployKind(state), "update": UpdateKind(state),
            "settings_push": PushKind(state), "remove": RemoveKind(state)}


async def used_by(state, *, destination: str | None = None, webhook: str | None = None) -> str | None:
    """`<server>/<slug>` of a deployment whose package posts to `destination`, or to TeamAI's
    webhook `webhook` through one of its destinations; None when none does."""
    for row in await state.run_store.deployments_list():
        names: set[str] = set()
        for n in {row["version"], row.get("healthy_version")} - {None}:
            record = await state.run_store.package_get(row["slug"], n)
            names |= set((record or {}).get("manifest", {}).get("destinations") or [])
        if destination is not None and destination in names:
            return f"{row['server']}/{row['slug']}"
        if webhook is not None:
            for name in names:
                dest = state.destinations.get(name)
                try:
                    path = urlsplit(dest["url"]).path if dest else ""
                except ValueError:
                    path = ""
                if path.rstrip("/") == f"/hooks/{webhook}":
                    return f"{row['server']}/{row['slug']}"
    return None
