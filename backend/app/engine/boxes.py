"""Boxes: a `group` node or a master node holds an inner graph. Before a run each box is unpacked
into its inner nodes, whose ids get the box id as a path prefix (`b1.render`).

An unwired box input skips the inner steps that need it: its wires are left out, a node that
loses a wire into a required port is skipped with its outgoing wires, and that spreads. A node
that loses a wire into a port that is not required runs without it."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from pydantic import BaseModel

from app.engine.graph import Edge, Node, Position, Workflow, _is_back_edge
from app.nodes.base import PortType
from app.nodes.registry import Registry

SEP = "."
GROUP_TYPE = "group"
NEVER_INSIDE = {"operator", "goal", "storage", "loop"}

Target = tuple[str, str]  # (node id, port)


class BoxInput(BaseModel):
    name: str
    type: PortType = "any"
    targets: list[tuple[str, str]]


class BoxOutput(BaseModel):
    name: str
    type: PortType = "any"
    node: str
    port: str


class InnerGraph(BaseModel):
    nodes: list[Node]
    edges: list[Edge]
    inputs: list[BoxInput]
    outputs: list[BoxOutput]


class UnpackError(ValueError):
    pass


@dataclass
class Unpacked:
    workflow: Workflow
    # box id (path id, nested boxes included) -> input name -> unpacked targets
    inputs: dict[str, dict[str, list[Target]]] = field(default_factory=dict)
    # box id -> output name -> unpacked source
    outputs: dict[str, dict[str, Target]] = field(default_factory=dict)
    skipped: set[str] = field(default_factory=set)


def graph_of(node: Node, registry: Registry) -> InnerGraph | None:
    if node.type == GROUP_TYPE:
        return InnerGraph.model_validate(node.config)
    try:
        node_type = registry.get(node.type)
    except KeyError:
        return None
    # Master node types carry their published graph (Task 4 adds `MasterNodeType.graph`).
    return getattr(node_type, "graph", None)


@dataclass
class _Boxes:
    """What unpacking learnt about the boxes it opened, at every depth, by path id."""

    inputs: dict[str, dict[str, list[Target]]] = field(default_factory=dict)
    outputs: dict[str, dict[str, Target]] = field(default_factory=dict)
    skipped: set[str] = field(default_factory=set)


def unpack(wf: Workflow, registry: Registry) -> Unpacked:
    nodes, edges, boxes = _unpack(wf.nodes, wf.edges, registry, set(), ())
    if nodes is not wf.nodes:
        wf = wf.model_copy(update={"nodes": nodes, "edges": edges})
    return Unpacked(workflow=wf, inputs=boxes.inputs, outputs=boxes.outputs, skipped=boxes.skipped)


def optional_inputs(graph: InnerGraph, registry: Registry) -> set[str]:
    """The inputs whose unwiring reaches no output."""
    flat = _flatten(graph, registry, "", "", ())
    sources = {node for node, _ in flat.outputs.values()}
    return {name for name in flat.inputs if not sources & _spread(flat, {name}, registry)}


def _edge(source: str, source_port: str, target: str, target_port: str, like: Edge) -> Edge:
    return Edge(id=f"{source}:{source_port}->{target}:{target_port}", source=source,
                source_port=source_port, target=target, target_port=target_port,
                kind=like.kind, back=like.back)


def _required(node: Node, port: str, registry: Registry) -> bool:
    """Unknown types and ports count as required: losing them skips the node."""
    try:
        inputs, _ = registry.ports_for(node.type, node.config)
    except (KeyError, ValueError):
        return True
    return next((p.required for p in inputs if p.name == port), True)


def _spread(flat: _Flat, unwired: set[str], registry: Registry) -> set[str]:
    """The node ids skipped when the box inputs `unwired` lose their wires. A node is skipped
    when a required port of it loses its last wire; its outgoing wires are then lost too. Back
    edges are never waited on, so losing one skips nothing and they count for nothing."""
    forward = [e for e in flat.edges if e.kind == "data" and not _is_back_edge(e, flat.nodes)]
    left: Counter[Target] = Counter((e.target, e.target_port) for e in forward)
    left.update(t for targets in flat.inputs.values() for t in targets)
    lost = [t for name in unwired for t in flat.inputs[name]]
    skipped: set[str] = set()
    while lost:
        target = lost.pop()
        left[target] -= 1
        nid, port = target
        if (nid in skipped or nid not in flat.nodes or left[target] > 0
                or not _required(flat.nodes[nid], port, registry)):
            continue
        skipped.add(nid)
        lost.extend((e.target, e.target_port) for e in forward if e.source == nid)
    return skipped


def _culprit(flat: _Flat, unwired: list[str], source: str, registry: Registry) -> str:
    """The unwired input to name for a skipped output source: the first whose wiring alone would
    save it, else the first that alone reaches it."""
    for name in unwired:
        if source not in _spread(flat, set(unwired) - {name}, registry):
            return name
    for name in unwired:
        if source in _spread(flat, {name}, registry):
            return name
    return unwired[0]


def _unique(edges: list[Edge]) -> list[Edge]:
    """Rewiring can give two edges one id: identical ones become one, the others get `#2`, `#3`…"""
    seen: dict[str, Edge] = {}
    for e in edges:
        if e.id in seen:
            if (seen[e.id].kind, seen[e.id].back) == (e.kind, e.back):
                continue
            k = 2
            while f"{e.id}#{k}" in seen:
                k += 1
            e = e.model_copy(update={"id": f"{e.id}#{k}"})
        seen[e.id] = e
    return list(seen.values())


@dataclass
class _Flat:
    nodes: dict[str, Node]  # prefixed ids
    edges: list[Edge]
    inputs: dict[str, list[Target]]  # input name -> prefixed targets
    outputs: dict[str, Target]  # output name -> prefixed source
    boxes: _Boxes  # nested boxes, prefixed


def _flatten(graph: InnerGraph, registry: Registry, prefix: str, title: str,
             stack: tuple[str, ...]) -> _Flat:
    """Unpack a box's inner graph and prefix its ids with `prefix`. Every box input counts as
    wired inside: whether it is wired outside is for the box's own skip rule, so a nested box
    never reports an outer box's unwired input as its own."""
    inner_wired: set[Target] = {tuple(t) for i in graph.inputs for t in i.targets}
    nodes, edges, boxes = _unpack(graph.nodes, graph.edges, registry, inner_wired, stack)

    def resolve_in(t: Target) -> list[Target]:
        return boxes.inputs.get(t[0], {}).get(t[1], [t])

    def resolve_out(t: Target) -> Target:
        return boxes.outputs.get(t[0], {}).get(t[1], t)

    def p(nid: str) -> str:
        return f"{prefix}{SEP}{nid}" if prefix else nid

    flat_nodes = {
        p(n.id): n.model_copy(update={"id": p(n.id), "title": f"{title} › {n.title or n.id}"} if prefix
                              else {})
        for n in nodes
    }
    flat_edges = [_edge(p(e.source), e.source_port, p(e.target), e.target_port, e) for e in edges]
    return _Flat(
        nodes=flat_nodes,
        edges=flat_edges,
        inputs={i.name: [(p(n), port) for t in i.targets for n, port in resolve_in(tuple(t))]
                for i in graph.inputs},
        outputs={o.name: (p(n), port) for o in graph.outputs
                 for n, port in [resolve_out((o.node, o.port))]},
        boxes=_Boxes(
            inputs={p(b): {k: [(p(n), port) for n, port in v] for k, v in m.items()}
                    for b, m in boxes.inputs.items()},
            outputs={p(b): {k: (p(v[0]), v[1]) for k, v in m.items()} for b, m in boxes.outputs.items()},
            skipped={p(s) for s in boxes.skipped},
        ),
    )


