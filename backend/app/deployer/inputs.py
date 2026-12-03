"""What a deploy needs, checked before the owner is asked: the keys to paste, the destinations as the
server will reach them, the package's port and health instance name, and the approval text.

Keys pasted at deploy never pass through here: they travel only as the operation's own argument.
Neither the repr of DeployInputs, an exception text nor the summary carries a destination secret."""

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
from app.deployer.entries import folder_view, local_view, server_view
from app.packager.check import on_owner_machine
from app.services.local import TAILNET as _TAILNET

FIRST_PORT = 7450
LAST_PORT = 65535
_HOOKS_PATH = "/hooks/"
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
    keys_needed: list[str]  # "provider:<p>", "secret:<NAME>" and "local:<id>", sorted
    agent_providers: list[str]  # providers in the archive's models.yaml; empty without steps or boxes
    destinations: dict[str, dict]  # name -> {url, secret}, rewritten for the server
    port: int
    instance: str
    hook_secret_new: bool
    address: str = ""  # the server's address as the owner set it; "this machine" for local
    agent_models: dict[str, list[str]] = field(default_factory=dict)  # provider -> its models in models.yaml
    local_services: dict[str, dict] = field(default_factory=dict)  # id -> {address, key} the server reaches
    local_absent: list[str] = field(default_factory=list)  # ids the server lists as not there
    folders: dict[str, str] = field(default_factory=dict)  # name -> path on the server

    def __repr__(self) -> str:
        return (f"DeployInputs(server={self.server!r}, slug={self.slug!r}, version={self.version}, "
                f"keys_needed={self.keys_needed!r}, agent_providers={self.agent_providers!r}, "
                f"destinations={sorted(self.destinations)!r}, port={self.port}, instance={self.instance!r}, "
                f"hook_secret_new={self.hook_secret_new})")

    __str__ = __repr__


async def server_info(state, server: str) -> dict:
    """The deploy command's `info` answer from `server`."""
    return await servers.info(await servers.transport_for(state, server))


def manifest_keys(manifest: dict) -> set[str]:
    return ({f"provider:{p}" for p in manifest.get("providers") or []}
            | {f"secret:{s}" for s in manifest.get("secrets") or []})


def running_keys(running: dict, agents_provider: str | None) -> set[str]:
    """The keys the running version already has on its server: its manifest's, plus its agents'."""
    return manifest_keys(running) | ({f"provider:{agents_provider}"} if agents_provider else set())


def _has_agents(manifest: dict) -> bool:
    agents = manifest.get("agents") or {}
    return bool(agents.get("steps") or agents.get("boxes"))


def _shipped_providers(path) -> tuple[list[str], dict[str, list[str]]] | None:
    """The providers of the archive's config/models.yaml and, per provider, the model ids it lists;
    None when the archive cannot be read."""
    try:
        with tarfile.open(path, "r:gz") as tar:
            member = tar.extractfile(f"{ROOT}/config/models.yaml")
            data = yaml.safe_load(member.read()) if member is not None else None
    except (OSError, KeyError, tarfile.TarError, yaml.YAMLError):
        return None
    providers = data.get("providers") if isinstance(data, dict) else None
    names = sorted(providers) if isinstance(providers, dict) else []
    models: dict[str, list[str]] = {p: [] for p in names}
    for m in (data.get("models") if isinstance(data, dict) else None) or []:
        if isinstance(m, dict) and m.get("provider") in models and isinstance(m.get("id"), str):
            models[m["provider"]].append(m["id"])
    return names, models


