"""What a deploy needs: the keys to paste, the destinations rewritten for the server, the port and
instance name, and the approval text. No value of any secret ever shows in a summary or a repr."""

import hashlib
import io
import socket
import tarfile
from types import SimpleNamespace

import pytest
import yaml

from app.deployer import inputs as I
from app.deployer.inputs import DeployRefused, deploy_inputs, running_keys, summary
from app.deployer.transport import TransportError
from app.deployer.settings import DeploySecrets
from app.packager.build import ROOT, archive_path
from app.store.destinations import DestinationStore
from app.store.runs import RunStore

SECRET = "dest-secret-6f1c0e9a"


@pytest.fixture
async def state(tmp_path, monkeypatch):
    store = RunStore(tmp_path / "runs.sqlite")
    await store.open()
    s = SimpleNamespace(
        run_store=store,
        settings=SimpleNamespace(port=7440, data_dir=tmp_path / "data", tokens_dir=tmp_path / "tokens"),
        destinations=DestinationStore(tmp_path / "tokens" / "destinations.json"),
        deploy_secrets=DeploySecrets(tmp_path / "tokens" / "deploy-hook-secrets.json"),
    )
    s.info = {"ports_in_use": [22]}

    async def fake_info(state, server):
        if isinstance(state.info, Exception):
            raise state.info
        return state.info

    monkeypatch.setattr(I, "server_info", fake_info)
    await store.deploy_server_put({"name": "box", "address": "192.0.2.10", "port": 22, "state": "connected",
                                   "teamai_url": "http://teamai.example:7440", "helper": 1, "created_at": 1.0})
    yield s
    await store.close()


def _manifest(**kw):
    m = {
        "slug": "app", "package_version": 1, "webhook": "app",
        "nodes": [{"path": "a", "type": "llm_call"}, {"path": "b", "type": "webhook_post"}],
        "services": [{"id": "weather", "sites": ["api.weather.example"]}],
        "secrets": [], "providers": [], "destinations": [],
        "agents": {"steps": [], "boxes": [], "profiles": [], "actions_offered": []},
    }
    m.update(kw)
    return m


async def _build(state, manifest, models=("openai",)):
    slug, version = manifest["slug"], manifest["package_version"]
    target = archive_path(state.settings.data_dir, slug, version)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = yaml.safe_dump({"providers": {p: {"kind": "openai"} for p in models}, "models": []}).encode()
    with tarfile.open(target, "w:gz") as tar:
        info = tarfile.TarInfo(f"{ROOT}/config/models.yaml")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    await state.run_store.package_add(SimpleNamespace(slug=slug, version=version, revision=1, built_at=1.0,
                                                      size=target.stat().st_size, manifest=manifest))


async def _refused(coro) -> list[str]:
    with pytest.raises(DeployRefused) as exc:
        await coro
    return exc.value.problems


async def test_keys_list(state):
    await _build(state, _manifest(providers=["openai", "anthropic"], secrets=["WEATHER_KEY"],
                                  agents={"steps": ["s"], "boxes": [], "profiles": [], "actions_offered": []}),
                 models=("openai", "mistral"))
    inp = await deploy_inputs(state, "box", "app", 1, agents_provider="mistral")
    assert inp.keys_needed == ["provider:anthropic", "provider:mistral", "provider:openai", "secret:WEATHER_KEY"]
    assert inp.agent_providers == ["mistral", "openai"]
    inp = await deploy_inputs(state, "box", "app", 1, agents_provider="openai")  # de-duplicated
    assert inp.keys_needed == ["provider:anthropic", "provider:openai", "secret:WEATHER_KEY"]


async def test_no_agents_no_agent_providers(state):
    await _build(state, _manifest(providers=["openai"]))
    inp = await deploy_inputs(state, "box", "app", 1, agents_provider="openai")
    assert inp.agent_providers == []
    assert inp.keys_needed == ["provider:openai"]


async def test_agents_need_a_shipped_provider(state):
    await _build(state, _manifest(agents={"steps": [], "boxes": ["x"], "profiles": [], "actions_offered": []}))
    assert len(await _refused(deploy_inputs(state, "box", "app", 1))) == 1
    problems = await _refused(deploy_inputs(state, "box", "app", 1, agents_provider="ghost"))
    assert len(problems) == 1 and "ghost" in problems[0]


