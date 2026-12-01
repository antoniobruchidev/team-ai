"""Leaving out what a package cannot use: a Display node whose output goes nowhere shows a person
something, so it does nothing on a server. It is dropped, with the wires into it, instead of
refusing the workflow."""

from __future__ import annotations

from pydantic import ValidationError

from app.engine.boxes import GROUP_TYPE, SEP, InnerGraph
from app.engine.graph import Edge, Node, Workflow
from app.nodes.registry import Registry


def without_dangling_displays(wf: Workflow, registry: Registry) -> tuple[Workflow, list[str]]:
    """A copy of `wf` without every `display` node that is the source of no edge, at the top level and
    inside groups (published masters are not opened: their graph is fixed by the library and a Display
    there is still refused), and the edges into them. Also the paths (`box.inner`) of what was removed,
    sorted. `wf` itself is not changed."""
    gone: list[str] = []
    nodes, edges = _trim(wf.nodes, wf.edges, [], "", gone)
    return wf.model_copy(update={"nodes": nodes, "edges": edges}), sorted(gone)


def _trim(nodes: list[Node], edges: list[Edge], outputs: list[str], prefix: str,
          gone: list[str]) -> tuple[list[Node], list[Edge]]:
    """`outputs` are ids of nodes that feed the box's own outputs: they feed something too."""
    feeding = {e.source for e in edges} | set(outputs)
    dropped = {n.id for n in nodes if n.type == "display" and n.id not in feeding}
    gone.extend(prefix + i for i in dropped)
    kept = [_trim_group(n, prefix, gone) if n.type == GROUP_TYPE else n for n in nodes if n.id not in dropped]
    return kept, [e for e in edges if e.target not in dropped]


def _trim_group(node: Node, prefix: str, gone: list[str]) -> Node:
    try:
        inner = InnerGraph.model_validate(node.config)
    except ValidationError:
        return node  # a group whose config does not parse; the checks report it
    before = len(gone)
    nodes, edges = _trim(inner.nodes, inner.edges, [o.node for o in inner.outputs], prefix + node.id + SEP, gone)
    if len(gone) == before:
        return node
    removed = {p[len(prefix + node.id + SEP):] for p in gone[before:] if SEP not in p[len(prefix + node.id + SEP):]}
    inputs = [i.model_copy(update={"targets": [t for t in i.targets if t[0] not in removed]}) for i in inner.inputs]
    trimmed = inner.model_copy(update={"nodes": nodes, "edges": edges, "inputs": inputs})
    return node.model_copy(update={"config": {**node.config, **trimmed.model_dump(mode="json")}})
