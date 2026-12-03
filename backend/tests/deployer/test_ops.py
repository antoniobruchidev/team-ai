"""The Deployer's operations against a fake host that keeps versions as the deploy command does: the
verbs in order, their stdin, the deployment row's steps and end states, one wake and one bot line per
end, retries and rollbacks landing where they should, and no pasted key kept anywhere."""

import asyncio
import io
import json
import logging
import tarfile
import time
from types import SimpleNamespace

import pytest
import yaml

from app.deployer import ops as O
from app.deployer import servers
from app.deployer.inputs import DeployRefused, deploy_inputs
from app.deployer.ops import Deployer, OperationRunning
from app.deployer.settings import DeploySecrets
from app.deployer.transport import HostKeyChanged, Result, TransportError
from app.packager.build import ROOT, archive_path
from app.store.destinations import DestinationStore
from app.store.runs import RunStore
from app.store.webhook_secrets import WebhookSecrets

KEY = "sk-test-123"
OTHER_KEY = "mk-test-4567"
WEATHER = "weather-key-9d2a"
DEST_SECRET = "dest-secret-77a1"
TAILNET_IP = "100.64.0.9"
INFO = {"helper": 3, "distro": "debian", "python": "3.12.3", "bwrap": True, "passt": True, "linger": True,
        "disk_free_mb": 5000, "tailnet_ip": "192.0.2.9", "ports_in_use": [22], "sandbox_problems": []}


class Pkg:
    def __init__(self):
        self.installed: set[int] = set()
        self.current: int | None = None
        self.previous: int | None = None
        self.active = False


class Host:
    """A deploy command that keeps each package's versions as teamai_deploy.py does: install refuses
    the current version, switch needs an installed one and moves `previous`, rollback follows
    `previous`, prune keeps only the current one. Records each verb and its stdin."""

    def __init__(self, store):
        self.store = store
        self.calls: list[tuple[list[str], bytes]] = []
        self.pkgs: dict[str, Pkg] = {}
        self.answers = {"info": dict(INFO), "logs": {"lines": ["log line one", "log line two"]},
                        "runs": {"runs": [{"id": "abc"}]}, "run": {"events": [{"type": "run_started"}]}}
        self.beat = True  # a switch, start or restart brings a heartbeat to every instance
        self.on: dict = {}  # verb -> async (verb, stdin) -> an answer or exception instead, or None
        self.hold_after: set[str] = set()  # verbs that never answer once done (TeamAI stops meanwhile)

    def verbs(self) -> list[str]:
        return [v[0] for v, _ in self.calls]

    def stdin(self, verb: str) -> list[bytes]:
        return [s for v, s in self.calls if v[0] == verb]

    def _switch(self, p: Pkg, n: int) -> dict:
        if n not in p.installed:
            return {"error": f"v{n} is not installed"}
        old = p.current
        p.current = n
        if old is not None and old != n:
            p.previous = old
        p.active = True
        return {"current": n, "previous": p.previous}

    def _do(self, verb: list[str]) -> dict:
        name, args = verb[0], verb[1:]
        if name in ("info", "logs"):
            return self.answers[name]
        slug = args[0]
        if name == "install":
            n = int(args[1])
            p = self.pkgs.setdefault(slug, Pkg())
            if p.current == n:
                return {"error": f"v{n} is the current version and cannot be installed over"}
            p.installed.add(n)
            return {"installed": n}
        if name == "remove":
            self.pkgs.pop(slug, None)
            return {"removed": True, "data_bytes": 0}
        p = self.pkgs.get(slug)
        if p is None:
            return {"error": f"no package {slug}"}
        if name == "settings":
            return {"written": ["settings.json"]}
        if name == "switch":
            return self._switch(p, int(args[1]))
        if name == "rollback":
            if p.previous is None:
                return {"error": "there is no previous version to roll back to"}
            return self._switch(p, p.previous)
        if name in ("start", "stop", "restart", "status"):
            if name != "status":
                p.active = name != "stop"
            return {"active": p.active, "current": p.current}
        if name == "prune":
            n = int(args[1])
            if p.current != n:
                return {"error": f"v{n} is not the current version; prune keeps only the current one"}
            removed = sorted(p.installed - {n})
            p.installed = {n}
            if p.previous in removed:
                p.previous = None
            return {"kept": n, "removed": removed}
        if name == "size":
            return {"data_bytes": 4096}
        return self.answers[name]

    async def run(self, verb, stdin=b"", timeout=600):
        self.calls.append((list(verb), stdin))
        answer = await self.on[verb[0]](verb, stdin) if verb[0] in self.on else None
        if answer is None:
            answer = self._do(list(verb))
            if verb[0] in ("switch", "rollback", "start", "restart") and "error" not in answer and self.beat:
                for row in await self.store.package_instances_list():
                    await self.store.package_instance_update(row["name"], last_beat_at=time.time())
            if verb[0] in self.hold_after:
                await asyncio.Event().wait()
        if isinstance(answer, Exception):
            raise answer
        return Result(2 if "error" in answer else 0, json.dumps(answer).encode(), b"")


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    async def sleep(self, s):
        self.now += s
        await asyncio.sleep(0)


class Wake:
    def __init__(self):
        self.sent: list[tuple] = []

    async def mode(self, slug):
        return "edit"

    async def enqueue(self, slug, run_id, port, iteration, value, mode):
        self.sent.append((slug, port, value))
        return len(self.sent)


class Bot:
    def __init__(self):
        self.lines: list[tuple[str, str]] = []
        self.fail = False

    async def say(self, slug, text):
        if self.fail:
            raise RuntimeError("the bot is down")
        self.lines.append((slug, text))


@pytest.fixture
async def env(tmp_path, monkeypatch):
    store = RunStore(tmp_path / "runs.sqlite")
    await store.open()
    tokens = tmp_path / "tokens"
    state = SimpleNamespace(
        run_store=store,
        settings=SimpleNamespace(port=7440, data_dir=tmp_path / "data", tokens_dir=tokens),
        destinations=DestinationStore(tokens / "destinations.json"),
        deploy_secrets=DeploySecrets(tokens / "deploy-hook-secrets.json"),
        package_secrets=WebhookSecrets(tokens / "package-secrets.json"),
        webhook_secrets=WebhookSecrets(tokens / "webhook-secrets.json"),
        package_instances_lock=asyncio.Lock(),
        deploy_server_locks={},
        wake=Wake(), escalations=Bot(),
    )
    host = Host(store)

    async def transport_for(st, name):
        return host

    monkeypatch.setattr(servers, "transport_for", transport_for)
    await store.deploy_server_put({"name": "box", "address": "192.0.2.10", "port": 22, "state": "connected",
                                   "teamai_url": "http://teamai.example:7440", "helper": 1, "created_at": 1.0})
    clock = Clock()
    deployer = Deployer(state, clock=clock, sleep=clock.sleep)
    yield SimpleNamespace(state=state, store=store, host=host, deployer=deployer, clock=clock, tmp=tmp_path)
    await deployer.close()
    await store.close()


def _manifest(version=1, **kw):
    m = {
        "slug": "app", "package_version": version, "webhook": "app-in",
        "nodes": [{"path": "a", "type": "llm_call"}], "services": [],
        "secrets": [], "providers": ["openai"], "destinations": [],
        "agents": {"steps": [], "boxes": [], "profiles": [], "actions_offered": []},
    }
    m.update(kw)
    return m


async def _build(env, manifest, models=("openai",), model_ids=None):
    """`model_ids`: provider -> the model ids its models.yaml lists (none by default)."""
    slug, version = manifest["slug"], manifest["package_version"]
    target = archive_path(env.state.settings.data_dir, slug, version)
    target.parent.mkdir(parents=True, exist_ok=True)
    listed = [{"id": m, "provider": p} for p, ids in (model_ids or {}).items() for m in ids]
    data = yaml.safe_dump({"providers": {p: {"kind": "openai"} for p in models}, "models": listed}).encode()
    with tarfile.open(target, "w:gz") as tar:
        info = tarfile.TarInfo(f"{ROOT}/config/models.yaml")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    await env.store.package_add(SimpleNamespace(slug=slug, version=version, revision=1, built_at=1.0,
                                                size=target.stat().st_size, manifest=manifest))
    return target.read_bytes()


async def _deploy(env, version=1, keys=None, agents=None, slug="app", **kw):
    inp = await deploy_inputs(env.state, "box", slug, version,
                              agents_provider=agents["provider"] if agents else None)
    await env.deployer.deploy(inp, {"provider:openai": KEY} if keys is None else keys, agents, **kw)
    await env.deployer.settle()
    return await env.store.deployment_get("box", slug)


async def _update(env, version, keys=None):
    inp, _, _ = await O.update_plan(env.state, "box", "app", version)
    await env.deployer.update(inp, keys or {})
    await env.deployer.settle()
    return await env.store.deployment_get("box", "app")