async def test_no_such_build(state):
    assert await _refused(deploy_inputs(state, "box", "app", 3)) == ["package app v3: no such build"]


async def test_unreadable_build(state):
    await _build(state, _manifest())
    archive_path(state.settings.data_dir, "app", 1).write_bytes(b"not a tar")
    assert await _refused(deploy_inputs(state, "box", "app", 1)) == ["package app v1: the build file cannot be read"]


async def test_missing_destination_refused(state):
    await _build(state, _manifest(destinations=["ghost"]))
    assert await _refused(deploy_inputs(state, "box", "app", 1)) == [
        "destination ghost: not in Settings → Webhooks → Destinations"]


async def test_teamai_own_destination_is_rewritten(state):
    state.destinations.put("me", "http://127.0.0.1:7440/hooks/inbox?x=1", SECRET)
    state.destinations.put("host", f"http://{socket.gethostname()}:7440/hooks/two", SECRET)
    state.destinations.put("far", "https://hooks.example/in", SECRET)
    await _build(state, _manifest(destinations=["far", "host", "me"]))
    inp = await deploy_inputs(state, "box", "app", 1)
    assert inp.destinations == {
        "me": {"url": "http://teamai.example:7440/hooks/inbox?x=1", "secret": SECRET},
        "host": {"url": "http://teamai.example:7440/hooks/two", "secret": SECRET},
        "far": {"url": "https://hooks.example/in", "secret": SECRET},
    }
    local = await deploy_inputs(state, "local", "app", 1)
    assert local.destinations["me"]["url"] == "http://127.0.0.1:7440/hooks/inbox?x=1"


async def test_other_local_destination_refused(state):
    state.destinations.put("lan", "http://10.0.0.5:9000/in", SECRET)
    state.destinations.put("otherport", "http://127.0.0.1:9999/in", SECRET)
    await _build(state, _manifest(destinations=["lan", "otherport"]))
    assert await _refused(deploy_inputs(state, "box", "app", 1)) == [
        "destination lan: 10.0.0.5 is reachable only from this machine",
        "destination otherport: 127.0.0.1 is reachable only from this machine",
    ]
    assert (await deploy_inputs(state, "local", "app", 1)).destinations["lan"]["url"] == "http://10.0.0.5:9000/in"


async def test_tailnet_destination_kept_for_a_tailnet_server(state):
    state.destinations.put("tn", "https://sink.example.ts.net/in", SECRET)
    state.destinations.put("cg", "http://100.100.1.2:8080/in", SECRET)
    await _build(state, _manifest(destinations=["cg", "tn"]))
    assert len(await _refused(deploy_inputs(state, "box", "app", 1))) == 2
    await state.run_store.deploy_server_update("box", address="box.example.ts.net")
    inp = await deploy_inputs(state, "box", "app", 1)
    assert inp.destinations["tn"]["url"] == "https://sink.example.ts.net/in"
    await state.run_store.deploy_server_update("box", address="100.64.0.7")
    inp = await deploy_inputs(state, "box", "app", 1)
    assert inp.destinations["cg"]["url"] == "http://100.100.1.2:8080/in"


async def test_missing_teamai_url_refused(state):
    await state.run_store.deploy_server_update("box", teamai_url=None)
    state.destinations.put("me", "http://localhost:7440/hooks/inbox", SECRET)
    await _build(state, _manifest(destinations=["me"]))
    assert await _refused(deploy_inputs(state, "box", "app", 1)) == [
        "server box: set TeamAI's address for this server first"]


async def test_remote_deploy_needs_teamai_url(state):
    await state.run_store.deploy_server_update("box", teamai_url=None)
    await _build(state, _manifest())  # no destination: the health posts still need the address
    assert await _refused(deploy_inputs(state, "box", "app", 1)) == [
        "server box: set TeamAI's address for this server first"]
    assert (await deploy_inputs(state, "local", "app", 1)).server == "local"  # loopback


async def test_unknown_server_refused(state):
    await _build(state, _manifest())
    assert await _refused(deploy_inputs(state, "nobox", "app", 1)) == ["server nobox: no such server"]


async def test_unreachable_server_is_a_transport_error(state):
    # Not a refusal: the server may be down only for a while (a proposal stays pending).
    await _build(state, _manifest())
    state.info = TransportError("box is not connected")
    with pytest.raises(TransportError, match="^box is not connected$"):
        await deploy_inputs(state, "box", "app", 1)
    state.info = TransportError("the deploy command answered something else")
    with pytest.raises(TransportError, match="^server box: the deploy command answered something else$"):
        await deploy_inputs(state, "box", "app", 1)


