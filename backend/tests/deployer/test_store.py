"""Servers and deployments in the store, and the deployer's settings files."""

import asyncio
import stat

import pytest

from app.deployer.settings import DeployerSettings, DeploySecrets
from app.main import create_app
from app.store.runs import RunStore
from app.store.webhook_secrets import WebhookSecrets
from fastapi.testclient import TestClient


@pytest.fixture
async def store(tmp_path):
    s = RunStore(tmp_path / "runs.sqlite")
    await s.open()
    yield s
    await s.close()


def _server(name="box", **kw):
    return {"name": name, "address": "192.0.2.10", "port": 22, "state": "new", "host_key": None,
            "fingerprint": None, "teamai_url": None, "helper": 0, "created_at": 1.0, **kw}


def _dep(server="box", slug="app", **kw):
    return {"server": server, "slug": slug, "version": 1, "previous": None, "port": 9001, "listen_tailnet": False,
            "instance": None, "agents": {"provider": "p", "model": "m"}, "state": "deployed", "step": None,
            "error": None, "log": ["a"], "updated_at": 5.0, "healthy_version": None, "local_keys": [], **kw}


async def test_server_round_trip(store):
    assert await store.deploy_server_get("box") is None
    await store.deploy_server_put(_server())
    await store.deploy_server_put(_server("alpha"))
    assert await store.deploy_server_get("box") == _server()
    assert [s["name"] for s in await store.deploy_servers_list()] == ["alpha", "box"]
    await store.deploy_server_update("box", state="connected", fingerprint="SHA256:x")
    assert await store.deploy_server_get("box") == _server(state="connected", fingerprint="SHA256:x")
    with pytest.raises(ValueError):
        await store.deploy_server_update("box", bogus="x")
    assert await store.deploy_server_delete("box") is True
    assert await store.deploy_server_delete("box") is False


async def test_deployment_round_trip(store):
    await store.deployment_put(_dep(slug="b"))
    await store.deployment_put(_dep(slug="a"))
    await store.deployment_put(_dep(server="aaa", slug="z"))
    assert await store.deployment_get("box", "a") == _dep(slug="a", listen_tailnet=0)
    assert [(d["server"], d["slug"]) for d in await store.deployments_list()] == [("aaa", "z"), ("box", "a"), ("box", "b")]
    assert [d["slug"] for d in await store.deployments_list("box")] == ["a", "b"]
    await store.deployment_update("box", "a", state="updating", step="copy", log=["a", "b"], listen_tailnet=True)
    got = await store.deployment_get("box", "a")
    assert got["updated_at"] > 5.0  # refreshed when not given
    got["updated_at"] = 5.0
    assert got == _dep(slug="a", state="updating", step="copy", log=["a", "b"], listen_tailnet=1)
    await store.deployment_update("box", "a", updated_at=7.0)
    assert (await store.deployment_get("box", "a"))["updated_at"] == 7.0
    with pytest.raises(ValueError):
        await store.deployment_update("box", "a", bogus="x")
    assert await store.deployment_delete("box", "a") is True
    assert await store.deployment_get("box", "a") is None
    assert await store.deployment_delete("box", "a") is False


async def test_server_with_deployments_cannot_be_deleted(store):
    await store.deploy_server_put(_server())
    await store.deployment_put(_dep())
    with pytest.raises(ValueError):
        await store.deploy_server_delete("box")
    assert await store.deploy_server_get("box") is not None
    await store.deployment_delete("box", "app")
    assert await store.deploy_server_delete("box") is True


async def test_interrupted_operations_fail_on_start(store):
    for i, state in enumerate(("deploying", "updating", "pushing", "removing", "deployed", "stopped", "failed",
                               "stopping", "starting")):
        await store.deployment_put(_dep(slug=f"s{i}", state=state, error="old" if state == "failed" else None))
    assert await store.deployments_interrupted() == 6
    rows = {d["slug"]: d for d in await store.deployments_list()}
    for i in (0, 1, 2, 3, 7, 8):
        assert rows[f"s{i}"]["state"] == "failed"
    for i in (0, 1, 3):
        assert rows[f"s{i}"]["error"] == "TeamAI stopped during the operation"
    assert rows["s2"]["error"] == "TeamAI stopped during the operation (a settings push): start it again"
    for i in (7, 8):
        assert rows[f"s{i}"]["error"] == "TeamAI stopped during the operation: stop or start it again"
    assert (rows["s4"]["state"], rows["s5"]["state"]) == ("deployed", "stopped")
    assert rows["s6"]["error"] == "old"
    assert await store.deployments_interrupted() == 0


