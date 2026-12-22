"""Building a package: a versioned `tar.gz` of one saved workflow, frozen with everything it needs to
run without TeamAI. It holds names of secrets, never their values."""

from __future__ import annotations

import asyncio
import io
import json
import re
import subprocess
import tarfile
import time
import tomllib
from importlib import metadata
from pathlib import Path

import yaml
from pydantic import BaseModel

import app as app_package
from app.agents.profiles import NAME_RE, Profile
from app.engine.boxes import GROUP_TYPE, InnerGraph, agent_steps, box_agents, unpack
from app.engine.codegate import code_hash, node_texts
from app.engine.graph import Node, Workflow, slugify
from app.library.spec import LibraryVersion, MasterSpec
from app.providers.catalog import Catalog
from app.packager.check import has_userinfo, on_owner_machine, package_problems
from app.packager.trim import without_dangling_displays
from app.packager.unit import UNIT_TEMPLATE

ROOT = "teamai-package"
FORMAT = 1
ACTIONS_OFFERED = ["rerun_step"]
# What the engine ships when git cannot say which files are tracked: every suffix tracked under
# backend/app today (only Python).
ENGINE_SUFFIXES = frozenset({".py"})
_LIB = re.compile(r"^lib:([a-z0-9-]+)@(\d+)$")
_REQUIREMENT = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(\[[A-Za-z0-9,._-]+\])?")


class PackageRefused(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


class PackageRecord(BaseModel):
    slug: str
    version: int
    revision: int
    built_at: float
    size: int
    manifest: dict


def archive_path(data_dir: Path, slug: str, version: int) -> Path:
    assert slug == slugify(slug) and slug, "a package slug is a slug"
    assert isinstance(version, int) and version >= 1, "a package version is a positive number"
    return Path(data_dir) / "packages" / slug / f"v{version}.tar.gz"


def default_webhook(slug: str) -> str:
    """The slug cut to a name `NAME_RE` accepts: a letter first, at most 24 characters."""
    name = re.sub(r"^[^a-z]+", "", slug)[:24].rstrip("-")
    return name or "workflow"


def _library_versions(wf: Workflow, state) -> list[LibraryVersion]:
    """Every pinned library version the workflow uses, masters opened recursively; in key order."""
    found: dict[str, LibraryVersion] = {}

    def walk(nodes: list[Node]) -> None:
        for n in nodes:
            if n.type == GROUP_TYPE:
                walk(InnerGraph.model_validate(n.config).nodes)
            elif m := _LIB.match(n.type):
                if n.type in found:
                    continue
                version = state.library.get(m.group(1), int(m.group(2)))
                found[n.type] = version
                if isinstance(version.spec, MasterSpec):
                    walk(version.spec.graph.nodes)

    walk(wf.nodes)
    return [found[k] for k in sorted(found)]


def _frozen_version(v: LibraryVersion) -> dict:
    """The spec and number; who proposed and approved it, and the proposal's talk, stay in TeamAI.
    LibraryVersion still requires the four who/when fields, so they are blank."""
    blank = v.model_copy(update={"proposed_by": "", "approved_by": "", "proposed_at": 0, "approved_at": 0})
    return blank.model_dump(mode="json", exclude={"proposal"})


def _models_yaml(catalog: Catalog, shared: Catalog, used: set[str]) -> str:
    """The providers a package may call, with their models and prices: every one of the shared (public)
    catalog, as that file has it, and of the owner's own ones only those the workflow's llm_call nodes
    use. Never one on the owner's machine, nor one whose address carries a user name or password.
    Key names (`api_key_env`) only: values never leave their stores."""
    def shippable(c) -> bool:
        return not on_owner_machine(c.base_url) and not has_userinfo(c.base_url)

    chosen = {n: (c, shared) for n, c in shared.providers.items() if shippable(c)}
    chosen.update({n: (catalog.providers[n], catalog) for n in used
                   if n in catalog.providers and shippable(catalog.providers[n])})
    providers = {n: c.model_dump(mode="json", exclude={"name"}, exclude_none=True)
                 for n, (c, _) in sorted(chosen.items())}
    models = [m.model_dump(mode="json", exclude_none=True)
              for n, (_, source) in sorted(chosen.items()) for m in source.models if m.provider == n]
    return yaml.safe_dump({"providers": providers, "models": models}, sort_keys=False)


def _project() -> dict:
    """TeamAI's own name, version and dependencies. Read from the file: an installed TeamAI's Python
    environment holds the dependencies only, so TeamAI itself has no package metadata there."""
    pyproject = Path(app_package.__file__).resolve().parent.parent / "pyproject.toml"
    return tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]