async def test_own_webhook_rewrite_edges(state):
    state.destinations.put("v6", "http://[::1]:7440/hooks/six", SECRET)
    state.destinations.put("dots", "http://127.0.0.1.evil.example:7440/hooks/x", SECRET)
    state.destinations.put("user", "http://localhost@evil.example:7440/hooks/x", SECRET)
    await _build(state, _manifest(destinations=["dots", "user", "v6"]))
    await state.run_store.deploy_server_update("box", teamai_url="https://teamai.example/base/")
    inp = await deploy_inputs(state, "box", "app", 1)
    assert inp.destinations["v6"]["url"] == "https://teamai.example/base/hooks/six"
    assert inp.destinations["dots"]["url"] == "http://127.0.0.1.evil.example:7440/hooks/x"
    assert inp.destinations["user"]["url"] == "http://localhost@evil.example:7440/hooks/x"


async def test_own_port_outside_hooks_or_no_port_refused(state):
    state.destinations.put("api", "http://127.0.0.1:7440/api/workflows", SECRET)
    state.destinations.put("noport", "http://localhost/hooks/x", SECRET)
    await _build(state, _manifest(destinations=["api", "noport"]))
    assert await _refused(deploy_inputs(state, "box", "app", 1)) == [
        "destination api: 127.0.0.1 is reachable only from this machine",
        "destination noport: localhost is reachable only from this machine",
    ]


async def test_tailnet_ipv6_destination_kept(state):
    state.destinations.put("v6", "http://[fd7a:115c:a1e0::5]:8080/in", SECRET)
    await _build(state, _manifest(destinations=["v6"]))
    assert len(await _refused(deploy_inputs(state, "box", "app", 1))) == 1
    await state.run_store.deploy_server_update("box", address="fd7a:115c:a1e0::1")
    assert (await deploy_inputs(state, "box", "app", 1)).destinations["v6"]["url"] == "http://[fd7a:115c:a1e0::5]:8080/in"


async def test_port_skips_used_ones(state):
    await _build(state, _manifest())
    await state.run_store.deployment_put({"server": "box", "slug": "other", "version": 1, "port": 7450,
                                          "state": "deployed"})
    await state.run_store.deployment_put({"server": "elsewhere", "slug": "x", "version": 1, "port": 7452,
                                          "state": "deployed"})
    state.info = {"ports_in_use": [22, 7451]}
    inp = await deploy_inputs(state, "box", "app", 1)
    assert inp.port == 7452
    await state.run_store.deployment_put({"server": "box", "slug": "app", "version": 1, "port": 7460,
                                          "state": "deployed"})
    state.info = {"ports_in_use": [7460]}  # its own running service listens there
    assert (await deploy_inputs(state, "box", "app", 1)).port == 7460


async def test_no_free_port_refused(state):
    await _build(state, _manifest())
    state.info = {"ports_in_use": list(range(7450, 65536))}
    assert await _refused(deploy_inputs(state, "box", "app", 1)) == ["server box: no free port from 7450"]


async def test_instance_names_never_clash(state):
    for name in ("box-a", "box"):
        await state.run_store.deploy_server_put({"name": name, "address": "192.0.2.12", "port": 22,
                                                 "state": "connected", "teamai_url": "http://teamai.example:7440", "helper": 1,
                                                 "created_at": 1.0})
    await _build(state, _manifest(slug="pp"))
    await _build(state, _manifest(slug="a-pp"))
    await state.run_store.package_instance_add("box-a-pp", "pp", 1, 1.0)
    await state.run_store.deployment_put({"server": "box-a", "slug": "pp", "version": 1, "port": 7450,
                                          "instance": "box-a-pp", "state": "deployed"})
    assert (await deploy_inputs(state, "box-a", "pp", 1)).instance == "box-a-pp"  # its own
    assert await _refused(deploy_inputs(state, "box", "a-pp", 1)) == [
        "instance box-a-pp already exists for something else: rename the server or the package"]