def _settings_body(env, n=0) -> dict:
    return json.loads(env.host.stdin("settings")[n])


def _forget(env):
    env.host.calls.clear()
    env.state.wake.sent.clear()
    env.state.escalations.lines.clear()


# ------------------------------------------------------------------------------------------ deploy

async def test_deploy_happy_path_order(env):
    archive = await _build(env, _manifest())
    row = await _deploy(env)
    assert env.host.verbs()[1:] == ["info", "status", "install", "settings", "switch"]  # [0]: deploy_inputs'
    assert env.host.calls[3] == (["install", "app", "1"], archive)
    body = _settings_body(env)
    instance = await env.store.package_instance_get("box-app")
    assert instance is not None and instance["version"] == 1
    assert body["settings"] == {
        "listen": [f"127.0.0.1:{row['port']}"], "heartbeat_s": 300,
        "teamai": {"url": "http://teamai.example:7440", "instance": "box-app"}, "agents": None,
    }
    assert body["secrets"] == {"TEAMAI_HEALTH": env.state.package_secrets.get("box-app")}
    assert body["hook_secrets"] == {"app-in": env.state.deploy_secrets.get("box/app")}
    assert env.state.deploy_secrets.get("box/app")
    assert body["destinations"] == {} and body["provider_keys"] == {"openai": KEY}
    assert row["state"] == "deployed" and row["step"] == "done" and row["error"] is None
    assert row["port"] == 7450 and row["instance"] == "box-app" and row["version"] == 1
    assert row["healthy_version"] == 1
    assert env.state.wake.sent == [("app", "deploy", {"server": "box", "slug": "app", "version": 1,
                                                      "op": "deploy", "ok": True, "error": None})]
    assert env.state.escalations.lines == [("app", "deploy box/app v1: done")]


async def test_deploy_listens_on_the_tailnet_when_asked(env):
    env.host.answers["info"]["tailnet_ip"] = TAILNET_IP
    await _build(env, _manifest())
    row = await _deploy(env, listen_tailnet=True)
    assert _settings_body(env)["settings"]["listen"] == [f"127.0.0.1:{row['port']}", f"{TAILNET_IP}:{row['port']}"]
    assert row["listen_tailnet"]


async def test_local_deploy_reaches_teamai_on_loopback(env):
    await _build(env, _manifest())
    inp = await deploy_inputs(env.state, "local", "app", 1)
    await env.deployer.deploy(inp, {"provider:openai": KEY}, None)
    await env.deployer.settle()
    assert _settings_body(env)["settings"]["teamai"] == {"url": "http://127.0.0.1:7440", "instance": "local-app"}
    assert (await env.store.deployment_get("local", "app"))["state"] == "deployed"


async def test_deploy_without_heartbeat_fails_and_stops(env):
    await _build(env, _manifest())
    env.host.beat = False
    row = await _deploy(env)
    assert env.host.verbs()[-3:] == ["switch", "stop", "logs"]
    assert row["state"] == "failed" and row["error"] == "at waiting for the first heartbeat: no heartbeat within 120 s"
    assert row["step"] == "waiting for the first heartbeat"
    assert row["log"] == ["log line one", "log line two"]
    assert "remove" not in env.host.verbs()  # files kept
    assert env.host.pkgs["app"].active is False
    assert env.state.wake.sent[0][2]["ok"] is False
    assert env.state.escalations.lines == [("app", "deploy box/app v1: failed: at waiting for the first heartbeat: no heartbeat within 120 s")]


async def test_retry_after_a_no_heartbeat_deploy(env):
    await _build(env, _manifest())
    env.host.beat = False
    assert (await _deploy(env))["state"] == "failed"
    env.host.beat = True
    _forget(env)
    row = await _deploy(env)  # v1 is current on the host: not installed over
    assert row["state"] == "deployed"
    assert "install" not in env.host.verbs() and env.host.verbs()[-1] == "switch"


async def test_retry_after_teamai_stopped_after_the_switch(env):
    await _build(env, _manifest())
    env.host.hold_after.add("switch")
    inp = await deploy_inputs(env.state, "box", "app", 1)
    await env.deployer.deploy(inp, {"provider:openai": KEY}, None)
    while env.host.verbs().count("switch") == 0:
        await asyncio.sleep(0.01)
    await env.deployer.close()  # TeamAI stops
    assert (await env.store.deployment_get("box", "app"))["state"] == "deploying"
    await env.store.deployments_interrupted()  # the startup sweep
    env.host.hold_after.clear()
    row = await _deploy(env)
    assert row["state"] == "deployed" and env.host.verbs().count("install") == 1


async def test_connection_drop_mid_deploy_fails_with_step(env):
    await _build(env, _manifest())

    async def drop(verb, stdin):
        return TransportError("could not reach 192.0.2.10:22: Connection reset by peer")

    env.host.on["install"] = drop
    row = await _deploy(env)
    assert row["state"] == "failed" and row["step"] == "installing"
    assert row["error"] == "at installing: could not reach 192.0.2.10:22: Connection reset by peer"
    assert "settings" not in env.host.verbs()
    assert len(env.state.wake.sent) == 1 and len(env.state.escalations.lines) == 1


async def test_drop_after_the_switch_stops_and_can_be_retried(env):
    await _build(env, _manifest())

    async def drop_after(verb, stdin):  # the switch lands, the answer is lost
        env.host._do(list(verb))
        return TransportError("could not reach 192.0.2.10:22: Connection reset by peer")

    env.host.on["switch"] = drop_after
    row = await _deploy(env)
    assert row["state"] == "failed" and row["step"] == "starting"
    assert "stop" in env.host.verbs() and env.host.pkgs["app"].active is False  # left stopped
    del env.host.on["switch"]
    assert (await _deploy(env))["state"] == "deployed"


async def test_host_key_change_mid_operation_marks_the_server(env):
    await _build(env, _manifest())

    async def changed(verb, stdin):
        return HostKeyChanged("the host key of 192.0.2.10:22 is not the one pinned")

    env.host.on["install"] = changed
    row = await _deploy(env)
    assert row["state"] == "failed" and "not the one pinned" in row["error"]
    assert (await env.store.deploy_server_get("box"))["state"] == "host_key_changed"


@pytest.mark.parametrize("change, words", [
    ({"python": "3.11.2"}, "3.11.2"),
    ({"disk_free_mb": 300}, "300 MB"),
    ({"bwrap": False}, "bwrap"),
    ({"passt": False}, "passt"),
    ({"linger": False}, "linger"),
])
async def test_deploy_refuses_an_unfit_host(env, change, words):
    await _build(env, _manifest())
    inp = await deploy_inputs(env.state, "box", "app", 1)
    env.host.answers["info"].update(change)
    await env.deployer.deploy(inp, {"provider:openai": KEY}, None)
    await env.deployer.settle()
    row = await env.store.deployment_get("box", "app")
    assert row["state"] == "failed" and row["step"] == "checking" and words in row["error"]
    if "python" not in change and "disk_free_mb" not in change:
        assert "setup script" in row["error"]
    assert "install" not in env.host.verbs()


async def test_deploy_refuses_a_host_whose_sandbox_does_not_run(env):
    # Seen live: bwrap and passt installed, pasta refused its user namespace; the deploy went
    # through and every run with network failed later.
    await _build(env, _manifest())
    inp = await deploy_inputs(env.state, "box", "app", 1)
    env.host.answers["info"]["sandbox_problems"] = [
        "the network helper (pasta) failed: clone: Operation not permitted"]
    await env.deployer.deploy(inp, {"provider:openai": KEY}, None)
    await env.deployer.settle()
    row = await env.store.deployment_get("box", "app")
    assert row["state"] == "failed" and row["step"] == "checking"
    assert "the network helper (pasta) failed: clone: Operation not permitted" in row["error"]
    assert "setup script" in row["error"]
    assert "install" not in env.host.verbs()


async def test_an_older_helper_without_the_sandbox_check_still_deploys(env):
    await _build(env, _manifest())
    inp = await deploy_inputs(env.state, "box", "app", 1)
    del env.host.answers["info"]["sandbox_problems"]
    env.host.answers["info"]["helper"] = 1
    await env.deployer.deploy(inp, {"provider:openai": KEY}, None)
    await env.deployer.settle()
    assert "install" in env.host.verbs()


