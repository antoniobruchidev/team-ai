"""The headless engine: a package's frozen workflow run on a server, with no canvas, no Operator and no
workflow store. It is an entry point of the backend, not a fork: it never imports `app.main`."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from app import sandbox as sandbox_mod
from app.config import Settings
from app.engine.codegate import CodeGate, code_hash
from app.engine.graph import Workflow, validate
from app.engine.runner import RunManager
from app.library.envs import LibraryEnvs
from app.library.node import library_node_type
from app.library.store import LibraryStore
from app.nodes.builtin import register_builtin
from app.nodes.base import Quote
from app.nodes.registry import Registry
from app.package.home import TEAMAI_HEALTH, PackageHome, PackageSettings
from app.package.jobs import PackageRunStore
from app.package.outbox import ERROR_MAX, HEALTH, RUN_OK, Outbox, OutboxPoster, make_sender, new_post_id
from app.package.boxes import BoxAgents
from app.package.steps import StepAgents, read_profiles
from app.providers.catalog import Catalog
from app.providers.keys import KeySource
from app.services.catalog import ServiceCatalog
from app.services.local import ServerServiceInfo
from app.services.names import local_key_name

log = logging.getLogger(__name__)

MIN_PYTHON = (3, 12)  # a backstop: `python -m app.package` checks first, before any app import
APPROVED = "approved with the package"
# Not TeamAI's `teamai-sbx-`: a package started on TeamAI's machine never sweeps TeamAI's sandboxed runs.
SANDBOX_UNIT_PREFIX = "teamai-pkg-sbx-"
SANDBOX_SLICE_PREFIX = "teamai-pkg-"
CUT = "… (cut)"
NONE = "none"  # the name, under the home, of the files a package never has (local catalogs)


class EngineError(Exception):
    """The package cannot run here: the reason is for the person starting it."""


class FrozenGate(CodeGate):
    """The code a package may run is the code TeamAI approved when it was built: the manifest's
    hashes, never more."""

    def __init__(self, hashes: list[str]) -> None:
        super().__init__()
        self._approved = set(hashes)

    def is_approved(self, text: str) -> bool:
        return code_hash(text) in self._approved

    async def approve(self, texts, via: str) -> None:
        raise RuntimeError("a package's code is frozen: approve it in TeamAI and build again")


class PackageRunManager(RunManager):
    """Writes are approved by the package: it has no one to ask, and deploying it was the owner's
    approval (the manifest lists every write node)."""

    SHUTDOWN_REASON = "the package shut down"

    async def write_gate(
        self, live, node_id: str, iteration: int | None, inputs: dict,
        *, called_by: str | None = None, config: dict | None = None,
        network: tuple[bool, bool] | None = None, quote: Quote | None = None, summary: str = "",
    ) -> tuple[bool, str | None]:
        aid = await self.run_store.write_approval_add(live.run_id, live.slug, node_id, iteration, inputs)
        await self.run_store.write_approval_decide(aid, True, APPROVED, "package")
        await self._emit_flushed(
            live, "write_approval_decided",
            {"approval_id": aid, "approved": True, "reason": APPROVED, "via": "package"}, node_id, iteration,
        )
        return True, APPROVED


async def _no_failure(failure: dict) -> None:
    return None


@dataclass
class Engine:
    archive: Path
    home: PackageHome
    package: PackageSettings
    manifest: dict
    workflow: Workflow  # validated for a run, as every job runs it
    settings: Settings
    registry: Registry
    run_store: PackageRunStore
    keys: KeySource
    manager: PackageRunManager
    # Told of a run that failed outside a node ({run_id, node, error}): an interrupted one. open_engine
    # points it at the outbox.
    on_failure: Callable[[dict], Awaitable[None]] = field(default=_no_failure)
    outbox: Outbox | None = None
    step_agents: StepAgents | None = None  # answers the agent steps; open_engine sets it
    box_agents: BoxAgents | None = None  # look after the boxes that have an agent; open_engine sets it

    async def report_failure(self, run_id: str | None, node: str | None, error: str | None) -> None:
        try:
            await self.on_failure({"run_id": run_id, "node": node, "error": error})
        except Exception:  # noqa: BLE001 - a report must not stop the engine
            log.exception("run %s: the failure report failed", run_id)

    async def close(self) -> None:
        try:
            if self.step_agents is not None:
                await self.step_agents.close()
            if self.box_agents is not None:
                await self.box_agents.close()
            await self.manager.shutdown()
        finally:
            await self.run_store.close()


def sandbox_names(slug: str | None, home: PackageHome) -> tuple[str, str]:
    """(slice, unit prefix) of this package's sandbox: its slug and a short hash of its home, so two
    packages on one host, even two homes of the same package, never sweep each other's units."""
    digest = hashlib.sha256(str(home.root).encode()).hexdigest()[:8]
    name = re.sub(r"[^a-z0-9]+", "_", (slug or "package").lower())[:24].strip("_") or "package"
    # The hash comes first, so no prefix is the start of another's; a dash in a slice name means a
    # parent slice, so the slug's dashes are underscores.
    return f"{SANDBOX_SLICE_PREFIX}{digest}_{name}.slice", f"{SANDBOX_UNIT_PREFIX}{digest}-{name}-"