def _requirements() -> str:
    lines = []
    for dep in _project()["dependencies"]:
        m = _REQUIREMENT.match(dep)
        lines.append(f"{m.group(1)}{m.group(2) or ''}=={metadata.version(m.group(1))}")
    return "\n".join(lines) + "\n"


def _engine_files(app_dir: Path | None = None) -> list[tuple[str, Path]]:
    """The files of backend/app that git tracks (a stray file in the tree never ships); when git
    cannot say, the files with a suffix in ENGINE_SUFFIXES. Symlinks and bytecode never ship."""
    app_dir = Path(app_package.__file__).resolve().parent if app_dir is None else Path(app_dir).resolve()
    names: list[Path] = []
    try:
        out = subprocess.run(["git", "-C", str(app_dir), "ls-files", "-z"], capture_output=True, timeout=30)
        if out.returncode == 0 and out.stdout:
            names = [app_dir / n.decode() for n in out.stdout.split(b"\0") if n]
    except (OSError, subprocess.SubprocessError):
        pass
    if not names:
        names = [p for p in app_dir.rglob("*") if p.suffix in ENGINE_SUFFIXES]
    return [
        (f"engine/app/{p.relative_to(app_dir).as_posix()}", p)
        for p in sorted(names)
        if p.is_file() and not p.is_symlink() and "__pycache__" not in p.parts and p.suffix != ".pyc"
    ]


