from __future__ import annotations

from app.engine.graph import Workflow
from app.nodes.registry import Registry, spends_money
from app.providers.catalog import Catalog
from app.services.catalog import ServiceCatalog


def paid_nodes(workflow: Workflow, registry: Registry, catalog: Catalog, services: ServiceCatalog) -> list[str]:
    """Ids of nodes that can cost money: a type that spends money or declares a service that is not
    local, or an llm_call whose configured model is priced per token."""
    out: list[str] = []
    for node in workflow.nodes:
        try:
            node_type = registry.get(node.type)
        except KeyError:
            continue
        if spends_money(node_type, services):
            out.append(node.id)
        elif node.type == "llm_call":
            model = catalog.find(str(node.config.get("provider", "")), str(node.config.get("model", "")))
            if model is not None and model.token_priced:
                out.append(node.id)
    return out
