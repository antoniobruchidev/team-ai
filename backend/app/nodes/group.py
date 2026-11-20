"""The `group` node: an unpublished box whose config is its inner graph. It never runs itself:
before a run, `unpack` replaces it with its inner nodes."""

from __future__ import annotations

from app.engine.boxes import GROUP_TYPE, InnerGraph, optional_inputs
from app.nodes.base import NodeType, Port
from app.nodes.registry import Registry


def box_ports(graph: InnerGraph, registry: Registry) -> tuple[list[Port], list[Port]]:
    """A box's ports: one per box input and output. An input whose unwiring reaches no output is
    not required."""
    optional = optional_inputs(graph, registry)
    return (
        [Port(i.name, i.type, required=i.name not in optional) for i in graph.inputs],
        [Port(o.name, o.type) for o in graph.outputs],
    )


class GroupNodeType(NodeType):
    family = "box"
    name = GROUP_TYPE
    title = "Group"
    description = "Nodes grouped into one box, in this workflow only"
    Config = InnerGraph
    ui = {"color": "#a070ff"}

    def __init__(self, registry: Registry) -> None:
        self._registry = registry  # the inner types' ports decide which inputs are optional

    def ports(self, config: InnerGraph | None) -> tuple[list[Port], list[Port]]:
        if config is None:
            return [], []
        return box_ports(config, self._registry)

    async def run(self, ctx, inputs, config):
        raise RuntimeError("a group runs unpacked")