def _engine_git(app_dir: Path | None = None) -> dict | None:
    """{head, dirty} of the engine's code: the commit and whether backend/app has changes on top of it;
    None when git cannot say."""
    app_dir = Path(app_package.__file__).resolve().parent if app_dir is None else Path(app_dir).resolve()
    try:
        head = subprocess.run(["git", "-C", str(app_dir), "rev-parse", "HEAD"], capture_output=True, text=True,
                              timeout=30)
        status = subprocess.run(["git", "-C", str(app_dir), "status", "--porcelain", "--", "."],
                                capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if head.returncode != 0 or status.returncode != 0 or not head.stdout.strip():
        return None
    return {"head": head.stdout.strip(), "dirty": bool(status.stdout.strip())}


def _services_yaml(state, ids: list[str]) -> str:
    catalog = state.service_catalog
    services = {sid: catalog.find(sid).model_dump(mode="json", exclude={"id"}, exclude_none=True)
                for sid in ids if catalog.find(sid) is not None}
    providers = {}
    for sid in services:
        provider = catalog.provider_of(sid)
        if provider is not None:
            providers[provider.id] = provider.model_dump(mode="json", exclude={"id"}, exclude_none=True)
    data = {k: v for k, v in (("providers", providers), ("services", services)) if v}
    return yaml.safe_dump(data, sort_keys=True) if data else "services: {}\n"


async def build_package(state, slug: str, *, webhook: str | None = None) -> PackageRecord:
    if webhook is not None and not NAME_RE.fullmatch(webhook):
        raise ValueError("a webhook name is a lowercase letter then up to 23 lowercase letters, digits or dashes")
    registry = state.registry
    wf = state.workflow_store.load(slug)  # loaded once: what is checked is what is frozen
    wf, left_out = without_dangling_displays(wf, registry)  # the stored workflow is never written back
    used: dict[str, Profile] = {}
    steps = agent_steps(wf, registry)
    boxes = box_agents(wf)
    names = {str(n.config.get("profile") or "") for n in steps.values()} | {a.profile for a in boxes.values()}
    for name in sorted(names - {""}):
        if (profile := await state.profiles.get(name)) is not None:
            used[name] = profile
    problems = package_problems(
        wf, registry, gate=state.code_gate, services=state.service_catalog, profiles=used,
        catalog=state.catalog,
    )
    if problems:
        raise PackageRefused(problems)

    flat = unpack(wf, registry).workflow
    versions = _library_versions(wf, state)
    secrets = {s for v in versions if v.spec.kind == "node" for s in v.spec.secrets}
    service_ids = sorted({s for v in versions if v.spec.kind == "node" for s in v.spec.services})
    service_catalog = state.service_catalog
    local_services = [sid for sid in service_ids if service_catalog.find_local(sid) is not None]
    secrets |= {k for sid in service_ids if (k := service_catalog.key_of(sid))}
    providers, destinations, writes, storage, folders = set(), set(), [], [], set()
    for n in flat.nodes:
        config = registry.parse_config(n.type, n.config)
        if n.type == "llm_call":
            providers.add(config.provider)
        elif n.type == "webhook_post" and config.destination.strip():
            destinations.add(config.destination)
        elif n.type == "storage":
            storage.append(n.id)
            if config.kind == "server":
                folders.add(config.folder)
        if n.type != "operator" and registry.get(n.type).effect(config) == "write":
            writes.append(n.id)
    built_at = time.time()
    engine_git = await asyncio.to_thread(_engine_git)

    async with state.packages_lock:
        number = await state.run_store.package_next_version(slug)
        manifest = {
            "format": FORMAT,
            "slug": wf.slug,
            "name": wf.name,
            "package_version": number,
            "workflow_revision": wf.revision,
            "teamai_version": _project()["version"],
            "engine_git": engine_git,
            "python": ">=3.12",
            "nodes": [{"path": n.id, "type": n.type} for n in flat.nodes if n.type != "operator"],
            "left_out": left_out,
            "library": [v.type_key for v in versions],
            "services": [{"id": sid, "sites": sorted(info.sites)}
                         for sid in service_ids if (info := service_catalog.find(sid)) is not None],
            "local_services": local_services,
            "secrets": sorted(secrets),
            "providers": sorted(providers),
            "destinations": sorted(destinations),
            "webhook": webhook or default_webhook(wf.slug),
            "writes": writes,
            "agents": {
                "steps": sorted(steps),
                "boxes": sorted(boxes),
                "profiles": sorted(used),
                "actions_offered": ACTIONS_OFFERED,
            },
            "storage": storage,
            "folders": sorted(folders),
            "code_hashes": sorted({code_hash(t) for _, texts in node_texts(wf, registry) for t in texts}),
            "built_at": built_at,
        }
        files: dict[str, bytes] = {
            "manifest.json": _json(manifest),
            "workflow.json": _json(wf.model_dump(mode="json")),
            "profiles.json": _json({k: p.model_dump(mode="json") for k, p in used.items()}),
            "services.yaml": _services_yaml(state, service_ids).encode(),
            "config/models.yaml": _models_yaml(
                state.catalog, Catalog(state.catalog_store.paths["shared"]), providers).encode(),
            "engine/requirements.txt": _requirements().encode(),
            "teamai-package.service": UNIT_TEMPLATE.encode(),
        }
        for v in versions:
            files[f"library/{v.spec.name}/v{v.version}.json"] = _json(_frozen_version(v))
        target = archive_path(state.settings.data_dir, slug, number)
        await asyncio.to_thread(_write_archive, target, files, built_at)
        record = PackageRecord(slug=slug, version=number, revision=wf.revision, built_at=built_at,
                               size=target.stat().st_size, manifest=manifest)
        try:
            await state.run_store.package_add(record)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
    return record


def _json(data) -> bytes:
    return json.dumps(data, indent=2, sort_keys=True).encode()


def _write_archive(target: Path, files: dict[str, bytes], at: float) -> None:
    engine = _engine_files()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    try:
        with tarfile.open(tmp, "w:gz") as tar:
            for name, data in [*files.items(), *((n, p.read_bytes()) for n, p in engine)]:
                info = tarfile.TarInfo(f"{ROOT}/{name}")
                info.size, info.mtime, info.mode = len(data), int(at), 0o644
                tar.addfile(info, io.BytesIO(data))
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
