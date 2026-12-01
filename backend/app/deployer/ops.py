"""The Deployer: deploy, update with automatic rollback, settings push, stop/start and remove, each
over the deploy command of one server.

An operation is claimed under the server's lock: the check that nothing else runs on the deployment
and the write of its `*ing` state are one step, so two calls never both proceed. The deploy also
writes its row, with its port and instance, in that step. The rest runs in a tracked background
task that writes `step` as it goes and ends with one wake to the package's workflow and one bot line.

Every operation can be retried after it stopped half-way (a failure, or TeamAI stopping): before
installing, the host is asked which version is current, and a version already current is not
installed again. A rollback switches to the version the row says ran before, by number.

Keys pasted at deploy are an argument of the call only: they go to the host in the `settings`
verb's stdin and nowhere else. Every text stored, logged or raised is scrubbed of every secret the
operation holds, so a host error that quotes its stdin cannot carry one."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
import traceback
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from app.deployer import servers
from app.deployer.entries import ServerView, folder_view, local_view, server_view
from app.deployer.inputs import (
    FIRST_PORT, LAST_PORT, DeployInputs, DeployRefused, deploy_inputs, running_keys, summary,
)
from app.deployer.package_settings import settings_file
from app.deployer.remote.teamai_deploy import RUN_ID, SLUG
from app.deployer.transport import HostKeyChanged, TransportError, clip, clip_lines, parse
from app.nodes.builtin.operator import DEPLOY
from app.packager.build import archive_path
from app.packager.health import delete_instance, make_instance
from app.services.names import local_key_name
from app.store.runs import INTERRUPTED_PUSH, INTERRUPTED_SERVICE

log = logging.getLogger(__name__)

FIRST_BEAT_S = 120
POLL_S = 2.0
MIN_DISK_MB = 500
MIN_PYTHON = (3, 12)
MIN_KEY_CHARS = 8
INSTALL_TIMEOUT_S = 1800  # copies the archive and makes the venv
VERB_TIMEOUT_S = 120
LOCAL_CHECK_S = 30.0  # an Operator's read trusts a local `info` that answered this recently
MAX_RUNS = 50  # an Operator's runs read: the newest
MAX_EVENTS = 500  # an Operator's run read: the last events
BACKGROUND = ("deploying", "updating", "pushing", "removing")
RUNNING = (*BACKGROUND, "stopping", "starting")
SETUP_HINT = "run the setup script on the server again"
_REDACTED = "[redacted]"
_STARTED = ("starting", "waiting for the first heartbeat")  # the service may run: a failure stops it
_HOOK_PATH = re.compile(r"/hooks/([^/]+)/?$")


def _hooks_sent(destinations: dict) -> list[tuple[str, str]]:
    """(TeamAI webhook name, secret) for each destination sent that posts to a /hooks/<name> path."""
    out = []
    for dest in destinations.values():
        try:
            path = urlsplit(str(dest.get("url") or "")).path
        except ValueError:
            continue
        m = _HOOK_PATH.search(path)
        if m and dest.get("secret"):
            out.append((m.group(1), dest["secret"]))
    return out

class OperationRunning(Exception):
    def __init__(self, server: str, slug: str) -> None:
        super().__init__(f"an operation is running on {server}/{slug}")


class NotDeployed(Exception):
    def __init__(self, server: str, slug: str) -> None:
        super().__init__(f"{slug} is not deployed on {server}")


class NotReachable(Exception):
    """An Operator's read refused before anything runs: the server is not connected, or this
    machine's setup did not answer a fresh check."""


class _Failed(Exception):
    """A step failed; the message is already scrubbed."""


class _HostRefused(_Failed):
    """The deploy command answered {"error"}: the host was reached and said no."""


class _Scrub:
    """Replaces every secret value the operation holds, raw and as JSON escapes it; never shown in a
    repr."""

    def __init__(self, values=()) -> None:
        self._values: list[str] = []
        self.add(*values)

    def add(self, *values: str | None) -> None:
        forms = set(self._values)
        for v in values:
            if isinstance(v, str) and v:
                forms |= {v, json.dumps(v)[1:-1]}
        self._values = sorted(forms, key=len, reverse=True)

    def __call__(self, text: str) -> str:
        for v in self._values:
            text = text.replace(v, _REDACTED)
        return text

    def __repr__(self) -> str:
        return "_Scrub(...)"


def _split_keys(keys: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """`provider:<p>` -> provider_keys, `secret:<NAME>` -> secrets. Errors name the key, never its value."""
    secret_map: dict[str, str] = {}
    provider_map: dict[str, str] = {}
    for name, value in keys.items():
        if not isinstance(name, str) or not isinstance(value, str) or not value:
            raise DeployRefused([f"key {name!s}: a value is needed"])
        if len(value) < MIN_KEY_CHARS:  # a short value would scrub common words out of every text
            raise DeployRefused([f"key {name} is too short"])
        kind, _, short = name.partition(":")
        if kind == "provider" and short:
            provider_map[short] = value
        elif kind == "secret" and short:
            secret_map[short] = value
        elif kind == "local" and short:
            secret_map[local_key_name(short)] = value
        else:
            raise DeployRefused([f"key {name}: not a provider:, secret: or local: name"])
    return secret_map, provider_map


def _local_ids(keys) -> list[str]:
    """The service ids of the `local:<id>` names among `keys`, sorted."""
    return sorted(k.partition(":")[2] for k in keys if k.startswith("local:"))


def _only(keys: dict[str, str], names) -> dict[str, str]:
    names = set(names)
    return {k: v for k, v in keys.items() if k in names}


def _missing(keys: dict[str, str], needed) -> None:
    missing = sorted(set(needed) - set(keys))
    if missing:
        raise DeployRefused([f"missing keys: {', '.join(missing)}"])


def _python_ok(version: object) -> bool:
    try:
        parts = tuple(int(p) for p in str(version).split(".")[:2])
    except ValueError:
        return False
    return len(parts) == 2 and parts >= MIN_PYTHON


def _hostport(ip: str, port: int) -> str:
    return f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}"