def package_settings(archive: Path, home: PackageHome, package: PackageSettings,
                     slug: str | None = None) -> Settings:
    """TeamAI's Settings pointed at the archive and the home: nothing read from a .env, nothing under
    the code's folder."""
    none = home.root / NONE
    sandbox_slice, sandbox_prefix = sandbox_names(slug, home)
    return Settings(
        _env_file=None,
        data_dir=home.data_dir,
        tokens_dir=home.secrets_dir,
        models_yaml=archive / "config" / "models.yaml",
        local_models_yaml=none / "local-models.yaml",
        services_yaml=archive / "services.yaml",  # Task 5 ships the ServiceCatalog YAML itself
        local_services_yaml=none / "local-services.yaml",
        env_file=None,
        sandbox_slice=sandbox_slice,
        sandbox_unit_prefix=sandbox_prefix,
        workflows_dir=none / "workflows",
        user_workflows_dir=none / "workflows",
        tickets_dir=none / "tickets",
        frontend_dist=none / "dist",
        claude_sessions_dir=none / "sessions",
        package_folders=dict(package.folders),
    )


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise EngineError(f"{path.name} cannot be read: {exc}") from None


async def open_engine(archive: Path, home: Path, *, sandbox=None, transport=None) -> Engine:
    """Open the extracted archive (the `teamai-package` folder) with its home. `sandbox`: one already
    started (tests); otherwise it is started here; `transport`: for the outbox's sends (tests). Raises EngineError when it cannot run."""
    if sys.version_info < MIN_PYTHON:
        raise EngineError(f"a package needs Python {'.'.join(map(str, MIN_PYTHON))} or newer")
    archive = Path(archive).resolve()
    manifest = _read_json(archive / "manifest.json")
    try:
        wf = Workflow.model_validate(_read_json(archive / "workflow.json"))
    except ValueError as exc:
        raise EngineError(f"workflow.json is not a workflow: {exc}") from None
    place = PackageHome(home)
    place.make()
    try:
        package = place.settings()
    except ValueError as exc:
        raise EngineError(f"settings.json does not parse: {exc}") from None
    try:
        place.check_files()
    except ValueError as exc:
        raise EngineError(str(exc)) from None
    settings = package_settings(archive, place, package, manifest.get("slug"))
    catalog = Catalog(settings.models_yaml)
    services = ServiceCatalog(settings.services_yaml, settings.local_services_yaml)
    if catalog.errors or services.errors:
        raise EngineError(f"the archive's catalogs do not load: {catalog.errors or services.errors}")
    for service_id, setting in package.local_services.items():
        if services.find(service_id) is not None:
            raise EngineError(f"settings.json: {service_id} is a paid service in this package")
        services.local[service_id] = ServerServiceInfo(
            id=service_id, address=setting.address, key=local_key_name(service_id) if setting.key else None)
    services.absent = set(package.local_services_absent)

    box = sandbox if sandbox is not None else await sandbox_mod.start_sandbox(settings)
    sandbox_mod.set_sandbox(box)
    if not box.available:
        log.warning("code sandbox unavailable: %s", box.reason)
    run_store = PackageRunStore(place.runs_db)
    await run_store.open()
    try:
        await run_store.mark_interrupted()
        registry = Registry()
        register_builtin(registry)
        envs = LibraryEnvs(place.library_envs)
        for version in LibraryStore(archive / "library").versions():
            registry.register_library(library_node_type(version, envs, registry, place.secrets, services))
        keys = KeySource(catalog, place.provider_keys, env_file=None)
        manager = PackageRunManager(registry, run_store, catalog, keys, services)
        manager.code_gate = FrozenGate(manifest.get("code_hashes", []))
        manager.settings = settings
        outbox = Outbox(run_store, make_sender(place, package, transport))
        manager.poster = OutboxPoster(outbox)
        try:
            profiles = read_profiles(archive)
        except ValueError as exc:
            raise EngineError(f"profiles.json cannot be read: {exc}") from None
        wf, issues = validate(wf, registry, for_run=True)
        errors = [i for i in issues if i.level == "error"]
        if errors:
            raise EngineError("the workflow does not validate: " + "; ".join(
                f"{i.node_id}: {i.message}" if i.node_id else i.message for i in errors))
    except BaseException:
        await run_store.close()
        raise
    engine = Engine(archive=archive, home=place, package=package, manifest=manifest, workflow=wf,
                    settings=settings, registry=registry, run_store=run_store, keys=keys, manager=manager,
                    outbox=outbox)
    engine.on_failure = lambda failure: _queue_failure(engine, failure)
    previous = manager.on_node_failed
    engine.box_agents = boxes = BoxAgents(engine, profiles)

    async def on_node_failed(live, event):
        if previous is not None:
            await previous(live, event)
        if not boxes.started(live.run_id):  # a rerun's failure reaches the owner in the agent's summary
            await engine.report_failure(live.run_id, event.node_id, event.payload.get("error"))
        await boxes.on_node_failed(live, event)  # a task of its own: it never holds the run up

    manager.on_node_failed = on_node_failed
    engine.step_agents = steps = StepAgents(engine, profiles)
    previous_waiting = manager.on_agent_step_waiting

    async def on_agent_step_waiting(live, event):
        if previous_waiting is not None:
            await previous_waiting(live, event)
        await steps.on_agent_step_waiting(live, event)

    manager.on_agent_step_waiting = on_agent_step_waiting
    previous_finished = manager.on_run_finished

    async def on_run_finished(live, event):
        if previous_finished is not None:
            await previous_finished(live, event)
        steps.run_finished(live.run_id)
        if event.payload.get("status") == "completed":  # the heartbeat's last_ok_at
            await run_store.outbox_state_set(RUN_OK, event.ts)

    manager.on_run_finished = on_run_finished
    return engine


