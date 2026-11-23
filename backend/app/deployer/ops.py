"""The Deployer: deploy, update with automatic rollback, settings push, stop/start and remove, each
over the deploy command of one server.

An operation is claimed under the server's lock: the check that nothing else runs on the deployment
and the write of its `*ing` state are one step, so two calls never both proceed. The deploy also
writes its row, with its port and instance, in that step. The rest runs in a tracked background
task that writes `step` as it goes and ends with one wake to the package's workflow and one bot line.

Keys pasted at deploy are an argument of the call only: they go to the host in the `settings`
verb's stdin and nowhere else. Every text stored, logged or raised is scrubbed of every secret the
operation holds, so a host error that quotes its stdin cannot carry one."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from collections.abc import Awaitable, Callable

from app.deployer import servers
from app.deployer.inputs import (
    FIRST_PORT, LAST_PORT, DeployInputs, DeployRefused, deploy_inputs, running_keys, summary,
)
from app.deployer.transport import TransportError, parse
from app.nodes.builtin.operator import DEPLOY
from app.packager.build import archive_path
from app.packager.health import delete_instance, make_instance

log = logging.getLogger(__name__)

FIRST_BEAT_S = 120
POLL_S = 2.0
MIN_DISK_MB = 500
MIN_PYTHON = (3, 12)
INSTALL_TIMEOUT_S = 1800  # copies the archive and makes the venv
VERB_TIMEOUT_S = 120
RUNNING = ("deploying", "updating", "pushing", "removing")
SETUP_HINT = "run the setup script on the server again"
_REDACTED = "[redacted]"


class OperationRunning(Exception):
    def __init__(self, server: str, slug: str) -> None:
        super().__init__(f"an operation is running on {server}/{slug}")


class NotDeployed(Exception):
    def __init__(self, server: str, slug: str) -> None:
        super().__init__(f"{slug} is not deployed on {server}")


class _Failed(Exception):
    """A step failed; the message is already scrubbed."""


class _Scrub:
    """Replaces every secret value the operation holds; never shown in a repr."""

    def __init__(self, values=()) -> None:
        self._values: list[str] = []
        self.add(*values)

    def add(self, *values: str | None) -> None:
        self._values = sorted({*self._values, *(v for v in values if isinstance(v, str) and v)},
                              key=len, reverse=True)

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
        kind, _, short = name.partition(":")
        if kind == "provider" and short:
            provider_map[short] = value
        elif kind == "secret" and short:
            secret_map[short] = value
        else:
            raise DeployRefused([f"key {name}: not a provider: or secret: name"])
    return secret_map, provider_map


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


async def update_plan(state, server: str, slug: str, version: int) -> tuple[DeployInputs, str, list[str]]:
    """An update's inputs, approval text and the keys to ask for: those the running version did not
    have, counting its agents' provider (the deployments.agents column)."""
    row = await state.run_store.deployment_get(server, slug)
    if row is None:
        raise NotDeployed(server, slug)
    provider = _agents_provider(row)
    inp = await deploy_inputs(state, server, slug, version, agents_provider=provider)
    running = await _manifest(state, slug, row["version"])
    return inp, summary(inp, running, provider), sorted(set(inp.keys_needed) - running_keys(running, provider))


async def _manifest(state, slug: str, version: int) -> dict:
    record = await state.run_store.package_get(slug, version)
    return record["manifest"] if record is not None else {}


