"""The TV's camera: which box the cast canvas has open and which node it is looking at, per workflow.

The state lives here, not on the TV, so a TV that reconnects returns to the same view and every TV
casting a workflow sees the same one. It starts at the whole view with the first feed for a workflow
and is dropped with the last."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from app.api.boxes import box_view
from app.engine.boxes import SEP, graph_of
from app.engine.graph import Node, Workflow
from app.tv.feed import msg, ports_for_workflow


@dataclass(frozen=True)
class Camera:
    path: tuple[str, ...] = ()  # box ids, outermost first, each relative to the box before it
    focus: str | None = None  # the focused node's full dotted id, in the innermost open level


@dataclass(frozen=True)
class Match:
    id: str  # the full dotted path id
    name: str
    box: bool


class CameraError(Exception):
    def __init__(self, code: str, message: str, detail: dict | None = None):
        super().__init__(message)
        self.code = code
        self.detail = detail or {}


def _norm(text: str) -> str:
    """Case-folded words with punctuation as a space: "Hazard-finder" and "hazard  finder" read the same."""
    return " ".join("".join(c if c.isalnum() else " " for c in text.casefold()).split())


def _name(node: Node, registry) -> str:
    if node.title.strip():
        return node.title
    try:
        return registry.get(node.type).title
    except KeyError:
        return node.type


def _graph(node: Node, registry):
    try:
        return graph_of(node, registry)
    except Exception:  # noqa: BLE001 - a box whose graph does not resolve is a plain node here
        return None


def _all(nodes: list[Node], registry, prefix: str = "") -> list[Match]:
    found: list[Match] = []
    for node in nodes:
        graph = _graph(node, registry)
        found.append(Match(prefix + node.id, _name(node, registry), graph is not None))
        if graph is not None:
            found.extend(_all(graph.nodes, registry, f"{prefix}{node.id}{SEP}"))
    return found


def find(wf: Workflow, registry, name: str, *, boxes_only: bool = False) -> Match:
    wanted = _norm(name)
    pool = [m for m in _all(wf.nodes, registry) if m.box or not boxes_only]
    hits = [m for m in pool if _norm(m.name) == wanted]
    if not hits:
        words = wanted.split()  # every spoken word is a word of the name, in any order
        hits = [m for m in pool if words and set(words) <= set(_norm(m.name).split())]
    if not hits:
        raise CameraError("no_match", f"nothing is named {name!r}")
    if len(hits) > 1:
        raise CameraError("ambiguous", f"more than one node fits {name!r}",
                          {"candidates": [{"id": m.id, "name": m.name} for m in hits]})
    return hits[0]


def focus(wf: Workflow, registry, name: str) -> Camera:
    match = find(wf, registry, name)
    return Camera(path=tuple(match.id.split(SEP)[:-1]), focus=match.id)


def open_box(wf: Workflow, registry, name: str) -> Camera:
    try:
        match = find(wf, registry, name, boxes_only=True)
    except CameraError as exc:
        if exc.code != "no_match":
            raise
        plain = find(wf, registry, name)  # no box fits: a plain node of that name is a better answer than none
        raise CameraError("not_a_box", f"{plain.name} is not a box",
                          {"id": plain.id, "name": plain.name}) from None
    return Camera(path=tuple(match.id.split(SEP)))


def zoom_out(cam: Camera) -> Camera:
    return Camera(path=cam.path)


def back(cam: Camera) -> Camera | None:
    if cam.focus is not None:
        return Camera(path=cam.path)
    if cam.path:
        return Camera(path=cam.path[:-1])
    return None


def reconcile(cam: Camera, wf: Workflow, registry) -> Camera:
    """The camera after an edit: a deleted box on the path sends it to the top, a deleted focus
    zooms out on its level; renames and moves keep it."""
    nodes = wf.nodes
    for step in cam.path:
        box = next((n for n in nodes if n.id == step), None)
        graph = _graph(box, registry) if box is not None else None
        if graph is None:
            return Camera()
        nodes = graph.nodes
    if cam.focus is not None:
        leaf = cam.focus.split(SEP)[-1]
        if (SEP.join(cam.path + (leaf,)) != cam.focus
                or not any(n.id == leaf for n in nodes)):
            return Camera(path=cam.path)
    return cam


def message(cam: Camera, wf: Workflow, registry) -> dict:
    boxes = [box_view(wf, SEP.join(cam.path[:i + 1]), registry) for i in range(len(cam.path))]
    ports: dict = {}
    if boxes:
        key = SEP.join(cam.path)
        inner = ports_for_workflow(registry, {"nodes": boxes[-1]["graph"]["nodes"]})
        ports = {f"{key}{SEP}{nid}": p for nid, p in inner.items()}
    return msg("camera", path=list(cam.path), focus=cam.focus, boxes=boxes, ports=ports)


class TvCasts:
    """The open TV feeds and the camera of each cast workflow (one per app)."""

    def __init__(self) -> None:
        self._queues: dict[str, list[asyncio.Queue[Camera]]] = {}
        self._cameras: dict[str, Camera] = {}

    def open(self, slug: str) -> asyncio.Queue[Camera]:
        queue: asyncio.Queue[Camera] = asyncio.Queue()
        queues = self._queues.setdefault(slug, [])
        queues.append(queue)
        if len(queues) == 1:
            self._cameras[slug] = Camera()
        return queue

    def close(self, slug: str, queue: asyncio.Queue[Camera]) -> None:
        queues = self._queues.get(slug)
        if not queues or queue not in queues:
            return
        queues.remove(queue)
        if not queues:
            del self._queues[slug]
            self._cameras.pop(slug, None)

    def casting(self, slug: str) -> bool:
        return bool(self._queues.get(slug))

    def camera(self, slug: str) -> Camera:
        return self._cameras.get(slug, Camera())

    def set(self, slug: str, cam: Camera) -> None:
        if self.camera(slug) == cam:
            return
        self._cameras[slug] = cam
        for queue in self._queues.get(slug, ()):
            queue.put_nowait(cam)
