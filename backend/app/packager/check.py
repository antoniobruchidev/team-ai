"""What can be packaged: a package runs headless on a server, so these checks refuse a workflow
that needs a person, the owner's machine or code the owner has not approved."""

from __future__ import annotations

from app.agents.profiles import Profile
from app.engine.boxes import GROUP_TYPE, SEP, InnerGraph, UnpackError, agent_steps, box_agents, unpack
from app.engine.codegate import CodeGate
from app.engine.graph import Node, Workflow
from app.nodes.registry import Registry
from app.services.catalog import ServiceCatalog
from app.webhooks import webhook_input_problem

ALLOWED_TYPES = frozenset({
    "goal", "text", "condition", "loop", "guard", "python_code", "storage", "llm_call",
    "webhook_input", "webhook_post", "agent_step", "operator", GROUP_TYPE,
})  # storage, llm_call and operator are allowed with conditions, checked below

REFUSED_TYPES: dict[str, str] = {
    **dict.fromkeys(("human_input", "display", "picker"), "needs a person"),
    **dict.fromkeys(
        ("codespace", "docker_service", "app_service", "image_edit", "video_render", "unhost"),
        "needs the owner's machine",
    ),
}

NOT_PACKAGEABLE = "not packageable"
OWNER_MACHINE = "reaches the owner's machine or pods"
WAITING = "code waits for the owner's approval"


def package_problems(
    wf: Workflow, registry: Registry, *, gate: CodeGate, services: ServiceCatalog,
    profiles: dict[str, Profile],
) -> list[str]:
    """One line per reason a node keeps the workflow from being packaged, `<path> (<type>): <reason>`
    with `box.inner` paths; empty when it can be packaged."""
    problems: list[str] = []
    if (why := webhook_input_problem(wf)) is not None:
        problems.append(f"workflow: {why}")
    try:
        flat = unpack(wf, registry).workflow
    except (UnpackError, ValueError) as exc:
        return [*problems, f"workflow: {exc}"]

    wired = {e.source for e in flat.edges} | {e.target for e in flat.edges}
    for node in flat.nodes:
        reasons = _type_reasons(node, registry, services, wired)
        problems += [f"{node.id} ({node.type}): {r}" for r in reasons]

    waiting = gate.unapproved_paths(wf, registry)
    types = {n.id: n.type for n in flat.nodes}
    for path, _texts in waiting.items():
        if path in types and not types[path].startswith("draft:"):
            problems.append(f"{path} ({types[path]}): {WAITING}")

    for path, node in agent_steps(wf, registry).items():
        name = node.config.get("profile") if isinstance(node.config, dict) else None
        if name not in profiles:
            problems.append(f"{path} (agent_step): profile {name} does not exist")
    boxes = _group_nodes(wf)
    for path, agent in box_agents(wf).items():
        if agent.profile not in profiles:
            problems.append(f"{path} ({boxes[path].type}): profile {agent.profile} does not exist")
    return problems


def _type_reasons(node: Node, registry: Registry, services: ServiceCatalog, wired: set[str]) -> list[str]:
    kind = node.type
    if kind.startswith("draft:"):
        return ["draft code cannot ship"]
    if kind in REFUSED_TYPES:
        return [REFUSED_TYPES[kind]]
    if kind == "operator":
        return ["a package has no Operator: unwire it"] if node.id in wired else []
    if kind == "storage":
        if node.config.get("kind", "managed") == "folder":
            return ["folder storage is on the owner's machine: use managed"]
        return []
    if kind == "llm_call":
        if node.config.get("provider", "anthropic") == "local":
            return ["the local model is on the owner's machine"]
        return []
    if kind in ALLOWED_TYPES:
        return []
    try:
        node_type = registry.get(kind)
    except KeyError:
        return [NOT_PACKAGEABLE]
    if node_type.family == "library":
        spec = node_type.version.spec
        if spec.lan or spec.host_ports or any(_on_owner_side(s, services) for s in spec.services):
            return [OWNER_MACHINE]
        return []
    return [NOT_PACKAGEABLE]


def _on_owner_side(service_id: str, services: ServiceCatalog) -> bool:
    if services.find_local(service_id) is not None:
        return True
    provider = services.provider_of(service_id)
    return provider is not None and provider.kind == "runpod"


def _group_nodes(wf: Workflow) -> dict[str, Node]:
    """Path id -> node for every node of the workflow, opening groups only (as `box_agents` does)."""
    found: dict[str, Node] = {}

    def walk(nodes: list[Node], prefix: str) -> None:
        for n in nodes:
            found[prefix + n.id] = n
            if n.type == GROUP_TYPE:
                try:
                    walk(InnerGraph.model_validate(n.config).nodes, prefix + n.id + SEP)
                except ValueError:
                    continue

    walk(wf.nodes, "")
    return found