async def test_ports_per_server(store):
    await store.deployment_put(_dep(slug="a", port=9001))
    await store.deployment_put(_dep(slug="b", port=9002))
    await store.deployment_put(_dep(server="other", slug="a", port=9001))
    await store.deployment_put(_dep(server="other", slug="c", port=None))
    assert await store.deploy_ports("box") == {9001, 9002}
    assert await store.deploy_ports("other") == {9001}
    assert await store.deploy_ports("none") == set()


def test_listener_settings_default_off(tmp_path):
    s = DeployerSettings(tmp_path / "t" / "deployer.json")
    assert s.listener() == {"enabled": False, "port": None}
    s.set_listener(True, 7450)
    assert DeployerSettings(s.path).listener() == {"enabled": True, "port": 7450}
    assert stat.S_IMODE(s.path.stat().st_mode) == 0o600
    s.set_listener(False, None)
    assert s.listener() == {"enabled": False, "port": None}


def test_deploy_secrets_keyed_by_server_and_slug(tmp_path):
    secrets = DeploySecrets(tmp_path / "deploy-hook-secrets.json")
    secrets.set("box/app", "s3")
    assert secrets.get("box/app") == "s3" and secrets.get("box/other") is None
    secrets.delete("box/app")
    assert secrets.get("box/app") is None


def test_corrupt_settings_file_reads_as_off(tmp_path):
    path = tmp_path / "deployer.json"
    path.write_text("{not json")
    assert DeployerSettings(path).listener() == {"enabled": False, "port": None}
    path.write_text("[1]")
    assert DeployerSettings(path).listener() == {"enabled": False, "port": None}


def test_one_private_writer(tmp_path):
    from app.store.private_file import write_private_json
    path = tmp_path / "d" / "x.json"
    write_private_json(path, {"a": 1})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    WebhookSecrets(tmp_path / "w.json").set("n", "v")
    assert stat.S_IMODE((tmp_path / "w.json").stat().st_mode) == 0o600


def test_start_fails_deployments_left_in_flight(settings):
    async def seed():
        s = RunStore(settings.data_dir / "runs.sqlite")
        await s.open()
        await s.deployment_put(_dep(slug="mid", state="deploying"))
        await s.deployment_put(_dep(slug="ok", state="deployed"))
        await s.close()
    asyncio.run(seed())
    with TestClient(create_app(settings)) as c:
        got = c.portal.call(c.app.state.run_store.deployment_get, "box", "mid")
        ok = c.portal.call(c.app.state.run_store.deployment_get, "box", "ok")
    assert (got["state"], got["error"]) == ("failed", "TeamAI stopped during the operation")
    assert ok["state"] == "deployed"


async def test_healthy_version_round_trip(store):
    await store.deployment_put(_dep(healthy_version=3))
    assert (await store.deployment_get("box", "app"))["healthy_version"] == 3
    await store.deployment_update("box", "app", healthy_version=4)
    assert (await store.deployment_get("box", "app"))["healthy_version"] == 4


async def test_an_older_database_gains_healthy_version(tmp_path):
    import sqlite3
    path = tmp_path / "runs.sqlite"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE deployments (server TEXT NOT NULL, slug TEXT NOT NULL, version INTEGER NOT NULL,"
               " previous INTEGER, port INTEGER, listen_tailnet INTEGER NOT NULL DEFAULT 0, instance TEXT,"
               " agents TEXT, state TEXT NOT NULL, step TEXT, error TEXT, log TEXT NOT NULL DEFAULT '[]',"
               " updated_at REAL NOT NULL, PRIMARY KEY(server, slug))")
    db.execute("INSERT INTO deployments (server, slug, version, state, updated_at) VALUES ('box', 'old', 2, 'deployed', 1.0)")
    db.commit()
    db.close()
    s = RunStore(path)
    await s.open()
    try:
        assert (await s.deployment_get("box", "old"))["healthy_version"] is None
        await s.deployment_update("box", "old", healthy_version=2)
        assert (await s.deployment_get("box", "old"))["healthy_version"] == 2
    finally:
        await s.close()


