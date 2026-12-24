"""Boxes: a `group` node or a master node holds an inner graph. Before a run each box is unpacked
into its inner nodes, whose ids get the box id as a path prefix (`b1.render`).

An unwired box input skips the inner steps that need it: its wires are left out, a node that
loses a wire into a required port is skipped with its outgoing wires, and that spreads. A node
that loses a wire into a port that is not required runs without it."""

from __future__ import annotations

import random
import string
from collections import Counter
from dataclasses import dataclass, field

from pydantic import BaseModel, ValidationError

from app.engine.graph import BoxAgent, Edge, Node, Position, Workflow, _is_back_edge
from app.nodes.base import PortType
from app.nodes.registry import Registry

SEP = "."
GROUP_TYPE = "group"
NEVER_INSIDE = {"operator", "goal", "storage", "loop"}
LIBRARY_PREFIX = "lib:"  # single library nodes and master nodes
IN_TESTED_BOX = ("text", "condition", "guard", "agent_step")  # the built-ins a tested or published box may hold


def tested_box_refusal(type_name: str) -> str | None:
    """Why a tested or published box may not hold a node of this type, else None."""
    if type_name.startswith(LIBRARY_PREFIX) or type_name == GROUP_TYPE or type_name in IN_TESTED_BOX:
        return None
    return f"{type_name} cannot be in a tested box: only library nodes, boxes, text, condition, guard and agent_step"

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


class UnwiredInputError(UnpackError):
    """A box input an output needs is wired nowhere: a run cannot start, but the workflow saves
    (a box is added first and wired after)."""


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
    # A master node type (`MasterNodeType`, in the library) carries its published graph.
    return getattr(node_type, "graph", None)


def without_agents(graph: InnerGraph) -> InnerGraph:
    """`graph` with no agent on any node, inside its groups too. A library version keeps none: an
    agent looks after a box of one workflow, not every workflow that uses the version."""
    def strip(node: Node) -> Node:
        update: dict = {"agent": None}
        if node.type == GROUP_TYPE:
            try:
                update["config"] = without_agents(InnerGraph.model_validate(node.config)).model_dump(mode="json")
            except ValidationError:
                pass  # a group whose config does not parse; validate reports it
        return node.model_copy(update=update)

    return graph.model_copy(update={"nodes": [strip(x) for x in graph.nodes]})


def box_agents(wf: Workflow) -> dict[str, BoxAgent]:
    """Path id -> agent of every box with one, at any depth. Only groups are opened: a published
    master's inner graph is fixed by its version, so no workflow can give its inner boxes agents."""
    found: dict[str, BoxAgent] = {}

    def walk(nodes: list[Node], prefix: str) -> None:
        for n in nodes:
            path = prefix + n.id
            if n.agent is not None:
                found[path] = n.agent
            if n.type == GROUP_TYPE:
                try:
                    inner = InnerGraph.model_validate(n.config)
                except ValidationError:
                    continue  # a group whose config does not parse; validate reports it
                walk(inner.nodes, path + SEP)

    walk(wf.nodes, "")
    return found


def agent_steps(wf: Workflow, registry: Registry, *, open_masters: bool = True) -> dict[str, Node]:
    """Path id -> node of every `agent_step`, at any depth. Groups and published masters are opened;
    a box that does not parse is skipped (validate reports it). With `open_masters=False` only groups
    are opened, as `box_agents` does."""
    found: dict[str, Node] = {}

    def walk(nodes: list[Node], prefix: str) -> None:
        for n in nodes:
            path = prefix + n.id
            if n.type == "agent_step":
                found[path] = n
                continue
            if n.type != GROUP_TYPE and not open_masters:
                continue
            try:
                inner = graph_of(n, registry)
            except (ValueError, ValidationError):
                continue
            if inner is not None:
                walk(inner.nodes, path + SEP)

    walk(wf.nodes, "")
    return found


def contains_itself(name: str, graph: InnerGraph, registry: Registry) -> bool:
    """Whether the box type `name` holding `graph` would hold itself, at any depth."""
    def walk(g: InnerGraph, stack: tuple[str, ...]) -> bool:
        for node in g.nodes:
            if node.type in stack:
                return True
            inner = graph_of(node, registry)
            if inner is not None and walk(inner, stack if node.type == GROUP_TYPE else (*stack, node.type)):
                return True
        return False

    return walk(graph, (name,))


@dataclass
class _Boxes:
    """What unpacking learnt about the boxes it opened, at every depth, by path id."""

    inputs: dict[str, dict[str, list[Target]]] = field(default_factory=dict)
    outputs: dict[str, dict[str, Target]] = field(default_factory=dict)
    skipped: set[str] = field(default_factory=set)