def _agents_provider(row: dict | None) -> str | None:
    agents = (row or {}).get("agents")
    return agents.get("provider") if isinstance(agents, dict) else None


def _ran(row: dict) -> int:
    """The version whose manifest counts as running: the last that sent a heartbeat, else the row's."""
    return row.get("healthy_version") or row["version"]


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


_RESTARTABLE = (INTERRUPTED_SERVICE, INTERRUPTED_PUSH)


def can_start(row: dict) -> bool:
    """Start is allowed on a stopped row, and on a failed one only after a stop, start or settings
    push that TeamAI's stopping cut short, on the version that ran: a failed redeploy keeps the older
    healthy_version while the host's current is the version that never ran."""
    if row["state"] == "stopped":
        return True
    return (row["state"] == "failed" and row.get("error") in _RESTARTABLE
            and bool(row.get("healthy_version")) and row["version"] == row["healthy_version"])


def update_above(row: dict) -> int | None:
    """An update is accepted to any version above this one; None when no update is (an operation
    runs, or a failed row never ran)."""
    if row["state"] not in ("deployed", "stopped", "failed"):
        return None
    if row["state"] == "failed" and not row.get("healthy_version"):
        return None
    return _ran(row)


def _not_understood(server: str) -> TransportError:
    return TransportError(f"{server} sent an answer TeamAI does not understand")


def _dicts(value, server: str) -> list[dict]:
    """A server's list of objects (runs, events); anything else is not understood."""
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
        raise _not_understood(server)
    return value


def ports(value, server: str) -> set[int]:
    """A server's `ports_in_use`: a list of ints, or it is not understood."""
    if value is None:
        return set()
    if not isinstance(value, list) or not all(isinstance(p, int) and not isinstance(p, bool) for p in value):
        raise _not_understood(server)
    return set(value)


def _not_older(version: int, row: dict) -> None:
    """An update moves forward: a target at or below the version that ran is refused."""
    if version <= _ran(row):
        raise DeployRefused([f"v{version} is not newer than the running v{_ran(row)}"])


def keys_to_ask(inp: DeployInputs, running: dict, running_agents_provider: str | None,
                sent_local: list[str] = ()) -> list[str]:
    """The keys an update needs that the running version did not have on its server. A `local:<id>`
    key already sent (the deployment's local_keys) is not asked again."""
    have = running_keys(running, running_agents_provider) | {f"local:{i}" for i in sent_local}
    return sorted(set(inp.keys_needed) - have)


async def update_plan(state, server: str, slug: str, version: int, *,
                      reach: bool = True) -> tuple[DeployInputs, str, list[str]]:
    """An update's inputs, approval text and the keys to ask for: those the running version did not
    have, counting its agents' provider (the deployments.agents column). `reach`: as deploy_inputs'."""
    row = await state.run_store.deployment_get(server, slug)
    if row is None:
        raise NotDeployed(server, slug)
    _not_older(version, row)
    provider = _agents_provider(row)
    inp = await deploy_inputs(state, server, slug, version, agents_provider=provider, reach=reach)
    running = await _manifest(state, slug, _ran(row))
    return inp, summary(inp, running, provider), keys_to_ask(inp, running, provider, row.get("local_keys") or [])


async def _manifest(state, slug: str, version: int) -> dict:
    record = await state.run_store.package_get(slug, version)
    return record["manifest"] if record is not None else {}


async def services_view(state, server: str, manifest: dict) -> ServerView:
    """The services `manifest` names, as `server` lists them now (this machine: the owner's catalog)."""
    if not manifest.get("local_services"):
        return ServerView()
    if server == servers.LOCAL:
        return local_view(manifest, state.service_catalog)
    return server_view(manifest, await state.run_store.deploy_server_services(server))


async def folders_for(state, server: str, manifest: dict) -> dict[str, str]:
    """The folders `manifest` names that `server` lists now ({name: path}); a name it no longer lists is left out."""
    if not manifest.get("folders") or server == servers.LOCAL:
        return {}
    return folder_view(manifest, await state.run_store.deploy_server_folders(server))[0]


async def local_keys_taken(state, server: str, manifest: dict) -> set[str]:
    """The `local:<id>` key names a package running `manifest` on `server` takes: an id the manifest
    names whose entry there takes a key."""
    view = await services_view(state, server, manifest)
    return {f"local:{sid}" for sid, entry in view.services.items() if entry["key"]}


def _owner_keys(state, view: ServerView) -> dict[str, str]:
    """This machine's view only: each service's key from the owner's store (under the catalog entry's
    own key name), keyed by the name the package reads it by. A key the owner has not stored is left
    out (deploy_inputs refuses that deploy)."""
    out: dict[str, str] = {}
    for sid, entry in view.services.items():
        info = state.service_catalog.find_local(sid) if entry["key"] else None
        if info is None or info.key is None:
            continue
        value = state.secrets.get_many([info.key]).get(info.key)
        if value:
            out[local_key_name(sid)] = value
    return out


