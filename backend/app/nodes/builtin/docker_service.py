"""The Docker node: runs a container under the operator user's rootless Podman as a long-lived service.

Each container port is published on a free port of this machine's loopback (127.0.0.1 only). Once the
first port accepts connections the node hands the container to the ServiceManager, which keeps the run
serving, opens the approved `expose` ports through its proxy, and turns `TEAMAI-EVENT <json>` lines of its
logs into `events` downstream. Any failure before that removes the container: nothing is left running.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from collections.abc import AsyncIterator
from typing import Annotated, Literal

from pydantic import BaseModel, Field

from app.nodes.base import NodeError, NodeType, Port, exposed_text
from app.nodes.builtin.service_common import POLL_S, TAIL_CHARS, Output, accepts, exposed_port_problems
from app.operator.agents.server_proc import free_port
from app.serving import podman
from app.nodes.subprocess_runner import cap_text
from app.serving.volumes import VolumeError, create_volume, labelled_volumes, volume_bytes, volume_exists
from app.store.volumes import VolumeRecordError
from app.serving.podman import CONTAINERS_USER, SETUP_HINT, ContainerSpec, env_secrets, podman_argv, podman_problem, run_args
from app.serving.proxy import Exposure

log = logging.getLogger(__name__)

IMAGE_RE = re.compile(r"[A-Za-z0-9][^\s@]*@sha256:[0-9a-f]{64}")
NAME_MAX = 63
CHECK_TIMEOUT_S = 30
PULL_TIMEOUT_S = 900
RUN_TIMEOUT_S = 120
RM_TIMEOUT_S = 60
SIZE_CHECK_S = 60  # how often a volume's size is measured while the container runs (and once at its start)
NOTICE_TIMEOUT_S = 30  # a Telegram send gets this long, so a hung one cannot stall later ticks
SIZE_TIMEOUT_S = 30  # one measurement gets this long
END_S = 5  # how long logs and wait get to end by themselves once the container is gone

_UNCHECKED = object()
_podman_status: object = _UNCHECKED  # None (set up), why not (str), or _UNCHECKED


async def podman_status(*, fresh: bool = False) -> str | None:
    """Why the operator's rootless Podman cannot run containers, or None; checked once per process unless
    `fresh`. Without the wrapper it never shells out."""
    global _podman_status
    if fresh or _podman_status is _UNCHECKED:
        if podman._MAC:
            why = podman.NOT_ON_A_MAC
        elif not os.path.exists(podman.WRAPPER):
            why = f"rootless Podman is not set up for {CONTAINERS_USER}; {SETUP_HINT}"
        else:
            try:
                why = await podman_problem()
            except Exception as e:  # noqa: BLE001 - a check that broke is a problem, not a crash
                why = f"rootless Podman could not be checked ({type(e).__name__}: {e}); {SETUP_HINT}"
        _podman_status = why
    return _podman_status  # type: ignore[return-value]


def cached_podman_problem() -> str | None:
    """The last check's result; None when it has not run yet (run() checks then)."""
    return None if _podman_status is _UNCHECKED else _podman_status  # type: ignore[return-value]


def container_name(install_id: str, run_id: str, node_id: str, iteration: int = 0) -> str:
    """`teamai-<install>-<run>-<node>` in Podman's name charset, cut to 63 characters. A later iteration of
    the same node gets its own name (its predecessor is still being stopped). A name that had to be cut ends
    in a short hash of the whole, so two long node ids never share one."""
    full = f"teamai-{install_id}-{run_id}-{node_id}" + (f"-{iteration}" if iteration > 1 else "")  # from 1
    name = re.sub(r"[^a-zA-Z0-9_.-]", "-", full)
    if len(name) <= NAME_MAX:
        return name
    digest = hashlib.sha256(full.encode()).hexdigest()[:8]
    return f"{name[:NAME_MAX - 9]}-{digest}"


def _tail(text: str) -> str:
    text = text.strip()[-TAIL_CHARS:]
    return f":\n{text}" if text else ""


async def _end(proc: asyncio.subprocess.Process, grace: float = END_S) -> None:
    """Let a podman call end; past the grace, SIGTERM (sudo passes it on), then SIGKILL."""
    if proc.returncode is not None:
        return
    with contextlib.suppress(asyncio.TimeoutError):
        await asyncio.wait_for(proc.wait(), grace)
        return
    with contextlib.suppress(ProcessLookupError):
        proc.terminate()
    try:
        await asyncio.wait_for(proc.wait(), 5)
    except asyncio.TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        await proc.wait()