async def test_second_operation_refused(env):
    await _build(env, _manifest())
    inp = await deploy_inputs(env.state, "box", "app", 1)
    results = await asyncio.gather(env.deployer.deploy(inp, {"provider:openai": KEY}, None),
                                   env.deployer.deploy(inp, {"provider:openai": KEY}, None),
                                   return_exceptions=True)
    refused = [r for r in results if isinstance(r, OperationRunning)]
    assert len(refused) == 1 and str(refused[0]) == "an operation is running on box/app"
    for call in (env.deployer.push("box", "app", keys={}, destinations=False, rotate_hook=False),
                 env.deployer.remove("box", "app"), env.deployer.stop("box", "app"),
                 env.deployer.start("box", "app")):
        with pytest.raises(OperationRunning):
            await call
    await env.deployer.settle()
    assert env.host.verbs().count("install") == 1
    assert (await env.store.deployment_get("box", "app"))["state"] == "deployed"


async def test_deploy_over_a_deployed_one_is_refused(env):
    await _build(env, _manifest())
    await _deploy(env)
    inp = await deploy_inputs(env.state, "box", "app", 1)
    for state in ("deployed", "stopped"):
        await env.store.deployment_update("box", "app", state=state)
        with pytest.raises(DeployRefused) as exc:
            await env.deployer.deploy(inp, {"provider:openai": KEY}, None)
        assert exc.value.problems == ["app is already deployed on box: use update"]


async def test_two_slugs_prepared_at_once_get_different_ports(env):
    await _build(env, _manifest())
    await _build(env, _manifest(slug="other"))
    a = await deploy_inputs(env.state, "box", "app", 1)
    b = await deploy_inputs(env.state, "box", "other", 1)
    assert a.port == b.port == 7450
    await asyncio.gather(env.deployer.deploy(a, {"provider:openai": KEY}, None),
                         env.deployer.deploy(b, {"provider:openai": KEY}, None))
    await env.deployer.settle()
    ports = {(await env.store.deployment_get("box", s))["port"] for s in ("app", "other")}
    assert ports == {7450, 7451}


async def test_port_taken_on_the_host_is_moved_under_the_lock(env):
    await _build(env, _manifest())
    inp = await deploy_inputs(env.state, "box", "app", 1)
    env.host.answers["info"]["ports_in_use"] = [22, 7450]  # something started listening since
    await env.deployer.deploy(inp, {"provider:openai": KEY}, None)
    await env.deployer.settle()
    row = await env.store.deployment_get("box", "app")
    assert row["port"] == 7451 and _settings_body(env)["settings"]["listen"] == ["127.0.0.1:7451"]


async def test_retry_after_half_finished_deploy_is_not_a_clash(env):
    await _build(env, _manifest())

    async def fail(verb, stdin):
        return {"error": "the disk is full"}

    env.host.on["settings"] = fail
    row = await _deploy(env)
    assert row["state"] == "failed" and row["instance"] == "box-app"
    assert await env.store.package_instance_get("box-app") is not None
    del env.host.on["settings"]
    row = await _deploy(env)  # deploy_inputs does not refuse the instance as someone else's
    assert row["state"] == "deployed"
    body = _settings_body(env, 1)
    assert body["secrets"]["TEAMAI_HEALTH"] == env.state.package_secrets.get("box-app")


async def test_deploy_to_a_deleted_server_writes_no_row(env):
    await _build(env, _manifest())
    inp = await deploy_inputs(env.state, "box", "app", 1)
    lock = servers.lock(env.state, "box")
    await lock.acquire()
    task = asyncio.create_task(env.deployer.deploy(inp, {"provider:openai": KEY}, None))
    await asyncio.sleep(0.01)
    assert await env.store.deploy_server_delete("box")  # the delete endpoint, holding the lock
    lock.release()
    with pytest.raises(DeployRefused):
        await task
    assert await env.store.deployment_get("box", "app") is None


async def test_deploy_needs_every_key_and_long_ones(env):
    await _build(env, _manifest(secrets=["WEATHER_KEY"]))
    inp = await deploy_inputs(env.state, "box", "app", 1)
    with pytest.raises(DeployRefused) as exc:
        await env.deployer.deploy(inp, {"provider:openai": KEY}, None)
    assert exc.value.problems == ["missing keys: secret:WEATHER_KEY"]
    with pytest.raises(DeployRefused) as exc:
        await env.deployer.deploy(inp, {"provider:openai": KEY, "secret:WEATHER_KEY": "short"}, None)
    assert exc.value.problems == ["key secret:WEATHER_KEY is too short"]
    assert await env.store.deployment_get("box", "app") is None


async def test_deploy_sends_secrets_destinations_and_agents(env):
    env.state.destinations.put("out", "https://hooks.example/in", DEST_SECRET)
    await _build(env, _manifest(secrets=["WEATHER_KEY"], destinations=["out"],
                                agents={"steps": ["s"], "boxes": [], "profiles": [], "actions_offered": []}),
                 models=("openai", "mistral"))
    agents = {"provider": "mistral", "model": "mistral-large"}
    row = await _deploy(env, keys={"provider:openai": KEY, "provider:mistral": OTHER_KEY,
                                   "secret:WEATHER_KEY": WEATHER}, agents=agents)
    body = _settings_body(env)
    assert body["provider_keys"] == {"openai": KEY, "mistral": OTHER_KEY}
    assert body["secrets"]["WEATHER_KEY"] == WEATHER
    assert body["destinations"] == {"out": {"url": "https://hooks.example/in", "secret": DEST_SECRET}}
    assert body["settings"]["agents"] == agents
    assert row["agents"] == agents and row["state"] == "deployed"


@pytest.mark.parametrize("fail", [False, True])
async def test_pasted_keys_are_kept_nowhere(env, caplog, fail):
    caplog.set_level(logging.DEBUG)
    weird = 'we"ird\\key-0042'  # JSON escapes it in stdin: an echo quotes the escaped form
    await _build(env, _manifest(secrets=["WEATHER_KEY", "WEIRD"]))
    if fail:
        async def echo(verb, stdin):  # a host error that quotes what it was sent
            return {"error": f"bad settings: {stdin.decode()}"}

        env.host.on["settings"] = echo
        env.host.answers["logs"] = {"lines": [f"started with {KEY}"]}
    row = await _deploy(env, keys={"provider:openai": KEY, "secret:WEATHER_KEY": WEATHER, "secret:WEIRD": weird})
    assert row["state"] == ("failed" if fail else "deployed")
    assert KEY.encode() in env.host.stdin("settings")[0]  # the host gets it, through stdin only
    for value in (KEY, WEATHER, weird, json.dumps(weird)[1:-1]):
        assert value not in json.dumps(row) and value not in str(row)
        assert value not in json.dumps(await env.store.deployments_list())
        assert value not in caplog.text
        assert value not in repr(env.state.wake.sent) and value not in repr(env.state.escalations.lines)
        assert value not in repr(env.deployer.__dict__)
        for f in env.tmp.rglob("*"):
            if f.is_file():
                assert value.encode() not in f.read_bytes(), f
        for verb, _ in env.host.calls:
            assert value not in " ".join(verb)


async def test_bot_down_and_multiline_errors(env):
    await _build(env, _manifest())

    async def fail(verb, stdin):
        return {"error": "line one\nline two"}

    env.host.on["settings"] = fail
    env.state.escalations.fail = True
    row = await _deploy(env)  # the bot failing does not stop the wake
    assert row["state"] == "failed" and len(env.state.wake.sent) == 1
    env.state.escalations.fail = False
    await _deploy(env)
    assert env.state.escalations.lines == [("app", "deploy box/app v1: failed: at writing settings: line one line two")]


@pytest.mark.parametrize("fails, end", [(2, "failed"), (3, "deploying")])
async def test_a_failed_row_write_is_retried_then_logged(env, monkeypatch, caplog, fails, end):
    await _build(env, _manifest())
    real = env.store.deployment_update
    left = {"n": fails}

    async def flaky(server, slug, **fields):
        if fields.get("state") in ("deployed", "failed") and left["n"] > 0:
            left["n"] -= 1
            raise OSError("database is locked")
        return await real(server, slug, **fields)

    monkeypatch.setattr(env.store, "deployment_update", flaky)
    row = await _deploy(env)
    assert row["state"] == end
    if end == "deploying":
        assert "could not record the failure" in caplog.text
    assert len(env.state.wake.sent) == 1 and env.state.wake.sent[0][2]["ok"] is False


# ------------------------------------------------------------------------------------------ update

SETTINGS = {"listen": ["127.0.0.1:7450"], "heartbeat_s": 300,  # the whole file, as the deploy wrote it
            "teamai": {"url": "http://teamai.example:7440", "instance": "box-app"}, "agents": None}


async def _deployed(env, **kw):
    await _build(env, _manifest(**kw.pop("v1", {})))
    row = await _deploy(env, **kw)
    assert row["state"] == "deployed"
    _forget(env)
    return row