def _unpack(nodes: list[Node], edges: list[Edge], registry: Registry, wired_from_outside: set[Target],
            stack: tuple[str, ...]) -> tuple[list[Node], list[Edge], _Boxes]:
    """Unpack every box among `nodes`. `wired_from_outside` holds (node, port) pairs wired by the
    enclosing box's inputs, which count as wired here. With no box, `nodes` and `edges` come
    back as they were given."""
    out = _Boxes()
    flats: dict[str, _Flat] = {}
    wired = {(e.target, e.target_port) for e in edges} | wired_from_outside
    for node in nodes:
        graph = graph_of(node, registry)
        if graph is None:
            continue
        if node.type != GROUP_TYPE and node.type in stack:
            raise UnpackError("a box cannot contain itself")
        inner_stack = stack if node.type == GROUP_TYPE else (*stack, node.type)
        title = node.title or node.id
        flat = _flatten(graph, registry, node.id, title, inner_stack)
        flat.nodes = {
            nid: n.model_copy(update={"position": Position(x=node.position.x + n.position.x,
                                                           y=node.position.y + n.position.y)})
            for nid, n in flat.nodes.items()
        }
        for e in edges:
            if e.target == node.id and e.target_port not in flat.inputs:
                raise UnpackError(f"{title}: no port {e.target_port}")
            if e.source == node.id and e.source_port not in flat.outputs:
                raise UnpackError(f"{title}: no port {e.source_port}")
        # The skip rule, once per box: the inputs wired nowhere lose their wires.
        unwired = [i.name for i in graph.inputs if (node.id, i.name) not in wired]
        skipped = _spread(flat, set(unwired), registry)
        for o in graph.outputs:
            if (source := flat.outputs[o.name][0]) in skipped:
                culprit = _culprit(flat, unwired, source, registry)
                raise UnpackError(f"{title}: input {culprit} is needed for output {o.name}")
        flat.nodes = {nid: n for nid, n in flat.nodes.items() if nid not in skipped}
        flat.edges = [e for e in flat.edges if e.source not in skipped and e.target not in skipped]
        flats[node.id] = flat
        out.inputs |= flat.boxes.inputs
        out.outputs |= flat.boxes.outputs
        out.skipped |= flat.boxes.skipped | skipped
        out.inputs[node.id] = flat.inputs
        out.outputs[node.id] = flat.outputs

    if not flats:
        return nodes, edges, out

    def sources(e: Edge) -> list[Target]:
        flat = flats.get(e.source)
        return [(e.source, e.source_port)] if flat is None else [flat.outputs[e.source_port]]

    def targets(e: Edge) -> list[Target]:
        flat = flats.get(e.target)
        return [(e.target, e.target_port)] if flat is None else flat.inputs[e.target_port]

    new_nodes: list[Node] = []
    new_edges: list[Edge] = []
    for node in nodes:
        if node.id in flats:
            new_nodes.extend(flats[node.id].nodes.values())
            new_edges.extend(flats[node.id].edges)
        else:
            new_nodes.append(node)
    for e in edges:
        if e.source not in flats and e.target not in flats:
            new_edges.append(e)
            continue
        new_edges.extend(_edge(s, sp, t, tp, e) for s, sp in sources(e) for t, tp in targets(e)
                         if t not in out.skipped)
    return new_nodes, _unique(new_edges), out
