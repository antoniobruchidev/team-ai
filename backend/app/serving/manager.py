"""ServiceManager: owns the long-running services nodes start, and ends them with their run.

A node starts a service (a sandboxed app or a Podman container) and hands it here with the ports it may
expose. The manager opens those ports through a ReachProxy each, holds the run open (status "serving"),
turns each `TEAMAI-EVENT <json>` stdout line into a service event downstream, and fails the node when
the service exits before anyone stopped it. A stop, from the owner, a timed stop or the run ending, closes the proxies,
stops the service, records `service_stopped` and releases the hold; the last release ends the run.
A restart (a box agent's) replaces the service with one from the node's `relaunch`, behind the same
proxies and under the same hold.
At startup `sweep()` removes containers an earlier backend of this install left behind.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import sys
import time
from datetime import datetime, timezone
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from app.serving.podman import WRAPPER, podman_argv
from app.serving.proxy import Exposure, ReachProxy, bind_hosts

if TYPE_CHECKING:
    from app.engine.runner import NodeContext, RunManager

log = logging.getLogger(__name__)

EVENT_PREFIX = "TEAMAI-EVENT "
SWEEP_TIMEOUT_S = 30.0
SHUTDOWN_REASON = "TeamAI shut down"
RUN_ENDED_REASON = "the run ended"
TIMED_STOP_REASON = "timed stop"


class Service(Protocol):
    addresses: dict[str, str]

    async def wait_exit(self) -> int:
        """The exit code, once the service has exited."""
        ...

    async def stop(self) -> None:
        """Stop the service; safe to call again."""
        ...

    def lines(self) -> AsyncIterator[str]:
        """The service's stdout lines."""
        ...


def _signal_name(number: int) -> str:
    try:
        return signal.Signals(number).name
    except ValueError:
        return str(number)


@dataclass
class _Entry:
    run_id: str
    node_id: str
    iteration: int
    service: Service
    proxies: list[ReachProxy]
    stopping: bool = False
    tasks: list[asyncio.Task] = field(default_factory=list)
    timer: asyncio.Task | None = None  # a timed stop, cancelled when the service stops another way
    stop_at: float | None = None  # when the timed stop fires (epoch seconds)
    relaunch: Callable[[], Awaitable[Service]] | None = None  # a new service like this one: restart() uses it
    restarting: asyncio.Task | None = None  # a restart under way; a stop waits for it
    slug: str = ""


async def machine_addresses() -> list[str]:
    """This machine's own addresses (from `ip -j addr`, on a Mac ifconfig), read now; [] when they cannot be read."""
    if sys.platform == "darwin":
        from app.sandbox import SandboxUnavailable, macnet

        try:
            return await macnet.host_addresses()
        except SandboxUnavailable as e:
            log.warning("%s", e)
            return []
    from app.sandbox.systemd import host_addresses

    ip = shutil.which("ip") or next((p for p in ("/usr/sbin/ip", "/sbin/ip") if os.path.exists(p)), None)
    if ip is None:
        log.warning("cannot read this machine's addresses: no ip command")
        return []
    try:
        proc = await asyncio.create_subprocess_exec(
            ip, "-j", "addr", stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 10)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise
        if proc.returncode != 0:
            raise ValueError(f"ip exited with {proc.returncode}")
        return host_addresses(out.decode(errors="replace"))
    except (OSError, ValueError, KeyError, TypeError, asyncio.TimeoutError) as e:
        log.warning("cannot read this machine's addresses: %s", e)
        return []