def unpack(wf: Workflow, registry: Registry, *, wired: set[Target] | frozenset = frozenset(),
           whole: bool = False) -> Unpacked:
    """`wired` holds (box id, input) pairs that count as wired with no wire: a run that seeds a
    box's inputs directly (a test) feeds them itself. `whole`: every box input counts as wired, so
    no node is left out; not for a run."""
    nodes, edges, boxes = _unpack(wf.nodes, wf.edges, registry, set(wired), (), whole)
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
            if seen[e.id].model_dump(exclude={"id"}) == e.model_dump(exclude={"id"}):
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
             stack: tuple[str, ...], whole: bool = False) -> _Flat:
    """Unpack a box's inner graph and prefix its ids with `prefix`. Every box input counts as
    wired inside: whether it is wired outside is for the box's own skip rule, so a nested box
    never reports an outer box's unwired input as its own."""
    inner_wired: set[Target] = {tuple(t) for i in graph.inputs for t in i.targets}
    nodes, edges, boxes = _unpack(graph.nodes, graph.edges, registry, inner_wired, stack, whole)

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
            stack: tuple[str, ...], whole: bool = False) -> tuple[list[Node], list[Edge], _Boxes]:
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
        flat = _flatten(graph, registry, node.id, title, inner_stack, whole)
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
        unwired = [] if whole else [i.name for i in graph.inputs if (node.id, i.name) not in wired]
        skipped = _spread(flat, set(unwired), registry)
        for o in graph.outputs:
            if (source := flat.outputs[o.name][0]) in skipped:
                culprit = _culprit(flat, unwired, source, registry)
                raise UnwiredInputError(f"{title}: input {culprit} is needed for output {o.name}")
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


# --- Group and ungroup: edits to a saved workflow -------------------------------------------


def _new_id(prefix: str, taken: set[str]) -> str:
    """The canvas's scheme for a new node: `<type>-` and five base-36 characters."""
    alphabet = string.ascii_lowercase + string.digits
    while (nid := f"{prefix}-{''.join(random.choices(alphabet, k=5))}") in taken:
        pass
    return nid


def _free(name: str, taken: set[str]) -> str:
    """`name`, or on a clash `name-2`, `name-3`…"""
    if name not in taken:
        return name
    k = 2
    while f"{name}-{k}" in taken:
        k += 1
    return f"{name}-{k}"


def _wire_id(source: str, source_port: str, target: str, target_port: str) -> str:
    """The canvas's id for a wire it connects."""
    return f"{source}:{source_port}->{target}:{target_port}"


def _port_type(node: Node, port: str, registry: Registry, *, output: bool) -> PortType:
    try:
        inputs, outputs = registry.ports_for(node.type, node.config)
    except (KeyError, ValueError):
        return "any"
    return next((p.type for p in (outputs if output else inputs) if p.name == port), "any")


def group(wf: Workflow, node_ids: list[str], registry: Registry, *, title: str = "") -> tuple[Workflow, str]:
    """Put the selected nodes into one new `group` box at the selection's centre. Data wires that
    cross the selection's edge become the box's inputs and outputs; a Storage node stays outside,
    still wired. A back wire from a selected node to the Operator crosses too, as an output whose
    wire keeps its back mark; tool wires and other back wires are refused. Returns the new
    workflow and the box id."""
    nodes = {n.id: n for n in wf.nodes}
    if missing := [nid for nid in node_ids if nid not in nodes]:
        raise UnpackError(f"no node {missing[0]}")
    chosen = set(node_ids)
    picked = [n for n in wf.nodes if n.id in chosen and n.type != "storage"]
    if len(picked) < 2:
        raise UnpackError("select two or more nodes")
    for n in picked:
        if n.type in NEVER_INSIDE:
            raise UnpackError(f"{n.title or n.id} cannot go in a box")
    inside = {n.id for n in picked}
    crossing = [e for e in wf.edges if (e.source in inside) != (e.target in inside)]
    for e in crossing:
        if e.kind == "tool":
            raise UnpackError(f"a tool wire crosses the selection: {e.id}")
        # A back wire from inside to the Operator is how a step inside reports back: it leaves
        # the box on an output that keeps its back mark. Any other back wire stays a loop's.
        if _is_back_edge(e, nodes) and not (e.source in inside and nodes[e.target].type == "operator"):
            raise UnpackError(f"a loop's back wire crosses the selection: {e.id}")

    box_id = _new_id(GROUP_TYPE, set(nodes))
    xs, ys = [n.position.x for n in picked], [n.position.y for n in picked]
    # Whole numbers, so ungroup's box position plus offset gives each position back exactly.
    centre = Position(x=round((min(xs) + max(xs)) / 2), y=round((min(ys) + max(ys)) / 2))

    # Keyed by the outside source (inputs) or the inner source (outputs): one port per source.
    inputs: dict[Target, BoxInput] = {}
    input_wires: dict[Target, list[Edge]] = {}
    outputs: dict[Target, BoxOutput] = {}
    outer: list[Edge] = []
    for e in crossing:
        key = (e.source, e.source_port)
        if e.target in inside:
            if key not in inputs:
                inputs[key] = BoxInput(
                    name=_free(e.target_port, {i.name for i in inputs.values()}),
                    type=_port_type(nodes[e.target], e.target_port, registry, output=False),
                    targets=[])
                input_wires[key] = []
            if (e.target, e.target_port) not in inputs[key].targets:
                inputs[key].targets.append((e.target, e.target_port))
            input_wires[key].append(e)
        else:
            if key not in outputs:
                outputs[key] = BoxOutput(
                    name=_free(e.source_port, {o.name for o in outputs.values()}),
                    type=_port_type(nodes[e.source], e.source_port, registry, output=True),
                    node=e.source, port=e.source_port)
            # One wire per outside target: it keeps its id, so ungroup gives it back.
            outer.append(e.model_copy(update={"source": box_id, "source_port": outputs[key].name}))
    for key, wires in input_wires.items():
        name = inputs[key].name
        # A wire into one inner port keeps its id; a shared source gets one new wire.
        wid = wires[0].id if len(wires) == 1 else _wire_id(*key, box_id, name)
        outer.append(wires[0].model_copy(update={"id": wid, "target": box_id, "target_port": name}))

    graph = InnerGraph(
        nodes=[n.model_copy(update={"position": Position(x=n.position.x - centre.x, y=n.position.y - centre.y)})
               for n in picked],
        edges=[e for e in wf.edges if e.source in inside and e.target in inside],
        inputs=list(inputs.values()),
        outputs=list(outputs.values()),
    )
    box = Node(id=box_id, type=GROUP_TYPE, title=title or "Group", position=centre,
               config=graph.model_dump(mode="json"))
    return wf.model_copy(update={
        "nodes": [*(n for n in wf.nodes if n.id not in inside), box],
        "edges": [*(e for e in wf.edges if e.source not in inside and e.target not in inside), *outer],
    }), box_id


