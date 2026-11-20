from __future__ import annotations

from app.engine.graph import Node, Workflow
from app.nodes.registry import Registry, spends_money
from app.providers.catalog import Catalog
from app.services.catalog import ServiceCatalog


def paid_nodes(workflow: Workflow, registry: Registry, catalog: Catalog, services: ServiceCatalog) -> list[str]:
    """Canvas ids of nodes that can cost money: a type that spends money or declares a service that
    is not local, or an llm_call whose configured model is priced per token. Boxes are unpacked: a
    box holding a paid node, at any depth, is listed by its canvas id. A workflow whose boxes do
    not unpack lists every box as paid, since what it holds cannot be read."""
    from app.engine.boxes import unpack  # boxes imports graph; kept lazy like codegate's
    from app.engine.codegate import canvas_id

    try:
        nodes = unpack(workflow, registry).workflow.nodes
    except ValueError:  # UnpackError or a group config that does not parse
        return [n.id for n in workflow.nodes if _is_box(n, registry) or _paid(n, registry, catalog, services)]
    return list(dict.fromkeys(canvas_id(workflow, n.id) for n in nodes
                              if _paid(n, registry, catalog, services)))


def _is_box(node: Node, registry: Registry) -> bool:
    from app.engine.boxes import GROUP_TYPE

    if node.type == GROUP_TYPE:
        return True
    try:
        return getattr(registry.get(node.type), "graph", None) is not None
    except KeyError:
        return False


def _paid(node: Node, registry: Registry, catalog: Catalog, services: ServiceCatalog) -> bool:
    try:
        node_type = registry.get(node.type)
    except KeyError:
        return False
    if spends_money(node_type, services):
        return True
    if node.type == "llm_call":
        model = catalog.find(str(node.config.get("provider", "")), str(node.config.get("model", "")))
        return model is not None and model.token_priced
    return False
