"""Operator-written code runs only once its exact text is approved.

Approval is by hash of the text. The owner's saves approve, code already on disk at the first
start is approved (seed), anything else waits. Templates are sandboxed, so they are not code.

Every text a saved workflow held while it was not approved is remembered as "seen": an owner
save, create, import or library version never approves it, so the owner cannot launder the
operator's code by carrying it back (a canvas merge, an Export then Import). Only a decided
proposal approves a seen text. What the text runs, without its settings, is remembered too: changing
the network or the limits of code that waits does not approve the code.

A folder of the owner's disk is approved by its real path, and a run that may write around it can
put a link in its place at any moment. So a save approves a folder only as the owner wrote it, never
where a link leads now, and never one that the workflow named before without approval. What the
owner wrote while a link lay there is remembered as the owner's: a save approves it when the link is
gone.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Iterable, Iterator

from app.engine.codetext import body_text, expression_text, is_marked, unmarked
from app.engine.graph import Node, Workflow
from app.nodes.registry import Registry
from app.nolinks import PathChanged, as_written, nothing_looked_up, one_lookup, real_path
from app.store.runs import RunStore


def code_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_OWNERS = "\0written by the owner while a link lay there\0"  # before a text in the approvals: see CodeGate._owners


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
        """True when a saved workflow held this text, or what it runs with other settings, while it was not approved."""
        body = body_text(text)
        return code_hash(text) in self._seen or body is not None and code_hash(body) in self._seen

    def waits(self, text: str) -> bool:
        """Seen unapproved and still not approved: only its proposal may approve it."""
        return self.is_seen(text) and not self.is_approved(text)

    async def approve(self, texts: Iterable[str], via: str) -> None:
        texts = set(texts)
        hashes = sorted({code_hash(t) for t in (*texts, *_bodies(texts))})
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
        lead now may be another place later. Code in a box that is not wired yet counts too. What the owner wrote does
        not count (see _owners)."""
        with nothing_looked_up():
            rows = _rows(wf, registry, whole=True)
        waiting = {t.text for r in rows for t in r.texts if not self.is_approved(t.text) and not self._owners(t.text)}
        # Code that was approved with other settings is known: only these settings wait, not every later change of them.
        new = {b for b in _bodies(waiting) if not self.is_approved(b)}
        hashes = sorted({code_hash(t) for t in (*waiting, *new)} - self._seen)
        if hashes:
            await self._store.code_seen_add(hashes)
            self._seen.update(hashes)

    async def know_bodies(self, wf: Workflow, registry: Registry) -> None:
        """For approvals given before bodies were kept: what this document's approved texts run is approved as well."""
        with nothing_looked_up():
            rows = _rows(wf, registry, whole=True)
        bodies = {b for b in _bodies(t.text for r in rows for t in r.texts if self.is_approved(t.text))
                  if not self.is_approved(b)}
        await self.approve(bodies, "body")

    async def forget_unmarked(self, saved: list[Workflow], library: list[dict], registry: Registry) -> None:
        """Once, at the first start after 0.5.0, which wrote some texts without the line that says what they are
        (codetext.py). There one approval could stand for code of two kinds, so it goes, wherever such a text is still
        kept: a saved workflow, a library version (a master node has nodes), a run or a proposal. In the first two the
        marked text takes its place, which can do no more than what was approved. A proposal that waits is for the
        marked text from now on."""
        docs = [*(wf.model_dump(mode="json") for wf in saved), *library]
        pairs = {p for doc in docs for p in _unmarked_texts(doc, registry)}
        kept = {new for old, new in pairs if self.is_approved(old)}
        async for doc in self._store.code_documents():
            pairs.update(_unmarked_texts(doc, registry))
        gone = {old for old, _ in pairs}
        known = {t.text for wf in saved for r in _rows(wf, registry, whole=True) for t in r.texts}
        python = {old: new for old, new in pairs if not is_marked(new)}
        for p in await self._store.code_proposals():
            if p["node_type"] is None:  # before 2026-12-04: an app's text that no saved node has may be an expression
                code = [expression_text(t) if t.startswith("{") and t not in known else python.get(t, t) for t in p["code"]]
            elif p["node_type"] in ("condition", "loop", "guard"):
                code = [t if is_marked(t) else expression_text(t) for t in p["code"]]
            else:
                code = [python.get(t, t) for t in p["code"]]
            if code != p["code"]:
                gone.update(set(p["code"]) - set(code))
                await self._store.code_proposal_set(p["id"], code)
        await self.approve(kept, "marked")  # first: a start cut off here does it all again
        hashes = {code_hash(t) for t in (*gone, *_bodies(gone))} & self._approved
        if hashes:
            await self._store.code_unapprove(sorted(hashes))
            self._approved.difference_update(hashes)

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
        and is the owner's choice (_chosen). One that only a link keeps from it is remembered as the owner's (_owners).
        One lookup serves both documents, and a node with a folder that cannot be looked up on either side gets
        nothing."""
        owners, approved = self._introduced(wf, registry, stored, seen_too)
        await self.approve([_OWNERS + w.text for w in owners], "owner-link")
        await self.approve([t.text for t in approved], via)

    async def new_folders(self, wf: Workflow, registry: Registry, stored: Workflow | None = None) -> list[str]:
        """The folders of the owner's disk, as written, that this document would give after an owner's save, and that
        the same workflow before it did not have or had with less access. One that another workflow has counts as new:
        it is another Operator that would get it. Approves nothing."""
        given = [*self.given_folders(wf, registry, wires=False, as_written=True)]
        owners, approved = self._introduced(wf, registry, stored, False)
        had = self.given_folders(stored, registry, as_written=True) if stored else set()
        new = {f.written for f in given if not _has(f, had)}
        # Code that only this save approves: the folder must be one the owner gave, not a copy of another workflow's
        # approved node that the Operator put in this one.
        theirs = {_Folder(*f) for f in await self._store.folders_get(wf.slug)} if stored else set()
        return sorted(new | {f.written for t in (*owners, *approved) if t.wire is None
                             for f in t.folders if not _has(f, theirs)})

    def given_folders(self, wf: Workflow, registry: Registry, *, wires: bool = True, as_written: bool = False) -> set[_Folder]:
        """The folders that the approved texts of this document give now. `wires`: also through a wire only.
        `as_written`: also those the owner approved where they are written, though a link leads elsewhere now, and in a
        node whose folder keeps changing: for a comparison by path and access, never to say where a folder leads."""
        with one_lookup():
            now = _rows(wf, registry, whole=True)
        with nothing_looked_up():
            written = {r.node: r for r in _rows(wf, registry, whole=True)}
        found: set[_Folder] = set()
        for row in now:
            ws = written[row.node].texts
            for t, w in zip(ws if row.changing else row.texts, ws, strict=True):
                if (wires or t.wire is None) and (not row.changing and self.is_approved(t.text) or as_written and (
                        self.is_approved(w.text) or self._owners(w.text))):
                    found.update(t.folders)
        return found

    async def remember_folders(self, wf: Workflow, registry: Registry, stored: Workflow | None = None) -> None:
        """After the owner's save: the folders the owner gave this workflow. Approvals are by text, so a node that an
        Operator copied from another workflow is approved too: a folder, or an access to it, that `stored` already
        named and the owner had not given is not taken for the owner's. One whose code an Operator changed waits, but is no new folder, as long
        as the workflow still names it."""
        before = await self._store.folders_get(wf.slug)
        theirs, was = {f[0] for f in before}, _named(stored, registry) if stored else set()
        paths = {path for path, _ in was}
        given = {f.key for f in self.given_folders(wf, registry) if f.written not in paths
                 or f.written in theirs and (f.written, f.access) not in was}
        named = {path for path, _ in _named(wf, registry)}
        if (now := given | {f for f in before if f[0] in named}) != before:
            await self._store.folders_set(wf.slug, now)

    async def add_folders(self, slug: str, folders: Iterable[tuple[str, str, str]]) -> None:
        """Those of a proposal that the owner approved."""
        await self._store.folders_set(slug, await self._store.folders_get(slug) | {tuple(f) for f in folders})

    async def not_had(self, slug: str, folders: Iterable[tuple[str, str, str]]) -> list[str]:
        """Where those of these folders really are that the owner did not give this workflow, or gave with less access."""
        had = await self._store.folders_get(slug)
        return sorted({f[1] for f in map(tuple, folders) if f not in had and (*f[:2], "read-write") not in had})

    def _introduced(
        self, wf: Workflow, registry: Registry, stored: Workflow | None, seen_too: bool
    ) -> tuple[list[_Text], list[_Text]]:
        """What approve_workflow approves: the texts kept as the owner's (as written), and those approved."""
        with one_lookup():
            new, old = (_rows(d, registry, whole=True) if d else [] for d in (wf, stored))
        with nothing_looked_up():
            new_written, old_written = (
                {r.node: r for r in _rows(d, registry, whole=True)} if d else {} for d in (wf, stored))
        had = {t.text for r in old_written.values() for t in r.texts}
        changing = {r.node for r in (*new, *old) if r.changing}
        folders = self._folders(old, old_written)
        waiting, paired = self._wires(old, old_written)
        held = _bodies(w.text for r in old_written.values() for w in r.texts
                       if not self.is_approved(w.text) and not self._owners(w.text))

        def introduced(t: _Text, w: _Text) -> bool:
            if w.text in had or not seen_too and (self.is_seen(t.text) or self.is_seen(w.text)):
                return False
            if not seen_too and body_text(w.text) in held:  # the stored node waits, and only its settings changed
                return False
            if t.wire is None:
                return all(_chosen(f, folders) for f in t.folders)
            return not any(t.wire.same(x) for x in waiting) or any(
                t.wire.same(x) and t.wire.storage == x.storage for x in paired)

        approved, owners = [], []
        for row in new:
            if row.node in changing:
                continue
            for t, w in zip(row.texts, new_written[row.node].texts, strict=True):
                if not self._owners(w.text) and not introduced(t, w):
                    continue
                if any(f.real != f.written for f in t.folders):
                    owners.append(w)
                elif all(_chosen(f, folders) for f in t.folders):
                    approved.append(t)
        return owners, approved

    def _owners(self, written: str) -> bool:
        """Whether the owner wrote this text, its folders as written, while a link lay on one of them. That approves
        nothing. It is kept with the approvals, as a text that no node can have."""
        return self.is_approved(_OWNERS + written)

    def _folders(self, rows: list[_Row], written: dict[str, _Row]) -> dict[str, dict[str, bool]]:
        """The folders that a document's nodes name themselves: path as written -> access -> whether a node that names
        it so is approved, as it is now or as written, or is what the owner wrote."""
        now = {r.node: r for r in rows if not r.changing}
        found: dict[str, dict[str, bool]] = {}
        for node, row in written.items():
            own = [t for t in row.texts if t.wire is None]
            fine = all(self._owners(t.text) or self.is_approved(t.text) for t in own) or node in now and all(
                self.is_approved(t.text) for t in now[node].texts if t.wire is None)
            for f in (f for t in own for f in t.folders):
                by_access = found.setdefault(f.written, {})
                by_access[f.access] = by_access.get(f.access, False) or fine
        return found

    def _wires(self, rows: list[_Row], written: dict[str, _Row]) -> tuple[list[_Wire], list[_Wire]]:
        """The Storage wires of a document that wait and are not what the owner wrote, and those that are approved."""
        waiting, approved = [], []
        for row in rows:
            for t, w in zip(row.texts, written[row.node].texts if row.texts else (), strict=True):
                if t.wire is None:
                    continue
                if self.is_approved(t.text):
                    approved.append(t.wire)
                elif not self._owners(w.text) and not self.is_approved(w.text):
                    waiting.append(t.wire)
        return waiting, approved

    async def approve_builtin_defaults(self, registry: Registry) -> None:
        """The code text of every builtin's default config (Loop until "False", Condition "value")."""
        texts = []
        for node_type in registry.all():
            try:
                texts += node_type.code_texts(node_type.Config())
            except Exception:  # noqa: BLE001 - a config with required fields has no default
                continue
        await self.approve(texts, "builtin")


