"""The Deployer's operations against a fake host: the verbs in order, their stdin, the deployment
row's steps and end states, one wake and one bot line per end, and no pasted key kept anywhere."""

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
from app.deployer.transport import Result, TransportError
from app.packager.build import ROOT, archive_path
from app.store.destinations import DestinationStore
from app.store.runs import RunStore
from app.store.webhook_secrets import WebhookSecrets

KEY = "sk-test-123"
WEATHER = "weather-key-9d2a"
DEST_SECRET = "dest-secret-77a1"
INFO = {"helper": 1, "distro": "debian", "python": "3.12.3", "bwrap": True, "passt": True, "linger": True,
        "disk_free_mb": 5000, "tailnet_ip": "100.64.0.9", "ports_in_use": [22]}


class Host:
    """A deploy command: records each verb and its stdin, answers from a script."""

    def __init__(self, store):
        self.store = store
        self.calls: list[tuple[list[str], bytes]] = []
        self.answers = {
            "info": dict(INFO), "install": {"installed": 1}, "settings": {"written": []},
            "switch": {"current": 1, "previous": None}, "rollback": {"current": 1, "previous": None},
            "stop": {"active": False, "current": 1}, "start": {"active": True, "current": 1},
            "restart": {"active": True, "current": 1}, "prune": {"kept": 2, "removed": [1]},
            "remove": {"removed": True, "data_bytes": 0}, "size": {"data_bytes": 4096},
            "runs": {"runs": [{"id": "abc"}]}, "run": {"events": [{"type": "run_started"}]},
            "logs": {"lines": ["log line one", "log line two"]},
        }
        self.beat = True
        self.on: dict = {}

    def verbs(self) -> list[str]:
        return [v[0] for v, _ in self.calls]

    def stdin(self, verb: str) -> list[bytes]:
        return [s for v, s in self.calls if v[0] == verb]

    async def run(self, verb, stdin=b"", timeout=600):
        self.calls.append((list(verb), stdin))
        if verb[0] in self.on:
            answer = await self.on[verb[0]](verb, stdin)
        else:
            answer = self.answers[verb[0]]
        if verb[0] == "switch" and self.beat:
            for row in await self.store.package_instances_list():
                await self.store.package_instance_update(row["name"], last_beat_at=time.time())
        if isinstance(answer, Exception):
            raise answer
        code = 2 if "error" in answer else 0
        return Result(code, json.dumps(answer).encode(), b"")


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

    async def say(self, slug, text):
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


async def _build(env, manifest, models=("openai",)):
    slug, version = manifest["slug"], manifest["package_version"]
    target = archive_path(env.state.settings.data_dir, slug, version)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = yaml.safe_dump({"providers": {p: {"kind": "openai"} for p in models}, "models": []}).encode()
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


def _settings_body(env, n=0) -> dict:
    return json.loads(env.host.stdin("settings")[n])


# ------------------------------------------------------------------------------------------ deploy

async def test_deploy_happy_path_order(env):
    archive = await _build(env, _manifest())
    row = await _deploy(env, listen_tailnet=True)
    assert env.host.verbs()[1:] == ["info", "install", "settings", "switch"]  # [0]: deploy_inputs' info
    assert env.host.calls[2] == (["install", "app", "1"], archive)
    body = _settings_body(env)
    instance = await env.store.package_instance_get("box-app")
    assert instance is not None and instance["version"] == 1
    assert body["settings"] == {
        "listen": [f"127.0.0.1:{row['port']}", f"100.64.0.9:{row['port']}"], "heartbeat_s": 300,
        "teamai": {"url": "http://teamai.example:7440", "instance": "box-app"}, "agents": None,
    }
    assert body["secrets"] == {"TEAMAI_HEALTH": env.state.package_secrets.get("box-app")}
    assert body["hook_secrets"] == {"app-in": env.state.deploy_secrets.get("box/app")}
    assert env.state.deploy_secrets.get("box/app")
    assert body["destinations"] == {} and body["provider_keys"] == {"openai": KEY}
    assert row["state"] == "deployed" and row["step"] == "done" and row["error"] is None
    assert row["port"] == 7450 and row["instance"] == "box-app" and row["version"] == 1
    assert env.state.wake.sent == [("app", "deploy", {"server": "box", "slug": "app", "version": 1,
                                                      "op": "deploy", "ok": True, "error": None})]
    assert env.state.escalations.lines == [("app", "deploy box/app v1: done")]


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
    assert row["state"] == "failed" and row["error"] == "no heartbeat within 120 s"
    assert row["step"] == "waiting for the first heartbeat"
    assert row["log"] == ["log line one", "log line two"]
    assert "remove" not in env.host.verbs()  # files kept
    assert env.state.wake.sent[0][2]["ok"] is False
    assert env.state.escalations.lines == [("app", "deploy box/app v1: failed: no heartbeat within 120 s")]