async def test_update_moves_instance_and_prunes(env):
    await _deployed(env)
    await _build(env, _manifest(2, providers=["openai", "anthropic"]))
    inp, _, ask = await O.update_plan(env.state, "box", "app", 2)
    assert ask == ["provider:anthropic"]
    await env.deployer.update(inp, {"provider:anthropic": "ak-test-1", "provider:openai": "not-sent-1"})
    await env.deployer.settle()
    assert env.host.verbs() == ["info", "status", "install", "settings", "switch", "prune"]  # info: update_plan's
    assert env.host.calls[2][0] == ["install", "app", "2"] and env.host.calls[5][0] == ["prune", "app", "2"]
    assert _settings_body(env) == {"settings": SETTINGS, "provider_keys": {"anthropic": "ak-test-1"}}
    instance = await env.store.package_instance_get("box-app")
    assert instance["version"] == 2
    row = await env.store.deployment_get("box", "app")
    assert (row["state"], row["version"], row["previous"], row["error"]) == ("deployed", 2, 1, None)
    assert row["healthy_version"] == 2
    assert env.host.pkgs["app"].installed == {2}
    assert env.state.wake.sent[0][2] == {"server": "box", "slug": "app", "version": 2, "op": "update",
                                         "ok": True, "error": None}
    assert env.state.escalations.lines == [("app", "deploy box/app v2: done")]


async def test_update_rolls_back_without_heartbeat(env):
    await _deployed(env)
    await _build(env, _manifest(2))
    inp, _, ask = await O.update_plan(env.state, "box", "app", 2)
    assert ask == []
    env.host.beat = False
    await env.deployer.update(inp, {})
    await env.deployer.settle()
    assert env.host.verbs() == ["info", "status", "install", "settings", "switch", "logs", "settings", "switch"]
    assert _settings_body(env, 1) == {"settings": SETTINGS}  # v1's, before the switch back
    assert env.host.calls[-1][0] == ["switch", "app", "1"] and env.host.pkgs["app"].current == 1
    instance = await env.store.package_instance_get("box-app")
    assert instance["version"] == 1
    row = await env.store.deployment_get("box", "app")
    error = "v2 sent no heartbeat; rolled back to v1"
    assert (row["state"], row["version"], row["error"]) == ("deployed", 1, error)
    assert env.state.wake.sent[0][2]["ok"] is False and env.state.wake.sent[0][2]["error"] == error
    assert env.state.escalations.lines == [("app", f"deploy box/app v2: failed: {error}")]


async def test_rollback_lands_on_old_when_the_switch_never_reached_the_host(env):
    await _deployed(env)  # the host has no `previous`: `rollback` would be refused
    await _build(env, _manifest(2))

    async def drop(verb, stdin):
        return TransportError("could not reach 192.0.2.10:22: Connection reset by peer")

    env.host.on["switch"] = drop
    inp, _, _ = await O.update_plan(env.state, "box", "app", 2)
    await env.deployer.update(inp, {})
    await env.deployer.settle()
    del env.host.on["switch"]
    row = await env.store.deployment_get("box", "app")
    # the rollback's own switch dropped too: nothing ran, so the row says so
    assert row["state"] == "failed" and "rollback to v1 failed" in row["error"]
    calls = 0

    async def drop_once(verb, stdin):
        nonlocal calls
        calls += 1
        return TransportError("could not reach 192.0.2.10:22: reset") if calls == 1 else None

    env.host.on["switch"] = drop_once
    row = await _update(env, 2)
    assert (row["state"], row["version"]) == ("deployed", 1) and "rolled back to v1" in row["error"]
    assert env.host.pkgs["app"].current == 1


@pytest.mark.parametrize("before", ["updated", "rolled back"])
async def test_rollback_lands_on_old_after_an_earlier_update(env, before):
    await _deployed(env)
    await _build(env, _manifest(2))
    await _build(env, _manifest(3))
    if before == "updated":
        assert (await _update(env, 2))["version"] == 2  # pruned: the host has no previous
        old = 2
    else:
        env.host.beat = False
        assert (await _update(env, 2))["version"] == 1  # the host's previous is now v2
        old = 1
    env.host.beat = False
    row = await _update(env, 3)
    assert (row["state"], row["version"]) == ("deployed", old)
    assert env.host.pkgs["app"].current == old
    assert (await env.store.package_instance_get("box-app"))["version"] == old


async def test_a_rollback_that_fails_ends_failed_and_stopped(env):
    await _deployed(env)
    await _build(env, _manifest(2))
    env.host.beat = False
    switches = 0

    async def second_fails(verb, stdin):
        nonlocal switches
        switches += 1
        return {"error": "the unit file cannot be written"} if switches == 2 else None

    env.host.on["switch"] = second_fails
    row = await _update(env, 2)
    assert row["state"] == "failed"
    assert row["error"] == "v2 did not start and the rollback to v1 failed: the unit file cannot be written"
    assert env.host.verbs()[-1] == "stop"


async def test_prune_failure_after_the_beat_keeps_the_update(env):
    await _deployed(env)
    await _build(env, _manifest(2))

    async def fail(verb, stdin):
        return {"error": "permission denied"}

    env.host.on["prune"] = fail
    row = await _update(env, 2)
    assert (row["state"], row["version"], row["error"]) == ("deployed", 2, "v1 was not removed: permission denied")
    assert env.host.pkgs["app"].current == 2 and "rollback" not in env.host.verbs()
    assert env.state.wake.sent[0][2]["ok"] is True


async def test_retry_of_an_interrupted_update(env):
    await _deployed(env)
    await _build(env, _manifest(2))
    env.host.hold_after.add("switch")
    inp, _, _ = await O.update_plan(env.state, "box", "app", 2)
    await env.deployer.update(inp, {})
    while env.host.verbs().count("switch") == 0:
        await asyncio.sleep(0.01)
    await env.deployer.close()
    await env.store.deployments_interrupted()
    row = await env.store.deployment_get("box", "app")
    assert (row["state"], row["version"]) == ("failed", 1)
    env.host.hold_after.clear()
    row = await _update(env, 2)  # v2 is current on the host: not installed over
    assert (row["state"], row["version"], row["previous"]) == ("deployed", 2, 1)
    assert env.host.verbs().count("install") == 1


async def test_update_asks_only_for_keys_the_running_one_lacks(env):
    agents = {"provider": "mistral", "model": "m"}
    shipped = ("openai", "mistral")
    a = {"steps": ["s"], "boxes": [], "profiles": [], "actions_offered": []}
    await _build(env, _manifest(agents=a), models=shipped)
    await _deploy(env, keys={"provider:openai": KEY, "provider:mistral": OTHER_KEY}, agents=agents)
    await _build(env, _manifest(2, agents=a, secrets=["NEW"]), models=shipped)
    inp, text, ask = await O.update_plan(env.state, "box", "app", 2)
    assert "provider:mistral" in inp.keys_needed  # the running agents' provider is passed through
    assert ask == ["secret:NEW"]
    assert "keys added: secret:NEW" in text and "provider:mistral" not in text.split("Changes")[1]
    with pytest.raises(DeployRefused) as exc:
        await env.deployer.update(inp, {})
    assert exc.value.problems == ["missing keys: secret:NEW"]


async def test_update_sends_a_renamed_webhook_its_secret(env):
    await _deployed(env)
    await _build(env, _manifest(2, webhook="app-renamed"))
    await _update(env, 2)
    assert _settings_body(env) == {"settings": SETTINGS,
                                   "hook_secrets": {"app-renamed": env.state.deploy_secrets.get("box/app")}}


# ---------------------------------------------------------------------------------- push, remove

async def test_push_sends_only_given_keys(env):
    await _deployed(env, v1={"secrets": ["WEATHER_KEY"]}, keys={"provider:openai": KEY, "secret:WEATHER_KEY": WEATHER})
    old_hook = env.state.deploy_secrets.get("box/app")
    await env.deployer.push("box", "app", keys={"secret:WEATHER_KEY": "new-weather-1"}, destinations=False,
                            rotate_hook=False)
    await env.deployer.settle()
    assert env.host.verbs() == ["settings", "restart"]
    assert _settings_body(env) == {"settings": SETTINGS, "secrets": {"WEATHER_KEY": "new-weather-1"}}
    assert env.state.deploy_secrets.get("box/app") == old_hook
    assert (await env.store.deployment_get("box", "app"))["state"] == "deployed"
    assert env.state.escalations.lines == [("app", "deploy box/app v1: done")]
    assert env.state.wake.sent[0][2]["op"] == "push"


async def test_push_keeps_a_stopped_package_stopped(env):
    await _deployed(env)
    await env.deployer.stop("box", "app")
    _forget(env)
    await env.deployer.push("box", "app", keys={"provider:openai": "sk-new-key-1"}, destinations=False,
                            rotate_hook=False)
    await env.deployer.settle()
    assert env.host.verbs() == ["settings"]
    assert (await env.store.deployment_get("box", "app"))["state"] == "stopped"