async def _podman(args: list[str], timeout: float | None, stdin: bytes | None = None) -> tuple[int, str, str]:
    """Run one podman call to its end: (exit code, stdout, stderr). Cancelled or timed out, the call is
    ended before this returns."""
    proc = await asyncio.create_subprocess_exec(
        *podman_argv(args), stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout)
    except BaseException:
        await asyncio.shield(_end(proc, grace=0))
        raise
    return proc.returncode, out.decode(errors="replace"), err.decode(errors="replace")


class Expose(BaseModel):
    port: int  # the outside port
    reach: Literal["machine", "home"]
    container_port: int  # one of the container's ports


ContainerPort = Annotated[int, Field(ge=1, le=65535)]


class VolumeMount(BaseModel):
    port: str  # an input port of type storage: the managed Storage wired into it holds the data
    path: str  # absolute, inside the container


class DockerConfig(BaseModel):
    image: str = ""  # with its digest: name@sha256:<64 hex>
    command: list[str] = []
    env: dict[str, str] = {}
    ports: list[ContainerPort] = []  # where it listens inside the container; the first is `address`
    expose: list[Expose] = []
    network: bool = False
    memory_mb: int = Field(1024, ge=1)
    cpus: float = Field(1.0, gt=0)
    start_timeout_s: int = Field(120, ge=1)
    volumes: list[VolumeMount] = []


def _holds_files(ctx, storage_id: str) -> bool:
    """The Storage node's managed folder exists and has any entry."""
    folder = ctx.managed_folder(storage_id)
    if folder is None:
        return False
    try:
        with folder.open() as open_folder:
            return bool(open_folder.names())
    except (FileNotFoundError, NotADirectoryError):
        return False


def _volume_problems(volumes: list[VolumeMount]) -> list[str]:
    problems, ports, paths = [], set(), set()
    for v in volumes:
        if v.port in ports:
            problems.append(f"volume {v.port} is listed twice")
        ports.add(v.port)
        if not v.path.startswith("/"):
            problems.append(f"volume {v.port}: the path must be absolute inside the container")
        elif ":" in v.path or "," in v.path:
            problems.append(f"volume {v.port}: the path cannot hold ':' or ','")
        if v.path in paths:
            problems.append(f"two volumes share the path {v.path}")
        paths.add(v.path)
    return problems


async def _volume(record, slug: str, storage_id: str, install_id: str) -> str:
    """The named volume holding this Storage's data: made now when the record has none, else checked."""
    try:
        name = record.get(slug, storage_id)
        if name is not None:
            if not await volume_exists(name):
                raise _missing(storage_id, name)
            return name
        # No entry: a volume labelled for this Storage that the record names nowhere means the record was
        # lost (a data dir restored or moved); a new empty one would orphan that data. A renamed workflow's
        # volume keeps its old slug label, but the record still names it.
        known = record.names()
        if found := [n for n in await labelled_volumes({"teamai.slug": slug, "teamai.storage": storage_id})
                     if n not in known]:
            raise NodeError(f"a volume made for Storage {storage_id} exists ({', '.join(found)}) but TeamAI's "
                            "record does not name it; it is not replaced with an empty one")
        try:
            name = record.make(slug, storage_id, install_id)
        except ValueError as e:  # made meanwhile, by another run of this workflow
            raise NodeError(f"the volume of Storage {storage_id} could not be recorded: {e}") from None
        try:
            await create_volume(name, {"teamai.install": install_id, "teamai.slug": slug,
                                       "teamai.storage": storage_id})
        except BaseException:
            # The name never existed: keeping it would fail every later run as "missing".
            try:
                record.forget(slug, storage_id)
            except Exception:  # noqa: BLE001 - the create's error is the one to report
                log.exception("forgetting volume %s of %s/%s failed", name, slug, storage_id)
            raise
        return name
    except (VolumeError, VolumeRecordError) as e:
        raise NodeError(str(e)) from None


def _missing(storage_id: str, name: str) -> NodeError:
    return NodeError(f"the data of Storage {storage_id} (volume {name}) is missing; it is not made again empty")