async def _queue_failure(engine: Engine, failure: dict) -> None:
    """A failure goes to TeamAI through the outbox, its row's id the post id."""
    error = str(failure.get("error") or "the node failed")
    if len(error) > ERROR_MAX:
        error = error[:ERROR_MAX - len(CUT)] + CUT
    post_id = new_post_id("f")
    await engine.outbox.add("failure", HEALTH, {
        "kind": "failure", "id": post_id, "at": engine.outbox.clock(), "run_id": failure["run_id"],
        "node": failure["node"], "error": error,
        "package": {"slug": engine.manifest.get("slug"), "version": engine.manifest.get("package_version")},
    }, post_id)


def missing_setup(engine: Engine) -> list[str]:
    """One line per thing the home lacks for this package to serve."""
    m, place, package = engine.manifest, engine.home, engine.package
    have = place.secrets.names()
    lines = [f"secret {name}: set it in {place.secrets.path}" for name in m.get("secrets", []) if name not in have]
    keyless = [p for p in m.get("providers", []) if engine.keys.state(p) == "none"]
    agents = m.get("agents") or {}
    has_agents = bool(agents.get("steps") or agents.get("boxes"))
    agent_line = None
    if has_agents and package.agents is not None:
        provider = package.agents.provider
        if provider not in engine.manager.catalog.providers:
            agent_line = (f"agents provider {provider}: not in the package's config/models.yaml, pick one that is"
                          f" in {place.settings_path}")
        elif engine.keys.state(provider) == "none" and provider not in keyless:
            keyless.append(provider)
    lines += [f"the key of service {sid}" for sid, one in package.local_services.items()
              if one.key and local_key_name(sid) not in have]
    lines += [f"provider key {p}: write it to {place.provider_keys / p}" for p in keyless]
    for name in m.get("destinations", []):
        entry = place.destinations.get(name)
        if not (isinstance(entry, dict) and entry.get("url") and entry.get("secret")):
            lines.append(f"destination {name}: add its url and secret to {place.destinations.path}")
    if (hook := m.get("webhook")) and not place.hook_secrets.get(hook):
        lines.append(f"hook secret {hook}: add the webhook's signing secret to {place.hook_secrets.path}")
    if has_agents and package.agents is None:
        lines.append(f"agents: set agents {{provider, model}} in {place.settings_path}")
    if agent_line is not None:
        lines.append(agent_line)
    if package.teamai is None:
        lines.append(f"teamai: set teamai {{url, instance}} in {place.settings_path}")
    if TEAMAI_HEALTH not in have:
        lines.append(f"secret {TEAMAI_HEALTH}: set the health secret TeamAI showed in {place.secrets.path}")
    return lines