class Deployer:
    def __init__(self, state, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 first_beat_s: float = FIRST_BEAT_S, poll_s: float = POLL_S) -> None:
        self.state = state
        self.clock = clock
        self.sleep = sleep
        self.first_beat_s = first_beat_s
        self.poll_s = poll_s
        self._local_ok_at: float | None = None  # the clock when this machine's setup last answered
        self.tasks: dict[tuple[str, str], asyncio.Task] = {}
        self._local_lock = asyncio.Lock()  # `local`'s servers.lock is its setup's: a claim must not look like one

    # ----------------------------------------------------------------------------------- plumbing

    def _lock(self, server: str) -> asyncio.Lock:
        """The server's lock: the one its wizard steps and its delete hold."""
        return self._local_lock if server == servers.LOCAL else servers.lock(self.state, server)

    async def _server_exists(self, server: str) -> None:
        if server != servers.LOCAL and await self.state.run_store.deploy_server_get(server) is None:
            raise DeployRefused([f"server {server}: no such server"])

    async def _claim(self, server: str, slug: str, op_state: str, allowed=None) -> dict:
        """Under the server's lock: the row, now in `op_state`. Raises OperationRunning while another
        operation runs on it, NotDeployed when there is none."""
        row = await self.state.run_store.deployment_get(server, slug)
        if row is None:
            raise NotDeployed(server, slug)
        if row["state"] in RUNNING:
            raise OperationRunning(server, slug)
        if allowed is not None and row["state"] not in allowed:
            raise DeployRefused([f"{server}/{slug} is {row['state']}"])
        await self.state.run_store.deployment_update(server, slug, state=op_state, step="checking", error=None)
        return row

    def _spawn(self, server: str, slug: str, coro) -> None:
        task = asyncio.create_task(coro)
        self.tasks[(server, slug)] = task
        task.add_done_callback(lambda t, key=(server, slug): self.tasks.pop(key, None) if self.tasks.get(key) is t else None)

    async def settle(self) -> None:
        """Wait for every operation running now."""
        while self.tasks:
            await asyncio.gather(*list(self.tasks.values()), return_exceptions=True)

    async def close(self) -> None:
        """Cancel what runs; the startup sweep marks those rows failed."""
        tasks = list(self.tasks.values())
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _held_secrets(self, server: str, slug: str, instance: str | None) -> list[str | None]:
        """The health secret and the package's webhook secret this deployment has."""
        return [self.state.package_secrets.get(instance) if instance else None,
                self.state.deploy_secrets.get(f"{server}/{slug}")]

    async def _transport(self, server: str):
        try:
            return await servers.transport_for(self.state, server)
        except TransportError as exc:
            raise _Failed(str(exc)) from None

    async def _call(self, t, server: str, verb: list[str], scrub: _Scrub, stdin: bytes = b"",
                    timeout: float = VERB_TIMEOUT_S) -> dict:
        """One verb's answer. A changed host key also marks the server, as Test connection does."""
        try:
            res = await t.run(verb, stdin=stdin, timeout=timeout)
        except HostKeyChanged as exc:
            if server != servers.LOCAL:
                await self.state.run_store.deploy_server_update(server, state="host_key_changed")
            raise _Failed(scrub(str(exc))) from None
        except (TransportError, ValueError) as exc:
            raise _Failed(scrub(str(exc))) from None
        try:
            return parse(res)
        except TransportError as exc:
            raise _HostRefused(scrub(str(exc))) from None

    async def _current(self, t, server: str, slug: str, scrub: _Scrub) -> int | None:
        """The version the host runs for `slug`; None when it has none (or no such package)."""
        try:
            answer = await self._call(t, server, ["status", slug], scrub)
        except _HostRefused:
            return None
        current = answer.get("current")
        return current if isinstance(current, int) and not isinstance(current, bool) else None

    async def _install(self, t, server: str, slug: str, n: int, scrub: _Scrub) -> None:
        """Install v`n` unless the host already runs it (a retry after the switch)."""
        if await self._current(t, server, slug, scrub) == n:
            return
        path = archive_path(self.state.settings.data_dir, slug, n)
        try:
            archive = await asyncio.to_thread(path.read_bytes)
        except OSError as exc:
            raise _Failed(f"the build file cannot be read: {exc.strerror or exc}") from None
        await self._step(server, slug, "installing")
        await self._call(t, server, ["install", slug, str(n)], scrub, stdin=archive, timeout=INSTALL_TIMEOUT_S)

    async def _save(self, server: str, slug: str, **fields) -> None:
        """deployment_update with its error and log clipped (TEXT_MAX each)."""
        if fields.get("error") is not None:
            fields["error"] = clip(fields["error"])
        if fields.get("log") is not None:
            fields["log"] = clip_lines(fields["log"])
        await self.state.run_store.deployment_update(server, slug, **fields)

    async def _step(self, server: str, slug: str, step: str) -> None:
        await self.state.run_store.deployment_update(server, slug, step=step)

    async def _logs(self, t, server: str, slug: str, scrub: _Scrub) -> list[str]:
        if t is None:
            return []
        try:
            answer = await self._call(t, server, ["logs", slug], scrub)
        except _Failed:
            return []
        return [scrub(str(line)) for line in answer.get("lines") or []]

    async def _stop_quietly(self, t, server: str, slug: str, scrub: _Scrub) -> None:
        try:
            await self._call(t, server, ["stop", slug], scrub)
        except _Failed:
            pass

    async def _settings(self, t, server: str, slug: str, body: dict, scrub: _Scrub) -> None:
        await self._call(t, server, ["settings", slug], scrub, stdin=json.dumps(body).encode())
        if "destinations" in body:  # landed: a rotated TeamAI webhook's grace ends where its new secret went
            self.state.webhook_secrets.landed(f"{server}/{slug}", _hooks_sent(body["destinations"]))

    async def _info_for(self, t, server: str, row: dict, scrub: _Scrub) -> dict:
        """The server's `info` when the settings need it (the row listens on the tailnet), else {}."""
        return await self._call(t, server, ["info"], scrub) if row.get("listen_tailnet") else {}

    async def _settings_for(self, server: str, slug: str, row: dict, manifest: dict, info: dict) -> dict:
        """The whole settings.json for the version whose `manifest` is given, with the services as
        `server` lists them now. `row`: the deployment's port, listen_tailnet, instance and agents;
        `info`: the server's `info` answer, read for its tailnet address when the row listens there."""
        port = row["port"]
        listen = [f"127.0.0.1:{port}"]
        if row.get("listen_tailnet"):
            ip = (info or {}).get("tailnet_ip")
            if not ip:
                raise _Failed("the server has no tailnet address to listen on")
            listen.append(_hostport(ip, port))
        return settings_file(listen=listen, teamai_url=await self._teamai_url(server), instance=row["instance"],
                             agents=row.get("agents"), manifest=manifest,
                             view=await services_view(self.state, server, manifest),
                             folders=await folders_for(self.state, server, manifest))

    async def _owner_keys(self, server: str, manifest: dict, scrub: _Scrub) -> dict[str, str]:
        """This machine's service keys for `manifest`, from the owner's store, already in `scrub`."""
        if server != servers.LOCAL or not manifest.get("local_services"):
            return {}
        keys = _owner_keys(self.state, await services_view(self.state, server, manifest))
        scrub.add(*keys.values())
        return keys

    async def _write_settings_of(self, t, row: dict, manifest: dict, scrub: _Scrub) -> bool:
        """Best effort: the settings file for `manifest`, alone (keys stay on the server). False when it
        was not written; the caller goes on regardless."""
        server, slug = row["server"], row["slug"]
        try:
            info = await self._info_for(t, server, row, scrub)
            await self._settings(t, server, slug, {
                "settings": await self._settings_for(server, slug, row, manifest, info)}, scrub)
        except Exception as exc:  # noqa: BLE001 - a rollback goes on to its switch whatever this says
            # An error with its traceback, as log.exception would, but scrubbed whole: the exception's
            # text may carry a key, and log.exception would print it raw.
            log.error("deploy %s/%s: the settings were not written: %s\n%s", server, slug, scrub(str(exc)),
                      scrub("".join(traceback.format_exception(exc))))
            return False
        return True

    async def _wait_beat(self, instance: str) -> bool:
        deadline = self.clock() + self.first_beat_s
        while True:
            row = await self.state.run_store.package_instance_get(instance)
            if row is not None and row["last_beat_at"] is not None:
                return True
            if self.clock() >= deadline:
                return False
            await self.sleep(self.poll_s)

    async def _end(self, server: str, slug: str, version: int, op: str, ok: bool, error: str | None) -> None:
        """One wake to the package's workflow and one bot line; neither failing stops the other."""
        error = clip(error) if error is not None else None
        value = {"server": server, "slug": slug, "version": version, "op": op, "ok": ok, "error": error}
        wake = getattr(self.state, "wake", None)
        if wake is not None:
            try:
                value = await servers.hide_for_operator(self.state, value)  # the bot line keeps it
                await wake.enqueue(slug, "", DEPLOY, None, value, await wake.mode(slug))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the owner is still told
                log.exception("deploy %s/%s: the wake was not queued", server, slug)
        bot = getattr(self.state, "escalations", None)
        if bot is not None:
            if ok:
                text = "done" + (f" ({error})" if error else "")
            else:
                text = f"failed: {error}"
            try:
                await bot.say(slug, _one_line(f"deploy {server}/{slug} v{version}: {text}"))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("deploy %s/%s: the bot line was not sent", server, slug)

    async def _record_failed(self, server: str, slug: str, error: str) -> None:
        """The row ends failed; one retry of the write, then a log line, never a silent `*ing` row."""
        store = self.state.run_store
        for attempt in (1, 2):
            try:
                if await store.deployment_get(server, slug) is not None:
                    await self._save(server, slug, state="failed", error=error)
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if attempt == 2:
                    log.error("deploy %s/%s: could not record the failure (%s): %s",
                              server, slug, type(exc).__name__, error)

    async def _guard(self, server: str, slug: str, op: str, version: int, body, scrub: _Scrub) -> None:
        """Run `body`; it returns (ok, error, version). Anything else ends the row failed, scrubbed."""
        try:
            ok, error, version = await body()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the row must end, the owner must hear
            error = scrub(f"{type(exc).__name__}: {exc}")
            log.error("deploy %s/%s %s: %s", server, slug, op, error)
            ok = False
            await self._record_failed(server, slug, error)
        await self._end(server, slug, version, op, ok, error)

    # ------------------------------------------------------------------------------------- deploy

    async def deploy(self, inp: DeployInputs, keys: dict[str, str], agents: dict | None, *,
                     listen_tailnet: bool = False) -> None:
        server, slug = inp.server, inp.slug
        _missing(keys, inp.keys_needed)
        used = _only(keys, inp.keys_needed)  # a key not needed never reaches the host
        secret_map, provider_map = _split_keys(used)
        store = self.state.run_store
        async with self._lock(server):
            await self._server_exists(server)
            existing = await store.deployment_get(server, slug)
            if existing is not None and existing["state"] in RUNNING:
                raise OperationRunning(server, slug)
            if existing is not None and existing["state"] in ("deployed", "stopped"):
                raise DeployRefused([f"{slug} is already deployed on {server}: use update"])
            ours = existing is not None and existing.get("instance") == inp.instance
            if not ours and await store.package_instance_get(inp.instance) is not None:
                raise DeployRefused([f"instance {inp.instance} already exists for something else: "
                                     "rename the server or the package"])
            fresh_port = existing is None or not existing.get("port")
            if fresh_port:
                taken = await store.deploy_ports(server)
                port = inp.port if inp.port not in taken else self._free(taken)
            else:
                port = existing["port"]
            await store.deployment_put({
                "server": server, "slug": slug, "version": inp.version,
                "previous": existing.get("previous") if existing else None, "port": port,
                "listen_tailnet": listen_tailnet, "instance": inp.instance, "agents": agents,
                "state": "deploying", "step": "checking", "error": None, "log": [],
                "healthy_version": existing.get("healthy_version") if existing else None,
                "local_keys": [],
            })
        scrub = _Scrub([*used.values(), *(d.get("secret") for d in inp.destinations.values()),
                        *self._held_secrets(server, slug, inp.instance)])

        async def body():
            return await self._deploy(inp, secret_map, provider_map, agents, listen_tailnet, port,
                                      fresh_port, scrub, _local_ids(used))

        self._spawn(server, slug, self._guard(server, slug, "deploy", inp.version, body, scrub))

    @staticmethod
    def _free(taken) -> int:
        port = next((p for p in range(FIRST_PORT, LAST_PORT + 1) if p not in taken), None)
        if port is None:
            raise DeployRefused([f"no free port from {FIRST_PORT}"])
        return port

    async def _deploy(self, inp, secret_map, provider_map, agents, listen_tailnet, port, fresh_port, scrub,
                      local_sent=()):
        server, slug, n = inp.server, inp.slug, inp.version
        store = self.state.run_store
        t = None
        step = "checking"
        try:
            t = await self._transport(server)
            info = await self._call(t, server, ["info"], scrub)
            self._check_host(info, listen_tailnet)
            if fresh_port:
                port = await self._recheck_port(server, slug, port, info)
            await self._teamai_url(server)  # refused before anything is copied

            step = "copying"
            await self._step(server, slug, step)
            await self._install(t, server, slug, n, scrub)

            step = "writing settings"
            await self._step(server, slug, step)
            async with self.state.package_instances_lock:
                stale = await store.package_instance_get(inp.instance)
            if stale is not None:  # ours (checked at the claim): a half-finished deploy's
                await delete_instance(self.state, inp.instance)
            health = await make_instance(self.state, inp.instance, slug, n)
            hook_key = f"{server}/{slug}"
            hook = self.state.deploy_secrets.get(hook_key)
            if hook is None:
                hook = secrets.token_urlsafe(32)
                self.state.deploy_secrets.set(hook_key, hook)
            scrub.add(health, hook)
            owner = await self._owner_keys(server, inp.manifest, scrub)
            facts = {"port": port, "listen_tailnet": listen_tailnet, "instance": inp.instance, "agents": agents}
            await self._settings(t, server, slug, {
                "settings": await self._settings_for(server, slug, facts, inp.manifest, info),
                "secrets": {**owner, **secret_map, "TEAMAI_HEALTH": health},
                "hook_secrets": {inp.manifest.get("webhook") or slug: hook},
                "destinations": inp.destinations,
                "provider_keys": provider_map,
            }, scrub)
            await store.deployment_update(server, slug, local_keys=sorted(local_sent))

            step = "starting"
            await self._step(server, slug, step)
            await self._call(t, server, ["switch", slug, str(n)], scrub)

            step = "waiting for the first heartbeat"
            await self._step(server, slug, step)
            if not await self._wait_beat(inp.instance):
                raise _Failed(f"no heartbeat within {self.first_beat_s:g} s")
        except (_Failed, DeployRefused, TransportError) as exc:
            at = ((await store.deployment_get(server, slug)) or {}).get("step") or step  # `installing` too
            error = f"at {at}: {scrub(str(exc))}"
            if step in _STARTED:
                await self._stop_quietly(t, server, slug, scrub)  # a failed deploy is left stopped
            lines = await self._logs(t, server, slug, scrub) if step != "checking" else []
            await self._save(server, slug, state="failed", error=error, log=lines)
            return False, error, n
        await store.deployment_update(server, slug, state="deployed", step="done", error=None, log=[],
                                      healthy_version=n)
        return True, None, n

    @staticmethod
    def _check_host(info: dict, listen_tailnet: bool) -> None:
        problems = []
        free = info.get("disk_free_mb")
        if not isinstance(free, int) or free < MIN_DISK_MB:
            problems.append(f"the server has {free} MB free; {MIN_DISK_MB} MB are needed")
        if not _python_ok(info.get("python")):
            problems.append(f"the server's Python is {info.get('python')}; 3.12 or newer is needed")
        for what in ("bwrap", "passt", "linger"):
            if info.get(what) is not True:
                problems.append(f"{what} is missing on the server: {SETUP_HINT}")
        sandbox = info.get("sandbox_problems")  # absent from a helper older than 2: not checked
        if isinstance(sandbox, list) and sandbox:
            problems.append(f"{'; '.join(map(str, sandbox))}: {SETUP_HINT}")
        if listen_tailnet and not info.get("tailnet_ip"):
            problems.append("the server has no tailnet address to listen on")
        if problems:
            raise _Failed("; ".join(problems))

    async def _recheck_port(self, server: str, slug: str, port: int, info: dict) -> int:
        """A port reserved at the claim but now listened on by something else on the host moves to a
        free one, under the server's lock, written before the lock goes."""
        async with self._lock(server):
            others = (await self.state.run_store.deploy_ports(server)) - {port}
            taken = others | ports(info.get("ports_in_use"), server)
            if port in taken:
                port = self._free(taken | {port})
                await self.state.run_store.deployment_update(server, slug, port=port)
        return port

    async def _teamai_url(self, server: str) -> str:
        if server == servers.LOCAL:
            return f"http://127.0.0.1:{self.state.settings.port}"
        row = await self.state.run_store.deploy_server_get(server)
        url = (row or {}).get("teamai_url")
        if not url:
            raise _Failed(f"server {server}: set TeamAI's address for this server first")
        return url

    # ------------------------------------------------------------------------------------- update

    async def update(self, inp: DeployInputs, keys: dict[str, str]) -> None:
        """`keys` only for names the running version did not need (see keys_to_ask)."""
        server, slug = inp.server, inp.slug
        store = self.state.run_store
        async with self._lock(server):
            await self._server_exists(server)
            row = await store.deployment_get(server, slug)
            if row is None:
                raise NotDeployed(server, slug)
            if row["state"] in RUNNING:
                raise OperationRunning(server, slug)
            _not_older(inp.version, row)
            running = await _manifest(self.state, slug, _ran(row))
            new = keys_to_ask(inp, running, _agents_provider(row), row.get("local_keys") or [])
            _missing(keys, new)
            used = _only(keys, new)
            secret_map, provider_map = _split_keys(used)
            if row["state"] == "failed" and not row.get("healthy_version"):
                raise DeployRefused([f"{slug} never ran on {server}: deploy it again"])
            await self._claim(server, slug, "updating", allowed=("deployed", "stopped", "failed"))
        scrub = _Scrub([*used.values(), *(d.get("secret") for d in inp.destinations.values()),
                        *self._held_secrets(server, slug, row.get("instance"))])

        async def body():
            return await self._update(inp, row, running, secret_map, provider_map, scrub, _local_ids(used))

        self._spawn(server, slug, self._guard(server, slug, "update", inp.version, body, scrub))

    async def _update(self, inp, row, running, secret_map, provider_map, scrub, local_sent=()):
        # The rollback goes to the last version that sent a heartbeat (a row from before that column:
        # its version, which was deployed or stopped, never failed: see update()).
        server, slug, new = inp.server, inp.slug, inp.version
        old = row.get("healthy_version") or row["version"]
        instance = row["instance"]
        store = self.state.run_store
        t = None
        moved = False
        sent = False  # the new settings went out: the helper may have written them whatever it answered
        step = "copying"
        try:
            t = await self._transport(server)
            await self._step(server, slug, step)
            await self._install(t, server, slug, new, scrub)

            step = "writing settings"
            await self._step(server, slug, step)
            info = await self._info_for(t, server, row, scrub)
            owner = await self._owner_keys(server, inp.manifest, scrub)
            body: dict = {"settings": await self._settings_for(server, slug, row, inp.manifest, info)}
            if owner or secret_map:
                body["secrets"] = {**owner, **secret_map}
            if provider_map:
                body["provider_keys"] = provider_map
            if set(inp.manifest.get("destinations") or []) != set(running.get("destinations") or []):
                body["destinations"] = inp.destinations
            old_hook = running.get("webhook") or slug
            new_hook = inp.manifest.get("webhook") or slug
            hook = self.state.deploy_secrets.get(f"{server}/{slug}")
            if new_hook != old_hook and hook:  # a renamed webhook keeps the package's one secret
                body["hook_secrets"] = {new_hook: hook}
            sent = True
            await self._settings(t, server, slug, body, scrub)
            if local_sent:
                await store.deployment_update(
                    server, slug, local_keys=sorted({*(row.get("local_keys") or []), *local_sent}))

            step = "starting"
            await self._step(server, slug, step)
            moved = True
            await store.package_instance_update(instance, version=new, last_beat_at=None)
            await self._call(t, server, ["switch", slug, str(new)], scrub)

            step = "waiting for the first heartbeat"
            await self._step(server, slug, step)
            beat = await self._wait_beat(instance)
        except (_Failed, DeployRefused, TransportError) as exc:
            error = scrub(str(exc))
            if moved:
                return await self._roll_back(t, row, new, old,
                                             f"v{new} failed at {step}: {error}; rolled back to v{old}", scrub)
            error = f"update to v{new}: {error}"
            # The old version runs on: its settings back, so its next restart reads what it knows.
            if sent and not await self._write_settings_of(t, row, running, scrub):
                error += "; the old settings could not be written"
            await self._save(server, slug, state=row["state"], error=error,
                                          log=await self._logs(t, server, slug, scrub))
            return False, error, new
        if not beat:
            return await self._roll_back(t, row, new, old, f"v{new} sent no heartbeat; rolled back to v{old}", scrub)
        # The beat came: the update has succeeded, whatever the clean-up says.
        error = None
        try:
            await self._call(t, server, ["prune", slug, str(new)], scrub)
        except _Failed as exc:
            error = f"v{old} was not removed: {exc}"
        await store.deployment_update(server, slug, state="deployed", step="done", version=new,
                                      previous=old, error=error, log=[], healthy_version=new)
        return True, error, new

    async def _roll_back(self, t, row, new, old, error, scrub):
        """Write v`old`'s settings (with the services the server lists now), then switch back to
        v`old` by number: the host's `previous` may name another version."""
        server, slug, instance = row["server"], row["slug"], row["instance"]
        store = self.state.run_store
        lines = await self._logs(t, server, slug, scrub)
        note = ""
        if not await self._write_settings_of(t, row, await _manifest(self.state, slug, old), scrub):
            note = "; the old settings could not be written"
        error += note
        try:
            await self._call(t, server, ["switch", slug, str(old)], scrub)
        except _Failed as exc:
            error = f"v{new} did not start and the rollback to v{old} failed: {exc}{note}"
            await self._stop_quietly(t, server, slug, scrub)
            await self._save(server, slug, state="failed", error=error, log=lines)
            return False, error, new
        await store.package_instance_update(instance, version=old, last_beat_at=None)
        await self._save(server, slug, state="deployed", step="done", version=old, error=error,
                                      log=lines)
        return False, error, new

    # --------------------------------------------------------------------------------------- push

    async def push(self, server: str, slug: str, *, keys: dict[str, str], destinations: bool,
                   rotate_hook: bool) -> None:
        secret_map, provider_map = _split_keys(keys)
        async with self._lock(server):
            await self._server_exists(server)
            await self._uses_local_keys(server, slug, _local_ids(keys))
            await self._keys_held(server, slug, keys)
            row = await self._claim(server, slug, "pushing", allowed=("deployed", "stopped"))
        scrub = _Scrub([*secret_map.values(), *provider_map.values(),  # what it sends, as deploy does
                        *self._held_secrets(server, slug, row.get("instance"))])

        async def body():
            return await self._push(row, secret_map, provider_map, destinations, rotate_hook, scrub,
                                    _local_ids(keys))

        self._spawn(server, slug, self._guard(server, slug, "push", row["version"], body, scrub))

    async def _uses_local_keys(self, server: str, slug: str, ids: list[str]) -> None:
        """A pushed `local:<id>` key is refused unless the running version's manifest names the id."""
        row = await self.state.run_store.deployment_get(server, slug) if ids else None
        if row is None:
            return
        named = set((await _manifest(self.state, slug, _ran(row))).get("local_services") or [])
        unknown = [i for i in ids if i not in named]
        if unknown:
            raise DeployRefused([f"key local:{i}: the package on {server} does not use it" for i in unknown])

    async def _keys_held(self, server: str, slug: str, keys: dict[str, str]) -> None:
        """A push writes the whole settings file with the server's entries as they are now: an entry
        that has come to take a key the package was never sent would leave it refusing every run.
        Refused before anything is sent unless this push carries that key. This machine copies its
        keys from the owner's store."""
        if server == servers.LOCAL:
            return
        row = await self.state.run_store.deployment_get(server, slug)
        if row is None:
            return  # _claim says so
        taken = await local_keys_taken(self.state, server, await _manifest(self.state, slug, row["version"]))
        have = {f"local:{i}" for i in row.get("local_keys") or []} | {k for k in keys if k.startswith("local:")}
        _missing({k: "" for k in have}, taken)

    async def _push(self, row, secret_map, provider_map, destinations, rotate_hook, scrub, local_sent=()):
        server, slug, n = row["server"], row["slug"], row["version"]
        store = self.state.run_store
        t = None
        try:
            t = await self._transport(server)
            await self._step(server, slug, "writing settings")
            manifest = await _manifest(self.state, slug, n)
            info = await self._info_for(t, server, row, scrub)
            owner = await self._owner_keys(server, manifest, scrub)
            body: dict = {"settings": await self._settings_for(server, slug, row, manifest, info)}
            if owner or secret_map:
                body["secrets"] = {**owner, **secret_map}
            if provider_map:
                body["provider_keys"] = provider_map
            if destinations:
                inp = await deploy_inputs(self.state, server, slug, n, agents_provider=_agents_provider(row))
                scrub.add(*(d.get("secret") for d in inp.destinations.values()))
                body["destinations"] = inp.destinations
            hook = None
            if rotate_hook:
                hook = secrets.token_urlsafe(32)
                scrub.add(hook)
                body["hook_secrets"] = {manifest.get("webhook") or slug: hook}
            await self._settings(t, server, slug, body, scrub)
            if local_sent:
                await store.deployment_update(
                    server, slug, local_keys=sorted({*(row.get("local_keys") or []), *local_sent}))
            if hook is not None:
                self.state.deploy_secrets.set(f"{server}/{slug}", hook)
        except (_Failed, DeployRefused, TransportError) as exc:  # unreachable: the row stays as it was
            error = scrub(str(exc))
            await self._save(server, slug, state=row["state"], error=error,
                                          log=await self._logs(t, server, slug, scrub))
            return False, error, n
        if row["state"] == "stopped":  # the new settings are read when it is started
            await store.deployment_update(server, slug, state="stopped", step="done", error=None, log=[])
            return True, None, n
        try:
            await self._step(server, slug, "starting")
            await self._call(t, server, ["restart", slug], scrub)
        except _Failed as exc:
            error = scrub(str(exc))
            await self._save(server, slug, state="failed", error=error,
                                          log=await self._logs(t, server, slug, scrub))
            return False, error, n
        await store.deployment_update(server, slug, state="deployed", step="done", error=None, log=[])
        return True, None, n

    # ------------------------------------------------------------------------------------- remove

    async def remove(self, server: str, slug: str) -> None:
        async with self._lock(server):
            row = await self._claim(server, slug, "removing")
        scrub = _Scrub(self._held_secrets(server, slug, row.get("instance")))

        async def body():
            return await self._remove(row, scrub)

        self._spawn(server, slug, self._guard(server, slug, "remove", row["version"], body, scrub))

    async def _remove(self, row, scrub):
        server, slug, n = row["server"], row["slug"], row["version"]
        store = self.state.run_store
        try:
            t = await self._transport(server)
            await self._step(server, slug, "removing")
            await self._call(t, server, ["remove", slug], scrub)
        except _Failed as exc:
            await self._save(server, slug, state="failed", error=str(exc))
            return False, str(exc), n
        if row.get("instance"):
            await delete_instance(self.state, row["instance"])
        self.state.deploy_secrets.delete(f"{server}/{slug}")
        self.state.webhook_secrets.forget(f"{server}/{slug}")  # it posts nothing any more
        await store.deployment_delete(server, slug)
        return True, None, n

    async def forget(self, server: str, slug: str) -> None:
        """The owner's way out when the server is gone for good: TeamAI stops tracking the
        deployment (its row, health instance, webhook secret and rotation grace) without contacting
        the server. Refused while the server answers (Remove is the way then) or an operation runs."""
        store = self.state.run_store
        async with self._lock(server):
            row = await store.deployment_get(server, slug)
            if row is None:
                raise NotDeployed(server, slug)
            if row["state"] in RUNNING:
                raise OperationRunning(server, slug)
            if server == servers.LOCAL:
                answers = await servers.local_state() == "connected"
            else:
                srow = await store.deploy_server_get(server)
                answers = srow is not None and srow["state"] in servers.USABLE
            if answers:
                raise DeployRefused([f"{server} is connected: use Remove"])
            if row.get("instance"):
                await delete_instance(self.state, row["instance"])
            self.state.deploy_secrets.delete(f"{server}/{slug}")
            self.state.webhook_secrets.forget(f"{server}/{slug}")
            await store.deployment_delete(server, slug)

    # --------------------------------------------------------------------- stop, start and reads

    async def _service(self, server: str, slug: str, verb: str, busy: str, end_state: str) -> dict:
        """Claim `busy` under the lock, run the verb without it, then the end state. A failure puts
        the row back and raises TransportError."""
        store = self.state.run_store
        async with self._lock(server):
            row = await store.deployment_get(server, slug)
            if row is None:
                raise NotDeployed(server, slug)
            if row["state"] in RUNNING:
                raise OperationRunning(server, slug)
            if verb == "start" and row["state"] == "failed" and not can_start(row):
                raise DeployRefused([f"{slug} failed: deploy or update it again"])
            if verb == "stop" and row["state"] == "failed":
                end_state = "failed"  # stopped (a crash loop ends), but still failed, with its error
            await store.deployment_update(server, slug, state=busy)
        scrub = _Scrub(self._held_secrets(server, slug, row.get("instance")))
        try:
            t = await self._transport(server)
            answer = await self._call(t, server, [verb, slug], scrub)
        except _Failed as exc:
            await store.deployment_update(server, slug, state=row["state"])
            raise TransportError(str(exc)) from None
        except BaseException:
            await asyncio.shield(store.deployment_update(server, slug, state=row["state"]))
            raise
        if end_state != "failed" and row.get("error") in _RESTARTABLE:  # done again: the note is moot
            await store.deployment_update(server, slug, state=end_state, error=None)
        else:  # a prune or rollback note stays
            await store.deployment_update(server, slug, state=end_state)
        return answer

    async def stop(self, server: str, slug: str) -> dict:
        return await self._service(server, slug, "stop", "stopping", "stopped")

    async def start(self, server: str, slug: str) -> dict:
        return await self._service(server, slug, "start", "starting", "deployed")

    async def _read(self, server: str, slug: str, verb: list[str]) -> dict:
        if await self.state.run_store.deployment_get(server, slug) is None:
            raise NotDeployed(server, slug)
        t = await servers.transport_for(self.state, server)
        try:
            return await self._call(t, server, verb, _Scrub())
        except _Failed as exc:
            raise TransportError(str(exc)) from None

    async def runs(self, server: str, slug: str) -> list[dict]:
        return list(_dicts((await self._read(server, slug, ["runs", slug])).get("runs"), server))

    async def run(self, server: str, slug: str, run_id: str) -> list[dict]:
        return list(_dicts((await self._read(server, slug, ["run", slug, run_id])).get("events"), server))

    async def operator_read(self, server: str, slug: str, run_id: str | None = None, *,
                            owner: bool = False) -> dict:
        """The Operator's one way to a server: `runs` of a deployed package, or one run's events
        (`run`). The verb is fixed here, never the caller's. A remote server must be stored as
        `connected` (for the `owner`, also `setup_old`, as every owner path); this machine must
        first answer a fresh `info`, else nothing more runs."""
        if SLUG.fullmatch(slug) is None or (run_id is not None and RUN_ID.fullmatch(run_id) is None):
            raise DeployRefused(["not a package slug or a run id"])
        if await self.state.run_store.deployment_get(server, slug) is None:
            raise NotDeployed(server, slug)
        if server == servers.LOCAL:
            t = servers.LocalTransport()
            fresh = self._local_ok_at is not None and self.clock() - self._local_ok_at < LOCAL_CHECK_S
            if not fresh:
                try:
                    await servers.info(t)
                except (TransportError, ValueError):
                    self._local_ok_at = None
                    raise NotReachable("local is not set up") from None
                self._local_ok_at = self.clock()
        else:
            row = await self.state.run_store.deploy_server_get(server) if servers.valid_name(server) else None
            if row is None or row["state"] not in (servers.USABLE if owner else ("connected",)):
                if row is not None and row["state"] == "setup_old":
                    raise NotReachable(f"{server} needs its setup step run again (Settings → Deployed) "
                                       "before its packages can be read")
                raise NotReachable(f"{server} is not connected")
            t = await servers.transport_for(self.state, server)
        verb = ["runs", slug] if run_id is None else ["run", slug, run_id]
        try:
            answer = await self._call(t, server, verb, _Scrub())
        except _Failed as exc:
            raise TransportError(str(exc)) from None
        if run_id is None:  # newest first: keep the head
            runs = _dicts(answer.get("runs"), server)
            return {"runs": runs[:MAX_RUNS], "truncated": len(runs) > MAX_RUNS}
        events = _dicts(answer.get("events"), server)  # oldest first: keep the tail
        return {"events": events[-MAX_EVENTS:], "truncated": len(events) > MAX_EVENTS}

    async def size(self, server: str, slug: str) -> int:
        return int((await self._read(server, slug, ["size", slug])).get("data_bytes") or 0)
