from __future__ import annotations

import re
import unicodedata
from typing import Literal

from pydantic import BaseModel, Field, ValidationError, model_serializer

from app.nodes.base import Port
from app.nodes.registry import Registry


class Position(BaseModel):
    x: float
    y: float


class BoxAgent(BaseModel):
    """The agent that looks after one box, under a permission profile the owner approved. Only the
    owner sets it."""

    profile: str
    instructions: str = Field("", max_length=4000)


class Node(BaseModel):
    id: str
    type: str
    title: str = ""
    position: Position = Position(x=0, y=0)
    config: dict = {}
    notes: str = ""
    agent: BoxAgent | None = None

    @model_serializer(mode="wrap")
    def _no_agent_no_key(self, handler):
        # A node with no agent dumps as it did before agents: saved files and the hashes of
        # published masters (whose graphs hold nodes) stay the same.
        data = handler(self)
        if self.agent is None and isinstance(data, dict):
            data.pop("agent", None)
        return data


class Edge(BaseModel):
    id: str
    source: str
    source_port: str
    target: str
    target_port: str
    kind: Literal["data", "tool"] = "data"
    back: bool = False


class RunSettings(BaseModel):
    concurrency: int = 4
    max_iterations_per_node: int = 20


class Workflow(BaseModel):
    version: int = 1
    name: str
    slug: str
    nodes: list[Node]
    edges: list[Edge]
    settings: RunSettings = RunSettings()
    revision: int = 0


class ValidationIssue(BaseModel):
    level: Literal["error", "warning"]
    message: str
    node_id: str | None = None
    edge_id: str | None = None


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def goal_node(wf: Workflow) -> Node:
    goals = [n for n in wf.nodes if n.type == "goal"]
    if len(goals) != 1:
        raise ValueError(f"expected exactly one goal node, found {len(goals)}")
    return goals[0]


def _is_back_edge(edge: Edge, nodes: dict[str, Node]) -> bool:
    if edge.back:
        return True
    src = nodes.get(edge.source)
    return src is not None and src.type == "loop" and edge.source_port == "retry"


def back_edge_ports(wf: Workflow, registry: Registry) -> set[tuple[str, str]]:
    """(target_node, target_port) pairs fed only by back-edges."""
    nodes = {n.id: n for n in wf.nodes}
    incoming: dict[tuple[str, str], list[bool]] = {}
    for e in wf.edges:
        if e.kind != "data":
            continue
        incoming.setdefault((e.target, e.target_port), []).append(_is_back_edge(e, nodes))
    return {key for key, flags in incoming.items() if all(flags)}


def _tool_edge_problem(edge: Edge, nodes: dict[str, Node], registry: Registry) -> str | None:
    """Tool edges carry no values: they offer the source node to the target LLM as a tool."""
    source, target = nodes[edge.source], nodes[edge.target]
    if source.type in ("goal", "operator"):
        return f"{source.type} cannot be a tool"
    if _is_back_edge(edge, nodes):
        return "a tool edge cannot be a back edge"
    try:
        accepts = registry.get(target.type).accepts_tools
    except KeyError:
        return None  # unknown type, already reported
    return None if accepts else f"{target.type} takes no tools"


def _tool_cycle_edges(edges: list[Edge]) -> set[str]:
    """Ids of tool edges on a cycle of tool edges (a node its own tool, two LLMs each other's):
    calling one would nest model calls without end."""
    tool = [e for e in edges if e.kind == "tool"]
    out: dict[str, set[str]] = {}
    for e in tool:
        out.setdefault(e.source, set()).add(e.target)

    def reaches(start: str, goal: str) -> bool:
        seen, todo = set(), [start]
        while todo:
            nid = todo.pop()
            if nid == goal:
                return True
            if nid not in seen:
                seen.add(nid)
                todo.extend(out.get(nid, ()))
        return False

    return {e.id for e in tool if reaches(e.target, e.source)}


