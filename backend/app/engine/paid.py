from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from pydantic import ValidationError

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


@dataclass(frozen=True)
class Unpriced:
    node: str  # canvas id of the node (a box's canvas id when the node is inside a box)
    what: str  # "service" | "model"
    name: str  # the service id, or "provider/model"


def unpriced(workflow: Workflow, registry: Registry, catalog: Catalog, services: ServiceCatalog) -> list[Unpriced]:
    """What the workflow uses that can cost money but has no price, so a budget cannot see it: a
    service that is not local and is missing from the catalog or has no price, and a model of a
    provider that is not local (nor fake) that is missing or unpriced. Boxes are unpacked and listed
    by their canvas id, as in paid_nodes; a workflow whose boxes do not unpack lists nothing here,
    since validation refuses it. Unknown node types are skipped. No duplicates, in node order."""
    from app.engine.boxes import unpack
    from app.engine.codegate import canvas_id

    try:
        nodes = unpack(workflow, registry).workflow.nodes
    except ValueError:
        return []
    found = (Unpriced(canvas_id(workflow, n.id), what, name)
             for n in nodes for what, name in _unpriced_in(n, registry, catalog, services))
    return list(dict.fromkeys(found))


def refusal_text(items: list[Unpriced], shown: int = 5) -> str:
    """Why a workflow with a budget will not start: what has no price, the first `shown` by name."""
    names = [f"{u.what} {u.name} (node {u.node})" for u in items]
    listed = ", ".join(names[:shown])
    if len(names) > shown:
        listed += f" and {len(names) - shown} more"
    return (f"this workflow has a budget, and no price is set for: {listed}. "
            "Add the price in Settings, or remove the budget.")


def unpriced_services(ids, services: ServiceCatalog) -> list[str]:
    """The ids, in order and once each, of services that are not local and are missing from the
    catalog or have no price."""
    out = []
    for sid in ids:
        if sid in out or services.find_local(sid) is not None:
            continue
        info = services.find(sid)
        if info is None or not info.priced:
            out.append(sid)
    return out


def _unpriced_in(node: Node, registry: Registry, catalog: Catalog,
                 services: ServiceCatalog) -> Iterator[tuple[str, str]]:
    try:
        node_type = registry.get(node.type)
    except KeyError:
        return
    for sid in unpriced_services(node_type.services, services):
        yield "service", sid
    model = _model_of(node)
    if model is None:
        return
    provider_name, model_id = model
    provider = catalog.providers.get(provider_name)
    if provider is not None and (provider.local or provider.kind == "fake"):
        return
    info = catalog.find(provider_name, model_id)
    if info is None or not info.priced:
        prefix = provider_name + "/"
        yield "model", prefix + (model_id[len(prefix):] if model_id.startswith(prefix) else model_id)


def _model_of(node: Node) -> tuple[str, str] | None:
    """(catalog provider, model) a built-in that bills by its model will use; None for any other
    node, a config that does not parse (validation reports it), or a price set in the config."""
    try:
        if node.type == "llm_call":
            from app.nodes.builtin.llm_call import LlmCallConfig

            cfg = LlmCallConfig.model_validate(node.config)
            return cfg.provider, cfg.model
        if node.type == "image_edit":
            from app.nodes.builtin.image_edit import ImageEditConfig

            cfg = ImageEditConfig.model_validate(node.config)
            if cfg.price_per_image is not None:  # the config's own price is the whole call's cost
                return None
            return cfg.provider, cfg.resolved_model
        if node.type == "video_render":
            from app.nodes.builtin.video_render import VideoRenderConfig
            from app.render.providers import PROVIDERS

            provider = PROVIDERS[VideoRenderConfig.model_validate(node.config).provider]
            return provider.catalog_provider, provider.model({})  # one model per provider
    except ValidationError:
        return None
    return None