async def _check_volumes(owners: dict[str, str]) -> None:
    """Right before `podman run`: every mounted volume is still there (run would make a missing one again,
    empty) and no container holds it, running or exited (one whose remove failed, of this run or any
    other). A list that cannot be read refuses too: never assumed free."""
    try:
        for name, storage_id in owners.items():
            if not await volume_exists(name):
                raise _missing(storage_id, name)
    except VolumeError as e:
        raise NodeError(str(e)) from None
    for name, storage_id in owners.items():
        try:
            code, out, err = await _podman(["ps", "-a", "--filter", f"volume={name}", "--format", "{{.Names}}"],
                                           CHECK_TIMEOUT_S)
        except (asyncio.TimeoutError, OSError) as e:
            raise NodeError(f"could not list the containers using volume {name} ({type(e).__name__})") from None
        if code != 0:
            raise NodeError(f"could not list the containers using volume {name} (exit {code}){_tail(err)}")
        if users := [line.strip() for line in out.splitlines() if line.strip()]:
            raise NodeError(f"Storage {storage_id} (volume {name}) is still used by container "
                            f"{', '.join(users)}; not starting a second one on the same data")


@dataclass
class _Watched:
    volume: str
    title: str
    cap_bytes: int
    storage_id: str = ""


class SizeWatch:
    """Measures each mounted volume once, then every SIZE_CHECK_S, and says when one crosses its Storage's
    cap: a warning on the box and one Telegram message per crossing. It never stops the container. One
    watch serves a node's containers in turn, so a restart while over the cap does not warn again."""

    def __init__(self, ctx, services, watched: list[_Watched]):
        self.ctx = ctx
        self.services = services
        self.watched = watched
        self.over: set[str] = set()  # volumes now over their cap

    async def run(self) -> None:
        while True:
            for w in self.watched:
                try:
                    await self.check(w)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001 - a watch that cannot measure changes nothing
                    log.warning("measuring the size of volume %s failed this time (%s: %s)",
                                w.volume, type(e).__name__, e)
            await asyncio.sleep(SIZE_CHECK_S)

    async def check(self, w: _Watched) -> None:
        size = await asyncio.wait_for(volume_bytes(w.volume), SIZE_TIMEOUT_S)
        now = self.ctx.storage_now(w.storage_id) if hasattr(self.ctx, "storage_now") else None
        if now is not None:  # the owner may have changed the cap or the title while the service runs
            w.title, w.cap_bytes = now[0], int(now[1] * 1024 ** 3)
        if size > w.cap_bytes and w.volume not in self.over:
            self.over.add(w.volume)
            self.ctx.log(f"Storage {w.title}: {cap_text(size)} used, over its {cap_text(w.cap_bytes)} cap",
                         "warning")
            try:
                await asyncio.wait_for(self.services.send_notice(
                    f"{self.ctx.slug}: Storage {w.title} is over its cap ({cap_text(size)} of {cap_text(w.cap_bytes)})",
                    self.ctx.slug), NOTICE_TIMEOUT_S)
            except asyncio.TimeoutError:
                log.warning("the notice that Storage %s is over its cap timed out", w.title)
        elif size <= w.cap_bytes and w.volume in self.over:
            self.over.discard(w.volume)
            self.ctx.log(f"Storage {w.title} is under its cap again")


