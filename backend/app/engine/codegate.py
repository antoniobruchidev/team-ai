"""Operator-written code runs only once its exact text is approved.

Approval is by hash of the text. The owner's saves approve, code already on disk at the first
start is approved (seed), anything else waits. Templates are sandboxed, so they are not code.

Every text a saved workflow held while it was not approved is remembered as "seen": an owner
save, create, import or library version never approves it, so the owner cannot launder the
operator's code by carrying it back (a canvas merge, an Export then Import). Only a decided
proposal approves a seen text.

A folder of the owner's disk is approved by its real path, and a run that may write around it can
put a link in its place at any moment. So a save approves a folder only as the owner wrote it, never
where a link leads now, and never one that the workflow named before without approval.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Iterable

from app.engine.graph import Node, Workflow
from app.nodes.registry import Registry
from app.nolinks import PathChanged, as_written, nothing_looked_up, one_lookup, real_path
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
        """Remember every text of this saved document that is not approved, its folders as they are written: where they
        lead now may be another place later. Code in a box that is not wired yet counts too."""
        with nothing_looked_up():
            rows = _rows(wf, registry, whole=True)
        hashes = sorted({code_hash(t.text) for r in rows for t in r.texts if not self.is_approved(t.text)} - self._seen)
        if hashes:
            await self._store.code_seen_add(hashes)
            self._seen.update(hashes)

    def unapproved_paths(self, wf: Workflow, registry: Registry) -> dict[str, list[str]]:
        """Unapproved texts by the id that runs them: an inner node's path id (`b1.calc`). A node with a folder that
        keeps changing waits too: what it would run with cannot be told."""
        out: dict[str, list[str]] = {}
        for row in _rows(wf, registry):
            waiting = [row.changing] if row.changing else [t.text for t in row.texts if not self.is_approved(t.text)]
            if waiting:
                out[row.node] = waiting
        return out

    def unapproved(self, wf: Workflow, registry: Registry) -> dict[str, list[str]]:
        """Unapproved texts by canvas node: an inner node's are its top-level box's."""
        out: dict[str, list[str]] = {}
        for path, texts in self.unapproved_paths(wf, registry).items():
            out.setdefault(canvas_id(wf, path), []).extend(texts)
        return out

    async def approve_workflow(
        self, wf: Workflow, registry: Registry, via: str, *, stored: Workflow | None = None, seen_too: bool = False
    ) -> None:
        """Approve the document's code texts; with `stored`, only those it introduces. A text seen unapproved is never
        approved here, only by its proposal (`seen_too`: also those, for the examples that TeamAI ships).

        A text that names folders is approved only when each of them is where it is written, with no link on the way,
        and is the owner's choice: not written in `stored` with this access, or approved there already. One lookup
        serves both documents, and a node with a folder that cannot be looked up on either side gets nothing."""
        with one_lookup():
            new, old = (_rows(d, registry, whole=True) if d else [] for d in (wf, stored))
        with nothing_looked_up():
            old_written = _rows(stored, registry, whole=True) if stored else []
        had = {t.text for r in old_written for t in r.texts}  # what is approved below has no link in it either
        changing = {r.node for r in (*new, *old) if r.changing}
        folders = self._folders(old_written, {r.node: r for r in old})
        moved = {t.wire for r in old for t in r.texts if t.wire and not self.is_approved(t.text)}
        moved -= {t.wire for r in old for t in r.texts if t.wire and self.is_approved(t.text)}
        await self.approve(
            [t.text for r in new if r.node not in changing for t in r.texts
             if t.text not in had and (seen_too or not self.is_seen(t.text)) and t.wire not in moved
             and all(f.real == f.written and _chosen(f, folders) for f in t.folders)],
            via,
        )

    def _folders(self, written: list[_Row], looked_up: dict[str, _Row]) -> dict[str, dict[str, bool]]:
        """The folders that a document's nodes name themselves: path as written -> access -> whether a node that names
        it so is approved as it is now."""
        found: dict[str, dict[str, bool]] = {}
        for row in written:
            for t in row.texts:
                if t.wire:
                    continue
                now = looked_up.get(row.node)
                approved = now is not None and not now.changing and all(
                    self.is_approved(x.text) for x in now.texts if not x.wire)
                for f in t.folders:
                    by_access = found.setdefault(f.written, {})
                    by_access[f.access] = by_access.get(f.access, False) or approved
        return found

    async def approve_builtin_defaults(self, registry: Registry) -> None:
        """The code text of every builtin's default config (Loop until "False", Condition "value")."""
        texts = []
        for node_type in registry.all():
            try:
                texts += node_type.code_texts(node_type.Config())
            except Exception:  # noqa: BLE001 - a config with required fields has no default
                continue
        await self.approve(texts, "builtin")