async def test_services_round_trip_and_go_with_the_server(store):
    await store.deploy_server_put(_server("srv"))
    await store.deploy_server_service_put("srv", {"id": "b", "address": "127.0.0.1:2", "takes_key": True, "absent": False})
    await store.deploy_server_service_put("srv", {"id": "a", "address": None, "takes_key": False, "absent": True})
    assert [e["id"] for e in await store.deploy_server_services("srv")] == ["a", "b"]
    await store.deploy_server_service_put("srv", {"id": "b", "address": "127.0.0.1:3", "takes_key": False, "absent": False})
    assert (await store.deploy_server_services("srv"))[1]["address"] == "127.0.0.1:3"   # one entry per id
    assert (await store.deploy_server_services("srv"))[0]["absent"] is True
    assert await store.deploy_server_service_delete("srv", "a") is True
    assert await store.deploy_server_service_delete("srv", "a") is False
    await store.deploy_server_delete("srv")
    assert await store.deploy_server_services("srv") == []


async def test_deployment_local_keys_are_a_list_and_migrate(store):
    await store.deployment_put(_dep(slug="a"))
    await store.deployment_update("box", "a", local_keys=["site-qdrant"])
    assert (await store.deployment_get("box", "a"))["local_keys"] == ["site-qdrant"]


async def test_folders_round_trip_and_go_with_the_server(store):
    await store.deploy_server_put(_server("srv"))
    await store.deploy_server_folder_put("srv", {"name": "b", "path": "/srv/b"})
    await store.deploy_server_folder_put("srv", {"name": "a", "path": "/srv/a"})
    assert [e["name"] for e in await store.deploy_server_folders("srv")] == ["a", "b"]
    await store.deploy_server_folder_put("srv", {"name": "b", "path": "/srv/c"})
    assert (await store.deploy_server_folders("srv"))[1] == {"name": "b", "path": "/srv/c"}
    assert await store.deploy_server_folder_delete("srv", "a") is True
    assert await store.deploy_server_folder_delete("srv", "a") is False
    await store.deploy_server_delete("srv")
    assert await store.deploy_server_folders("srv") == []


async def test_a_newer_teamai_marks_connected_servers_set_up_before_it(store):
    await store.deploy_server_put(_server("old", state="connected", helper=2))
    await store.deploy_server_put(_server("current", state="connected", helper=3))
    await store.deploy_server_put(_server("down", state="unreachable", helper=2))
    await store.deploy_server_put(_server("fresh", state="new", helper=None))
    assert await store.deploy_servers_setup_old(3) == 1
    states = {s["name"]: s["state"] for s in await store.deploy_servers_list()}
    assert states == {"old": "setup_old", "current": "connected", "down": "unreachable", "fresh": "new"}
    assert await store.deploy_servers_setup_old(3) == 0


def test_start_marks_a_server_set_up_for_an_older_teamai(settings):
    from app.deployer.remote.teamai_deploy import HELPER_VERSION

    async def seed():
        s = RunStore(settings.data_dir / "runs.sqlite")
        await s.open()
        await s.deploy_server_put(_server("old", state="connected", helper=HELPER_VERSION - 1))
        await s.deploy_server_put(_server("now", state="connected", helper=HELPER_VERSION))
        await s.close()
    asyncio.run(seed())
    with TestClient(create_app(settings)) as c:
        rows = c.portal.call(c.app.state.run_store.deploy_servers_list)
    states = {s["name"]: s["state"] for s in rows}
    assert states == {"old": "setup_old", "now": "connected"}
