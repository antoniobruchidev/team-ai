"""What a deploy needs, checked before the owner is asked: the keys to paste, the destinations as the
server will reach them, the package's port and health instance name, and the approval text.

Keys pasted at deploy live only in memory for the operation: `DeployInputs.keys` is never stored,
and neither its repr, an exception text nor the summary carries a key or a destination secret."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import socket
import tarfile
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import yaml

from app.agents.profiles import NAME_RE
from app.deployer import servers
from app.deployer.transport import TransportError
from app.packager.build import ROOT, archive_path
from app.packager.check import on_owner_machine

FIRST_PORT = 7450
_TAILNET = ipaddress.ip_network("100.64.0.0/10")
_TAILNET_SUFFIX = ".ts.net"
_LOOPBACK_NAMES = ("127.0.0.1", "localhost", "::1")


class DeployRefused(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(repr=False)
class DeployInputs:
    server: str
    slug: str
    version: int
    manifest: dict
    keys_needed: list[str]  # "provider:<p>" and "secret:<NAME>", sorted
    agent_providers: list[str]  # providers in the archive's models.yaml; empty without steps or boxes
    destinations: dict[str, dict]  # name -> {url, secret}, rewritten for the server
    port: int
    instance: str
    hook_secret_new: bool
    address: str = ""  # the server's address as the owner set it; "this machine" for local
    keys: dict[str, str] = field(default_factory=dict)  # pasted at approval; memory only, never stored

    def __repr__(self) -> str:
        return (f"DeployInputs(server={self.server!r}, slug={self.slug!r}, version={self.version}, "
                f"keys_needed={self.keys_needed!r}, agent_providers={self.agent_providers!r}, "
                f"destinations={sorted(self.destinations)!r}, port={self.port}, instance={self.instance!r}, "
                f"hook_secret_new={self.hook_secret_new}, keys={sorted(self.keys)!r})")

    __str__ = __repr__


async def server_info(state, server: str) -> dict:
    """The deploy command's `info` answer from `server`."""
    return await servers._info(await servers.transport_for(state, server))


def manifest_keys(manifest: dict) -> set[str]:
    return ({f"provider:{p}" for p in manifest.get("providers") or []}
            | {f"secret:{s}" for s in manifest.get("secrets") or []})


def _has_agents(manifest: dict) -> bool:
    agents = manifest.get("agents") or {}
    return bool(agents.get("steps") or agents.get("boxes"))


def _shipped_providers(path) -> list[str] | None:
    """The providers of the archive's config/models.yaml; None when the archive cannot be read."""
    try:
        with tarfile.open(path, "r:gz") as tar:
            member = tar.extractfile(f"{ROOT}/config/models.yaml")
            data = yaml.safe_load(member.read()) if member is not None else None
    except (OSError, KeyError, tarfile.TarError, yaml.YAMLError):
        return None
    providers = data.get("providers") if isinstance(data, dict) else None
    return sorted(providers) if isinstance(providers, dict) else []


def _on_tailnet(host: str) -> bool:
    host = host.lower().rstrip(".")
    if host.endswith(_TAILNET_SUFFIX):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.version == 4 and ip in _TAILNET


def _teamai_own(host: str, port: int | None, teamai_port: int) -> bool:
    names = {*_LOOPBACK_NAMES, socket.gethostname().lower()}
    return host.lower().rstrip(".") in names and port == teamai_port


def _split(url: str):
    try:
        parts = urlsplit(url)
        return parts, parts.hostname or "", parts.port
    except ValueError:
        return None, "", None


def _host_of(url: str) -> str:
    return _split(url)[1] or "?"


def instance_name(server: str, slug: str) -> str:
    name = f"{server}-{slug}"
    if NAME_RE.fullmatch(name):
        return name
    return f"{server[:10]}-{hashlib.sha256(f'{server}/{slug}'.encode()).hexdigest()[:8]}"


