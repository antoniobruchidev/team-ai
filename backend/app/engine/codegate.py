"""Operator-written code runs only once its exact text is approved.

Approval is by hash of the text. The owner's saves approve, code already on disk at the first
start is approved (seed), anything else waits. Templates are sandboxed, so they are not code.

Every text a saved workflow held while it was not approved is remembered as "seen": an owner
save, create, import or library version never approves it, so the owner cannot launder the
operator's code by carrying it back (a canvas merge, an Export then Import). Only a decided
proposal approves a seen text.
"""

from __future__ import annotations

import hashlib
from typing import Iterable

from app.engine.graph import Workflow
from app.nodes.registry import Registry
from app.store.runs import RunStore


def code_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class CodeGate:
    def __init__(self) -> None:
        self._store: RunStore | None = None
        self._approved: set[str] = set()
        self._seen: set[str] = set()

    async def load(self, run_store: RunStore) -> None:
        self._store = run_store
        self._approved = await run_store.code_approved_all()
        self._seen = await run_store.code_seen_all()

    def is_approved(self, text: str) -> bool:
        return code_hash(text) in self._approved

    def is_seen(self, text: str) -> bool:
        """True when a saved workflow held this text while it was not approved."""
        return code_hash(text) in self._seen

    def waits(self, text: str) -> bool:
        """Seen unapproved and still not approved: only its proposal may approve it."""
        return self.is_seen(text) and not self.is_approved(text)

    async def approve(self, texts: Iterable[str], via: str) -> None:
        hashes = sorted({code_hash(t) for t in texts})
        if not hashes:
            return
        await self._store.code_approve(hashes, via)
        self._approved.update(hashes)
        seen = [h for h in hashes if h in self._seen]
        if seen:
            await self._store.code_seen_forget(seen)
            self._seen.difference_update(seen)

    async def record_unapproved(self, wf: Workflow, registry: Registry) -> None:
        """Remember every text of this saved document that is not approved."""
        hashes = sorted({
            code_hash(t) for texts in self.unapproved(wf, registry).values() for t in texts
        } - self._seen)
        if hashes:
            await self._store.code_seen_add(hashes)
            self._seen.update(hashes)

    def unapproved(self, wf: Workflow, registry: Registry) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for node, texts in node_texts(wf, registry):
            waiting = [t for t in texts if not self.is_approved(t)]
            if waiting:
                out[node] = waiting
        return out

    async def approve_workflow(
        self, wf: Workflow, registry: Registry, via: str, *, stored: Workflow | None = None
    ) -> None:
        """Approve the document's code texts; with `stored`, only those it introduces. A text
        seen unapproved is never approved here, only by its proposal."""
        had = {t for _, texts in node_texts(stored, registry) for t in texts} if stored else set()
        await self.approve(
            [t for _, texts in node_texts(wf, registry) for t in texts
             if t not in had and not self.is_seen(t)],
            via,
        )

    async def approve_builtin_defaults(self, registry: Registry) -> None:
        """The code text of every builtin's default config (Loop until "False", Condition "value")."""
        texts = []
        for node_type in registry.all():
            try:
                texts += node_type.code_texts(node_type.Config())
            except Exception:  # noqa: BLE001 - a config with required fields has no default
                continue
        await self.approve(texts, "builtin")


def node_texts(wf: Workflow, registry: Registry) -> list[tuple[str, list[str]]]:
    """(node id, code texts) for every node that has code; nodes that do not parse are skipped."""
    from app.engine.wiring import texts_for_node  # wiring imports this module

    rows = []
    for n in wf.nodes:
        try:
            texts = texts_for_node(wf, n, registry)
        except Exception:  # noqa: BLE001 - validate() reports unknown types and bad configs
            continue
        if texts:
            rows.append((n.id, texts))
    return rows