def _on_tailnet(host: str) -> bool:
    host = host.lower().rstrip(".")
    if host.endswith(_TAILNET_SUFFIX):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(ip.version == n.version and ip in n for n in _TAILNET)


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
                        agents_provider: str | None = None, agents_on_approval: bool = False,
                        reach: bool = True, agents_model: str | None = None) -> DeployInputs:
    """Everything a deploy of `slug` v`version` to `server` needs but the keys, or DeployRefused with
    one line per problem. The port is only a proposal: Task 7's operation reserves it under the
    server's lock and writes the deployment row before anything else can pick it.
    `reach=False` (the Operator asked): the server is not asked for its `info`; the stored state
    stands in and the port counts TeamAI's own rows only. The approval asks the server again."""
    record = await state.run_store.package_get(slug, version) if isinstance(version, int) and version >= 1 else None
    shipped = None
    if record is not None:
        shipped = await asyncio.to_thread(_shipped_providers, archive_path(state.settings.data_dir, slug, version))
    if record is None:
        raise DeployRefused([f"package {slug} v{version}: no such build"])
    if shipped is None:
        raise DeployRefused([f"package {slug} v{version}: the build file cannot be read"])
    shipped, shipped_models = shipped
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
    if not local and not teamai_url:  # the health posts reach TeamAI there; only local uses loopback
        problems.append(f"server {server}: set TeamAI's address for this server first")
        asked_teamai_url = True
    for name in manifest.get("destinations") or []:
        dest = state.destinations.get(name)
        if dest is None:
            problems.append(f"destination {name}: not in Settings → Webhooks → Destinations")
            continue
        url = dest["url"]
        if not local:
            parts, host, port = _split(url)
            own = bool(host) and _teamai_own(host, port, state.settings.port)
            if parts is not None and own and parts.path.startswith(_HOOKS_PATH):
                if not teamai_url:
                    if not asked_teamai_url:
                        problems.append(f"server {server}: set TeamAI's address for this server first")
                        asked_teamai_url = True
                    continue
                url = teamai_url.rstrip("/") + parts.path + (f"?{parts.query}" if parts.query else "")
            elif (own or on_owner_machine(url)) and not (server_on_tailnet and _on_tailnet(host)):
                problems.append(f"destination {name}: {host or '?'} is reachable only from this machine")
                continue
        destinations[name] = {"url": url, "secret": dest["secret"]}

    agent_providers: list[str] = []
    agent_models: dict[str, list[str]] = {}
    keys = manifest_keys(manifest)
    if _has_agents(manifest):
        agent_providers = shipped
        agent_models = shipped_models
        if not agents_provider:
            if not agents_on_approval:  # a proposal: the owner chooses them on the approval page
                problems.append("agents: choose the provider for the agent steps and box agents")
        elif agents_provider not in shipped:
            problems.append(f"agents: provider {agents_provider} is not in the package's config/models.yaml")
        else:
            keys.add(f"provider:{agents_provider}")
            if agents_model and agents_model not in shipped_models.get(agents_provider, []):
                problems.append(f'the package has no model "{agents_model}" for {agents_provider}')
    if manifest.get("local_services"):
        if local:
            view = local_view(manifest, state.service_catalog)
            held = state.secrets.names()
        else:
            view = server_view(manifest, await state.run_store.deploy_server_services(server))
            held = set()
        for sid in view.missing:
            problems.append(f"service {sid}: not in Settings → Services" if local
                            else f"service {sid}: not in server {server}'s services (Settings → Deployed)")
        for sid, entry in view.services.items():
            if not entry["key"]:
                continue
            if local:
                if state.service_catalog.find_local(sid).key not in held:
                    problems.append(f"add a key for {sid} in Settings → Services")
            else:
                keys.add(f"local:{sid}")
        local_services, local_absent = view.services, view.absent
    else:
        local_services, local_absent = {}, []
    folders: dict[str, str] = {}
    if manifest.get("folders"):
        if local:
            problems.append("this machine has no server folders: deploy this package to a server")
        else:
            folders, missing_folders = folder_view(manifest, await state.run_store.deploy_server_folders(server))
            problems += [f"folder {n}: not in server {server}'s folders (Settings → Deployed)"
                         for n in missing_folders]
    existing = await state.run_store.deployment_get(server, slug)
    instance = instance_name(server, slug)
    ours = existing is not None and existing.get("instance") == instance
    if not ours and await state.run_store.package_instance_get(instance) is not None:
        problems.append(f"instance {instance} already exists for something else: rename the server or the package")
    if problems:
        raise DeployRefused(problems)

    if not reach:
        if not local and row["state"] not in servers.USABLE:
            raise DeployRefused([f"server {server}: not connected"])
        info: dict = {}
    else:
        try:
            info = await server_info(state, server)
        except (TransportError, ValueError) as exc:
            # Not a refusal: the server may be down only for a while, so a proposal stays pending.
            text = str(exc)
            raise TransportError(text if text.startswith(f"{server} ") else f"server {server}: {text}") from None

    if existing is not None and existing.get("port"):
        port = existing["port"]
    else:
        in_use = info.get("ports_in_use")
        if in_use is not None and (not isinstance(in_use, list) or not all(
                isinstance(p, int) and not isinstance(p, bool) for p in in_use)):
            raise TransportError(f"{server} sent an answer TeamAI does not understand")
        taken = set(await state.run_store.deploy_ports(server)) | set(in_use or [])
        port = next((p for p in range(FIRST_PORT, LAST_PORT + 1) if p not in taken), None)
        if port is None:
            raise DeployRefused([f"server {server}: no free port from {FIRST_PORT}"])

    return DeployInputs(
        server=server, slug=slug, version=version, manifest=manifest, keys_needed=sorted(keys),
        agent_providers=agent_providers, agent_models=agent_models, destinations=destinations, port=port,
        instance=instance,
        hook_secret_new=state.deploy_secrets.get(f"{server}/{slug}") is None, address=address,
        local_services=local_services, local_absent=local_absent, folders=folders,
    )


def _nodes(manifest: dict) -> list[str]:
    return [f"{n['path']} ({n['type']})" for n in manifest.get("nodes") or []]


def _sites(manifest: dict) -> list[str]:
    return sorted({site for s in manifest.get("services") or [] for site in s.get("sites") or []})


def _list(items) -> str:
    return ", ".join(items) if items else "none"


def summary(inp: DeployInputs, running: dict | None, running_agents_provider: str | None = None) -> str:
    """The approval text, one fact per line. Names and hosts only: no value of any secret. `running`
    is the manifest of the version on the server, `running_agents_provider` its agents' provider."""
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
                                ("keys", running_keys(running, running_agents_provider), inp.keys_needed)):
            added = sorted(set(new) - set(old))
            removed = sorted(set(old) - set(new))
            if added:
                changes.append(f"  {label} added: {', '.join(added)}")
            if removed:
                changes.append(f"  {label} removed: {', '.join(removed)}")
        lines += changes or ["  none"]
    return "\n".join(lines)