async def test_instance_name_and_hook_secret(state):
    await _build(state, _manifest())
    inp = await deploy_inputs(state, "box", "app", 1)
    assert inp.instance == "box-app"
    assert inp.hook_secret_new is True
    state.deploy_secrets.set("box/app", "s")
    assert (await deploy_inputs(state, "box", "app", 1)).hook_secret_new is False


async def test_long_instance_name_hashed(state):
    await state.run_store.deploy_server_put({"name": "a-long-server-nm", "address": "192.0.2.11", "port": 22,
                                             "state": "connected", "teamai_url": "http://teamai.example:7440", "helper": 1,
                                             "created_at": 1.0})
    await _build(state, _manifest(slug="a-rather-long-package-slug"))
    inp = await deploy_inputs(state, "a-long-server-nm", "a-rather-long-package-slug", 1)
    digest = hashlib.sha256(b"a-long-server-nm/a-rather-long-package-slug").hexdigest()[:8]
    assert inp.instance == f"a-long-ser-{digest}"
    assert len(inp.instance) <= 24


async def test_summary_lists_changes(state):
    old = _manifest(nodes=[{"path": "a", "type": "llm_call"}, {"path": "gone", "type": "text"}],
                    services=[{"id": "weather", "sites": ["api.weather.example", "old.example"]}],
                    providers=["openai"], secrets=["OLD_KEY"])
    state.destinations.put("far", "https://hooks.example/in", SECRET)
    await _build(state, _manifest(package_version=2, providers=["openai"], secrets=["WEATHER_KEY"],
                                  destinations=["far"],
                                  services=[{"id": "weather", "sites": ["api.weather.example", "new.example"]}]))
    inp = await deploy_inputs(state, "box", "app", 2)
    text = summary(inp, old)
    lines = text.splitlines()
    assert "server: box (192.0.2.10)" in lines
    assert "package: app v2" in lines
    assert "sites: api.weather.example, new.example" in lines
    assert "keys: provider:openai, secret:WEATHER_KEY" in lines
    assert "destinations: far (hooks.example)" in lines
    changes = lines[lines.index("Changes from v1:"):]
    assert "nodes added: b (webhook_post)" in " | ".join(changes)
    assert any(line.strip() == "nodes removed: gone (text)" for line in changes)
    assert any(line.strip() == "sites added: new.example" for line in changes)
    assert any(line.strip() == "sites removed: old.example" for line in changes)
    assert any(line.strip() == "keys added: secret:WEATHER_KEY" for line in changes)
    assert any(line.strip() == "keys removed: secret:OLD_KEY" for line in changes)
    assert "Changes from" not in summary(inp, None)


async def test_summary_has_no_secret_values(state):
    state.destinations.put("far", "https://hooks.example/in", SECRET)
    await _build(state, _manifest(providers=["openai"], secrets=["WEATHER_KEY"], destinations=["far"]))
    inp = await deploy_inputs(state, "box", "app", 1)
    assert not hasattr(inp, "keys")  # pasted keys travel only as the operation's own argument
    for text in (str(inp), repr(inp), summary(inp, None), summary(inp, _manifest())):
        assert SECRET not in text
    assert "far" in repr(inp) and "provider:openai" in repr(inp)


async def test_summary_asks_for_the_agents_new_key(state):
    steps = {"steps": ["s"], "boxes": [], "profiles": [], "actions_offered": []}
    await _build(state, _manifest(package_version=2, agents=steps), models=("mistral",))
    inp = await deploy_inputs(state, "box", "app", 2, agents_provider="mistral")
    changes = summary(inp, _manifest()).split("Changes from v1:")[1]
    assert "keys added: provider:mistral" in changes
    old = _manifest(agents=steps)
    assert running_keys(old, "mistral") == {"provider:mistral"}
    assert running_keys(old, None) == set()
    assert "provider:mistral" not in summary(inp, old, "mistral").split("Changes from v1:")[1]



@pytest.mark.parametrize("bad", [[22, "x"], "22", [True], {"a": 1}, [1.5]])
async def test_ports_in_use_of_the_wrong_type_is_not_understood(state, bad):
    from app.deployer.transport import TransportError
    await _build(state, _manifest())
    state.info = {"ports_in_use": bad}
    with pytest.raises(TransportError, match="^box sent an answer TeamAI does not understand$"):
        await deploy_inputs(state, "box", "app", 1)


# ------------------------------------------------------------------------------------ local services

async def _server_services(state, *entries):
    for e in entries:
        await state.run_store.deploy_server_service_put("box", e)


