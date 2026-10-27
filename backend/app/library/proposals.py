"""Operator proposals: new code for a node, or a new library node, that the owner decides."""

from __future__ import annotations

import asyncio
from typing import Literal

from pydantic import BaseModel, Field

from app.library.envs import EnvError
from app.library.node import publish_version
from app.library.spec import LibrarySpec
from app.nodes.builtin.operator import PROPOSAL


class Case(BaseModel):
    why: str = Field(min_length=200)
    reach: str = Field(min_length=1)
    effect: Literal["read", "write"]


class CodeProposal(BaseModel):
    case: Case
    node_id: str


class NodeProposal(BaseModel):
    case: Case
    spec: LibrarySpec
    replaces: int | None = None


class ProposalError(ValueError):
    """The proposal cannot be made (422)."""


class ProposalNotFound(KeyError):
    pass


class ProposalDecided(Exception):
    """The proposal is not pending or failed any more (409)."""


class ProposalService:
    def __init__(self, run_store, code_gate, library_store, envs, registry, escalations, wake, workflow_store,
                 secrets) -> None:
        self.run_store = run_store
        self.code_gate = code_gate
        self.library = library_store
        self.envs = envs
        self.registry = registry
        self.escalations = escalations
        self.wake = wake
        self.workflow_store = workflow_store
        self.secrets = secrets
        self._lock = asyncio.Lock()  # one decision at a time: a double tap decides once

    async def submit(self, slug: str, kind: str, body: dict) -> dict:
        if kind == "code":
            proposal = CodeProposal.model_validate(body)
            title, texts = self._code_target(slug, proposal)
            what, secrets, packages = f"run new code in {title}", [], []
            stored = proposal.model_dump(mode="json")
        elif kind == "node":
            proposal = NodeProposal.model_validate(body)
            spec = proposal.spec
            if proposal.case.effect != spec.effect:
                raise ProposalError("case.effect must equal the spec's effect")
            latest = self.library.latest(spec.name)
            if proposal.replaces is None:
                if latest is not None:
                    raise ProposalError(f"a node named {spec.name} exists: say which version this replaces")
                what = f"add node {spec.title}"
            else:
                try:
                    self.library.get(spec.name, proposal.replaces)
                except KeyError:
                    raise ProposalError(f"{spec.name} has no version {proposal.replaces}")
                what = f"change {spec.title} to v{latest.version + 1}"
            texts, secrets, packages = None, spec.secrets, spec.packages
            stored = proposal.model_dump(mode="json")
        else:
            raise ProposalError(f"unknown proposal kind {kind!r}")
        id = await self.run_store.proposal_add(slug, kind, stored, texts)
        case = proposal.case
        await self.escalations.open(
            slug,
            f"wants to {what}. Reach: {case.reach}. {case.effect}. Secrets: {', '.join(secrets) or 'none'}. "
            f"Packages: {', '.join(packages) or 'none'}. Why: {case.why[:300]} Tap Approve or Reject.",
            kind="proposal", ref=id,
        )
        return {"id": id, "status": "pending"}

    def _code_target(self, slug: str, proposal: CodeProposal) -> tuple[str, list[str]]:
        try:
            wf = self.workflow_store.load(slug)
        except (FileNotFoundError, ValueError):
            raise ProposalError(f"no workflow {slug}")
        node = next((n for n in wf.nodes if n.id == proposal.node_id), None)
        if node is None:
            raise ProposalError(f"no node {proposal.node_id} in the saved workflow")
        try:
            node_type = self.registry.get(node.type)
            config = self.registry.parse_config(node.type, node.config)
        except Exception:  # noqa: BLE001 - unknown type or invalid config: nothing to approve
            raise ProposalError(f"node {node.id} has no valid code")
        texts = node_type.code_texts(config)
        if not texts:
            raise ProposalError(f"node {node.id} has no code")
        if all(self.code_gate.is_approved(t) for t in texts):
            raise ProposalError(f"the code of node {node.id} is already approved")
        if proposal.case.effect != node_type.effect(config):
            raise ProposalError("case.effect must equal the node's saved effect")
        return node.title or node.id, texts

    async def get(self, id: int) -> dict:
        row = await self.run_store.proposal_get(id)
        if row is None:
            raise ProposalNotFound(id)
        return row

    async def list(self, slug: str | None = None, status: str | None = None) -> list[dict]:
        return await self.run_store.proposal_list(slug, status)

    async def decide(self, id: int, approved: bool, reason: str | None, via: str) -> dict:
        async with self._lock:
            row = await self.get(id)
            if row["status"] not in ("pending", "failed"):
                raise ProposalDecided(id)
            status, error, result = "rejected", None, None
            if approved:
                status = "approved"
                try:
                    result = await self._apply(row)
                except (EnvError, ProposalError) as exc:
                    status, error = "failed", str(exc)
            await self.run_store.proposal_decide(
                id, status, reason=None if approved else reason, error=error, via=via, result=result
            )
            if status != "failed":
                await self.escalations.close_ref("proposal", id, via)
            slug = row["workflow_slug"]
            value = {"id": id, "status": status, "reason": error if status == "failed" else (reason or "no reason given")}
            if result and "type" in result:
                value["type"] = result["type"]
            mode = (await self.run_store.get_workflow_settings(slug))["operator_mode"]
            await self.wake.enqueue(slug, "", PROPOSAL, None, value, mode)
            return await self.get(id)

    async def _apply(self, row: dict) -> dict | None:
        if row["kind"] == "code":
            await self.code_gate.approve(row["code"], via=f"proposal:{row['id']}")
            return None
        proposal = NodeProposal.model_validate(row["body"])
        spec = proposal.spec
        if proposal.replaces is None and self.library.latest(spec.name) is not None:
            raise ProposalError(f"a node named {spec.name} was added meanwhile")
        await self.envs.ensure(spec.packages)
        version = publish_version(
            self.library, self.envs, self.registry, self.secrets, spec,
            proposal={"case": proposal.case.model_dump(), "replaces": proposal.replaces},
            proposed_by=f"operator:{row['workflow_slug']}", proposed_at=row["created"], approved_by="owner",
        )
        return {"type": version.type_key, "version": version.version}