async def deploy_inputs(state, server: str, slug: str, version: int, *,
                        agents_provider: str | None = None) -> DeployInputs:
    record = await state.run_store.package_get(slug, version) if isinstance(version, int) and version >= 1 else None
    shipped = None
    if record is not None:
        shipped = await asyncio.to_thread(_shipped_providers, archive_path(state.settings.data_dir, slug, version))
    if record is None or shipped is None:
        raise DeployRefused([f"package {slug} v{version}: no such build"])
    manifest = record["manifest"]

    local = server == servers.LOCAL
    row = None if local else (await state.run_store.deploy_server_get(server) if servers.valid_name(server) else None)
    if not local and row is None:
        raise DeployRefused([f"server {server}: no such server"])
    address = "this machine" if local else str(row["address"])
    teamai_url = None if local else row.get("teamai_url")
    server_on_tailnet = not local and _on_tailnet(address)

    problems: list[str] = []
    destinations: dict[str, dict] = {}
    asked_teamai_url = False
    for name in manifest.get("destinations") or []:
        dest = state.destinations.get(name)
        if dest is None:
            problems.append(f"destination {name}: not in Settings → Webhooks → Destinations")
            continue
        url = dest["url"]
        if not local:
            parts, host, port = _split(url)
            if parts is not None and host and _teamai_own(host, port, state.settings.port):
                if not teamai_url:
                    if not asked_teamai_url:
                        problems.append(f"server {server}: set TeamAI's address for this server first")
                        asked_teamai_url = True
                    continue
                url = teamai_url.rstrip("/") + parts.path + (f"?{parts.query}" if parts.query else "")
            elif on_owner_machine(url) and not (server_on_tailnet and _on_tailnet(host)):
                problems.append(f"destination {name}: {host or '?'} is reachable only from this machine")
                continue
        destinations[name] = {"url": url, "secret": dest["secret"]}

    agent_providers: list[str] = []
    keys = manifest_keys(manifest)
    if _has_agents(manifest):
        agent_providers = shipped
        if not agents_provider:
            problems.append("agents: choose the provider for the agent steps and box agents")
        elif agents_provider not in shipped:
            problems.append(f"agents: provider {agents_provider} is not in the package's config/models.yaml")
        else:
            keys.add(f"provider:{agents_provider}")
    if problems:
        raise DeployRefused(problems)

    try:
        info = await server_info(state, server)
    except (TransportError, ValueError) as exc:
        raise DeployRefused([f"server {server}: {exc}"]) from None

    existing = await state.run_store.deployment_get(server, slug)
    if existing is not None and existing.get("port"):
        port = existing["port"]
    else:
        taken = set(await state.run_store.deploy_ports(server)) | set(info.get("ports_in_use") or [])
        port = FIRST_PORT
        while port in taken:
            port += 1

    return DeployInputs(
        server=server, slug=slug, version=version, manifest=manifest, keys_needed=sorted(keys),
        agent_providers=agent_providers, destinations=destinations, port=port,
        instance=instance_name(server, slug),
        hook_secret_new=state.deploy_secrets.get(f"{server}/{slug}") is None, address=address,
    )


def _nodes(manifest: dict) -> list[str]:
    return [f"{n['path']} ({n['type']})" for n in manifest.get("nodes") or []]


def _sites(manifest: dict) -> list[str]:
    return sorted({site for s in manifest.get("services") or [] for site in s.get("sites") or []})


def _list(items) -> str:
    return ", ".join(items) if items else "none"


def summary(inp: DeployInputs, running: dict | None) -> str:
    """The approval text, one fact per line. Names and hosts only: no value of any secret."""
    m = inp.manifest
    lines = [
        f"server: {inp.server} ({inp.address})" if inp.address else f"server: {inp.server}",
        f"package: {inp.slug} v{inp.version}",
        f"nodes: {_list(_nodes(m))}",
        f"sites: {_list(_sites(m))}",
        f"keys: {_list(inp.keys_needed)}",
        f"destinations: {_list([f'{n} ({_host_of(d['url'])})' for n, d in sorted(inp.destinations.items())])}",
    ]
    if running is not None:
        lines.append(f"Changes from v{running.get('package_version', '?')}:")
        changes = []
        for label, old, new in (("nodes", _nodes(running), _nodes(m)), ("sites", _sites(running), _sites(m)),
                                ("keys", manifest_keys(running), manifest_keys(m))):
            added = sorted(set(new) - set(old))
            removed = sorted(set(old) - set(new))
            if added:
                changes.append(f"  {label} added: {', '.join(added)}")
            if removed:
                changes.append(f"  {label} removed: {', '.join(removed)}")
        lines += changes or ["  none"]
    return "\n".join(lines)