def _bodies(texts: Iterable[str]) -> set[str]:
    return {b for t in texts if (b := body_text(t)) is not None}


def _unmarked_texts(part: Any, registry: Registry) -> Iterator[tuple[str, str]]:
    """(as 0.5.0 wrote it, as it is written now) for every text that differs, of every node anywhere in this JSON: also
    in a box, in a proposal or in the list of a library node's files."""
    if isinstance(part, list):
        for p in part:
            yield from _unmarked_texts(p, registry)
    if not isinstance(part, dict):
        return
    if isinstance(part.get("type"), str) and isinstance(part.get("config"), dict):
        try:
            node_type = registry.get(part["type"])
            config = registry.parse_config(part["type"], part["config"])
            new = node_type.code_texts(config)
            with unmarked():
                old = node_type.code_texts(config)
            yield from ((o, n) for o, n in zip(old, new, strict=True) if o != n)
        except Exception:  # noqa: BLE001 - not a node, or one that does not run
            pass
    for p in part.values():
        yield from _unmarked_texts(p, registry)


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

    @property
    def key(self) -> tuple[str, str, str]:
        return self.written, self.real, self.access


@dataclass(frozen=True)
class _Wire:
    """A Storage wire. The ids are those inside a box: grouping changes what comes before them."""
    node: str
    code: str
    port: str
    storage: str
    target: tuple  # the kind, and the folder as written: not the access

    def same(self, other: _Wire) -> bool:
        """Whether an edit of the code, the access or an id may have made one of the other: it is no new wire then."""
        return (self.node == other.node or self.code == other.code) and (
            self.port, self.target) == (other.port, other.target)