async def test_push_restart_failure_ends_failed(env):
    await _deployed(env)

    async def fail(verb, stdin):
        return {"error": "the unit failed to start"}

    env.host.on["restart"] = fail
    await env.deployer.push("box", "app", keys={"provider:openai": "sk-new-key-1"}, destinations=False,
                            rotate_hook=False)
    await env.deployer.settle()
    row = await env.store.deployment_get("box", "app")
    assert (row["state"], row["error"]) == ("failed", "the unit failed to start")


async def test_push_rotates_hook_and_sends_destinations(env):
    env.state.destinations.put("out", "https://hooks.example/in", DEST_SECRET)
    await _deployed(env, v1={"destinations": ["out"]})
    old_hook = env.state.deploy_secrets.get("box/app")
    env.state.destinations.put("out", "https://hooks.example/moved", DEST_SECRET)
    await env.deployer.push("box", "app", keys={}, destinations=True, rotate_hook=True)
    await env.deployer.settle()
    body = _settings_body(env)
    new_hook = env.state.deploy_secrets.get("box/app")
    assert new_hook != old_hook and body["hook_secrets"] == {"app-in": new_hook}
    assert body["destinations"] == {"out": {"url": "https://hooks.example/moved", "secret": DEST_SECRET}}
    assert "secrets" not in body and "provider_keys" not in body


async def test_held_secrets_are_scrubbed_from_push_errors(env):
    await _deployed(env)
    health = env.state.package_secrets.get("box-app")
    hook = env.state.deploy_secrets.get("box/app")

    async def echo(verb, stdin):
        return {"error": f"refused {health} and {hook}"}

    env.host.on["settings"] = echo
    await env.deployer.push("box", "app", keys={"provider:openai": "sk-new-key-1"}, destinations=False,
                            rotate_hook=False)
    await env.deployer.settle()
    error = (await env.store.deployment_get("box", "app"))["error"]
    assert health not in error and hook not in error and "[redacted]" in error


async def test_remove_deletes_instance_and_row(env):
    await _deployed(env)
    await env.deployer.remove("box", "app")
    await env.deployer.settle()
    assert env.host.verbs() == ["remove"]
    assert await env.store.deployment_get("box", "app") is None
    assert await env.store.package_instance_get("box-app") is None
    assert env.state.package_secrets.get("box-app") is None
    assert env.state.deploy_secrets.get("box/app") is None
    assert env.state.wake.sent[0][2] == {"server": "box", "slug": "app", "version": 1, "op": "remove",
                                         "ok": True, "error": None}


async def test_stop_start_no_background(env):
    await _deployed(env)
    assert await env.deployer.stop("box", "app") == {"active": False, "current": 1}
    assert not env.deployer.tasks
    assert (await env.store.deployment_get("box", "app"))["state"] == "stopped"
    assert await env.deployer.start("box", "app") == {"active": True, "current": 1}
    assert (await env.store.deployment_get("box", "app"))["state"] == "deployed"
    assert env.host.verbs() == ["stop", "start"]
    assert env.state.wake.sent == [] and env.state.escalations.lines == []


async def test_stop_claims_and_releases_the_lock_for_the_call(env):
    await _deployed(env)
    seen = {}

    async def look(verb, stdin):
        seen["state"] = (await env.store.deployment_get("box", "app"))["state"]
        seen["locked"] = servers.lock(env.state, "box").locked()
        return None

    env.host.on["stop"] = look
    await env.deployer.stop("box", "app")
    assert seen == {"state": "stopping", "locked": False}

    async def fail(verb, stdin):
        return {"error": "systemctl failed"}

    env.host.on["start"] = fail
    with pytest.raises(TransportError):
        await env.deployer.start("box", "app")
    assert (await env.store.deployment_get("box", "app"))["state"] == "stopped"  # put back


async def test_start_refused_on_a_failed_row_stop_keeps_it_failed(env):
    await _build(env, _manifest())
    env.host.beat = False
    row = await _deploy(env)
    assert row["healthy_version"] is None
    with pytest.raises(DeployRefused) as exc:
        await env.deployer.start("box", "app")
    assert exc.value.problems == ["app failed: deploy or update it again"]
    env.host.pkgs["app"].active = True  # crash-looping
    await env.deployer.stop("box", "app")
    assert env.host.pkgs["app"].active is False
    after = await env.store.deployment_get("box", "app")
    assert (after["state"], after["error"]) == ("failed", row["error"])
    with pytest.raises(DeployRefused):  # no way round the refusal through a stop
        await env.deployer.start("box", "app")


@pytest.mark.parametrize("busy", ["stopping", "starting"])
async def test_an_interrupted_stop_or_start_can_be_done_again(env, busy):
    await _deployed(env)
    await env.store.deployment_update("box", "app", state=busy)
    await env.store.deployments_interrupted()  # TeamAI stopped during the call
    row = await env.store.deployment_get("box", "app")
    assert (row["state"], row["error"]) == ("failed", "TeamAI stopped during the operation: stop or start it again")
    await env.deployer.stop("box", "app")
    assert (await env.store.deployment_get("box", "app"))["state"] == "failed"
    await env.deployer.start("box", "app")
    row = await env.store.deployment_get("box", "app")
    assert (row["state"], row["error"]) == ("deployed", None)


async def test_update_after_a_deploy_that_never_ran_refused(env):
    await _build(env, _manifest())
    env.host.beat = False
    await _deploy(env)
    await _build(env, _manifest(2))
    env.host.beat = True
    inp, _, _ = await O.update_plan(env.state, "box", "app", 2)
    with pytest.raises(DeployRefused) as exc:
        await env.deployer.update(inp, {})
    assert exc.value.problems == ["app never ran on box: deploy it again"]


async def test_update_from_failed_rolls_back_to_the_healthy_version(env):
    await _deployed(env)
    await _build(env, _manifest(2))
    await _build(env, _manifest(3))

    async def refuse(verb, stdin):
        return {"error": "the unit file cannot be written"}

    env.host.on["switch"] = refuse  # v2's switch and its rollback both refused: the row ends failed
    row = await _update(env, 2)
    assert (row["state"], row["healthy_version"]) == ("failed", 1)
    del env.host.on["switch"]
    env.host.beat = False
    row = await _update(env, 3)
    assert (row["state"], row["version"], row["healthy_version"]) == ("deployed", 1, 1)
    assert env.host.pkgs["app"].current == 1 and env.host.calls[-1][0] == ["switch", "app", "1"]


async def test_keys_not_needed_are_neither_checked_nor_scrubbed(env):
    await _build(env, _manifest())

    async def fail(verb, stdin):
        return {"error": "the disk is full"}

    env.host.on["settings"] = fail
    row = await _deploy(env, keys={"provider:openai": KEY, "secret:UNUSED": "disk"})  # dropped, never sent
    assert "UNUSED" not in env.host.stdin("settings")[0].decode()
    assert row["error"] == "at writing settings: the disk is full"  # "disk" was never the host's to see: nothing to scrub


async def test_reads(env):
    await _deployed(env)
    assert await env.deployer.runs("box", "app") == [{"id": "abc"}]
    assert await env.deployer.run("box", "app", "0123456789ab") == [{"type": "run_started"}]
    assert await env.deployer.size("box", "app") == 4096
    assert env.host.calls[1][0] == ["run", "app", "0123456789ab"]
    with pytest.raises(O.NotDeployed):
        await env.deployer.size("box", "ghost")


def test_app_has_a_deployer(settings):
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app(settings)) as c:
        assert isinstance(c.app.state.deployer, Deployer) and c.app.state.deployer.state is c.app.state


async def test_a_crash_during_a_stop_of_a_never_run_version_does_not_start_it(env):
    await _build(env, _manifest())
    env.host.beat = False
    await _deploy(env)  # failed, healthy_version unset
    await env.store.deployment_update("box", "app", state="stopping")  # stop claimed, then TeamAI crashed
    await env.store.deployments_interrupted()
    row = await env.store.deployment_get("box", "app")
    assert row["error"] == "TeamAI stopped during the operation: stop or start it again"
    with pytest.raises(DeployRefused) as exc:
        await env.deployer.start("box", "app")
    assert exc.value.problems == ["app failed: deploy or update it again"]


async def test_stop_and_start_keep_a_prune_note(env):
    await _deployed(env)
    await _build(env, _manifest(2))

    async def fail(verb, stdin):
        return {"error": "permission denied"}

    env.host.on["prune"] = fail
    note = (await _update(env, 2))["error"]
    assert note == "v1 was not removed: permission denied"
    await env.deployer.stop("box", "app")
    await env.deployer.start("box", "app")
    row = await env.store.deployment_get("box", "app")
    assert (row["state"], row["error"]) == ("deployed", note)


