"""What a master proposal changes inside a box: the difference between the graph it publishes and
the graph it replaces, one line per change, so no change inside reaches the owner unseen."""

from __future__ import annotations

import json
from collections.abc import Callable

from app.engine.boxes import GROUP_TYPE, SEP, InnerGraph
from app.engine.graph import Edge, Node

VALUE_MAX = 80  # a changed value is cut to this, with "…"; its key is always named
NOT_SET = "(not set)"


def _group_inside(node: Node) -> InnerGraph | None:
    if node.type != GROUP_TYPE:
        return None
    try:
        return InnerGraph.model_validate(node.config)
    except ValueError:
        return None


WIDTH = VALUE_MAX - 4  # the characters of a value shown, its quotes and "…" aside
LEAD = 20  # how much of a value before its first difference a window shows


def _text(value) -> tuple[str, bool]:
    """A value as one line of text, and whether it is a string (shown in quotes)."""
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)[1:-1], True
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str), False


def _window(value, start: int) -> str:
    text, quoted = _text(value)
    shown = ("…" if start > 0 else "") + text[start:start + WIDTH] + ("…" if start + WIDTH < len(text) else "")
    return f'"{shown}"' if quoted else shown


def _shown(value) -> str:
    return _window(value, 0)


def _pair(old, new) -> tuple[str, str]:
    """Both values of a change, cut alike: from the start, or, when they first differ past what the
    start shows, from a little before that difference, so the shown sides differ where the values do."""
    a, b = _text(old)[0], _text(new)[0]
    differ = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    start = 0 if differ < WIDTH - LEAD // 2 else differ - LEAD
    return _window(old, start), _window(new, start)


def _wire(e: Edge, prefix: str) -> str:
    flags = ([] if e.kind == "data" else [e.kind]) + (["back"] if e.back else [])
    suffix = f" ({', '.join(flags)})" if flags else ""
    return f"{prefix}{e.source}:{e.source_port} → {prefix}{e.target}:{e.target_port}{suffix}"


def _wire_key(e: Edge) -> tuple:
    return (e.source, e.source_port, e.target, e.target_port, e.kind, e.back)


def inside_changes(base: InnerGraph | None, new: InnerGraph, *, replaced: dict[str, str] | None = None,
                   inside_of: Callable[[Node], InnerGraph | None] = _group_inside) -> list[str] | None:
    """The changes from `base` to `new`, in order: nodes removed and added, then per node its type,
    title and settings, then wires, then the box's inputs and outputs; a box inside is compared
    inside as well, its lines under its path. None when there is no base (a new box).

    `replaced` maps a node's path in `new` to the type it stands for in `base` (a draft to the
    version the box runs at that path); `inside_of` gives a node's inner graph when it is a box. Positions are not changes."""
    if base is None:
        return None
    return _diff(base, new, replaced or {}, inside_of, "")


_EMPTY = InnerGraph(nodes=[], edges=[], inputs=[], outputs=[])


def _added(node: Node, inside_of: Callable[[Node], InnerGraph | None], prefix: str) -> list[str]:
    """An added node in full: its settings, or, for a box, everything inside it."""
    path = prefix + node.id
    lines = [f"added node {path} ({node.type})"]
    inside = inside_of(node)
    if inside is not None:
        return lines + _diff(_EMPTY, inside, {}, inside_of, path + SEP)
    if node.type == GROUP_TYPE:
        return lines + ["  (its inside cannot be read)"]
    return lines + [f"  {key} = {_shown(value)}" for key, value in node.config.items()]


def _diff(base: InnerGraph, new: InnerGraph, replaced: dict[str, str],
          inside_of: Callable[[Node], InnerGraph | None], prefix: str) -> list[str]:
    lines: list[str] = []
    old_nodes = {x.id: x for x in base.nodes}
    new_nodes = {x.id: x for x in new.nodes}
    lines += [f"removed node {prefix}{x.id} ({x.type})" for x in base.nodes if x.id not in new_nodes]
    for x in new.nodes:
        if x.id not in old_nodes:
            lines += _added(x, inside_of, prefix)
    for node in new.nodes:
        old = old_nodes.get(node.id)
        if old is None:
            continue
        path = prefix + node.id
        old_inside, new_inside = inside_of(old), inside_of(node)
        old_box, new_box = old_inside is not None, new_inside is not None
        # A box against a plain node, or a group that does not parse: never a diff of its JSON.
        if old_box != new_box or GROUP_TYPE in (old.type, node.type) and not (old_box and new_box):
            lines.append(f"removed node {path} ({old.type})")
            lines += _added(node, inside_of, prefix)
            continue
        if replaced.get(path, node.type) != old.type:
            lines.append(f"{path}: {old.type} → {node.type}")
        if node.title != old.title:
            lines.append(f"{path}: title {' → '.join(_pair(old.title, node.title))}")
        if old_box and new_box:
            lines += _diff(old_inside, new_inside, replaced, inside_of, path + SEP)
            continue
        for key in dict.fromkeys([*old.config, *node.config]):
            if key not in old.config:
                lines.append(f"{path}: {key} {NOT_SET} → {_shown(node.config[key])}")
            elif key not in node.config:
                lines.append(f"{path}: {key} {_shown(old.config[key])} → {NOT_SET}")
            elif old.config[key] != node.config[key]:
                before, after = _pair(old.config[key], node.config[key])
                lines.append(f"{path}: {key} {before} → {after}")

    old_wires = {_wire_key(e) for e in base.edges}
    new_wires = {_wire_key(e) for e in new.edges}
    lines += [f"removed wire {_wire(e, prefix)}" for e in base.edges if _wire_key(e) not in new_wires]
    lines += [f"added wire {_wire(e, prefix)}" for e in new.edges if _wire_key(e) not in old_wires]

    def feeds(targets) -> str:
        return ", ".join(f"{prefix}{nid}:{port}" for nid, port in targets) or "nothing"

    old_in = {i.name: i for i in base.inputs}
    new_in = {i.name: i for i in new.inputs}
    lines += [f"removed input {prefix}{i.name} ({i.type})" for i in base.inputs if i.name not in new_in]
    lines += [f"added input {prefix}{i.name} ({i.type})" for i in new.inputs if i.name not in old_in]
    for i in new.inputs:
        if (was := old_in.get(i.name)) is None:
            continue
        if i.type != was.type:
            lines.append(f"input {prefix}{i.name}: {was.type} → {i.type}")
        if sorted(map(tuple, i.targets)) != sorted(map(tuple, was.targets)):
            lines.append(f"input {prefix}{i.name}: feeds {feeds(i.targets)} (was {feeds(was.targets)})")

    old_out = {o.name: o for o in base.outputs}
    new_out = {o.name: o for o in new.outputs}
    lines += [f"removed output {prefix}{o.name} ({o.type})" for o in base.outputs if o.name not in new_out]
    lines += [f"added output {prefix}{o.name} ({o.type})" for o in new.outputs if o.name not in old_out]
    for o in new.outputs:
        if (was := old_out.get(o.name)) is None:
            continue
        if o.type != was.type:
            lines.append(f"output {prefix}{o.name}: {was.type} → {o.type}")
        if (o.node, o.port) != (was.node, was.port):
            lines.append(f"output {prefix}{o.name}: from {prefix}{o.node}:{o.port} (was {prefix}{was.node}:{was.port})")
    return lines