@dataclass(frozen=True)
class _Text:
    text: str
    folders: tuple[_Folder, ...] = ()  # the folders of the owner's disk that it names
    wire: _Wire | None = None  # of a Storage wire


@dataclass(frozen=True)
class _Row:
    node: str
    texts: tuple[_Text, ...] = ()
    changing: str = ""  # why its folders could not be looked up; it has no texts then


def _has(f: _Folder, had: set[_Folder]) -> bool:
    """Whether this folder, as it is written, is among those with at least this access."""
    return any(h.written == f.written and h.access in (f.access, "read-write") for h in had)


def _named(wf: Workflow, registry: Registry) -> set[tuple[str, str]]:
    """(as written, access) of every folder that this document names, approved or not."""
    with nothing_looked_up():
        return {(f.written, f.access) for r in _rows(wf, registry, whole=True) for t in r.texts for f in t.folders}


def _chosen(f: _Folder, stored: dict[str, dict[str, bool]]) -> bool:
    """Whether a save may take this folder for the owner's choice: its path is new, or it was fine before. Another access
    for a path that was fine is the owner's choice too; for one that waits it is not, the Operator may have written it.
    `stored`: CodeGate._folders of the document before."""
    by_access = stored.get(f.written)
    return by_access is None or by_access.get(f.access, any(by_access.values()))


