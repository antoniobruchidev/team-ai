import json

import pytest

from app.library.node import library_node_type
from app.library.spec import LibrarySpec
from app.package.engine import EngineError, missing_setup, open_engine
from app.package.home import PackageHome, PackageSettings
from app.services.catalog import ServiceInfo
from app.services.local import LOCAL_PORT_BASE, LocalServiceInfo
from app.services.names import local_key_name
from tests.package.test_engine import HOOK, _done, _edge, engine_and_jobs

KEY = "the-key-value-1234567890"
SETTINGS = {"local_services": {"site-qdrant": {"address": "127.0.0.1:6343", "key": True}},
            "local_services_absent": ["teamai-qdrant"]}
# a run's outputs are masked of secret values, so the code reports whether it holds the key instead
CODE = ('seen = sorted(local)\nentry = dict(local["site-qdrant"])\n'
        f'entry["key"] = entry["key"] == "{KEY}"')


def test_package_settings_take_local_services():
    s = PackageSettings.model_validate(SETTINGS)
    assert s.local_services["site-qdrant"].key is True
    assert s.local_services_absent == ["teamai-qdrant"]
    with pytest.raises(ValueError):
        PackageSettings.model_validate({"local_services": {"x": {"address": "203.0.113.5:80"}}})
    with pytest.raises(ValueError):
        PackageSettings.model_validate({"local_services": {"Bad_Id": {"address": "127.0.0.1:80"}}})
    with pytest.raises(ValueError):
        PackageSettings.model_validate({"local_services_absent": ["Bad_Id"]})
    assert PackageSettings().local_services == {} and PackageSettings().local_services_absent == []


def _package(client, make_package, code=CODE):
    state = client.app.state
    for sid in ("site-qdrant", "teamai-qdrant"):
        state.service_catalog.local[sid] = LocalServiceInfo(id=sid, address="127.0.0.1:6333", tests="open")
    version = state.library.add(
        LibrarySpec(name="vec-tool", title="T", description="d", inputs=[{"name": "inp", "description": "i"}],
                    outputs=[{"name": "seen"}, {"name": "entry"}], effect="read", code=code,
                    services=["site-qdrant", "teamai-qdrant"]),
        proposal=None, proposed_by="o", proposed_at=1, approved_by="o")
    state.registry.register_library(library_node_type(
        version, state.library_envs, state.registry, state.secrets, state.service_catalog))
    return make_package("Vec", [HOOK, {"id": "lib", "type": "lib:vec-tool@1", "config": {}}],
                        [_edge(1, "hook", "body", "lib", "inp")])


def _home(home, *, key=True, settings=SETTINGS):
    h = PackageHome(home)
    h.make()
    h.settings_path.write_text(json.dumps(settings))
    if key:
        h.secrets.set(local_key_name("site-qdrant"), KEY)


async def _run(engine, jobs):
    job = await _done(engine, await jobs.submit({"q": 1}))
    run = await engine.run_store.get_run(job["run_id"])
    return run, await engine.run_store.events(run.id)


async def test_a_node_gets_local_as_on_the_canvas(client, make_package, home):
    archive = _package(client, make_package)
    _home(home)
    async with engine_and_jobs(archive, home) as (engine, jobs):
        run, events = await _run(engine, jobs)
        assert run.status == "completed"
        out = next(e.payload["outputs"] for e in events if e.type == "node_finished" and e.node_id == "lib")
        assert out["seen"] == ["site-qdrant"]
        assert out["entry"] == {"host": "127.0.0.1", "port": LOCAL_PORT_BASE, "settings": {}, "key": True}


async def test_reading_an_absent_service_is_a_key_error(client, make_package, home):
    archive = _package(client, make_package, code='entry = local["teamai-qdrant"]\nseen = []')
    _home(home)
    async with engine_and_jobs(archive, home) as (engine, jobs):
        run, events = await _run(engine, jobs)
        assert run.status == "failed"
        failed = next(e for e in events if e.type == "node_failed" and e.node_id == "lib")
        assert "teamai-qdrant" in str(failed.payload["error"])


async def test_a_missing_service_key_is_reported(client, make_package, home):
    archive = _package(client, make_package)
    _home(home, key=False)
    engine = await open_engine(archive, home)
    try:
        assert "the key of service site-qdrant" in missing_setup(engine)
    finally:
        await engine.close()
    async with engine_and_jobs(archive, home) as (engine, jobs):
        run, events = await _run(engine, jobs)
        assert run.status == "failed"
        failed = next(e for e in events if e.type == "node_failed" and e.node_id == "lib")
        assert "add a key for site-qdrant" in str(failed.payload["error"])


async def test_a_service_without_a_key_needs_none(client, make_package, home):
    archive = _package(client, make_package)
    _home(home, key=False, settings={"local_services": {"site-qdrant": {"address": "127.0.0.1:6343"}}})
    engine = await open_engine(archive, home)
    try:
        assert not any("site-qdrant" in line for line in missing_setup(engine))
        assert engine.manager.services.local["site-qdrant"].key is None
    finally:
        await engine.close()


async def test_a_local_id_that_is_a_paid_service_stops_the_start(client, make_package, home):
    archive = _package(client, make_package)
    # the archive's services.yaml holds this paid service; the settings try to make it local
    state = client.app.state
    state.service_catalog.services["pay-me"] = ServiceInfo(
        id="pay-me", charge="unit", unit="page", price=1, key="PAY_KEY", sites=["api.example.com"])
    version = state.library.add(
        LibrarySpec(name="paid-tool", title="T", description="d", inputs=[{"name": "inp", "description": "i"}],
                    outputs=[{"name": "out"}], effect="read", code="out = 1", services=["pay-me"], network=True),
        proposal=None, proposed_by="o", proposed_at=1, approved_by="o")
    state.registry.register_library(library_node_type(
        version, state.library_envs, state.registry, state.secrets, state.service_catalog))
    archive = make_package("Paid", [HOOK, {"id": "lib", "type": "lib:paid-tool@1", "config": {}}],
                           [_edge(1, "hook", "body", "lib", "inp")])
    _home(home, settings={"local_services": {"pay-me": {"address": "127.0.0.1:6343"}}})
    with pytest.raises(EngineError, match="settings.json: pay-me is a paid service in this package"):
        await open_engine(archive, home)