class Deployer:
    def __init__(self, state, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 first_beat_s: float = FIRST_BEAT_S, poll_s: float = POLL_S) -> None:
        self.state = state
        self.clock = clock
        self.sleep = sleep
        self.first_beat_s = first_beat_s
        self.poll_s = poll_s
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

    async def _transport(self, server: str):
        try:
            return await servers.transport_for(self.state, server)
        except TransportError as exc:
            raise _Failed(str(exc)) from None

    async def _verb(self, t, verb: list[str], scrub: _Scrub, stdin: bytes = b"",
                    timeout: float = VERB_TIMEOUT_S) -> dict:
        try:
            return parse(await t.run(verb, stdin=stdin, timeout=timeout))
        except (TransportError, ValueError) as exc:
            raise _Failed(scrub(str(exc))) from None

    async def _step(self, server: str, slug: str, step: str) -> None:
        await self.state.run_store.deployment_update(server, slug, step=step)

    async def _logs(self, t, slug: str, scrub: _Scrub) -> list[str]:
        try:
            answer = await self._verb(t, ["logs", slug], scrub)
        except _Failed:
            return []
        return [scrub(str(line)) for line in answer.get("lines") or []]

    async def _settings(self, t, slug: str, body: dict, scrub: _Scrub) -> None:
        await self._verb(t, ["settings", slug], scrub, stdin=json.dumps(body).encode())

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
        """One wake to the package's workflow and one bot line."""
        value = {"server": server, "slug": slug, "version": version, "op": op, "ok": ok, "error": error}
        wake = getattr(self.state, "wake", None)
        if wake is not None:
            try:
                await wake.enqueue(slug, "", DEPLOY, None, value, await wake.mode(slug))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the owner is still told
                log.exception("deploy %s/%s: the wake was not queued", server, slug)
        bot = getattr(self.state, "escalations", None)
        if bot is not None:
            await bot.say(slug, f"deploy {server}/{slug} v{version}: " + ("done" if ok else f"failed: {error}"))

    async def _guard(self, server: str, slug: str, op: str, version: int, body, scrub: _Scrub) -> None:
        """Run `body`; it returns (ok, error, version). A bug ends the row failed, scrubbed."""
        try:
            ok, error, version = await body()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the row must end, the owner must hear
            error = scrub(f"{type(exc).__name__}: {exc}")
            log.error("deploy %s/%s %s: %s", server, slug, op, error)
            ok = False
            if await self.state.run_store.deployment_get(server, slug) is not None:
                await self.state.run_store.deployment_update(server, slug, state="failed", error=error)
        await self._end(server, slug, version, op, ok, error)

    # ------------------------------------------------------------------------------------- deploy

    async def deploy(self, inp: DeployInputs, keys: dict[str, str], agents: dict | None, *,
                     listen_tailnet: bool = False) -> None:
        server, slug = inp.server, inp.slug
        _missing(keys, inp.keys_needed)
        secret_map, provider_map = _split_keys(_only(keys, inp.keys_needed))
        store = self.state.run_store
        async with self._lock(server):
            await self._server_exists(server)
            existing = await store.deployment_get(server, slug)
            if existing is not None and existing["state"] in RUNNING:
                raise OperationRunning(server, slug)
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
            })
        scrub = _Scrub([*keys.values(), *(d.get("secret") for d in inp.destinations.values())])

        async def body():
            return await self._deploy(inp, secret_map, provider_map, agents, listen_tailnet, port,
                                      fresh_port, scrub)

        self._spawn(server, slug, self._guard(server, slug, "deploy", inp.version, body, scrub))

    @staticmethod
    def _free(taken) -> int:
        port = next((p for p in range(FIRST_PORT, LAST_PORT + 1) if p not in taken), None)
        if port is None:
            raise DeployRefused([f"no free port from {FIRST_PORT}"])
        return port

    async def _deploy(self, inp, secret_map, provider_map, agents, listen_tailnet, port, fresh_port, scrub):
        server, slug, n = inp.server, inp.slug, inp.version
        store = self.state.run_store
        t = None
        step = "checking"
        try:
            t = await self._transport(server)
            try:
                info = await servers.info(t)
            except (TransportError, ValueError) as exc:
                raise _Failed(scrub(str(exc))) from None
            self._check_host(info, listen_tailnet)
            if fresh_port:
                port = await self._recheck_port(server, slug, port, info)

            step = "copying"
            await self._step(server, slug, step)
            path = archive_path(self.state.settings.data_dir, slug, n)
            try:
                archive = await asyncio.to_thread(path.read_bytes)
            except OSError as exc:
                raise _Failed(f"the build file cannot be read: {exc.strerror or exc}") from None

            step = "installing"
            await self._step(server, slug, step)
            await self._verb(t, ["install", slug, str(n)], scrub, stdin=archive, timeout=INSTALL_TIMEOUT_S)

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
            listen = [f"127.0.0.1:{port}"]
            if listen_tailnet:
                listen.append(_hostport(info["tailnet_ip"], port))
            await self._settings(t, slug, {
                "settings": {"listen": listen, "heartbeat_s": 300,
                             "teamai": {"url": await self._teamai_url(server), "instance": inp.instance},
                             "agents": agents},
                "secrets": {**secret_map, "TEAMAI_HEALTH": health},
                "hook_secrets": {inp.manifest.get("webhook") or slug: hook},
                "destinations": inp.destinations,
                "provider_keys": provider_map,
            }, scrub)

            step = "starting"
            await self._step(server, slug, step)
            await self._verb(t, ["switch", slug, str(n)], scrub)

            step = "waiting for the first heartbeat"
            await self._step(server, slug, step)
            if not await self._wait_beat(inp.instance):
                error = f"no heartbeat within {self.first_beat_s:g} s"
                try:
                    await self._verb(t, ["stop", slug], scrub)
                except _Failed:
                    pass
                await store.deployment_update(server, slug, state="failed", error=error,
                                              log=await self._logs(t, slug, scrub))
                return False, error, n
        except (_Failed, DeployRefused) as exc:
            error = scrub(str(exc))
            lines = await self._logs(t, slug, scrub) if t is not None and step != "checking" else []
            await store.deployment_update(server, slug, state="failed", error=error, log=lines)
            return False, error, n
        await store.deployment_update(server, slug, state="deployed", step="done", error=None, log=[])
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
        if listen_tailnet and not info.get("tailnet_ip"):
            problems.append("the server has no tailnet address to listen on")
        if problems:
            raise _Failed("; ".join(problems))

    async def _recheck_port(self, server: str, slug: str, port: int, info: dict) -> int:
        """A port reserved at the claim but now listened on by something else on the host moves to a
        free one, under the server's lock, written before the lock goes."""
        async with self._lock(server):
            others = (await self.state.run_store.deploy_ports(server)) - {port}
            taken = others | set(info.get("ports_in_use") or [])
            if port in taken:
                port = self._free(taken | {port})
                await self.state.run_store.deployment_update(server, slug, port=port)
        return port

    async def _teamai_url(self, server: str) -> str:
        row = None if server == servers.LOCAL else await self.state.run_store.deploy_server_get(server)
        url = (row or {}).get("teamai_url")
        return url or f"http://127.0.0.1:{self.state.settings.port}"

    # ------------------------------------------------------------------------------------- update

    async def update(self, inp: DeployInputs, keys: dict[str, str]) -> None:
        """`keys` only for names the running version did not need (see update_plan)."""
        server, slug = inp.server, inp.slug
        store = self.state.run_store
        async with self._lock(server):
            await self._server_exists(server)
            row = await store.deployment_get(server, slug)
            if row is None:
                raise NotDeployed(server, slug)
            if row["state"] in RUNNING:
                raise OperationRunning(server, slug)
            running = await _manifest(self.state, slug, row["version"])
            new = set(inp.keys_needed) - running_keys(running, _agents_provider(row))
            _missing(keys, new)
            secret_map, provider_map = _split_keys(_only(keys, new))
            await self._claim(server, slug, "updating", allowed=("deployed", "stopped"))
        scrub = _Scrub([*keys.values(), *(d.get("secret") for d in inp.destinations.values())])

        async def body():
            return await self._update(inp, row, running, secret_map, provider_map, scrub)

        self._spawn(server, slug, self._guard(server, slug, "update", inp.version, body, scrub))

    async def _update(self, inp, row, running, secret_map, provider_map, scrub):
        server, slug, new, old = inp.server, inp.slug, inp.version, row["version"]
        instance = row["instance"]
        store = self.state.run_store
        t = None
        moved = False
        step = "copying"
        try:
            t = await self._transport(server)
            await self._step(server, slug, step)
            path = archive_path(self.state.settings.data_dir, slug, new)
            try:
                archive = await asyncio.to_thread(path.read_bytes)
            except OSError as exc:
                raise _Failed(f"the build file cannot be read: {exc.strerror or exc}") from None
            step = "installing"
            await self._step(server, slug, step)
            await self._verb(t, ["install", slug, str(new)], scrub, stdin=archive, timeout=INSTALL_TIMEOUT_S)

            step = "writing settings"
            await self._step(server, slug, step)
            body: dict = {}
            if secret_map:
                body["secrets"] = secret_map
            if provider_map:
                body["provider_keys"] = provider_map
            if set(inp.manifest.get("destinations") or []) != set(running.get("destinations") or []):
                body["destinations"] = inp.destinations
            if body:
                await self._settings(t, slug, body, scrub)

            step = "starting"
            await self._step(server, slug, step)
            moved = True
            await store.package_instance_update(instance, version=new, last_beat_at=None)
            await self._verb(t, ["switch", slug, str(new)], scrub)

            step = "waiting for the first heartbeat"
            await self._step(server, slug, step)
            if await self._wait_beat(instance):
                await self._verb(t, ["prune", slug, str(new)], scrub)
                await store.deployment_update(server, slug, state="deployed", step="done", version=new,
                                              previous=old, error=None, log=[])
                return True, None, new
            return await self._roll_back(t, server, slug, instance, new, old,
                                         f"v{new} sent no heartbeat; rolled back to v{old}", scrub)
        except (_Failed, DeployRefused) as exc:
            error = scrub(str(exc))
            if moved:
                return await self._roll_back(t, server, slug, instance, new, old,
                                             f"v{new} failed at {step}: {error}; rolled back to v{old}", scrub)
            await store.deployment_update(server, slug, state=row["state"], error=f"update to v{new}: {error}",
                                          log=await self._logs(t, slug, scrub) if t is not None else [])
            return False, f"update to v{new}: {error}", new

    async def _roll_back(self, t, server, slug, instance, new, old, error, scrub):
        store = self.state.run_store
        lines = await self._logs(t, slug, scrub)
        try:
            await self._verb(t, ["rollback", slug], scrub)
        except _Failed as exc:
            error = f"v{new} did not start and the rollback to v{old} failed: {exc}"
            await store.deployment_update(server, slug, state="failed", error=error, log=lines)
            return False, error, new
        await store.package_instance_update(instance, version=old, last_beat_at=None)
        await store.deployment_update(server, slug, state="deployed", step="done", version=old, error=error,
                                      log=lines)
        return False, error, new

    # --------------------------------------------------------------------------------------- push

    async def push(self, server: str, slug: str, *, keys: dict[str, str], destinations: bool,
                   rotate_hook: bool) -> None:
        secret_map, provider_map = _split_keys(keys)
        async with self._lock(server):
            await self._server_exists(server)
            row = await self._claim(server, slug, "pushing", allowed=("deployed", "stopped"))
        scrub = _Scrub(keys.values())

        async def body():
            return await self._push(row, secret_map, provider_map, destinations, rotate_hook, scrub)

        self._spawn(server, slug, self._guard(server, slug, "push", row["version"], body, scrub))

    async def _push(self, row, secret_map, provider_map, destinations, rotate_hook, scrub):
        server, slug, n = row["server"], row["slug"], row["version"]
        store = self.state.run_store
        t = None
        try:
            t = await self._transport(server)
            await self._step(server, slug, "writing settings")
            body: dict = {}
            if secret_map:
                body["secrets"] = secret_map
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
                manifest = await _manifest(self.state, slug, n)
                body["hook_secrets"] = {manifest.get("webhook") or slug: hook}
            if body:
                await self._settings(t, slug, body, scrub)
            if hook is not None:
                self.state.deploy_secrets.set(f"{server}/{slug}", hook)
            await self._step(server, slug, "starting")
            await self._verb(t, ["restart", slug], scrub)
        except (_Failed, DeployRefused) as exc:
            error = scrub(str(exc))
            await store.deployment_update(server, slug, state=row["state"], error=error,
                                          log=await self._logs(t, slug, scrub) if t is not None else [])
            return False, error, n
        await store.deployment_update(server, slug, state="deployed", step="done", error=None, log=[])
        return True, None, n

    # ------------------------------------------------------------------------------------- remove

    async def remove(self, server: str, slug: str) -> None:
        async with self._lock(server):
            row = await self._claim(server, slug, "removing")
        scrub = _Scrub()

        async def body():
            return await self._remove(row, scrub)

        self._spawn(server, slug, self._guard(server, slug, "remove", row["version"], body, scrub))

    async def _remove(self, row, scrub):
        server, slug, n = row["server"], row["slug"], row["version"]
        store = self.state.run_store
        try:
            t = await self._transport(server)
            await self._step(server, slug, "removing")
            await self._verb(t, ["remove", slug], scrub)
        except _Failed as exc:
            await store.deployment_update(server, slug, state="failed", error=str(exc))
            return False, str(exc), n
        if row.get("instance"):
            await delete_instance(self.state, row["instance"])
        self.state.deploy_secrets.delete(f"{server}/{slug}")
        await store.deployment_delete(server, slug)
        return True, None, n

    # --------------------------------------------------------------------- stop, start and reads

    async def _service(self, server: str, slug: str, verb: str, end_state: str) -> dict:
        async with self._lock(server):
            row = await self.state.run_store.deployment_get(server, slug)
            if row is None:
                raise NotDeployed(server, slug)
            if row["state"] in RUNNING:
                raise OperationRunning(server, slug)
            t = await servers.transport_for(self.state, server)
            answer = parse(await t.run([verb, slug], timeout=VERB_TIMEOUT_S))
            await self.state.run_store.deployment_update(server, slug, state=end_state)
            return answer

    async def stop(self, server: str, slug: str) -> dict:
        return await self._service(server, slug, "stop", "stopped")

    async def start(self, server: str, slug: str) -> dict:
        return await self._service(server, slug, "start", "deployed")

    async def _read(self, server: str, slug: str, verb: list[str]) -> dict:
        if await self.state.run_store.deployment_get(server, slug) is None:
            raise NotDeployed(server, slug)
        t = await servers.transport_for(self.state, server)
        return parse(await t.run(verb, timeout=VERB_TIMEOUT_S))

    async def runs(self, server: str, slug: str) -> list[dict]:
        return list((await self._read(server, slug, ["runs", slug])).get("runs") or [])

    async def run(self, server: str, slug: str, run_id: str) -> list[dict]:
        return list((await self._read(server, slug, ["run", slug, run_id])).get("events") or [])

    async def size(self, server: str, slug: str) -> int:
        return int((await self._read(server, slug, ["size", slug])).get("data_bytes") or 0)