def validate(wf: Workflow, registry: Registry, *, for_run: bool = False,
             unpacked: bool = False) -> tuple[Workflow, list[ValidationIssue]]:
    """Check a workflow. A node's `missing()` settings (a just-added App with no program yet) are a
    warning, so the workflow still saves; with `for_run` they are errors, so a run cannot start.
    `unpacked` is for the check of the workflow boxes unpack into, whose ids are box paths."""
    issues: list[ValidationIssue] = [] if unpacked else _separator_issues(wf)
    ports: dict[str, tuple[list[Port], list[Port]]] = {}
    seen: set[str] = set()
    nodes: dict[str, Node] = {}

    for n in wf.nodes:
        if n.id in seen:
            issues.append(ValidationIssue(level="error", message="duplicate node id", node_id=n.id))
            continue
        seen.add(n.id)
        nodes[n.id] = n
        # An id goes into approval texts and the owner's pages: no newline or text-direction
        # control may fake their layout.
        if any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in n.id):
            issues.append(ValidationIssue(level="error", message="node id holds a control character", node_id=n.id))
        try:
            registry.get(n.type)
        except KeyError:
            issues.append(
                ValidationIssue(level="error", message=f"unknown node type: {n.type}", node_id=n.id)
            )
            continue
        try:
            ports[n.id] = registry.ports_for(n.type, n.config)
        except ValidationError as exc:
            issues.append(
                ValidationIssue(
                    level="error", message=f"invalid config: {exc.error_count()} error(s)", node_id=n.id
                )
            )
        else:
            node_type, config = registry.get(n.type), registry.parse_config(n.type, n.config)
            for problem in node_type.problems(config):
                issues.append(ValidationIssue(level="error", message=problem, node_id=n.id))
            for need in node_type.missing(config):
                issues.append(ValidationIssue(level="error" if for_run else "warning", message=need, node_id=n.id))
        if n.agent is not None and not _is_box(n, registry):
            issues.append(ValidationIssue(level="error", message="only a box can have an agent", node_id=n.id))

    goals = sum(1 for n in wf.nodes if n.type == "goal")
    if goals != 1:
        issues.append(
            ValidationIssue(level="error", message=f"expected exactly one goal node, found {goals}")
        )

    operators = sum(1 for n in wf.nodes if n.type == "operator")
    if operators != 1:
        issues.append(
            ValidationIssue(
                level="error", message=f"expected exactly one operator node, found {operators}"
            )
        )

    in_cycle = _tool_cycle_edges(wf.edges)
    kept: list[Edge] = []
    target_counts: dict[tuple[str, str], int] = {}
    for e in wf.edges:
        if e.source not in nodes or e.target not in nodes:
            missing = e.source if e.source not in nodes else e.target
            issues.append(
                ValidationIssue(
                    level="error", message=f"edge references missing node: {missing}", edge_id=e.id
                )
            )
            continue
        if e.kind == "tool":
            kept.append(e)
            if problem := ("tool edges form a cycle" if e.id in in_cycle
                           else _tool_edge_problem(e, nodes, registry)):
                issues.append(ValidationIssue(level="error", message=problem, edge_id=e.id))
            continue
        if e.source not in ports or e.target not in ports:
            kept.append(e)  # endpoint already reported as an error; ports unknowable
            continue
        src_port = next((p for p in ports[e.source][1] if p.name == e.source_port), None)
        tgt_port = next((p for p in ports[e.target][0] if p.name == e.target_port), None)
        if src_port is None or tgt_port is None:
            issues.append(
                ValidationIssue(
                    level="warning",
                    message="edge references a port that does not exist; edge removed",
                    edge_id=e.id,
                )
            )
            continue
        kept.append(e)
        if src_port.type != tgt_port.type and not (
            "any" in (src_port.type, tgt_port.type) and "storage" not in (src_port.type, tgt_port.type)
        ):
            issues.append(
                ValidationIssue(
                    level="error",
                    message=f"type mismatch: {src_port.type} -> {tgt_port.type}",
                    edge_id=e.id,
                )
            )
        if _is_back_edge(e, nodes):
            continue  # back-edges never count toward fan-in
        key = (e.target, e.target_port)
        target_counts[key] = target_counts.get(key, 0) + 1
        if target_counts[key] == 2 and not tgt_port.many:
            issues.append(
                ValidationIssue(
                    level="error",
                    message="port already connected",
                    node_id=e.target,
                    edge_id=e.id,
                )
            )

    issues.extend(_storage_home_issues(nodes, ports, kept))
    for n in nodes.values():
        if n.type == "docker_service" and n.id in ports:
            wired = {e.target_port for e in kept if e.target == n.id}
            for p in ports[n.id][0]:
                if p.type == "storage" and p.name not in wired:
                    issues.append(ValidationIssue(level="error" if for_run else "warning", node_id=n.id,
                                                  message=f"volume {p.name}: nothing is wired into it"))
    issues.extend(_box_issues(wf, nodes, issues, registry, for_run))
    return wf.model_copy(update={"edges": kept}), issues