def canvas_id(wf: Workflow, path: str) -> str:
    """The canvas node that holds `path`: itself, or the top-level box it is unpacked from."""
    from app.engine.boxes import SEP

    ids = {n.id for n in wf.nodes}
    if path in ids:
        return path
    return next((n.id for n in wf.nodes if path.startswith(n.id + SEP)), path)


@dataclass(frozen=True)
class _Folder:
    written: str
    real: str
    access: str


@dataclass(frozen=True)
class _Text:
    text: str
    folders: tuple[_Folder, ...] = ()  # the folders of the owner's disk that it names
    wire: tuple | None = None  # of a Storage wire: all that it says but the Storage node's id, which a box changes


@dataclass(frozen=True)
class _Row:
    node: str
    texts: tuple[_Text, ...] = ()
    changing: str = ""  # why its folders could not be looked up; it has no texts then


def _chosen(f: _Folder, stored: dict[str, dict[str, bool]]) -> bool:
    """Whether a save may take this folder for the owner's choice. `stored`: CodeGate._folders of the document before."""
    return stored.get(f.written, {}).get(f.access, True)


def _folder(path: str, access: str) -> _Folder:
    return _Folder(str(as_written(path)), str(real_path(path)), access)


def _row(wf: Workflow, node: Node, registry: Registry) -> _Row:
    from app.engine.wiring import storage_wiring, texts_for_node  # wiring imports this module

    wires = storage_wiring(wf, node.id, registry)
    texts = texts_for_node(wf, node, registry, wires)
    own = len(texts) - len(wires)
    if own < 0:  # a node with no code of its own: its wires have no texts
        own, wires = len(texts), []
    node_type = registry.get(node.type)
    named = tuple(_folder(p, a) for p, a in node_type.folders(registry.parse_config(node.type, node.config))) if own else ()
    return _Row(node.id, tuple(_Text(t, named) for t in texts[:own]) + tuple(
        _Text(t, (_folder(w.written, w.access),) if w.kind == "folder" else (),
              (texts[0] if own else node.type, w.port, w.kind, w.written, w.access, w.server, w.folder))
        for t, w in zip(texts[own:], wires, strict=True)))


def _rows(wf: Workflow, registry: Registry, *, whole: bool = False) -> list[_Row]:
    """Every node that has code, as it runs: boxes unpacked, so an inner node is listed under its path id with the
    texts of its wires as they run. A workflow whose boxes do not unpack is read as saved. Nodes that do not parse are
    skipped. `whole`: also what is in a box but does not run, because an input of the box is not wired yet."""
    from app.engine.boxes import unpack  # boxes imports graph, as this module does; kept lazy

    try:
        wf = unpack(wf, registry, whole=whole).workflow
    except ValueError:  # UnpackError or a group config that does not parse; validate() reports it
        pass
    rows = []
    with one_lookup():
        for n in wf.nodes:
            try:
                row = _row(wf, n, registry)
            except PathChanged as exc:
                row = _Row(n.id, changing=str(exc))
            except Exception:  # noqa: BLE001 - validate() reports unknown types and bad configs
                continue
            if row.texts or row.changing:
                rows.append(row)
    return rows


def node_texts(wf: Workflow, registry: Registry) -> list[tuple[str, list[str]]]:
    """(node id, code texts) for every node that has code, as it runs (see _rows). A node with a folder that keeps
    changing is left out."""
    return [(r.node, [t.text for t in r.texts]) for r in _rows(wf, registry) if r.texts]


def linked_folders(wf: Workflow, registry: Registry) -> dict[str, dict[str, str]]:
    """By the id that runs them: the folders in a node's texts that a link leads elsewhere, as written -> real."""
    return {r.node: found for r in _rows(wf, registry)
            if (found := {f.written: f.real for t in r.texts for f in t.folders if f.real != f.written})}
