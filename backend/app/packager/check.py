"""What can be packaged: a package runs headless on a server, so these checks refuse a workflow
that needs a person, the owner's machine or code the owner has not approved."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

from app.agents.profiles import Profile
from app.engine.boxes import GROUP_TYPE, SEP, UnpackError, agent_steps, box_agents, graph_of, unpack
from app.engine.codegate import CodeGate
from app.engine.graph import Node, Workflow
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.providers.hosts import is_local_url
from app.services.catalog import ServiceCatalog
from app.services.names import LOCAL_KEY_PREFIX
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

# Beyond what is_local_url calls local: a tailnet (CGNAT range or MagicDNS name) and link-local addresses.
_OWNER_NETWORKS = [ipaddress.ip_network(n) for n in ("100.64.0.0/10", "169.254.0.0/16", "fe80::/10")]
_PRIVATE = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")]
_OWNER_SUFFIXES = (".ts.net",)

NOT_PACKAGEABLE = "not packageable"
RESERVED_SECRET = "its secret name is reserved for service keys"
OWNER_MACHINE = "reaches the owner's machine or pods"
UNPARSED = "its config does not parse"
DEAD = "never runs (fed by an unwired box input): remove it or wire the input"
WAITING = "code waits for the owner's approval"


def package_problems(
    wf: Workflow, registry: Registry, *, gate: CodeGate, services: ServiceCatalog,
    profiles: dict[str, Profile], catalog: Catalog,
) -> list[str]:
    """One line per reason a node keeps the workflow from being packaged, `<path> (<type>): <reason>`
    with `box.inner` paths; empty when it can be packaged."""
    problems: list[str] = []
    if (why := webhook_input_problem(wf)) is not None:
        problems.append(f"workflow: {why}")
    try:
        unpacked = unpack(wf, registry)
        flat = unpacked.workflow
    except (UnpackError, ValueError) as exc:
        return [*problems, f"workflow: {exc}"]

    wired = {e.source for e in flat.edges} | {e.target for e in flat.edges}
    unparsed: set[str] = set()
    for node in flat.nodes:
        reasons = _type_reasons(node, registry, services, catalog, wired)
        if reasons == [UNPARSED]:
            unparsed.add(node.id)
        problems += [f"{node.id} ({node.type}): {r}" for r in reasons]

    types = {n.id: n.type for n in flat.nodes}
    for path in gate.unapproved_paths(wf, registry):
        if path in types and not types[path].startswith("draft:") and path not in unparsed:
            problems.append(f"{path} ({types[path]}): {WAITING}")

    everything = _all_nodes(wf, registry)
    for path in sorted(unpacked.skipped):
        kind = everything[path].type if path in everything else "?"
        problems.append(f"{path} ({kind}): {DEAD}")

    for path, node in agent_steps(wf, registry).items():
        if path not in unparsed:
            problems += _profile_problem(path, "agent_step", str(node.config.get("profile") or ""), profiles)
    for path, agent in box_agents(wf).items():
        problems += _profile_problem(path, everything[path].type, agent.profile, profiles)
    return problems


def _profile_problem(path: str, kind: str, name: str, profiles: dict[str, Profile]) -> list[str]:
    if not name:
        return [f"{path} ({kind}): needs a profile"]
    if name not in profiles:
        return [f"{path} ({kind}): profile {name} does not exist"]
    return []


def _type_reasons(node: Node, registry: Registry, services: ServiceCatalog, catalog: Catalog,
                  wired: set[str]) -> list[str]:
    kind = node.type
    if kind.startswith("draft:"):
        return ["draft code cannot ship"]
    if kind in REFUSED_TYPES:
        return [REFUSED_TYPES[kind]]
    try:
        config = registry.parse_config(kind, node.config)
    except KeyError:
        return [NOT_PACKAGEABLE]
    except ValueError:  # a config that does not parse (pydantic's ValidationError is one)
        return [UNPARSED]
    if kind == "operator":
        return ["a package has no Operator: unwire it"] if node.id in wired else []
    if kind == "storage":
        if config.kind == "folder":
            return ["folder storage is on the owner's machine: use managed"]
        if config.kind == "server":
            return ["server folders cannot be packaged yet"]
        return []
    if kind == "llm_call":
        provider = catalog.providers.get(config.provider)
        if provider is None:
            return [f"provider {config.provider} does not exist"]
        reasons = []
        if has_userinfo(provider.base_url):
            reasons.append(f"provider {config.provider}'s address carries a user name or password: it cannot ship")
        if on_owner_machine(provider.base_url):
            reasons.append("the local model is on the owner's machine")
        return reasons
    if kind in ALLOWED_TYPES:
        return []
    node_type = registry.get(kind)
    if node_type.family == "library":
        spec = node_type.version.spec
        if spec.lan or spec.host_ports or any(_on_owner_side(s, services) for s in spec.services):
            return [OWNER_MACHINE]
        if any(n.startswith(LOCAL_KEY_PREFIX) for n in spec.secrets):
            return [RESERVED_SECRET]
        return []
    return [NOT_PACKAGEABLE]


def _on_owner_side(service_id: str, services: ServiceCatalog) -> bool:
    """Only a RunPod service is on the owner's side: a local service is one the deploy server reaches."""
    provider = services.provider_of(service_id)
    return provider is not None and provider.kind == "runpod"


def _all_nodes(wf: Workflow, registry: Registry) -> dict[str, Node]:
    """Path id -> node for every node of the workflow, opening groups and published masters."""
    found: dict[str, Node] = {}

    def walk(nodes: list[Node], prefix: str) -> None:
        for n in nodes:
            found[prefix + n.id] = n
            try:
                inner = graph_of(n, registry)
            except ValueError:
                continue
            if inner is not None:
                walk(inner.nodes, prefix + n.id + SEP)

    walk(wf.nodes, "")
    return found


def on_owner_machine(url: str | None) -> bool:
    """True when a provider at this URL is on the owner's machine or network: what is_local_url says,
    plus tailnet, link-local and unspecified addresses (IPv4-mapped ones judged as their IPv4), a
    single-label host, and an IPv4 address written in any form but the dotted quad (`127.1`, `0x7f.1`)."""
    if is_local_url(url):
        return True
    try:
        host = urlsplit(url or "").hostname
    except ValueError:
        return False
    if not host:
        return False
    host = host.lower().rstrip(".")
    if host.endswith(_OWNER_SUFFIXES):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            socket.inet_aton(host)
        except OSError:
            return "." not in host  # a single-label name resolves on the owner's own network
        return True  # a number the resolver reads as IPv4, in a form that hides which one
    return _owner_ip(ip)


def _owner_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (ip.is_loopback or ip.is_unspecified
            or any(ip.version == n.version and ip in n for n in (*_PRIVATE, *_OWNER_NETWORKS)))


def has_userinfo(url: str | None) -> bool:
    """True when the URL carries a user name or password (`https://user:pass@host`)."""
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return "@" in (url or "")
    return "@" in parts.netloc