async def test_a_crash_during_a_stop_of_a_redeploy_that_never_ran_does_not_start_it(env):
    await _deployed(env)  # v1 ran

    async def fail(verb, stdin):
        return {"error": "the unit failed to start"}

    env.host.on["restart"] = fail
    await env.deployer.push("box", "app", keys={}, destinations=True, rotate_hook=False)
    await env.deployer.settle()
    del env.host.on["restart"]
    row = await env.store.deployment_get("box", "app")
    assert (row["state"], row["healthy_version"]) == ("failed", 1)
    await _build(env, _manifest(2))
    env.host.beat = False
    row = await _deploy(env, 2)  # the redeploy over the failed row sends no heartbeat
    assert (row["state"], row["version"], row["healthy_version"]) == ("failed", 2, 1)
    assert env.host.pkgs["app"].current == 2
    await env.store.deployment_update("box", "app", state="stopping")  # the owner stops it, TeamAI crashes
    await env.store.deployments_interrupted()
    row = await env.store.deployment_get("box", "app")
    assert row["error"] == "TeamAI stopped during the operation: stop or start it again"
    _forget(env)
    with pytest.raises(DeployRefused) as exc:
        await env.deployer.start("box", "app")
    assert exc.value.problems == ["app failed: deploy or update it again"]
    assert "start" not in env.host.verbs() and env.host.pkgs["app"].active is False
    row = await env.store.deployment_get("box", "app")
    assert (row["state"], row["version"]) == ("failed", 2)


async def test_update_counts_keys_from_the_version_that_ran(env):
    await _deployed(env)  # v1 ran: providers openai, no secrets
    await _build(env, _manifest(2, secrets=["NEW"]))
    await _build(env, _manifest(3, secrets=["NEW"]))
    await env.store.deployment_update("box", "app", state="failed", version=2)  # v2 never ran
    _, text, ask = await O.update_plan(env.state, "box", "app", 3)
    assert ask == ["secret:NEW"] and "Changes from v1" in text
    inp, _, _ = await O.update_plan(env.state, "box", "app", 3)
    with pytest.raises(DeployRefused) as exc:
        await env.deployer.update(inp, {})
    assert exc.value.problems == ["missing keys: secret:NEW"]


async def test_an_update_is_never_a_downgrade(env):
    await _deployed(env)
    await _build(env, _manifest(2))
    with pytest.raises(DeployRefused) as exc:
        await O.update_plan(env.state, "box", "app", 1)
    assert exc.value.problems == ["v1 is not newer than the running v1"]
    inp, _, _ = await O.update_plan(env.state, "box", "app", 2)  # planned while v1 ran
    assert (await _update(env, 2))["version"] == 2
    with pytest.raises(DeployRefused) as exc:  # v2 went live meanwhile
        await env.deployer.update(inp, {})
    assert exc.value.problems == ["v2 is not newer than the running v2"]


async def test_a_push_to_an_unreachable_server_changes_nothing(env):
    await _deployed(env)
    _forget(env)

    async def down(verb, stdin):
        return TransportError("could not reach 192.0.2.10:22: refused")

    env.host.on["info"] = down  # the destinations' deploy_inputs asks the server
    await env.deployer.push("box", "app", keys={}, destinations=True, rotate_hook=False)
    await env.deployer.settle()
    row = await env.store.deployment_get("box", "app")
    assert row["state"] == "deployed" and "could not reach" in row["error"]
    assert "settings" not in env.host.verbs() and "restart" not in env.host.verbs()


async def test_an_update_to_an_unreachable_server_changes_nothing(env):
    await _deployed(env)
    await _build(env, _manifest(2))
    inp, _, _ = await O.update_plan(env.state, "box", "app", 2)
    _forget(env)

    async def down(verb, stdin):
        return TransportError("could not reach 192.0.2.10:22: refused")

    env.host.on["install"] = down
    await env.deployer.update(inp, {})
    await env.deployer.settle()
    row = await env.store.deployment_get("box", "app")
    assert (row["state"], row["version"]) == ("deployed", 1) and "could not reach" in row["error"]


async def test_a_long_error_and_log_are_clipped_everywhere(env):
    from app.deployer.transport import TEXT_MAX
    await _build(env, _manifest())

    async def long_refusal(verb, stdin):
        return {"error": "refused " + "e" * 20000}

    env.host.on["install"] = long_refusal
    env.host.answers["logs"] = {"lines": ["l" * 3000 for _ in range(10)]}
    row = await _deploy(env)
    assert row["state"] == "failed" and len(row["error"]) <= TEXT_MAX
    assert row["error"].endswith("[cut]") and "refused eee" in row["error"]
    assert 0 < sum(map(len, row["log"])) <= TEXT_MAX
    [(_, _, value)] = env.state.wake.sent
    assert len(value["error"]) <= TEXT_MAX
    [(_, line)] = env.state.escalations.lines
    assert len(line) <= TEXT_MAX + 100


# ------------------------------------------------------------------------- forget (a server gone for good)

async def test_forget_a_deployment_on_a_server_that_is_gone(env):
    await _deployed(env)
    env.state.webhook_secrets.set("inbox", "first-secret-value")
    env.state.webhook_secrets.rotate("inbox", ["box/app"])
    assert env.state.webhook_secrets.holding("box/app") == ["inbox"]
    await env.store.deploy_server_update("box", state="unreachable")
    await env.deployer.forget("box", "app")
    assert await env.store.deployment_get("box", "app") is None
    assert await env.store.package_instance_get("box-app") is None
    assert env.state.package_secrets.get("box-app") is None
    assert env.state.deploy_secrets.get("box/app") is None
    assert env.state.webhook_secrets.holding("box/app") == []
    assert env.host.calls == [] and not env.deployer.tasks  # the server is never contacted
    assert await env.store.deploy_server_delete("box")  # the server can be forgotten now


@pytest.mark.parametrize("server_state", ["connected", "setup_old"])
async def test_forget_is_refused_while_the_server_answers(env, server_state):
    await _deployed(env)
    await env.store.deploy_server_update("box", state=server_state)
    with pytest.raises(DeployRefused) as exc:
        await env.deployer.forget("box", "app")
    assert exc.value.problems == ["box is connected: use Remove"]
    assert await env.store.deployment_get("box", "app") is not None


async def test_forget_is_refused_while_an_operation_runs_and_needs_a_row(env):
    await _deployed(env)
    await env.store.deploy_server_update("box", state="unreachable")
    await env.store.deployment_update("box", "app", state="updating")
    with pytest.raises(OperationRunning):
        await env.deployer.forget("box", "app")
    with pytest.raises(O.NotDeployed):
        await env.deployer.forget("box", "other")


async def test_forget_on_this_machine_only_when_it_is_not_set_up(env, monkeypatch):
    await _build(env, _manifest())
    await env.store.deployment_put({
        "server": "local", "slug": "app", "version": 1, "previous": None, "port": 7450,
        "listen_tailnet": False, "instance": None, "agents": None, "state": "failed",
        "step": "checking", "error": "x", "log": [], "healthy_version": None})
    answer = {"state": "connected"}

    async def local_state():
        return answer["state"]

    monkeypatch.setattr(servers, "local_state", local_state)
    with pytest.raises(DeployRefused):
        await env.deployer.forget("local", "app")
    answer["state"] = "new"
    await env.deployer.forget("local", "app")
    assert await env.store.deployment_get("local", "app") is None


# ------------------------------------------------------------- rotate: the destination holds the secret

async def test_rotate_then_push_keeps_the_grace_until_the_destination_has_the_new_secret(env):
    first = "first-webhook-secret"
    env.state.webhook_secrets.set("inbox", first)
    env.state.destinations.put("out", "https://hooks.example/hooks/inbox", first)
    await _deployed(env, v1={"destinations": ["out"]})
    new = env.state.webhook_secrets.rotate("inbox", ["box/app"])
    assert env.state.webhook_secrets.holding("box/app") == ["inbox"]
    await env.deployer.push("box", "app", keys={}, destinations=True, rotate_hook=False)
    await env.deployer.settle()
    assert env.state.webhook_secrets.holding("box/app") == ["inbox"]  # the destination still had the old one
    env.state.destinations.put("out", "https://hooks.example/hooks/inbox", new)
    await env.deployer.push("box", "app", keys={}, destinations=True, rotate_hook=False)
    await env.deployer.settle()
    assert env.state.webhook_secrets.holding("box/app") == []



# ---------------------------------------------------------------------------------- final-wave minors

@pytest.mark.parametrize("answer", [{"runs": "abc"}, {"runs": [1, 2]}, {"runs": [{"id": "a"}, "b"]}])
async def test_runs_of_the_wrong_type_are_not_understood(env, answer):
    await _deployed(env)
    env.host.answers["runs"] = answer
    with pytest.raises(TransportError, match="^box sent an answer TeamAI does not understand$"):
        await env.deployer.runs("box", "app")
    with pytest.raises(TransportError, match="does not understand"):
        await env.deployer.operator_read("box", "app")