class ServiceManager:
    def __init__(self, manager: RunManager, install_id: str):
        self.manager = manager
        self.install_id = install_id
        self.addresses: Callable[[], Awaitable[list[str]]] = machine_addresses  # tests replace it
        self._services: dict[tuple[str, str], _Entry] = {}
        # told (run_id, node_id) once a service has stopped for good: by a stop, a crash or the run's end
        self.on_stopped: Callable[[str, str], Awaitable[None]] | None = None
        # Each told (slug, run_id, node_id, x), a failing one logged: x is a plain (non-event) output
        # line for on_line, an event's value for on_event, a connection's peer ("host:port") for
        # on_connection.
        self.on_line: Callable[[str, str, str, str], Awaitable[None]] | None = None
        self.on_event: Callable[[str, str, str, Any], Awaitable[None]] | None = None
        self.on_connection: Callable[[str, str, str, str], Awaitable[None]] | None = None
        # Told (text, slug) when a service has something the owner should hear outside the box (a Telegram message).
        self.notify: Callable[[str, str], Awaitable[None]] | None = None
        self._hook_tasks: set[asyncio.Task] = set()

    async def send_notice(self, text: str, slug: str) -> None:
        """Pass a notice to `notify`; it never raises (a failing one is logged)."""
        if self.notify is None:
            return
        try:
            await self.notify(text, slug)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a notice must not stop what sent it
            log.exception("a service notice for %s failed", slug)

    async def start(self, ctx: NodeContext, service: Service, *, exposed: list[Exposure],
                    relaunch: Callable[[], Awaitable[Service]] | None = None) -> dict[str, str]:
        """Own the service: open its ports, hold the run, watch its events and exit. On any failure
        nothing is left running (the service is stopped) and the error is raised. `relaunch` starts a
        new service with the same config and ports, ready to serve; without it the service cannot restart."""
        key = (ctx.run_id, ctx.node_id)
        proxies: list[ReachProxy] = []
        try:
            live = self.manager.live_run(ctx.run_id)
            if live is None:
                raise RuntimeError("the run is no longer live")
            old = self._services.pop(key, None)
            if old is not None:  # the node ran again: its old service goes, the hold stays
                await self._halt(old)
            addresses = await self.addresses() if any(e.reach == "home" for e in exposed) else []
            for exposure in exposed:
                proxy = ReachProxy(exposure, bind_hosts(exposure.reach, addresses), lambda: None,
                                   on_peer=self._peer_hook(live.slug, ctx.run_id, ctx.node_id))
                await proxy.start()
                proxies.append(proxy)
        except BaseException:
            for proxy in proxies:
                await _quietly(proxy.stop(), "stopping a proxy")
            await _quietly(service.stop(), "stopping a service that failed to start")
            raise
        entry = _Entry(ctx.run_id, ctx.node_id, ctx.iteration, service, proxies, relaunch=relaunch,
                       slug=live.slug)
        if not ctx.hold():  # refused: the run is stopping or ending
            await self._halt(entry)
            raise RuntimeError("the run is ending; the service was stopped")
        self._services[key] = entry
        self._watch(entry, live.scheduler)
        await ctx.event("service_started", _started(entry))
        return dict(service.addresses)

    async def restart(self, run_id: str, node_id: str) -> dict[str, str]:
        """Replace the running service with a new one from its `relaunch`, behind the same proxies and
        under the same hold: the run keeps serving. KeyError when the run has no such service;
        RuntimeError when it has no relaunch. A relaunch that fails fails the node, and its error is raised."""
        entry = self._services.get((run_id, node_id))
        live = self.manager.live_run(run_id)
        if entry is None or (entry.stopping and entry.restarting is None) or live is None:
            raise KeyError(node_id)
        if entry.relaunch is None:
            raise RuntimeError("this service cannot restart")
        if entry.restarting is None:
            entry.restarting = asyncio.create_task(self._restart(entry, live))
        return await asyncio.shield(entry.restarting)

    async def stop(self, run_id: str, node_id: str, reason: str) -> None:
        """Stop one service, record why, and release its hold. Unknown or already stopped: no-op."""
        restarting = getattr(self._services.get((run_id, node_id)), "restarting", None)
        if restarting is not None:  # the new service is stopped, not the old one mid-swap
            await asyncio.wait({restarting})
        entry = self._services.pop((run_id, node_id), None)
        if entry is None or entry.stopping:
            return
        await self._halt(entry)
        live = self.manager.live_run(run_id) if self.manager is not None else None
        if live is not None:
            try:
                await self.manager._emit(live, "service_stopped", {"reason": reason}, node_id, entry.iteration)
            except Exception:  # noqa: BLE001 - the hold must still be released
                log.exception("run %s: could not record service_stopped for %s", run_id, node_id)
            live.scheduler.release(node_id)
        await self._stopped(run_id, node_id)

    async def stop_previous(self, run_id: str, node_id: str) -> None:
        """Before the node runs again: stop its current service, if any, and return once it is removed,
        so the new one never runs beside it (they share a volume). The hold stays, as in start(): the
        node is running, and its new service takes the hold over. A service with `confirm_removed` (a
        container) is asked to prove it is gone; that raises when it is still there."""
        restarting = getattr(self._services.get((run_id, node_id)), "restarting", None)
        if restarting is not None:  # the relaunched service is the one to stop
            await asyncio.wait({restarting})
        entry = self._services.pop((run_id, node_id), None)
        if entry is None:
            return
        await self._halt(entry)
        confirm = getattr(entry.service, "confirm_removed", None)
        if confirm is not None:
            await confirm()

    async def on_run_finished(self, live, event) -> None:
        """A service never outlives its run."""
        reason = (event.payload or {}).get("reason") or RUN_ENDED_REASON
        for run_id, node_id in [k for k in self._services if k[0] == live.run_id]:
            await _quietly(self.stop(run_id, node_id, reason), f"stopping service {node_id}")

    async def close(self) -> None:
        """Stop every service (TeamAI is shutting down)."""
        for run_id, node_id in list(self._services):
            await _quietly(self.stop(run_id, node_id, SHUTDOWN_REASON), f"stopping service {node_id}")
        tasks, self._hook_tasks = list(self._hook_tasks), set()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def sweep(self) -> None:
        """Remove containers an earlier backend of this install left, and env secrets of theirs. Never raises."""
        if not os.path.exists(WRAPPER):
            return  # no Podman set up on this machine: nothing can have been left
        await self._sweep_podman(["rm", "-f", "--filter", f"label=teamai.install={self.install_id}"])
        prefix = f"teamai-{self.install_id}-"  # of container_name, which the secrets of a container's env start with
        names = await self._sweep_podman(["secret", "ls", "--format", "{{.Name}}"])
        if mine := [n for n in names.split() if n.startswith(prefix)]:
            await self._sweep_podman(["secret", "rm", *mine])

    async def _sweep_podman(self, args: list[str]) -> str:
        """One podman call of the sweep: its output, "" when it failed (which the log says)."""
        try:
            proc = await asyncio.create_subprocess_exec(
                *podman_argv(args), stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            try:
                out, err = await asyncio.wait_for(proc.communicate(), SWEEP_TIMEOUT_S)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                log.error("container sweep timed out after %ss", SWEEP_TIMEOUT_S)
                return ""
        except Exception as e:  # noqa: BLE001 - startup must go on
            log.error("container sweep failed: %s", e)
            return ""
        if proc.returncode != 0:
            log.error("container sweep failed (exit %s): %s", proc.returncode,
                      (err or b"").decode(errors="replace").strip()[-500:])
            return ""
        return out.decode(errors="replace")

    def stop_at(self, run_id: str, node_id: str, delay_s: float) -> None:
        """Stop this service in delay_s seconds, as a "timed stop"; replaces a timed stop set before.
        KeyError when the run has no such service."""
        entry = self._services[(run_id, node_id)]
        if entry.timer is not None:
            entry.timer.cancel()

        async def fire() -> None:
            await asyncio.sleep(delay_s)
            await _quietly(self.stop(run_id, node_id, TIMED_STOP_REASON), f"the timed stop of {node_id}")

        entry.timer = asyncio.create_task(fire())
        entry.stop_at = time.time() + delay_s

    def serves(self, run_id: str, node_id: str) -> bool:
        """Whether this node of the run has a service running."""
        return (run_id, node_id) in self._services

    def has_services(self, run_id: str) -> bool:
        """Whether the run holds any running service, whatever its scheduler status."""
        return any(rid == run_id for rid, _ in self._services)

    def services(self, run_id: str) -> list[dict]:
        """The run's running services: their addresses, requests so far, exposed ports and when a
        timed stop fires (ISO 8601, UTC; None without one)."""
        return [{"node_id": entry.node_id, "addresses": dict(entry.service.addresses),
                 "requests": sum(p.count for p in entry.proxies),
                 "exposed": [{"port": p.exposure.port, "reach": p.exposure.reach} for p in entry.proxies],
                 "stop_at": None if entry.stop_at is None
                 else datetime.fromtimestamp(entry.stop_at, timezone.utc).isoformat()}
                for (rid, _), entry in self._services.items() if rid == run_id]

    def logs(self, run_id: str, node_id: str) -> str:
        """The last of the service's output (its `tail_text()`), or "" when it has none or is not running."""
        entry = self._services.get((run_id, node_id))
        tail = getattr(entry.service, "tail_text", None) if entry is not None else None
        return tail() if callable(tail) else ""

    def requests(self, run_id: str, node_id: str) -> int:
        """Connections made to this service's exposed ports so far."""
        entry = self._services.get((run_id, node_id))
        return sum(p.count for p in entry.proxies) if entry is not None else 0

    # --- internals ---------------------------------------------------------

    def _watch(self, entry: _Entry, scheduler) -> None:
        entry.tasks = [asyncio.create_task(self._watch_lines(entry, scheduler)),
                       asyncio.create_task(self._watch_exit(entry, scheduler))]

    async def _restart(self, entry: _Entry, live) -> dict[str, str]:
        # Stopping, so the old service's exit is not read as a crash; the proxies, the timed stop and
        # the hold stay.
        key = (entry.run_id, entry.node_id)
        entry.stopping = True
        try:
            for t in entry.tasks:
                t.cancel()
            await asyncio.gather(*entry.tasks, return_exceptions=True)
            await _quietly(entry.service.stop(), "stopping a service to restart it")
            try:
                service = await entry.relaunch()
            except BaseException as e:  # cancelled too: nothing may be left holding the run
                if self._services.get(key) is not entry:
                    raise  # the node ran again meanwhile: its new entry holds the run, not this one
                entry.stopping = False
                await self._fail(entry, live.scheduler, f"the service could not restart: {e}")
                raise
            if self._services.get(key) is not entry:  # the node ran again meanwhile: nothing uses this one
                await _quietly(service.stop(), "stopping a service relaunched for a node that ran again")
                raise RuntimeError("the node ran again during the restart; the relaunched service was stopped")
            entry.service = service
            entry.stopping = False
            self._watch(entry, live.scheduler)
        finally:
            entry.restarting = None
        try:
            await self.manager._emit(live, "service_started", _started(entry), entry.node_id, entry.iteration)
        except Exception:  # noqa: BLE001 - the new service runs: the restart stands
            log.exception("run %s: could not record service_started for %s", entry.run_id, entry.node_id)
        return dict(entry.service.addresses)

    async def _halt(self, entry: _Entry) -> None:
        """Stop watching, close the proxies and stop the service. Marks it stopping first, so an exit
        that follows is never read as a crash."""
        entry.stopping = True
        me = asyncio.current_task()
        if entry.timer is not None and entry.timer is not me:
            entry.timer.cancel()  # not awaited: a timer only sleeps until it fires
        tasks = [t for t in entry.tasks if t is not me]
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for proxy in entry.proxies:
            await _quietly(proxy.stop(), "stopping a proxy")
        await _quietly(entry.service.stop(), "stopping a service")

    async def _watch_lines(self, entry: _Entry, scheduler) -> None:
        try:
            async for line in entry.service.lines():
                if not line.startswith(EVENT_PREFIX):
                    await self._tell(self.on_line, entry, line)
                    continue
                try:
                    value: Any = json.loads(line[len(EVENT_PREFIX):])
                    await scheduler.service_event(entry.node_id, "events", value)
                    await self._tell(self.on_event, entry, value)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001 - one bad line is skipped, the watch goes on
                    log.warning("run %s: service %s: event line skipped (%s: %s)",
                                entry.run_id, entry.node_id, type(e).__name__, e)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - nobody would read the output again: fail the node
            log.exception("run %s: reading service %s's output failed", entry.run_id, entry.node_id)
            await self._fail(entry, scheduler, f"reading the service's output failed: {e}")

    async def _tell(self, hook, entry: _Entry, x) -> None:
        if hook is None:
            return
        try:
            await hook(entry.slug, entry.run_id, entry.node_id, x)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a hook must not stop the watch
            log.exception("run %s: service %s: a line hook failed", entry.run_id, entry.node_id)

    def _peer_hook(self, slug: str, run_id: str, node_id: str) -> Callable[[str], None]:
        """The proxy's synchronous on_peer, handing the peer to on_connection in a task."""
        def told(peer: str) -> None:
            if self.on_connection is None:
                return
            task = asyncio.create_task(self.on_connection(slug, run_id, node_id, peer))
            self._hook_tasks.add(task)
            task.add_done_callback(self._hook_done)
        return told

    def _hook_done(self, task: asyncio.Task) -> None:
        self._hook_tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("a connection hook failed", exc_info=task.exception())

    async def _watch_exit(self, entry: _Entry, scheduler) -> None:
        try:
            code = await entry.service.wait_exit()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            log.exception("run %s: waiting on service %s failed", entry.run_id, entry.node_id)
            code = f"unknown ({type(e).__name__})"
        # A service that ended itself for a reason (a Storage cap) says so in `failure`.
        why = getattr(entry.service, "failure", None)
        if not why and not entry.stopping and isinstance(code, int) and code < 0:
            # Its client was killed by a signal TeamAI did not send (a backend restart signals the whole
            # process group): someone stopped it, so the run stops; it did not crash.
            await self._stopped_from_outside(entry, _signal_name(-code))
            return
        await self._fail(entry, scheduler, why or f"the service exited with code {code}")

    async def _stopped_from_outside(self, entry: _Entry, signal_name: str) -> None:
        from app.engine.runner import RunNotLive  # runner imports this module

        reason = f"the service was stopped from outside TeamAI (signal {signal_name})"
        try:
            await self.manager.stop(entry.run_id, reason)  # first, so its hold ending cannot complete the run
        except RunNotLive:
            pass  # the run already ended
        await self.stop(entry.run_id, entry.node_id, reason)

    async def _fail(self, entry: _Entry, scheduler, error: str) -> None:
        """The service broke on its own: stop what is left of it and fail the node. Not after a stop began."""
        if entry.stopping:
            return
        if self._services.get((entry.run_id, entry.node_id)) is entry:
            del self._services[(entry.run_id, entry.node_id)]
        await self._halt(entry)
        scheduler.release(entry.node_id, failed=True, error=error)
        await self._stopped(entry.run_id, entry.node_id)

    async def _stopped(self, run_id: str, node_id: str) -> None:
        if self.on_stopped is not None:
            await _quietly(self.on_stopped(run_id, node_id), f"telling that service {node_id} stopped")


def _started(entry: _Entry) -> dict:
    """The `service_started` payload: the service's addresses and the ports it is exposed on."""
    return {"addresses": dict(entry.service.addresses),
            "exposed": [{"port": p.exposure.port, "reach": p.exposure.reach} for p in entry.proxies]}


async def _quietly(aw, what: str) -> None:
    try:
        await aw
    except Exception:  # noqa: BLE001
        log.exception("%s failed", what)
