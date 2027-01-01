import asyncio
import logging
import os
import re
import time
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import agent, agent_profiles, agent_steps, boxes, build, canvas_gestures, codespaces, deployer, destinations, devices, github, handed, hooks, library, limits, login, models, nodes, operator, package_health, packages, proposals, push, runs, secrets, settings_models, settings_services, shell, shell_lock, storage, superop, telegram, tests, tickets, transcript, tv, voice, waits, webhooks, workflows, ws
from app.api.canvas_gestures import GestureBroker
from app.api.identity import DeviceCutoff, OldCookie, principal
from app.browser_sessions import BrowserSessions
from app.deployer.folders import ServerFolders
from app.deployer.ops import Deployer
from app.deployer.proposals import kinds as deploy_kinds
from app.deployer.listener import ServerListener
from app.deployer.settings import DeployerSettings, DeploySecrets
from app.deployer.remote.teamai_deploy import HELPER_VERSION
from app.deployer.transport import DeployKey
from app.config import Settings, get_settings
from app.devices import DeviceStore, PairCodes
from app.engine.codegate import CodeGate
from app.engine.limits import RunLimits
from app.engine.runner import RunManager, RunNotLive
from app.build.routine import RoutineService
from app.codespaces import lifecycle as codespace_lifecycle
from app.codespaces.old_token import drop_old_token
from app.codespaces.service import CodespaceService
from app.github.service import GitHubService, _run_git
from app.github.watch import Watcher, live_check, startup_head
from app.library.envs import LibraryEnvs
from app.library.node import library_node_type
from app.agents.profiles import ProfileStore
from app.agents.definitions import make_step_scratch, remove_run_scratch, step_title
from app.agents.wakes import BoxWakes
from app.engine.boxes import agent_steps as step_nodes  # app.api.agent_steps is the routes
from app.api.workflows import sync_box_files
from app.library.proposals import ProposalService
from app.library.registry_index import RegistryIndex
from app.library.store import LibraryStore
from app.library.tester import Tester
from app.nodes.builtin import register_builtin
from app.nodes.builtin import docker_service
from app.nodes.builtin.codespace import CodespaceNode
from app.nodes.builtin.image_edit import ImageEdit
from app.nodes.builtin.video_render import VideoRender
from app.nodes.registry import Registry
from app.nolinks import PathChanged
from app.operator.escalation import LONGEST_S, EscalationService
from app.operator.handed import HandedFiles
from app.operator.launcher import Launcher
from app.providers.keys import KeySource
from app.operator.proxy.grants import Grants
from app.operator.proxy.server import ProxyServer
from app.operator.service import OperatorService
from app.operator.routing import Router
from app.operator.replies import ReplyService
from app.operator.telegram import NotPaired, TelegramError, TelegramService
from app.operator.wake import WakeService, shell_ended
from app.push.expo import ExpoPush
from app.push.notifier import PhoneNotifier, compose_hooks
from app.superop.incidents import Incidents
from app.superop.reviews import Reviews
from app.superop.service import SuperService
from app.packager.health import PackageHealth
from app.pods.manager import PodManager
from app.posting import DirectPoster
from app.serving.manager import ServiceManager
from app.providers.catalog_store import CatalogStore
from app.services.catalog import ServiceCatalog
from app.services.store import ServiceStore
from app import sandbox as sandbox_mod
from app.store.bus import Bus
from app.store.runs import RunStore
from app.store.tickets import TicketStore
from app.store.volumes import VolumeRecord
from app.store.secrets import SecretStore
from app.store.destinations import DestinationStore
from app.store.webhook_secrets import WebhookSecrets
from app.store.workflows import WorkflowStore
from app.shell.handoffs import HandoffService
from app.shell.lock import ShellLock
from app.tokens import TokenStore
from app.transcript.store import TranscriptStore
from app.tv.camera import TvCasts
from app.tv.cors import TvCors
from app.tv.tokens import TvTokens
from app.voice.service_client import ServiceTranscriber
from app.voice.transcriber import Transcriber

log = logging.getLogger(__name__)
# On the SPA's index.html (and in Vite dev): what the app's frames may load or navigate to.
SPA_CSP = "frame-src 'self' blob: data:"