async def test_events_of_the_wrong_type_are_not_understood(env):
    await _deployed(env)
    env.host.answers["run"] = {"events": [["x"]]}
    with pytest.raises(TransportError, match="does not understand"):
        await env.deployer.run("box", "app", "0123456789ab")
    with pytest.raises(TransportError, match="does not understand"):
        await env.deployer.operator_read("box", "app", "0123456789ab")


async def test_ports_in_use_of_the_wrong_type_fails_the_deploy(env):
    await _build(env, _manifest())
    inp = await deploy_inputs(env.state, "box", "app", 1)
    env.host.answers["info"] = {**INFO, "ports_in_use": ["22"]}
    await env.deployer.deploy(inp, {"provider:openai": KEY}, None)
    await env.deployer.settle()
    row = await env.store.deployment_get("box", "app")
    assert row["state"] == "failed" and row["error"] == "at checking: box sent an answer TeamAI does not understand"


async def test_an_interrupted_push_can_be_started(env):
    await _deployed(env)
    await env.store.deployment_update("box", "app", state="pushing")
    await env.store.deployments_interrupted()
    row = await env.store.deployment_get("box", "app")
    assert row["state"] == "failed" and row["version"] == row["healthy_version"]
    assert O.can_start(row) is True
    await env.deployer.start("box", "app")
    row = await env.store.deployment_get("box", "app")
    assert (row["state"], row["error"]) == ("deployed", None)


async def test_an_interrupted_deploy_or_update_cannot_be_started(env):
    await _deployed(env)
    await env.store.deployment_update("box", "app", state="updating")
    await env.store.deployments_interrupted()
    assert O.can_start(await env.store.deployment_get("box", "app")) is False
    with pytest.raises(DeployRefused):
        await env.deployer.start("box", "app")


async def test_the_owners_runs_read_allows_setup_old(env):
    await _deployed(env)
    await env.store.deploy_server_update("box", state="setup_old")
    assert (await env.deployer.operator_read("box", "app", owner=True))["runs"] == [{"id": "abc"}]
    with pytest.raises(O.NotReachable, match=r"^box needs its setup step run again \(Settings → Deployed\) "
                                             "before its packages can be read$"):
        await env.deployer.operator_read("box", "app")
    await env.store.deploy_server_update("box", state="host_key_changed")
    with pytest.raises(O.NotReachable, match="^box is not connected$"):
        await env.deployer.operator_read("box", "app")


async def test_the_actions_a_row_allows(env):
    row = await _deployed(env)
    assert (O.can_start(row), O.update_above(row)) == (False, 1)
    assert O.can_start({**row, "state": "stopped"}) is True
    redeploy = {**row, "state": "failed", "version": 2, "healthy_version": 1, "error": "at starting: x"}
    assert (O.can_start(redeploy), O.update_above(redeploy)) == (False, 1)  # update to v2 is accepted
    never = {**row, "state": "failed", "healthy_version": None}
    assert (O.can_start(never), O.update_above(never)) == (False, None)
    assert O.update_above({**row, "state": "updating"}) is None


# ------------------------------------------------------------------------------------ local services

LOCAL_KEY = "qd-key-77aa1c2e9f"


async def _with_service(env, takes_key=True):
    await env.store.deploy_server_service_put(
        "box", {"id": "site-qdrant", "address": "127.0.0.1:6343", "takes_key": takes_key})


def test_split_keys_puts_a_local_key_under_its_reserved_name():
    secrets_, providers = O._split_keys({"local:site-qdrant": "k" * 20})
    assert secrets_ == {"LOCAL_SERVICE_SITE_QDRANT": "k" * 20} and providers == {}


async def test_a_deploy_sends_a_local_key_and_records_only_its_id(env, caplog):
    caplog.set_level(logging.DEBUG)
    await _with_service(env)
    await _build(env, _manifest(local_services=["site-qdrant"]))
    row = await _deploy(env, keys={"provider:openai": KEY, "local:site-qdrant": LOCAL_KEY})
    assert row["state"] == "deployed" and row["local_keys"] == ["site-qdrant"]
    assert _settings_body(env)["secrets"]["LOCAL_SERVICE_SITE_QDRANT"] == LOCAL_KEY
    assert LOCAL_KEY not in json.dumps(row) and LOCAL_KEY not in json.dumps(await env.store.deployments_list())
    assert LOCAL_KEY not in caplog.text
    assert LOCAL_KEY not in repr(env.state.wake.sent) and LOCAL_KEY not in repr(env.state.escalations.lines)


async def test_an_update_unions_a_new_local_key_into_local_keys(env):
    await _with_service(env, takes_key=False)
    await _build(env, _manifest(local_services=["site-qdrant"]))
    row = await _deploy(env)
    assert row["local_keys"] == []
    _forget(env)
    await env.store.deploy_server_service_put(
        "box", {"id": "site-qdrant", "address": "127.0.0.1:6343", "takes_key": True})
    await _build(env, _manifest(2, local_services=["site-qdrant"]))
    inp, _, ask = await O.update_plan(env.state, "box", "app", 2)
    assert ask == ["local:site-qdrant"]
    await env.deployer.update(inp, {"local:site-qdrant": LOCAL_KEY})
    await env.deployer.settle()
    row = await env.store.deployment_get("box", "app")
    assert row["local_keys"] == ["site-qdrant"] and row["version"] == 2
    assert _settings_body(env)["secrets"] == {"LOCAL_SERVICE_SITE_QDRANT": LOCAL_KEY}
    assert LOCAL_KEY not in json.dumps(row)
    await _build(env, _manifest(3, local_services=["site-qdrant"]))  # already sent: not asked again
    assert (await O.update_plan(env.state, "box", "app", 3))[2] == []


def test_a_key_is_asked_again_only_when_not_sent():
    inp = SimpleNamespace(keys_needed=["local:site-qdrant", "provider:openai"])
    running = {"providers": ["openai"]}
    assert O.keys_to_ask(inp, running, None, sent_local=[]) == ["local:site-qdrant"]
    assert O.keys_to_ask(inp, running, None, sent_local=["site-qdrant"]) == []


async def test_a_push_unions_a_local_key(env):
    await _with_service(env, takes_key=False)
    await _build(env, _manifest(local_services=["site-qdrant"]))
    await _deploy(env)
    await env.deployer.push("box", "app", keys={"local:site-qdrant": LOCAL_KEY}, destinations=False,
                            rotate_hook=False)
    await env.deployer.settle()
    assert (await env.store.deployment_get("box", "app"))["local_keys"] == ["site-qdrant"]


async def test_a_push_refuses_a_local_key_the_package_does_not_name(env):
    await _deployed(env)
    with pytest.raises(DeployRefused) as exc:
        await env.deployer.push("box", "app", keys={"local:site-qdrant": LOCAL_KEY}, destinations=False,
                                rotate_hook=False)
    assert exc.value.problems == ["key local:site-qdrant: the package on box does not use it"]
    assert env.host.calls == []
    row = await env.store.deployment_get("box", "app")
    assert row["state"] == "deployed" and row["local_keys"] == []


async def test_a_push_refuses_when_a_service_came_to_take_a_key_never_sent(env):
    await _with_service(env, takes_key=False)
    await _deployed(env, v1={"local_services": ["site-qdrant"]})
    await _with_service(env, takes_key=True)  # the owner ticked "Takes a key" since
    calls = len(env.host.calls)
    with pytest.raises(DeployRefused) as exc:
        await env.deployer.push("box", "app", keys={}, destinations=False, rotate_hook=False)
    assert exc.value.problems == ["missing keys: local:site-qdrant"]
    assert len(env.host.calls) == calls  # nothing sent
    row = await env.store.deployment_get("box", "app")
    assert row["state"] == "deployed" and row["local_keys"] == []
    await env.deployer.push("box", "app", keys={"local:site-qdrant": LOCAL_KEY}, destinations=False,
                            rotate_hook=False)  # carrying it: sent, and recorded
    await env.deployer.settle()
    row = await env.store.deployment_get("box", "app")
    assert row["state"] == "deployed" and row["local_keys"] == ["site-qdrant"]
    await env.deployer.push("box", "app", keys={}, destinations=False, rotate_hook=False)  # sent before: fine
    await env.deployer.settle()
    assert (await env.store.deployment_get("box", "app"))["state"] == "deployed"


# ------------------------------------------------------------------ the whole settings file

NEW_ADDRESS = "127.0.0.1:6344"


async def _move_service(env, address=NEW_ADDRESS, takes_key=False):
    await env.store.deploy_server_service_put(
        "box", {"id": "site-qdrant", "address": address, "takes_key": takes_key})