def _folder(path: str, access: str) -> _Folder:
    return _Folder(str(as_written(path)), str(real_path(path)), access)


def _row(wf: Workflow, node: Node, registry: Registry) -> _Row:
    from app.engine.boxes import SEP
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
              _Wire(node.id.split(SEP)[-1], texts[0] if own else node.type, w.port, w.storage_id.split(SEP)[-1],
                    (w.kind, str(as_written(w.written)) if w.written else "", w.server, w.folder)))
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


def folders_of(wf: Workflow, node: Node, registry: Registry) -> list[tuple[str, str, str]]:
    """(path as written, real path, access) of each folder of the owner's disk that this node's texts name. Inside
    one_lookup(), the very folders in those texts."""
    return sorted({(f.written, f.real, f.access) for t in _row(wf, node, registry).texts for f in t.folders})


def node_texts(wf: Workflow, registry: Registry) -> list[tuple[str, list[str]]]:
    """(node id, code texts) for every node that has code, as it runs (see _rows). A node with a folder that keeps
    changing is left out."""
    return [(r.node, [t.text for t in r.texts]) for r in _rows(wf, registry) if r.texts]


def linked_folders(wf: Workflow, registry: Registry) -> dict[str, dict[str, str]]:
    """By the id that runs them: the folders in a node's texts that a link leads elsewhere, as written -> real."""
    return {r.node: found for r in _rows(wf, registry)
            if (found := {f.written: f.real for t in r.texts for f in t.folders if f.real != f.written})}