async def test_connection_drop_mid_deploy_fails_with_step(env):
    await _build(env, _manifest())

    async def drop(verb, stdin):
        return TransportError("could not reach 192.0.2.10:22: Connection reset by peer")

    env.host.on["install"] = drop
    row = await _deploy(env)
    assert row["state"] == "failed" and row["step"] == "installing"
    assert row["error"] == "could not reach 192.0.2.10:22: Connection reset by peer"
    assert "settings" not in env.host.verbs()
    assert len(env.state.wake.sent) == 1 and len(env.state.escalations.lines) == 1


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


async def test_deploy_needs_every_key(env):
    await _build(env, _manifest(secrets=["WEATHER_KEY"]))
    inp = await deploy_inputs(env.state, "box", "app", 1)
    with pytest.raises(DeployRefused) as exc:
        await env.deployer.deploy(inp, {"provider:openai": KEY}, None)
    assert exc.value.problems == ["missing keys: secret:WEATHER_KEY"]
    assert await env.store.deployment_get("box", "app") is None


async def test_deploy_sends_secrets_destinations_and_agents(env):
    env.state.destinations.put("out", "https://hooks.example/in", DEST_SECRET)
    await _build(env, _manifest(secrets=["WEATHER_KEY"], destinations=["out"],
                                agents={"steps": ["s"], "boxes": [], "profiles": [], "actions_offered": []}),
                 models=("openai", "mistral"))
    agents = {"provider": "mistral", "model": "mistral-large"}
    row = await _deploy(env, keys={"provider:openai": KEY, "provider:mistral": "mk-1", "secret:WEATHER_KEY": WEATHER},
                        agents=agents)
    body = _settings_body(env)
    assert body["provider_keys"] == {"openai": KEY, "mistral": "mk-1"}
    assert body["secrets"]["WEATHER_KEY"] == WEATHER
    assert body["destinations"] == {"out": {"url": "https://hooks.example/in", "secret": DEST_SECRET}}
    assert body["settings"]["agents"] == agents
    assert row["agents"] == agents and row["state"] == "deployed"


@pytest.mark.parametrize("fail", [False, True])
async def test_pasted_keys_are_kept_nowhere(env, caplog, fail):
    caplog.set_level(logging.DEBUG)
    await _build(env, _manifest(secrets=["WEATHER_KEY"]))
    if fail:
        async def echo(verb, stdin):  # a host error that quotes what it was sent
            return {"error": f"bad settings: {stdin.decode()}"}

        env.host.on["settings"] = echo
        env.host.answers["logs"] = {"lines": [f"started with {KEY}"]}
    row = await _deploy(env, keys={"provider:openai": KEY, "secret:WEATHER_KEY": WEATHER})
    assert row["state"] == ("failed" if fail else "deployed")
    assert KEY.encode() in env.host.stdin("settings")[0]  # the host gets it, through stdin only
    for value in (KEY, WEATHER):
        assert value not in json.dumps(row)
        assert value not in json.dumps(await env.store.deployments_list())
        assert value not in caplog.text
        assert value not in repr(env.state.wake.sent) and value not in repr(env.state.escalations.lines)
        assert value not in repr(env.deployer.__dict__)
        for f in env.tmp.rglob("*"):
            if f.is_file():
                assert value.encode() not in f.read_bytes(), f
        for verb, _ in env.host.calls:
            assert value not in " ".join(verb)