NOT_FROM_TELEGRAM = ("This gives access to a new folder of the computer. Approve it in TeamAI, on the computer or with the "
                     "shell unlocked.")


class QuietGesturePolls(logging.Filter):
    """Drops uvicorn's access line for a desktop tab's gesture poll (every open canvas sends one a
    second) and for the Operator's casting check. Acks, disconnects and every other request are still logged."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            path = args[2].split("?", 1)[0]
            if "/canvas-gestures/" in path and path.endswith("/poll"):
                return False
            return not (args[1] == "GET" and path.endswith("/tv/casting"))
        return True


def _quiet_gesture_polls() -> None:
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, QuietGesturePolls) for f in access.filters):
        access.addFilter(QuietGesturePolls())


class HideTvTokens(logging.Filter):
    """Blanks the `tv=` query value in uvicorn's request and socket lines. A TV token rides in the query (a TV
    page cannot set a socket header), and anyone reading the log could otherwise watch that workflow until the
    token ends. The line itself is kept."""

    TOKEN = re.compile(r"([?&]tv=)[^&\s]*")

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and any(isinstance(a, str) and "tv=" in a for a in args):
            record.args = tuple(self.TOKEN.sub(r"\1…", a) if isinstance(a, str) else a for a in args)
        return True


def _hide_tv_tokens() -> None:
    for name in ("uvicorn.access", "uvicorn.error"):  # uvicorn logs socket handshakes on uvicorn.error
        logger = logging.getLogger(name)
        if not any(isinstance(f, HideTvTokens) for f in logger.filters):
            logger.addFilter(HideTvTokens())


async def _cancel(task: asyncio.Task | None) -> None:
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


SHELL_ON_WARNING = ("Shell handoffs are on: the Operator can hand you commands that run as you. "
                    "Remote devices need the shell password (scripts/shell-password.sh).")
SHELL_NO_PASSWORD_WARNING = ("No shell password is set: remote devices are refused shell handoffs "
                             "until you set one with scripts/shell-password.sh.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = app.state.settings
    if app.state.tokens.replace_old_owner_token():
        log.warning("the owner token was replaced, once: every browser has to sign in again")
    box = await sandbox_mod.start_sandbox(settings)  # through the module: tests patch it
    sandbox_mod.set_sandbox(box)
    app.state.sandbox = box
    if not box.available:
        log.warning("code sandbox unavailable: %s", box.reason)
    if settings.public_url and not settings.public_url.startswith(("http://", "https://")):
        log.warning("HARNESS_PUBLIC_URL %r has no https://: Connect phone will ask for the address. "
                    "Use e.g. https://<machine>.<tailnet>.ts.net:7443", settings.public_url)
    if settings.shell_handoff:
        log.warning(SHELL_ON_WARNING)
        if not app.state.shell_lock.has_password():
            log.warning(SHELL_NO_PASSWORD_WARNING)
    run_store = RunStore(settings.data_dir / "runs.sqlite", default_agent=settings.default_operator_agent)
    await run_store.open()
    try:
        app.state.webhook_taken = await run_store.signed_posts()
        await run_store.mark_interrupted()
        await run_store.deployments_interrupted()
        await run_store.deploy_servers_setup_old(HELPER_VERSION)  # states are stored: an upgrade re-judges them
        register_builtin(app.state.registry)
        for version in app.state.library.versions():
            try:
                app.state.registry.register_library(library_node_type(
                    version, app.state.library_envs, app.state.registry, app.state.secrets,
                    app.state.service_catalog, app.state.registry_index,
                ))
            except Exception:  # noqa: BLE001 - one bad version must not stop the app
                log.exception("library version %s skipped", version.type_key)
        app.state.keys = KeySource(app.state.catalog, settings.tokens_dir / "provider-keys", settings.env_file)
        app.state.run_store = run_store
        app.state.profiles = ProfileStore(run_store)
        app.state.proxy_grants = Grants()
        app.state.proxy_server = ProxyServer(app.state.proxy_grants, app.state.keys)
        await app.state.proxy_server.start(settings.operator_proxy_port)
        manager = RunManager(app.state.registry, run_store, app.state.catalog, app.state.keys, app.state.service_catalog)
        manager.settings = settings
        manager.volumes = app.state.volumes  # the Docker node's record of which volume is whose
        manager.poster = DirectPoster(app.state.destinations)
        manager.server_folders = ServerFolders(app.state)  # a Storage on a server folder runs on its snapshot
        wake = WakeService(run_store, Bus())
        manager.on_operator_woken = wake.on_operator_woken
        manager.on_operator_answered = wake.on_operator_answered
        manager.on_run_finished = wake.on_run_finished
        def workflow_name(slug: str) -> str:
            return next((r.get("name") or slug for r in app.state.workflow_store.list() if r["slug"] == slug), slug)

        expo = ExpoPush()
        notifier = PhoneNotifier(run_store, app.state.devices, workflow_name, expo)
        app.state.phone_notifier = notifier
        manager.on_waiting_input = compose_hooks(wake.on_waiting_input, notifier.on_waiting_input)
        gate = CodeGate()
        await gate.load(run_store)
        await gate.approve_builtin_defaults(app.state.registry)
        for wf in app.state.workflow_store.examples_all():  # tracked in the repo: the owner's, as a pull changed them
            await gate.approve_workflow(wf, app.state.registry, "example", seen_too=True)
        if await run_store.tg_state_get("code_gate_seeded") is None:
            # Code already on disk at the first start was the owner's: approve it once.
            for row in app.state.workflow_store.list():
                try:
                    wf = app.state.workflow_store.load(row["slug"])
                except (OSError, ValueError):
                    continue
                await gate.approve_workflow(wf, app.state.registry, "seed")
            await run_store.tg_state_set("code_gate_seeded", "1")
        saved = []
        for row in app.state.workflow_store.list():
            try:
                saved.append(app.state.workflow_store.load(row["slug"]))
            except (OSError, ValueError):
                continue
        if await run_store.tg_state_get("code_texts_marked") is None:
            await gate.forget_unmarked(
                saved, [v.spec.model_dump(mode="json") for v in app.state.library.versions()], app.state.registry)
            for wf in saved:  # what the workflows have now was given; later only the owner's saves and approvals count
                await gate.remember_folders(wf, app.state.registry)
            await run_store.tg_state_set("code_texts_marked", "1")
        for wf in saved:
            await gate.know_bodies(wf, app.state.registry)
        for wf in saved:  # what is left unapproved on disk is seen
            await gate.record_unapproved(wf, app.state.registry)
        app.state.code_gate = gate
        manager.code_gate = gate
        app.state.run_manager = manager
        app.state.wake = wake
        # Commands the Operator hands the owner run as the backend's OS user, in its home.
        # Never in TeamAI's own folders: the Operator writes in its work dir under the tokens dir.
        operator_root = settings.operator_dir or settings.tokens_dir / "operator"
        app.state.shell_handoffs = HandoffService(Launcher(), wake, app.state.workflow_bus, Path.home(),
                                                  on=lambda: bool(app.state.settings.shell_handoff),
                                                  forbidden=(operator_root, settings.tokens_dir))
        app.state.telegram = TelegramService(settings, run_store)
        app.state.transcripts = TranscriptStore(Bus())  # the Operators' conversations, by workflow slug
        app.state.super_transcript = TranscriptStore(Bus())  # apart, so no slug can be its key
        app.state.replies = ReplyService(app.state.workflow_bus, app.state.telegram,
                                         transcripts=app.state.transcripts)
        app.state.operator = OperatorService(settings, app.state.tokens, run_store, Launcher(),
                                             wake=wake, replies=app.state.replies,
                                             proxy=(app.state.proxy_grants, app.state.proxy_server),
                                             workflows=app.state.workflow_store, registry=app.state.registry,
                                             transcripts=app.state.transcripts)
        await app.state.operator.clear_leftovers()
        app.state.superop = SuperService(settings, app.state.tokens, run_store, Launcher(), app.state.operator,
                                         wake, app.state.workflow_store,
                                         transcripts=app.state.super_transcript)
        app.state.superop.clear_leftovers()

        async def super_command_ended(h: dict) -> None:
            await app.state.superop.notify("shell", shell_ended(h["id"], h["state"], h["exit"]))

        app.state.shell_handoffs.on_super_end = super_command_ended
        step_name = partial(app.state.operator.box_files.name, kind="step")
        box_wakes = BoxWakes(wake, load=app.state.workflow_store.load,
                             running=app.state.operator.box_files.running,
                             name=app.state.operator.box_files.name,
                             settle_in=app.state.operator.box_files.settle_in,
                             step_name=step_name, live=manager.is_live)
        app.state.box_wakes = box_wakes

        async def on_node_failed(live, event):
            await box_wakes.node_failed(live.slug, live.run_id, event.node_id, event.payload.get("error"))

        manager.on_node_failed = on_node_failed
        wake.step_agent = step_name  # a replayed step wake names its agent as now
        wake.run_live = manager.is_live  # and is not replayed once its run has ended

        async def on_agent_step_waiting(live, event):
            path = event.node_id
            profile = await app.state.profiles.get(event.payload.get("profile"))
            if profile is not None and "files" in profile.tools:
                try:
                    await asyncio.to_thread(make_step_scratch, app.state.operator.work_dir(live.slug),
                                            live.run_id, path)
                except Exception:  # noqa: BLE001 - the wake still goes: get_step makes the folder when it can
                    log.exception("run %s: scratch folder of step %s not made", live.run_id, path)
            node = step_nodes(live.packed, live.registry).get(path)
            await box_wakes.step(live.slug, live.run_id, path, step_title(node, path))

        manager.on_agent_step_waiting = on_agent_step_waiting
        (settings.tokens_dir / "voice").mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(settings.tokens_dir / "voice", 0o700)  # mkdir leaves an existing directory's mode alone
        app.state.transcriber = (ServiceTranscriber(settings) if settings.voice_service_url
                                 else Transcriber(settings))
        app.state.github = GitHubService(settings)
        app.state.routine = RoutineService(settings)
        drop_old_token(settings)
        app.state.codespaces = CodespaceService(settings, app.state.github)
        CodespaceNode.service = app.state.codespaces
        VideoRender.secrets = app.state.secrets
        ImageEdit.secrets = app.state.secrets
        ImageEdit.client_factory = lambda: httpx.AsyncClient(timeout=httpx.Timeout(180, connect=30))
        VideoRender.client_factory = lambda: httpx.AsyncClient(timeout=httpx.Timeout(60, connect=30))
        stranded = {r["id"]: r["status"] for r in app.state.tickets.list()}
        for id in await app.state.tickets.reset_stranded():
            if stranded.get(id) == "launching":
                log.warning("ticket %s was left launching by a crash; marked launch_unknown", id)
            else:
                log.warning("ticket %s was left %s by a crash; reopened", id, stranded.get(id))
        await run_store.esc_shorten(LONGEST_S, time.time())  # those an older version stored
        escalations = EscalationService(run_store, app.state.telegram, app.state.workflow_store, manager.record_event)
        app.state.escalations = escalations
        app.state.incidents = Incidents(run_store, app.state.superop, escalations)
        app.state.package_health = PackageHealth(run_store, wake, escalations.say, started_at=time.time())
        manager.escalations = escalations
        run_limits = RunLimits(run_store, manager, escalations)
        await run_limits.close_stale()
        app.state.run_limits = run_limits
        app.state.pods = PodManager(run_store, app.state.service_catalog, app.state.secrets, settings.data_dir)
        manager.pods = app.state.pods
        run_limits.pods = app.state.pods
        app.state.pods.manager = manager
        app.state.pods.escalations = escalations
        app.state.pods.limits = run_limits
        manager.on_cost = run_limits.on_cost
        app.state.services = ServiceManager(manager, app.state.pods.install_id)
        manager.service_manager = app.state.services
        app.state.services.on_line = box_wakes.line
        app.state.services.on_event = box_wakes.error_event
        app.state.services.on_connection = box_wakes.connection
        await app.state.services.sweep()  # before any run can start a container; never raises

        async def on_run_finished(live, event):
            box_wakes.drop_run(live.run_id)  # before its wakes close: a held step wake sent later stays open
            try:
                await wake.on_run_finished(live, event)
            finally:
                try:
                    await app.state.pods.on_run_finished(live, event)  # a pod never outlives its run
                finally:
                    try:
                        await app.state.services.on_run_finished(live, event)  # nor does a service
                    finally:
                        try:  # after the cleanup, so a retry it prompts finds no leftover pod or service
                            await app.state.incidents.on_run_finished(live, event)  # never raises
                        finally:
                            try:
                                await run_limits.run_finished(live)
                            finally:  # nor do its steps' scratch folders
                                await asyncio.to_thread(remove_run_scratch, app.state.operator.work_dir(live.slug),
                                                        live.run_id)

        manager.on_run_finished = on_run_finished

        proposal_service = ProposalService(
            run_store, gate, app.state.library, app.state.library_envs, app.state.registry, escalations, wake,
            app.state.workflow_store, app.state.secrets,
            library_lock=app.state.library_lock, services=app.state.service_catalog,
            service_store=app.state.service_store, registry_index=app.state.registry_index,
        )
        proposal_service.run_limits = run_limits
        proposal_service.runs = manager
        proposal_service.profiles = app.state.profiles
        proposal_service.extra_kinds.update(deploy_kinds(app.state))  # deploy, update, settings push, remove
        app.state.services.on_stopped = proposal_service.service_stopped
        app.state.proposals = proposal_service
        tester = Tester(run_store, manager, app.state.registry, app.state.library, app.state.library_envs,
                        app.state.secrets, app.state.service_catalog, escalations, wake,
                        workflows=app.state.workflow_store)
        app.state.tester = tester
        proposal_service.tester = tester
        reviews = Reviews(run_store, app.state.superop, escalations, proposal_service, manager, tester,
                          app.state.workflow_store, settings)
        app.state.reviews = reviews
        escalations.take = reviews.take
        app.state.superop.on_stopped = lambda: reviews.turn_off("the super-operator stopped")
        proposal_service.workflow_bus = app.state.workflow_bus
        proposal_service.on_saved = lambda slug, wf: sync_box_files(app.state, slug, wf)
        try:
            await tester.recover()  # after mark_interrupted, so these wakes are not closed with the runs
            await tester.prune()
        except Exception:  # noqa: BLE001 - old test records left over must not stop the app
            log.exception("recovering or pruning node tests failed")

        async def on_decision(kind: str, ref: int, approved: bool, page: int | None = None) -> bool | str:
            """A tap on a page's Approve/Reject; True when it decided, or why it may not. A repeated or stale tap
            does nothing, and nothing raises into the Telegram poller."""
            try:
                if kind == "write":
                    row = await run_store.write_approval_get(ref)
                    if row is None or row["status"] != "pending":
                        return False
                    try:
                        await manager.decide_write(row["run_id"], ref, approved, None, "telegram")
                        return True
                    except (RunNotLive, KeyError):
                        log.info("write approval %s: stale tap ignored", ref)
                elif kind == "proposal":
                    if approved and await proposal_service.new_folders(ref):
                        return NOT_FROM_TELEGRAM
                    if await proposal_service.start_decision(ref, approved, "telegram", page):
                        return True
                    log.info("proposal %s: stale tap ignored", ref)
                elif kind == "budget":
                    if await run_limits.answer(ref, approved, "telegram"):
                        return True
                    log.info("budget ping %s: stale tap ignored", ref)
                elif kind == "test":
                    if await tester.decide(ref, approved, "telegram"):
                        return True
                    log.info("test %s: stale tap ignored", ref)
                else:
                    log.info("%s %s: decision ignored, no handler", kind, ref)
            except Exception:  # noqa: BLE001
                log.exception("%s %s: decision failed", kind, ref)
            return False

        escalations.on_decision = on_decision
        app.state.telegram.on_callback = escalations.on_callback
        app.state.telegram.on_paired = escalations.on_paired
        app.state.telegram.on_message = Router(
            run_store, app.state.telegram, escalations, wake, app.state.workflow_store
        ).route

        async def on_guard_tripped(live, event):
            try:
                await wake.on_guard_tripped(live, event)
            finally:
                await escalations.on_guard_tripped(live, event)

        manager.on_guard_tripped = on_guard_tripped
        app.state.git = _run_git
        # The running code is this commit until the next restart, whatever `git pull` does meanwhile.
        app.state.startup_head = await startup_head(_run_git)

        # The Watcher and a refresh can both finish a poll at once; one check at a time keeps
        # the wake (sent before close_live) from going out twice for one ticket.
        live_lock = asyncio.Lock()

        async def check_live():
            async with live_lock:
                try:
                    await live_check(app.state.tickets, app.state.git, wake, run_store, app.state.startup_head)
                except Exception:  # noqa: BLE001 - a failed check must not stop the app
                    log.exception("live check failed")

        app.state.check_live = check_live

        async def ticket_notify(text: str, slug: str) -> None:
            try:
                await app.state.telegram.send(text, slug=slug)
            except (NotPaired, TelegramError):  # not paired, or Telegram is down: the poll still records the pull request
                log.info("ticket notice for %s not sent", slug)

        app.state.ticket_notify = ticket_notify

        async def service_notify(text: str, slug: str) -> None:
            try:
                await app.state.telegram.send(text, slug=slug)
            except (NotPaired, TelegramError):  # not paired, or Telegram is down: the box warning stands
                log.info("service notice for %s not sent", slug)

        app.state.services.notify = service_notify
        watcher = Watcher(app.state.tickets, app.state.github, on_changed=check_live, notify=ticket_notify, codespaces=app.state.codespaces)
        resend: asyncio.Task | None = None
        timer: asyncio.Task | None = None
        reaper: asyncio.Task | None = None
        pods_timer: asyncio.Task | None = None
        box_flush: asyncio.Task | None = None
        health_watch: asyncio.Task | None = None
        shell_expiry: asyncio.Task | None = None
        review_timer: asyncio.Task | None = None

        async def pods_lifecycle():
            # The sweep runs in the background: RunPod being slow or down must not hold up startup.
            try:
                await app.state.pods.sweep()
            except Exception:  # noqa: BLE001 - the loop below retries what the sweep could not do
                log.exception("pod sweep failed")
            await app.state.pods.run_loop()  # ticks the pods, then the run limits

        try:
            resend = asyncio.create_task(wake.run_resend_loop())
            shell_expiry = asyncio.create_task(app.state.shell_handoffs.run_expire_loop())
            box_flush = asyncio.create_task(box_wakes.run_flush_loop())
            try:
                await reviews.startup()  # before the pager's timer: nothing a restart left held stays held
            except Exception:  # noqa: BLE001 - the backend starts whatever this does
                log.exception("dogs out: startup release failed")
            timer = asyncio.create_task(escalations.run_loop())
            review_timer = asyncio.create_task(reviews.run_loop())
            health_watch = asyncio.create_task(app.state.package_health.run_loop())
            pods_timer = asyncio.create_task(pods_lifecycle())
            podman_check = asyncio.create_task(docker_service.podman_status())  # cached for problems()
            await app.state.telegram.start()
            await check_live()
            process_start = app.state.codespaces.now()
            await codespace_lifecycle.fail_interrupted_previews(app.state.tickets, app.state.codespaces)
            await codespace_lifecycle.sweep(app.state.codespaces, app.state.tickets)
            reaper = asyncio.create_task(
                codespace_lifecycle.run_loop(app.state.codespaces, app.state.tickets, since=process_start))
            watcher.start()
            await app.state.server_listener.restore(app.state.deployer_settings)  # a busy port only logs
            yield
            await app.state.server_listener.stop()  # no post from a server while the rest shuts down
            await app.state.superop.shutdown()
            await app.state.operator.shutdown()
            app.state.workflow_bus.publish_all({"type": "eof"})
            await app.state.run_manager.shutdown()
            await notifier.aclose()  # a send still in flight is dropped
            await expo.aclose()
            await tester.settle()  # each stopped test records its end before the store closes
        finally:
            # The pager first (its timer and in-flight first sends use the bot), then the bot.
            await _cancel(reaper)
            await _cancel(health_watch)  # before the pager and the bot it messages through
            await app.state.deployer.close()  # its operations end with a wake and a bot line
            await watcher.stop()
            await app.state.transcriber.aclose()
            await _cancel(review_timer)
            await _cancel(timer)
            await _cancel(pods_timer)
            await _cancel(podman_check)
            await app.state.services.close()
            await run_limits.close()
            await proposal_service.close()
            await tester.close()
            await reviews.close()  # its last bot line, before the bot stops
            await escalations.close()
            await app.state.telegram.stop()
            await _cancel(shell_expiry)
            await app.state.shell_handoffs.shutdown()  # every handed-over command ends with the backend
            await _cancel(resend)
            await _cancel(box_flush)
    finally:
        await box.close()  # a network check in the background
        await app.state.server_listener.stop()  # again on a failed start: idempotent
        proxy_server = getattr(app.state, "proxy_server", None)
        if proxy_server is not None:
            await proxy_server.stop()
        CodespaceNode.service = None
        VideoRender.secrets = None
        ImageEdit.secrets = None
        ImageEdit.client_factory = None
        VideoRender.client_factory = None
        await run_store.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    app = FastAPI(title="Harness Canvas", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    _quiet_gesture_polls()  # uvicorn configured its loggers before importing the app
    _hide_tv_tokens()
    app.state.settings = settings or get_settings()
    app.state.registry = Registry()
    settings = app.state.settings
    app.state.workflow_store = WorkflowStore(
        settings.user_workflows_dir or settings.data_dir / "workflows", examples=settings.workflows_dir
    )
    app.state.workflow_bus = Bus()
    app.state.catalog_store = CatalogStore(settings.models_yaml, settings.local_models_yaml)
    app.state.catalog = app.state.catalog_store.catalog
    app.state.service_catalog = ServiceCatalog(settings.services_yaml, settings.local_services_yaml)
    app.state.service_store = ServiceStore(settings.services_yaml, settings.local_services_yaml, app.state.service_catalog)
    app.state.tokens = TokenStore(app.state.settings.tokens_dir)
    app.state.tv_casts = TvCasts()  # the open TV feeds and each cast workflow's camera
    app.state.tv_tokens = TvTokens()  # a TV's read-only credential: only the TV routes look at it
    app.state.secrets = SecretStore(app.state.settings.tokens_dir / "secrets.json")
    app.state.webhook_secrets = WebhookSecrets(app.state.settings.tokens_dir / "webhook-secrets.json")
    app.state.package_secrets = WebhookSecrets(app.state.settings.tokens_dir / "package-secrets.json")
    app.state.package_instances_lock = asyncio.Lock()  # every instance change: the secrets file is unlocked
    app.state.deploy_key = DeployKey(app.state.settings.tokens_dir / "deploy")
    app.state.deployer_settings = DeployerSettings(app.state.settings.tokens_dir / "deployer.json")
    app.state.deploy_secrets = DeploySecrets(app.state.settings.tokens_dir / "deploy-hook-secrets.json")
    app.state.server_listener = ServerListener(app.state)  # off until the owner turns it on (deployer/listener.py)
    app.state.deploy_server_locks = {}  # one wizard step at a time per server (deployer/servers.py)
    app.state.deployer = Deployer(app.state)  # deploy operations; wake and escalations are read when one ends
    app.state.destinations = DestinationStore(app.state.settings.tokens_dir / "destinations.json")
    app.state.library = LibraryStore(settings.data_dir / "library")
    app.state.registry_index = RegistryIndex(settings.data_dir / "library" / "registry.json")
    app.state.library_envs = LibraryEnvs(settings.data_dir / "library-envs")
    app.state.library_lock = asyncio.Lock()
    app.state.packages_lock = asyncio.Lock()  # one build at a time: version numbers count up per slug
    app.state.webhook_reserved = {}  # (name, post id) being taken right now (api/hooks.py)
    app.state.webhook_taken = {}  # signed posts already taken, against replay (api/hooks.py)
    app.state.webhooks_lock = asyncio.Lock()  # every webhook change: the secrets file is an unlocked read-modify-write
    app.state.voice_busy = set()
    app.state.delivery_locks = {}  # workflow slug -> asyncio.Lock: one text send at a time (api/voice.py)
    app.state.canvas_gestures = GestureBroker()  # desktop tabs' presence and the phone's gesture commands
    app.state.tickets = TicketStore(app.state.settings.tickets_dir)
    app.state.volumes = VolumeRecord(settings.data_dir / "volumes.json")
    app.state.handed = HandedFiles(settings.data_dir / "handed")
    app.state.preview_tasks = {}
    app.state.devices = DeviceStore(settings.tokens_dir / "devices.json")
    app.state.pair_codes = PairCodes()
    app.state.browser_sessions = BrowserSessions(settings.tokens_dir)
    app.state.device_notices = set()  # the Telegram lines in flight, so none is collected early

    def device_waiting(row: dict) -> None:
        escalations = getattr(app.state, "escalations", None)
        if escalations is None:  # before startup: nobody to tell
            return
        text = f"A new device is waiting for approval in Settings → Devices: {row['user_agent'][:80]}"
        task = asyncio.get_running_loop().create_task(escalations.say("TeamAI", text))
        app.state.device_notices.add(task)
        task.add_done_callback(app.state.device_notices.discard)

    app.state.devices.on_waiting = device_waiting
    app.state.shell_lock = ShellLock(settings.tokens_dir)
    # Deny and Forget end that device's sign-in and shell unlock (looked up at call time: tests swap the lock's clocks)
    # and drop its desktop tabs' gesture leases at once.
    def device_forgotten(device: str) -> None:
        app.state.shell_lock.end(device)
        app.state.canvas_gestures.forget_device(device)
        app.state.browser_sessions.end_device(device)

    app.state.devices.on_forgotten = device_forgotten
    for module in (workflows, agent, agent_steps, agent_profiles, boxes, nodes, models, runs, operator, telegram, github, secrets, library, limits, proposals, tests, tickets, voice, canvas_gestures, build, codespaces, storage, settings_models, settings_services, webhooks, destinations, packages, deployer, handed, devices, shell, shell_lock, superop, tv, waits, push):
        app.include_router(module.router, prefix="/api", dependencies=[Depends(principal)])
    app.include_router(tv.tv_router, prefix="/api")  # no principal: a TV token is not one; tv_slug guards each route

    @app.exception_handler(PathChanged)  # a folder of a run that keeps changing: refused, whatever asked for it
    async def path_changed(_, exc: PathChanged) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    app.add_middleware(DeviceCutoff)  # Deny and Forget close an approved device's open sockets
    app.add_middleware(OldCookie)
    app.add_middleware(TvCors)  # only /api/tv/, only for the TV page origins in settings.tv_origins
    app.include_router(ws.router)
    app.include_router(operator.ws_router)
    app.include_router(transcript.ws_router)
    app.include_router(shell.ws_router)
    app.include_router(superop.agent_router)
    app.include_router(superop.ws_router)
    app.include_router(tv.ws_router)
    app.include_router(login.router)
    app.include_router(hooks.router)  # no token: the signature is a post's identity
    app.include_router(package_health.router)  # no token: the signature is a post's identity
    login.hide_url_tokens()

    @app.get("/api/sandbox", dependencies=[Depends(principal)])
    async def sandbox_status() -> dict:
        box = app.state.sandbox
        network = bool(box.available and box.network)
        if box.available and not network:
            box.look_again()
        # Why network nodes cannot run: the sandbox's own reason when it is down, else the network check's.
        why = None if network else (getattr(box, "network_reason", None) if box.available else box.reason)
        return {"available": box.available, "network": network, "reason": box.reason, "network_reason": why}

    @app.get("/healthz")
    def healthz() -> dict[str, bool]:
        return {"ok": True}

    dist = app.state.settings.frontend_dist.resolve()
    index = dist / "index.html"
    if index.is_file():
        if (dist / "assets").is_dir():
            app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            if path.split("/", 1)[0] in ("api", "ws"):
                raise HTTPException(status_code=404)
            candidate = (dist / path).resolve()
            if path and candidate.is_file() and candidate.is_relative_to(dist) and candidate != index:
                return FileResponse(candidate)
            # The app's frames (a Display page, a handed HTML file) are srcdoc: a page in one that
            # navigates its frame (meta refresh, location=) cannot load anything from the network.
            return FileResponse(index, headers={"Content-Security-Policy": SPA_CSP})

    return app


def __getattr__(name: str):
    """`app.main:app` for uvicorn, made when it is asked for: importing this module touches no folder of the owner."""
    if name != "app":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    globals()["app"] = made = create_app()
    return made