def _storage_home_issues(nodes: dict[str, Node], ports: dict[str, tuple[list[Port], list[Port]]],
                         edges: list[Edge]) -> list[ValidationIssue]:
    """A Storage node is a container's (Docker service volumes) or code's, and one container's."""
    docker: dict[str, set[str]] = {}
    code: set[str] = set()
    for e in edges:
        if e.kind == "tool" or nodes[e.source].type != "storage" or e.target not in ports:
            continue
        if not any(p.name == e.target_port and p.type == "storage" for p in ports[e.target][0]):
            continue
        if nodes[e.target].type == "docker_service":
            docker.setdefault(e.source, set()).add(e.target)
        else:
            code.add(e.source)
    out = []
    for sid in sorted(docker.keys() | code):
        if sid in docker and sid in code:
            out.append(ValidationIssue(level="error", node_id=sid,
                       message="a Storage node wired into a Docker service cannot also be wired into code"))
        if len(docker.get(sid, ())) > 1:
            out.append(ValidationIssue(level="error", node_id=sid,
                       message="a Storage node can be mounted by one Docker service only"))
    return out


def _is_box(n: Node, registry: Registry) -> bool:
    from app.engine.boxes import graph_of  # boxes imports this module

    try:
        return graph_of(n, registry) is not None
    except ValueError:
        return True  # a group whose config does not parse; already reported


def _separator_issues(wf: Workflow) -> list[ValidationIssue]:
    """The box separator joins the ids of a box path, so no node id may hold it, at any depth:
    a top-level `a.b` would read as node b inside box a. An inner one is reported on its
    top-level box, its path ahead of the message as for other inner issues."""
    from app.engine.boxes import GROUP_TYPE, SEP, InnerGraph  # boxes imports this module

    message = f'node id holds "{SEP}", the box separator'
    out: list[ValidationIssue] = []

    def walk(nodes: list[Node], prefix: str, top: str | None) -> None:
        for n in nodes:
            path = prefix + n.id
            if SEP in n.id:
                out.append(ValidationIssue(level="error", message=message if top is None else f"{path}: {message}",
                                           node_id=n.id if top is None else top))
            if n.type == GROUP_TYPE:
                try:
                    inner = InnerGraph.model_validate(n.config)
                except ValueError:
                    continue  # a group whose config does not parse; its own check reports it
                walk(inner.nodes, path + SEP, top or n.id)

    walk(wf.nodes, "", None)
    return out


def _box_issues(wf: Workflow, nodes: dict[str, Node], issues: list[ValidationIssue],
                registry: Registry, for_run: bool = False) -> list[ValidationIssue]:
    """The issues of the workflow its boxes unpack into, each on its box: an inner one with the
    inner path ahead of its message, an unpacking error as it is. A box input an output needs but
    wired nowhere is a warning, so the box saves before it is wired; with `for_run` an error. A
    workflow with no box has none."""
    from app.engine.boxes import SEP, UnwiredInputError, unpack  # boxes imports this module

    def level(exc: Exception) -> str:
        return "warning" if isinstance(exc, UnwiredInputError) and not for_run else "error"

    boxes = [n for n in nodes.values() if _is_box(n, registry)]
    if not boxes:
        return []
    reported = {i.node_id for i in issues if i.level == "error"}
    try:
        unpacked = unpack(wf, registry).workflow
    except ValueError as combined_error:
        combined = combined_error
        out = []
        for box in boxes:  # which boxes fail: each unpacked alone, with the wires the others leave
            alone = [n for n in wf.nodes if n.id == box.id or not _is_box(n, registry)]
            ids = {n.id for n in alone}
            try:
                unpack(wf.model_copy(update={"nodes": alone, "edges": [
                    e for e in wf.edges if e.source in ids and e.target in ids]}), registry)
            except ValueError as exc:
                if box.id not in reported:
                    out.append(ValidationIssue(level=level(exc), message=str(exc), node_id=box.id))
        if not out:  # no box fails alone, so they fail together: each one says so
            out = [ValidationIssue(level=level(combined), message=str(combined), node_id=box.id)
                   for box in boxes if box.id not in reported]
        return out

    def box_of(nid: str | None) -> str | None:
        return next((b.id for b in boxes if nid is not None and nid.startswith(b.id + SEP)), None)

    inner_edges = {e.id: e for e in unpacked.edges}
    out = []
    for issue in validate(unpacked, registry, unpacked=True)[1]:
        path = issue.node_id
        if box_of(path) is None and issue.edge_id in inner_edges:
            e = inner_edges[issue.edge_id]
            path = e.target if box_of(e.target) is not None else e.source
        box = box_of(path)
        if box is None:
            continue  # an outside node's or wire's issue, reported above
        out.append(ValidationIssue(level=issue.level, message=f"{path}: {issue.message}", node_id=box))
    return out
