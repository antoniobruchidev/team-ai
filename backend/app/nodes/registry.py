from __future__ import annotations

from dataclasses import asdict

from pydantic import BaseModel

from app.nodes.base import NodeType, Port


def spends_money(node_type: NodeType, services=None) -> bool:
    """A type that spends money, or declares a service that is not local (a local service is never
    paid). services: the ServiceCatalog that knows the local ones; None counts every service paid."""
    if node_type.spends_money:
        return True
    return any(services is None or services.find_local(s) is None for s in node_type.services)


class Registry:
    def __init__(self) -> None:
        self._types: dict[str, NodeType] = {}

    def register(self, node_type: NodeType) -> None:
        if node_type.name in self._types:
            raise ValueError(f"node type already registered: {node_type.name}")
        self._types[node_type.name] = node_type

    def register_library(self, node_type: NodeType) -> None:
        """A library version's type: a single node, or a master node, refused when its graph holds
        itself at any depth (its own type, or a master that holds it)."""
        graph = getattr(node_type, "graph", None)
        if graph is not None:
            from app.engine.boxes import UnpackError, contains_itself  # boxes reads this module

            if contains_itself(node_type.name, graph, self):
                raise UnpackError("a box cannot contain itself")
        self.register(node_type)

    def unregister(self, name: str) -> None:
        self._types.pop(name, None)

    def all(self) -> list[NodeType]:
        return list(self._types.values())

    def get(self, name: str) -> NodeType:
        return self._types[name]

    def parse_config(self, name: str, config: dict) -> BaseModel:
        return self.get(name).Config.model_validate(config)

    def ports_for(self, name: str, config: dict) -> tuple[list[Port], list[Port]]:
        return self.get(name).ports(self.parse_config(name, config))

    def export(self, services=None) -> list[dict]:
        return [
            {
                "name": t.name,
                "family": t.family,
                "title": t.title,
                "description": t.description,
                "inputs": [asdict(p) for p in t.inputs],
                "outputs": [asdict(p) for p in t.outputs],
                "config_schema": t.config_schema(),
                "ui": t.ui,
                "library": t.library(),
                "accepts_tools": t.accepts_tools,
                "spends_money": spends_money(t, services),
                "services": list(t.services),
                "secrets": t.secret_names(),
            }
            for t in self._types.values()
        ]