async def test_deploy_refused_naming_every_missing_service(state):
    await _build(state, _manifest(local_services=["site-engine", "site-qdrant"]))
    problems = await _refused(deploy_inputs(state, "box", "app", 1, reach=False))
    assert "service site-engine: not in server box's services (Settings → Deployed)" in problems
    assert "service site-qdrant: not in server box's services (Settings → Deployed)" in problems


async def test_a_listed_service_with_a_key_is_asked_for(state):
    await _build(state, _manifest(local_services=["site-qdrant", "embed"]))
    await _server_services(state, {"id": "site-qdrant", "address": "127.0.0.1:6343", "takes_key": True},
                           {"id": "embed", "address": "127.0.0.1:5368"})
    inp = await deploy_inputs(state, "box", "app", 1, reach=False)
    assert "local:site-qdrant" in inp.keys_needed and "local:embed" not in inp.keys_needed
    assert inp.local_services["site-qdrant"] == {"address": "127.0.0.1:6343", "key": True}


async def test_an_absent_service_needs_nothing(state):
    await _build(state, _manifest(local_services=["teamai-qdrant"]))
    await _server_services(state, {"id": "teamai-qdrant", "absent": True})
    inp = await deploy_inputs(state, "box", "app", 1, reach=False)
    assert inp.local_absent == ["teamai-qdrant"] and "local:teamai-qdrant" not in inp.keys_needed
    assert inp.local_services == {}


async def test_this_machine_asks_no_local_key_and_reports_a_missing_one(state, tmp_path):
    from app.deployer import servers
    from app.services.catalog import ServiceCatalog
    from app.store.secrets import SecretStore
    local = tmp_path / "local.yaml"
    local.write_text("local_services:\n  site-qdrant: {address: '127.0.0.1:6343', key: QDRANT_KEY}\n")
    state.service_catalog = ServiceCatalog(tmp_path / "none.yaml", local)
    state.secrets = SecretStore(tmp_path / "secrets.json")
    await _build(state, _manifest(local_services=["site-qdrant", "gone"]))
    problems = await _refused(deploy_inputs(state, servers.LOCAL, "app", 1, reach=False))
    assert problems == ["service gone: not in Settings → Services", "add a key for site-qdrant in Settings → Services"]
    await _build(state, _manifest(package_version=2, local_services=["site-qdrant"]))
    state.secrets.set("LOCAL_SERVICE_SITE_QDRANT", "k" * 20)  # not where Settings saves it
    assert await _refused(deploy_inputs(state, servers.LOCAL, "app", 2, reach=False)) == [
        "add a key for site-qdrant in Settings → Services"]
    state.secrets.set("QDRANT_KEY", "k" * 20)  # the catalog entry's own key name
    inp = await deploy_inputs(state, servers.LOCAL, "app", 2, reach=False)
    assert not [k for k in inp.keys_needed if k.startswith("local:")]


# ------------------------------------------------------------------------------------ server folders

async def test_deploy_refused_for_a_folder_the_server_lacks(state):
    await _build(state, _manifest(folders=["site-content"]))
    problems = await _refused(deploy_inputs(state, "box", "app", 1, reach=False))
    assert "folder site-content: not in server box's folders (Settings → Deployed)" in problems


async def test_a_listed_folder_is_resolved(state):
    await _build(state, _manifest(folders=["site-content"]))
    await state.run_store.deploy_server_folder_put("box", {"name": "site-content", "path": "/srv/site/content"})
    inp = await deploy_inputs(state, "box", "app", 1, reach=False)
    assert inp.folders == {"site-content": "/srv/site/content"}


async def test_another_server_with_the_same_folder_name_is_fine(state):
    # the Storage names "srv"; the package is deployed to "box", which lists the folder itself
    await _build(state, _manifest(folders=["site-content"]))
    await state.run_store.deploy_server_folder_put("box", {"name": "site-content", "path": "/srv/other"})
    inp = await deploy_inputs(state, "box", "app", 1, reach=False)
    assert inp.folders == {"site-content": "/srv/other"}


async def test_local_target_refuses_server_folders(state):
    from app.deployer import servers
    await _build(state, _manifest(folders=["site-content"]))
    problems = await _refused(deploy_inputs(state, servers.LOCAL, "app", 1, reach=False))
    assert "this machine has no server folders: deploy this package to a server" in problems