# ------------------------------------------------------------------------------------------ update

async def _deployed(env, **kw):
    await _build(env, _manifest(**kw.pop("v1", {})))
    row = await _deploy(env, **kw)
    assert row["state"] == "deployed"
    env.host.calls.clear()
    env.state.wake.sent.clear()
    env.state.escalations.lines.clear()
    return row


async def test_update_moves_instance_and_prunes(env):
    await _deployed(env)
    await _build(env, _manifest(2, providers=["openai", "anthropic"]))
    inp, _, ask = await O.update_plan(env.state, "box", "app", 2)
    assert ask == ["provider:anthropic"]
    await env.deployer.update(inp, {"provider:anthropic": "ak-1", "provider:openai": "not-sent"})
    await env.deployer.settle()
    assert env.host.verbs() == ["info", "install", "settings", "switch", "prune"]  # info: update_plan's
    assert env.host.calls[1][0] == ["install", "app", "2"] and env.host.calls[4][0] == ["prune", "app", "2"]
    assert _settings_body(env) == {"provider_keys": {"anthropic": "ak-1"}}
    instance = await env.store.package_instance_get("box-app")
    assert instance["version"] == 2
    row = await env.store.deployment_get("box", "app")
    assert (row["state"], row["version"], row["previous"], row["error"]) == ("deployed", 2, 1, None)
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
    assert env.host.verbs() == ["info", "install", "switch", "logs", "rollback"]
    instance = await env.store.package_instance_get("box-app")
    assert instance["version"] == 1
    row = await env.store.deployment_get("box", "app")
    error = "v2 sent no heartbeat; rolled back to v1"
    assert (row["state"], row["version"], row["error"]) == ("deployed", 1, error)
    assert env.state.wake.sent[0][2]["ok"] is False and env.state.wake.sent[0][2]["error"] == error
    assert env.state.escalations.lines == [("app", f"deploy box/app v2: failed: {error}")]


async def test_update_asks_only_for_keys_the_running_one_lacks(env):
    agents = {"provider": "mistral", "model": "m"}
    shipped = ("openai", "mistral")
    a = {"steps": ["s"], "boxes": [], "profiles": [], "actions_offered": []}
    await _build(env, _manifest(agents=a), models=shipped)
    await _deploy(env, keys={"provider:openai": KEY, "provider:mistral": "mk"}, agents=agents)
    await _build(env, _manifest(2, agents=a, secrets=["NEW"]), models=shipped)
    inp, text, ask = await O.update_plan(env.state, "box", "app", 2)
    assert "provider:mistral" in inp.keys_needed  # the running agents' provider is passed through
    assert ask == ["secret:NEW"]
    assert "keys added: secret:NEW" in text and "provider:mistral" not in text.split("Changes")[1]
    with pytest.raises(DeployRefused) as exc:
        await env.deployer.update(inp, {})
    assert exc.value.problems == ["missing keys: secret:NEW"]


# ---------------------------------------------------------------------------------- push, remove

async def test_push_sends_only_given_keys(env):
    await _deployed(env, v1={"secrets": ["WEATHER_KEY"]}, keys={"provider:openai": KEY, "secret:WEATHER_KEY": WEATHER})
    old_hook = env.state.deploy_secrets.get("box/app")
    await env.deployer.push("box", "app", keys={"secret:WEATHER_KEY": "new-weather"}, destinations=False,
                            rotate_hook=False)
    await env.deployer.settle()
    assert env.host.verbs() == ["settings", "restart"]
    assert _settings_body(env) == {"secrets": {"WEATHER_KEY": "new-weather"}}
    assert env.state.deploy_secrets.get("box/app") == old_hook
    assert (await env.store.deployment_get("box", "app"))["state"] == "deployed"
    assert env.state.escalations.lines == [("app", "deploy box/app v1: done")]
    assert env.state.wake.sent[0][2]["op"] == "push"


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