async def test_update_sends_the_new_address(env):
    await _with_service(env, takes_key=False)
    await _deployed(env, v1={"local_services": ["site-qdrant"]})
    await _move_service(env)
    await _build(env, _manifest(2, local_services=["site-qdrant"]))
    row = await _update(env, 2)
    assert row["version"] == 2
    body = _settings_body(env)
    assert body["settings"]["local_services"]["site-qdrant"]["address"] == NEW_ADDRESS
    assert body["settings"]["local_services_absent"] == []
    assert body["settings"]["teamai"] == {"url": "http://teamai.example:7440", "instance": "box-app"}
    assert body["settings"]["listen"] == [f"127.0.0.1:{row['port']}"]


async def test_update_listens_on_the_tailnet_when_the_row_does(env):
    env.host.answers["info"]["tailnet_ip"] = TAILNET_IP
    row = await _deployed(env, listen_tailnet=True)
    await _build(env, _manifest(2))
    await _update(env, 2)
    assert _settings_body(env)["settings"]["listen"] == [f"127.0.0.1:{row['port']}", f"{TAILNET_IP}:{row['port']}"]


async def test_rollback_writes_the_old_versions_settings(env):
    await _with_service(env, takes_key=False)
    await _deployed(env)  # v1 names no service
    await _build(env, _manifest(2, local_services=["site-qdrant"]))
    env.host.beat = False
    row = await _update(env, 2)
    assert (row["version"], row["error"]) == (1, "v2 sent no heartbeat; rolled back to v1")
    verbs = env.host.verbs()
    assert verbs[-3:] == ["logs", "settings", "switch"] and env.host.calls[-1][0] == ["switch", "app", "1"]
    assert "local_services" in _settings_body(env, 0)["settings"]
    last = _settings_body(env, -1)
    assert set(last) == {"settings"} and "local_services" not in last["settings"]


async def test_rollback_leaves_out_a_service_the_server_no_longer_lists(env):
    await _with_service(env, takes_key=False)
    await _deployed(env, v1={"local_services": ["site-qdrant"]})
    await _build(env, _manifest(2, local_services=["site-qdrant"]))
    env.host.beat = False

    async def drop_entry(verb, stdin):
        if verb[2] == "2":
            await env.store.deploy_server_service_delete("box", "site-qdrant")
        return None

    env.host.on["switch"] = drop_entry
    row = await _update(env, 2)
    assert row["version"] == 1
    assert _settings_body(env, -1)["settings"]["local_services"] == {}


async def test_a_rollback_whose_settings_fail_still_switches(env):
    await _deployed(env)
    await _build(env, _manifest(2))
    env.host.beat = False
    writes = 0

    async def second_fails(verb, stdin):
        nonlocal writes
        writes += 1
        return {"error": "disk full"} if writes == 2 else None

    env.host.on["settings"] = second_fails
    row = await _update(env, 2)
    assert (row["state"], row["version"]) == ("deployed", 1)
    assert row["error"] == "v2 sent no heartbeat; rolled back to v1; the old settings could not be written"
    assert env.host.calls[-1][0] == ["switch", "app", "1"]


async def test_an_update_whose_settings_answer_is_lost_writes_the_old_settings_back(env):
    await _with_service(env, takes_key=False)
    await _deployed(env)  # v1 names no service
    await _build(env, _manifest(2, local_services=["site-qdrant"]))
    writes = 0

    async def first_lost(verb, stdin):
        nonlocal writes
        writes += 1  # recorded by the host: the helper wrote it, then the connection dropped
        return TransportError("could not reach 192.168.1.10:22: Connection reset") if writes == 1 else None

    env.host.on["settings"] = first_lost
    row = await _update(env, 2)
    assert (row["state"], row["version"]) == ("deployed", 1)
    assert row["error"].startswith("update to v2: could not reach")
    assert "switch" not in env.host.verbs()
    assert len(env.host.stdin("settings")) == 2
    assert "local_services" in _settings_body(env, 0)["settings"]  # v2's
    last = _settings_body(env, -1)
    assert set(last) == {"settings"} and "local_services" not in last["settings"]  # v1's back


async def test_an_update_that_fails_before_its_settings_writes_none_back(env):
    await _deployed(env)
    await _build(env, _manifest(2))

    async def refuse(verb, stdin):
        return {"error": "disk full"}

    env.host.on["install"] = refuse
    row = await _update(env, 2)
    assert row["version"] == 1 and "settings" not in env.host.verbs()


async def test_settings_not_written_are_logged_as_an_error_with_the_key_scrubbed(env, caplog):
    caplog.set_level(logging.DEBUG)
    await _deployed(env)

    async def leaks(verb, stdin):
        return RuntimeError(f"boom with {KEY}")

    env.host.on["settings"] = leaks
    row = await env.store.deployment_get("box", "app")
    t = await env.deployer._transport("box")
    ok = await env.deployer._write_settings_of(t, row, {}, O._Scrub([KEY]))
    assert ok is False
    [rec] = [r for r in caplog.records if "settings were not written" in r.getMessage()]
    assert rec.levelno == logging.ERROR
    assert "Traceback" in rec.getMessage() and "RuntimeError" in rec.getMessage()
    assert KEY not in caplog.text and rec.exc_info is None


async def test_push_rewrites_settings(env):
    await _with_service(env, takes_key=False)
    await _deployed(env, v1={"local_services": ["site-qdrant"]})
    await _move_service(env)
    await env.deployer.push("box", "app", keys={}, destinations=False, rotate_hook=False)
    await env.deployer.settle()
    assert env.host.verbs() == ["settings", "restart"]
    body = _settings_body(env)
    assert set(body) == {"settings"}
    assert body["settings"]["local_services"] == {"site-qdrant": {"address": NEW_ADDRESS, "key": False}}


async def _owner_service(env):
    from app.services.catalog import ServiceCatalog
    from app.store.secrets import SecretStore
    local = env.tmp / "local.yaml"
    local.write_text("local_services:\n  site-qdrant: {address: '127.0.0.1:6343', key: QDRANT_KEY}\n")
    env.state.service_catalog = ServiceCatalog(env.tmp / "none.yaml", local)
    env.state.secrets = SecretStore(env.tmp / "secrets.json")
    env.state.secrets.set("QDRANT_KEY", LOCAL_KEY)


async def test_local_deploy_copies_the_key_from_the_owners_store(env, caplog):
    caplog.set_level(logging.DEBUG)
    await _owner_service(env)
    await _build(env, _manifest(local_services=["site-qdrant"]))
    env.host.beat = False
    env.host.answers["logs"] = {"lines": [f"connecting with {LOCAL_KEY}"]}
    inp = await deploy_inputs(env.state, "local", "app", 1)
    await env.deployer.deploy(inp, {"provider:openai": KEY}, None)
    await env.deployer.settle()
    body = _settings_body(env)
    assert body["secrets"]["LOCAL_SERVICE_SITE_QDRANT"] == LOCAL_KEY
    assert body["settings"]["local_services"] == {"site-qdrant": {"address": "127.0.0.1:6343", "key": True}}
    row = await env.store.deployment_get("local", "app")
    assert row["state"] == "failed" and row["log"] == ["connecting with [redacted]"]
    assert LOCAL_KEY not in json.dumps(row) and LOCAL_KEY not in caplog.text
    assert LOCAL_KEY not in repr(env.state.wake.sent) and LOCAL_KEY not in repr(env.state.escalations.lines)


async def test_local_update_and_push_copy_the_key_from_the_owners_store(env):
    await _owner_service(env)
    await _build(env, _manifest(local_services=["site-qdrant"]))
    inp = await deploy_inputs(env.state, "local", "app", 1)
    await env.deployer.deploy(inp, {"provider:openai": KEY}, None)
    await env.deployer.settle()
    _forget(env)
    env.state.secrets.set("QDRANT_KEY", "qd-key-rotated-1234")
    await _build(env, _manifest(2, local_services=["site-qdrant"]))
    inp, _, _ = await O.update_plan(env.state, "local", "app", 2)
    await env.deployer.update(inp, {})
    await env.deployer.settle()
    assert (await env.store.deployment_get("local", "app"))["version"] == 2
    assert _settings_body(env)["secrets"] == {"LOCAL_SERVICE_SITE_QDRANT": "qd-key-rotated-1234"}
    _forget(env)
    await env.deployer.push("local", "app", keys={}, destinations=False, rotate_hook=False)
    await env.deployer.settle()
    assert _settings_body(env)["secrets"] == {"LOCAL_SERVICE_SITE_QDRANT": "qd-key-rotated-1234"}


async def test_deploy_writes_the_folders_into_settings(env):
    await env.store.deploy_server_folder_put("box", {"name": "site-content", "path": "/srv/site/content"})
    await _build(env, _manifest(folders=["site-content"]))
    row = await _deploy(env)
    assert row["state"] == "deployed"
    assert _settings_body(env)["settings"]["folders"] == {"site-content": "/srv/site/content"}