class PodmanContainer:
    """A container as a Service: its log lines, its exit (`podman wait`), and a stop that removes it."""

    def __init__(self, name: str, addresses: dict[str, str]):
        self.name = name
        self.addresses = addresses
        self.failure: str | None = None  # read by the manager; nothing here ends a container by itself
        self.output: Output | None = None
        self._creating: asyncio.Task | None = None
        self._waiter: asyncio.Task | None = None
        self._logs: asyncio.subprocess.Process | None = None
        self._stopping: asyncio.Task | None = None
        self._size_watch: asyncio.Task | None = None

    def watch_sizes(self, watch: SizeWatch) -> None:
        """Run the size watch for as long as this container does: stop() ends it."""
        self._size_watch = asyncio.create_task(watch.run())

    async def _create(self, args: list[str], secrets: list[tuple[str, str]]) -> tuple[int, str, str]:
        """`podman run` with its secrets there only while it starts. Each is removed first too: one with that name
        was left by a start that broke off."""
        names = [name for name, _ in secrets]
        try:
            for name, value in secrets:
                await _podman(["secret", "rm", name], RM_TIMEOUT_S)  # refused when there is none
                code, out, err = await _podman(["secret", "create", name, "-"], RM_TIMEOUT_S, value.encode())
                if code != 0:
                    raise NodeError(f"podman could not take a value of env (exit {code}){_tail(err)}")
            return await _podman(args, RUN_TIMEOUT_S)
        finally:
            for name in names:
                try:
                    await _podman(["secret", "rm", name], RM_TIMEOUT_S)
                except Exception:  # noqa: BLE001 - the next start of TeamAI removes it
                    log.exception("removing the podman secret %s failed", name)

    async def create(self, args: list[str], secrets: list[tuple[str, str]] = ()) -> None:
        """`podman run -d`, then follow its logs and its exit. Cancelled, the run still goes to its end
        (stop() waits for it), so the container it makes is never missed by the remove."""
        self._creating = asyncio.create_task(self._create(args, list(secrets)))
        try:
            code, _, err = await asyncio.shield(self._creating)
        except asyncio.TimeoutError:
            raise NodeError(f"podman run did not finish within {RUN_TIMEOUT_S} s") from None
        except OSError as e:
            raise NodeError(f"podman could not be started: {e}") from None
        if code != 0:
            raise NodeError(f"podman run failed (exit {code}){_tail(err)}")
        self._waiter = asyncio.create_task(self._wait())
        self._logs = await asyncio.create_subprocess_exec(
            *podman_argv(["logs", "-f", self.name]), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        self.output = Output(self._logs.stdout, self._logs.stderr)

    async def _wait(self) -> int:
        code, out, err = await _podman(["wait", self.name], None)
        try:
            return int(out.split()[-1])
        except (IndexError, ValueError):
            raise RuntimeError(f"podman wait failed (exit {code}){_tail(err)}") from None

    def exited(self) -> bool:
        return self._waiter is not None and self._waiter.done()

    def tail_text(self) -> str:
        return self.output.tail_text() if self.output is not None else ""

    async def lines(self) -> AsyncIterator[str]:
        """The container's log lines. `podman logs -f` ending while the container still runs is a broken
        stream (nobody would read its output again): it raises, so the manager fails the node. Ending
        with the container, it just ends (the exit watch reports the exit)."""
        async for line in self.output.lines():
            yield line
        if self._waiter is not None:
            await asyncio.wait({self._waiter}, timeout=END_S)
        if not self.exited():
            raise RuntimeError("the container's logs ended while it still runs")

    async def wait_exit(self) -> int:
        return await asyncio.shield(self._waiter)

    async def confirm_removed(self) -> None:
        """NodeError unless Podman no longer has this container (after stop(), whose remove may fail)."""
        try:
            code, _, err = await _podman(["container", "exists", self.name], CHECK_TIMEOUT_S)
        except (asyncio.TimeoutError, OSError) as e:
            raise NodeError(f"could not check that the previous container {self.name} is gone "
                            f"({type(e).__name__})") from None
        if code == 0:
            raise NodeError(f"the previous container {self.name} is still there; "
                            "not starting a second one on the same data")
        if code != 1:
            raise NodeError(f"could not check that the previous container {self.name} is gone "
                            f"(exit {code}){_tail(err)}")

    async def stop(self) -> None:
        if self._stopping is None:
            self._stopping = asyncio.create_task(self._stop())
        await asyncio.shield(self._stopping)

    async def _stop(self) -> None:
        if self._size_watch is not None:
            self._size_watch.cancel()
            await asyncio.gather(self._size_watch, return_exceptions=True)
        if self._creating is not None and not self._creating.done():
            await asyncio.wait({self._creating}, timeout=RUN_TIMEOUT_S + 10)
        try:
            code, _, err = await _podman(["rm", "-f", self.name], RM_TIMEOUT_S)
            if code != 0:
                log.error("removing container %s failed (exit %s): %s", self.name, code, err.strip()[-500:])
        except Exception:  # noqa: BLE001 - what follows must still end
            log.exception("removing container %s failed", self.name)
        if self._logs is not None:
            await _end(self._logs)
        if self.output is not None:
            await self.output.drain(END_S)
        if self._waiter is not None:
            await asyncio.wait({self._waiter}, timeout=END_S)
            if not self._waiter.done():
                self._waiter.cancel()
            await asyncio.gather(self._waiter, return_exceptions=True)


class DockerService(NodeType):
    family = "code"
    name = "docker_service"
    title = "Docker"
    description = ("Serves a container image (pinned by digest) under rootless Podman for as long as the run "
                   "lives. The container must listen on 0.0.0.0:<port> for each of its `ports`; each is "
                   "published on this machine's loopback only. `address` is the first port's, `addresses` "
                   "maps every port to its address, and `expose` opens a port further, as far as approved. "
                   "A log line `TEAMAI-EVENT <json>` sends that value out of `events`.")
    Config = DockerConfig
    ui = {"color": "#2496ed"}

    def ports(self, config):
        inputs = [Port(v.port, "storage") for v in config.volumes] if config is not None else []
        return (inputs, [Port("address", "text"), Port("addresses", "json"), Port("events", "any")])

    def network(self, config):
        # Network on is Podman's default rootless network: the home network is reachable too.
        return (config.network, config.network)

    def effect(self, config):
        return "write"

    def approval_summary(self, config):
        parts = [f"Image: {config.image}", exposed_text([(e.port, e.reach) for e in config.expose])]
        if not config.network:
            parts.append("network: off")
        parts += [f"Volume {v.port} at {v.path}" for v in config.volumes]
        return ". ".join(p for p in parts if p)

    def code_texts(self, config):
        return [json.dumps(config.model_dump(mode="json"), sort_keys=True)]

    def problems(self, config):
        problems = []
        if config.image and not IMAGE_RE.fullmatch(config.image):
            problems.append("image must name its digest: <name>@sha256:<64 lowercase hex>")
        for key in config.env:
            if not key or "=" in key or "," in key:
                problems.append(f"env key {key!r} must be non-empty and without '=' or ','")
        if len(set(config.ports)) != len(config.ports):
            problems.append("a container port is listed twice")
        if config.ports and not config.network:
            problems.append("a container with ports needs network on in this version")
        for e in config.expose:
            if e.container_port not in config.ports:
                problems.append(f"expose {e.port}: container port {e.container_port} is not one of its ports")
        problems += exposed_port_problems(e.port for e in config.expose)
        problems += _volume_problems(config.volumes)
        return problems

    def missing(self, config):
        # Podman not set up yet must not stop the workflow saving: the owner sets it up, then runs.
        need = [] if config.image else ["set the image, with its digest: <name>@sha256:<64 lowercase hex>"]
        if why := cached_podman_problem():
            need.append(why)
        return need

    async def run(self, ctx, inputs, config):
        if _podman_status is not None:  # not checked yet, or not set up last time: check now
            await podman_status(fresh=True)
        if problems := self.missing(config) + self.problems(config):
            raise NodeError("; ".join(problems))
        services = ctx.services
        if services is None:
            raise NodeError("TeamAI cannot serve containers here (no service manager)")
        mounts, owners, watched = await self._volumes(ctx, config)
        watch = SizeWatch(ctx, services, watched) if watched else None
        await self._ensure_image(config.image)
        if mounts:  # two containers never write one volume: the node's previous one goes first
            await services.stop_previous(ctx.run_id, ctx.node_id)
        host_ports = {p: free_port() for p in config.ports}
        by_port = {str(p): f"http://127.0.0.1:{h}" for p, h in host_ports.items()}
        first = by_port[str(config.ports[0])] if config.ports else ""
        name = container_name(services.install_id, ctx.run_id, ctx.node_id, getattr(ctx, "iteration", 0))
        spec = ContainerSpec(image=config.image, command=list(config.command), env=dict(config.env),
                             ports=list(config.ports), network=config.network, memory_mb=config.memory_mb,
                             cpus=config.cpus, volumes=mounts)
        args = run_args(spec, name=name, install_id=services.install_id, run_id=ctx.run_id, host_ports=host_ports)
        secrets = list(env_secrets(spec, name).values())

        async def launch() -> PodmanContainer:
            """The container created and listening on its host ports; a restart creates it again the same
            way, under the same name (the old one is removed first)."""
            await _check_volumes(owners)  # nothing is created before this: no container to remove
            container = PodmanContainer(name, {"address": first, **by_port})
            try:
                await container.create(args, secrets)
                await self._wait_listening(container, host_ports, config)
                if watch is not None:
                    container.watch_sizes(watch)
            except BaseException:
                await asyncio.shield(container.stop())
                raise
            return container

        container = await launch()
        try:
            exposed = [Exposure(port=e.port, reach=e.reach, target=host_ports[e.container_port])
                       for e in config.expose]
            addresses = await services.start(ctx, container, exposed=exposed, relaunch=launch)
        except BaseException:
            await asyncio.shield(container.stop())
            raise
        # No `events` here: a value on it (even None) would launch every node wired to it.
        return {"address": addresses.get("address", ""),
                "addresses": {k: v for k, v in addresses.items() if k != "address"}}

    async def _volumes(self, ctx, config: DockerConfig) -> tuple[list[tuple[str, str, bool]], dict[str, str], list[_Watched]]:
        """(volume, container path, writable) per `volumes` entry, from the managed Storage wired into
        its port, after the approval and wiring checks code gets, and each volume's Storage node id. A
        Storage's first mount makes its volume; a recorded volume that is gone fails the node and is
        never made again empty."""
        if not config.volumes:
            return [], {}, []
        wires = {w.port: w for w in ctx.storage_wires(self, config)}  # NodeError while it waits
        record = ctx.volumes
        if record is None:
            raise NodeError("TeamAI cannot keep container volumes here (no volume record)")
        for v in config.volumes:  # every wire checked before any volume is made
            w = wires.get(v.port)
            if w is None:  # the node left the live workflow: nothing is wired
                raise NodeError(f"storage {v.port}: not mounted")
            if w.kind != "managed":
                raise NodeError(f"storage {w.port}: a Docker service can mount only managed Storage")
            if record.get(ctx.slug, w.storage_id) is None and _holds_files(ctx, w.storage_id):
                raise NodeError(f"Storage {w.storage_id} holds files; delete them first to mount it in a container")
        mounts, owners, watched = [], {}, []
        for v in config.volumes:
            w = wires[v.port]
            name = await _volume(record, ctx.slug, w.storage_id, ctx.services.install_id)
            mounts.append((name, v.path, w.access == "read-write"))
            owners[name] = w.storage_id
            title = ctx.node_title(w.storage_id) if hasattr(ctx, "node_title") else w.storage_id
            watched.append(_Watched(name, title, int(w.cap_gb * 1024 ** 3), w.storage_id))
        return mounts, owners, watched

    async def _ensure_image(self, image: str) -> None:
        """Pull the image when it is missing: the harness's own network use, not the container's."""
        try:
            code, _, err = await _podman(["image", "exists", image], CHECK_TIMEOUT_S)
            if code == 1:
                code, _, err = await _podman(["pull", image], PULL_TIMEOUT_S)
                if code != 0:
                    raise NodeError(f"pulling {image} failed (exit {code}){_tail(err)}")
            elif code != 0:
                raise NodeError(f"podman could not check for {image} (exit {code}){_tail(err)}")
        except asyncio.TimeoutError:
            raise NodeError(f"podman did not finish with {image} in time") from None
        except OSError as e:
            raise NodeError(f"podman could not be started: {e}") from None

    async def _wait_listening(self, container: PodmanContainer, host_ports: dict[int, int],
                              config: DockerConfig) -> None:
        deadline = time.monotonic() + config.start_timeout_s
        while True:
            if container.exited():
                await container.output.drain(2)  # the last of its logs
                try:
                    code = container._waiter.result()
                except Exception as e:  # noqa: BLE001
                    code = f"unknown ({e})"
                raise NodeError(f"the container exited with code {code} before it listened"
                                + _tail(container.tail_text()))
            if not config.ports:
                return  # nothing to listen on: running is ready
            port = config.ports[0]
            if await accepts(host_ports[port]):
                return
            if time.monotonic() >= deadline:
                tail = container.tail_text()
                raise NodeError(f"the container did not listen on port {port} within {config.start_timeout_s} s "
                                f"(it must listen on 0.0.0.0:{port} inside the container)"
                                + (f"; its output:\n{tail}" if tail else ""))
            await asyncio.sleep(POLL_S)