def ungroup(wf: Workflow, box_id: str, registry: Registry) -> Workflow:
    """Put a box's inner nodes back on the canvas, at the box's position plus their offsets, wired
    as they were; the box goes. An inner id that clashes gets `-2`, `-3`…, and its wires follow."""
    box = next((n for n in wf.nodes if n.id == box_id), None)
    if box is None:
        raise UnpackError(f"no node {box_id}")
    graph = graph_of(box, registry)
    if graph is None:
        raise UnpackError(f"{box.title or box.id} is not a box")
    if box.type != GROUP_TYPE:  # a master's version: one stored before versions dropped their agents
        graph = without_agents(graph)

    taken = {n.id for n in wf.nodes if n.id != box_id}
    rename: dict[str, str] = {}
    for n in graph.nodes:
        rename[n.id] = _free(n.id, taken)
        taken.add(rename[n.id])
    placed = [n.model_copy(update={"id": rename[n.id], "position": Position(
        x=box.position.x + n.position.x, y=box.position.y + n.position.y)}) for n in graph.nodes]
    # Ends as the inner graph names them, before any rename.
    inputs = {i.name: [(t, port) for t, port in i.targets] for i in graph.inputs}
    outputs = {o.name: (o.node, o.port) for o in graph.outputs}

    def follow(e: Edge, sources: list[Target], targets: list[Target], inner: set[str]) -> list[Edge]:
        """The wire rewired to its new ends (`inner` holds the ends' ids that are inner ids, still
        unrenamed). An id in the canvas scheme, of the wire's own ends or of its ends before the
        rename, follows its new ends; any other id is kept while the wire stays one wire."""
        def new(nid: str, side: str) -> str:
            return rename[nid] if side in inner else nid

        old_ids = {_wire_id(e.source, e.source_port, e.target, e.target_port)}
        old_ids |= {_wire_id(s, sp, t, tp) for s, sp in sources for t, tp in targets}
        keep = e.id not in old_ids and len(sources) * len(targets) == 1
        out = []
        for s, sp in sources:
            for t, tp in targets:
                s2, t2 = new(s, "source"), new(t, "target")
                out.append(e.model_copy(update={"id": e.id if keep else _wire_id(s2, sp, t2, tp),
                                                "source": s2, "source_port": sp,
                                                "target": t2, "target_port": tp}))
        return out

    edges: list[Edge] = []
    for e in wf.edges:
        if box_id not in (e.source, e.target):
            edges.append(e)
            continue
        sources = [outputs[e.source_port]] if e.source == box_id and e.source_port in outputs else (
            [] if e.source == box_id else [(e.source, e.source_port)])
        targets = inputs.get(e.target_port, []) if e.target == box_id else [(e.target, e.target_port)]
        inner = {side for side, end in (("source", e.source), ("target", e.target)) if end == box_id}
        edges.extend(follow(e, sources, targets, inner))
    for e in graph.edges:
        edges.extend(follow(e, [(e.source, e.source_port)], [(e.target, e.target_port)], {"source", "target"}))
    return wf.model_copy(update={
        "nodes": [*(n for n in wf.nodes if n.id != box_id), *placed],
        "edges": _unique(edges),
    })
