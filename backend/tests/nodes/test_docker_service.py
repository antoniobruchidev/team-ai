"""The Docker node: a container served under the operator's rootless Podman, for as long as its run lives."""
from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import socket
import sys
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from app.config import Settings
from app.engine.codegate import CodeGate, node_texts
from app.engine.graph import Edge, Node, Workflow
from app.engine.runner import CODE_WAITS, NodeContext, RunManager
from app.nodes.base import NodeError, NodeType, Port
from app.nodes.builtin import docker_service, register_builtin
from app.nodes.builtin.docker_service import DockerConfig, DockerService, container_name
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.serving import podman, volumes
from app.serving.manager import ServiceManager
from app.store.runs import RunStore
from app.store.volumes import VolumeRecord
from sandbox_fake import _keys

PY = sys.executable
FAKE = str(Path(__file__).with_name("fake_podman.py"))
DIGEST = "sha256:" + "a" * 64
IMAGE = f"ghcr.io/example/web@{DIGEST}"
INSTALL = "0123456789abcdef"


def _cfg(**kw) -> DockerConfig:
    base = dict(image=IMAGE, ports=[8080], network=True)
    base.update(kw)
    return DockerConfig(**base)


@pytest.fixture
def podman_ok(monkeypatch):
    """Podman counts as set up (nothing shells out to check)."""
    monkeypatch.setattr(docker_service, "_podman_status", None)


# --- config ------------------------------------------------------------------

def test_the_node_is_the_docker_write_node_with_addresses_and_events(podman_ok):
    node = DockerService()
    assert node.name == "docker_service" and node.title == "Docker"
    assert node.effect(_cfg()) == "write"
    ins, outs = node.ports(_cfg())
    assert ins == []
    assert [(p.name, p.type) for p in outs] == [("address", "text"), ("addresses", "json"), ("events", "any")]
    assert node.ports(None)[1] == outs


def test_network_on_includes_the_home_network():
    # Podman's default rootless network reaches the home network too: the approval pages say so.
    assert DockerService().network(_cfg()) == (True, True)
    assert DockerService().network(_cfg(ports=[], network=False)) == (False, False)


def test_code_texts_is_one_sorted_json_of_every_field():
    [text] = DockerService().code_texts(_cfg())
    assert json.loads(text) == _cfg().model_dump(mode="json")
    assert text == json.dumps(_cfg().model_dump(mode="json"), sort_keys=True)
    assert set(json.loads(text)) == set(DockerConfig.model_fields)


@pytest.mark.parametrize("change", [
    {"image": f"ghcr.io/example/other@{DIGEST}"}, {"command": ["serve"]}, {"env": {"A": "1"}},
    {"ports": [8080, 9090]}, {"expose": [{"port": 9000, "reach": "machine", "container_port": 8080}]},
    {"network": False, "ports": []}, {"memory_mb": 2048}, {"cpus": 2.0}, {"start_timeout_s": 5},
])
def test_code_texts_change_when_any_field_changes(change):
    assert DockerService().code_texts(_cfg(**change)) != DockerService().code_texts(_cfg())


def test_a_good_config_has_no_problems(podman_ok):
    assert DockerService().problems(_cfg(
        ports=[8080, 9090], env={"MODE": "live"},
        expose=[{"port": 9000, "reach": "machine", "container_port": 8080},
                {"port": 9001, "reach": "home", "container_port": 9090}])) == []
    assert DockerService().problems(_cfg(ports=[], network=False)) == []


@pytest.mark.parametrize("change, words", [
    ({"image": "ghcr.io/example/web:latest"}, "digest"),
    ({"image": "ghcr.io/example/web@sha256:" + "a" * 63}, "digest"),
    ({"image": "ghcr.io/example/web@sha256:" + "A" * 64}, "digest"),
    ({"image": "ghcr.io/example/web:1@sha256:" + "a" * 64 + "x"}, "digest"),
    ({"image": "-v@" + DIGEST}, "digest"),
    ({"expose": [{"port": 9000, "reach": "machine", "container_port": 9999}]}, "not one of its ports"),
    ({"expose": [{"port": 9000, "reach": "machine", "container_port": 8080},
                 {"port": 9000, "reach": "home", "container_port": 8080}]}, "twice"),
    ({"expose": [{"port": 80, "reach": "machine", "container_port": 8080}]}, "1024"),
    ({"expose": [{"port": 7440, "reach": "machine", "container_port": 8080}]}, "TeamAI"),
    ({"network": False}, "needs network on"),
    ({"env": {"": "x"}}, "env"),
    ({"env": {"A=B": "x"}}, "env"),
    ({"ports": [8080, 8080]}, "twice"),
])
def test_problems_refuse(change, words, podman_ok):
    problems = DockerService().problems(_cfg(**change))
    assert len(problems) == 1 and words in problems[0], problems


def test_podman_not_set_up_is_missing_so_the_workflow_still_saves(monkeypatch):
    monkeypatch.setattr(docker_service, "_podman_status", "rootless Podman is not set up; run: setup")
    assert DockerService().problems(_cfg()) == []
    assert DockerService().missing(_cfg()) == ["rootless Podman is not set up; run: setup"]
    monkeypatch.setattr(docker_service, "_podman_status", docker_service._UNCHECKED)
    assert DockerService().missing(_cfg()) == []  # not known yet: run() checks


def test_an_unset_image_is_missing_not_a_problem(monkeypatch):
    monkeypatch.setattr(docker_service, "_podman_status", None)
    assert DockerService().problems(_cfg(image="")) == []
    assert "set the image" in DockerService().missing(_cfg(image=""))[0]


async def test_without_the_wrapper_the_check_never_shells_out(monkeypatch):
    called = []

    async def problem():
        called.append(1)
        return None
    monkeypatch.setattr(docker_service, "podman_problem", problem)
    monkeypatch.setattr(podman, "WRAPPER", "/nonexistent/teamai-podman")
    monkeypatch.setattr(docker_service, "_podman_status", docker_service._UNCHECKED)
    why = await docker_service.podman_status(fresh=True)
    assert "not set up" in why and podman.SETUP_HINT in why and called == []
    assert DockerService().missing(_cfg()) == [why]


async def test_on_a_mac_the_node_says_that_it_does_not_work_there(monkeypatch):
    monkeypatch.setattr(podman, "_MAC", True)
    monkeypatch.setattr(podman, "WRAPPER", "/nonexistent/teamai-podman")
    monkeypatch.setattr(docker_service, "_podman_status", docker_service._UNCHECKED)
    assert await docker_service.podman_status(fresh=True) == podman.NOT_ON_A_MAC
    assert DockerService().missing(_cfg()) == [podman.NOT_ON_A_MAC]


def test_the_config_rejects_values_no_container_could_use():
    for bad in ({"ports": [0]}, {"ports": [65536]}, {"start_timeout_s": 0}, {"memory_mb": 0}, {"cpus": 0},
                {"expose": [{"port": 9000, "reach": "internet", "container_port": 8080}]}):
        with pytest.raises(ValueError):
            _cfg(**bad)


def test_volumes_add_storage_inputs_and_count_in_the_approval():
    cfg = _cfg(volumes=[{"port": "data", "path": "/qdrant/storage"}])
    assert [(p.name, p.type) for p in DockerService().ports(cfg)[0]] == [("data", "storage")]
    assert DockerService().ports(cfg)[1] == DockerService().ports(_cfg())[1]
    assert "/qdrant/storage" in DockerService().code_texts(cfg)[0]
    assert "Volume data at /qdrant/storage" in DockerService().approval_summary(cfg)


@pytest.mark.parametrize("vols, words", [
    ([{"port": "data", "path": "qdrant"}], "volume data: the path must be absolute inside the container"),
    ([{"port": "data", "path": "/a"}, {"port": "data", "path": "/b"}], "volume data is listed twice"),
    ([{"port": "data", "path": "/a"}, {"port": "logs", "path": "/a"}], "two volumes share the path /a"),
    ([{"port": "data", "path": "/a:/b"}], "volume data: the path cannot hold ':' or ','"),
])
def test_volume_problems(vols, words, podman_ok):
    assert words in DockerService().problems(_cfg(volumes=vols))


def test_the_container_name_is_cut_to_63_and_sanitised():
    assert container_name("i1", "r1", "web") == "teamai-i1-r1-web"
    assert container_name("i1", "r1", "my node/2") == "teamai-i1-r1-my-node-2"
    long = container_name("0123456789abcdef", "r" * 40, "n" * 40)
    assert len(long) == 63 and long.startswith("teamai-0123456789abcdef-rrr")
    # a later iteration of the node gets its own name, and so does each long node id, even when cut
    assert container_name("i1", "r1", "web", 1) == "teamai-i1-r1-web"
    assert container_name("i1", "r1", "web", 2) == "teamai-i1-r1-web-2"
    names = {container_name("0123456789abcdef", "r" * 12, "n" * 40 + tail, i)
             for tail in ("a", "b") for i in (1, 2)}
    assert len(names) == 4 and all(len(n) == 63 for n in names)
    assert all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", n) for n in names)


# --- runs, through a fake podman ---------------------------------------------

@pytest.fixture
def fake(tmp_path, monkeypatch, podman_ok):
    state = tmp_path / "podman"
    state.mkdir()
    argv = lambda args: [PY, "-I", FAKE, str(state), *args]  # noqa: E731
    monkeypatch.setattr(docker_service, "podman_argv", argv)
    monkeypatch.setattr(volumes, "podman_argv", argv)
    yield state
    for pids in state.glob("*.pid"):  # never leave a stand-in container behind
        for pid in pids.read_text().split():
            try:
                os.kill(int(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass


def _calls(state: Path) -> list[list[str]]:
    log = state / "argv.log"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _connects(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), 1).close()
        return True
    except OSError:
        return False


@pytest.fixture
async def setup(tmp_path):
    store = RunStore(tmp_path / "runs.sqlite")
    await store.open()
    registry = Registry()
    register_builtin(registry)
    m = RunManager(registry, store, Catalog(Settings().models_yaml), _keys())
    m.settings = Settings(data_dir=tmp_path / "data")
    gate = CodeGate()
    await gate.load(store)
    m.code_gate = gate
    m.volumes = VolumeRecord(tmp_path / "data" / "volumes.json")

    async def approve_writes(*a, **kw):
        return True, None
    m.write_gate = approve_writes
    services = ServiceManager(m, INSTALL)
    m.service_manager = services
    m.on_run_finished = services.on_run_finished
    yield m, services
    await m.shutdown()
    await services.close()
    await store.close()


async def _start(m, config: dict):
    wf = Workflow(name="D", slug="d", nodes=[Node(id="web", type="docker_service", config=config)], edges=[])
    await m.code_gate.approve_workflow(wf, m.registry, "owner")
    return await m.start(wf)


async def _until(pred, timeout=30.0):
    async with asyncio.timeout(timeout):
        while not await pred():
            await asyncio.sleep(0.05)


async def _finished(m, run_id):
    async def done():
        return not m.is_live(run_id)
    await _until(done)
    return await m.run_store.get_run(run_id)


async def _failures(m, run_id):
    return [e.payload.get("error") for e in await m.run_store.events(run_id) if e.type == "node_failed"]


def _host_port(calls) -> int:
    [run] = [c for c in calls if c[:2] == ["run", "-d"]]
    published = run[run.index("-p") + 1]
    assert published.startswith("127.0.0.1:") and published.endswith(":8080")
    return int(published.split(":")[1])


async def test_a_container_that_never_listens_is_removed_and_the_node_fails(setup, fake):
    m, _ = setup
    began = time.monotonic()
    record = await _start(m, {"image": IMAGE, "ports": [8080], "network": True, "start_timeout_s": 2,
                              "env": {"MODE": "live"}, "command": ["serve", "--port", "8080"]})
    run = await _finished(m, record.id)
    assert run.status == "failed"
    assert time.monotonic() - began < 15
    [error] = await _failures(m, record.id)
    # the stand-in forwarder accepts and closes at once: a bare connect would have counted as listening
    assert error.startswith("the container did not listen on port 8080 within 2 s"), error
    assert "starting the server" in error  # the tail of its logs
    calls = _calls(fake)
    name = container_name(INSTALL, record.id, "web")
    assert calls[0] == ["image", "exists", IMAGE] and calls[1] == ["pull", IMAGE]  # missing: pulled first
    [run_call] = [c for c in calls if c[:2] == ["run", "-d"]]
    assert f"--label=teamai.install={INSTALL}" in run_call and run_call[run_call.index("--name") + 1] == name
    assert run_call[-4:] == [IMAGE, "serve", "--port", "8080"]
    assert json.loads((fake / f"{name}.env").read_text()) == {"MODE": "live"}
    assert not any("live" in a for c in calls for a in c)  # every user of the machine can read a command line
    assert not list(fake.glob("*.secret"))
    assert ["rm", "-f", name] in calls
    assert not await asyncio.to_thread(_connects, _host_port(calls))  # nothing left running


async def test_env_reaches_the_container_through_secrets_that_do_not_stay(setup, fake):
    m, _ = setup
    (fake / "image").touch()
    env = {"KEY": "s3cret-value", "EMPTY": "", "LINES": "a\nb"}
    record = await _start(m, {"image": IMAGE, "env": env})

    async def created():
        return any(c[0] == "run-done" for c in _calls(fake)) and not list(fake.glob("*.secret"))
    await _until(created)
    name = container_name(INSTALL, record.id, "web")
    assert json.loads((fake / f"{name}.env").read_text()) == env
    assert not any("s3cret" in a for c in _calls(fake) for a in c)
    await m.stop(record.id, "stopped by you")
    await _finished(m, record.id)


async def test_a_secret_podman_refuses_fails_the_node(setup, fake):
    m, _ = setup
    (fake / "image").touch()
    (fake / "fail-secret").touch()
    record = await _start(m, {"image": IMAGE, "env": {"KEY": "s3cret-value"}})
    await _finished(m, record.id)
    [error] = await _failures(m, record.id)
    assert "could not take a value of env" in error and "s3cret" not in error
    assert not any(c[:2] == ["run", "-d"] for c in _calls(fake))


async def test_stopping_the_run_while_the_container_starts_removes_it(setup, fake):
    m, _ = setup
    (fake / "image").touch()
    record = await _start(m, {"image": IMAGE, "ports": [8080], "network": True, "start_timeout_s": 60})

    async def created():
        return any(c[0] == "run-done" for c in _calls(fake))
    await _until(created)
    await asyncio.sleep(0.5)  # well inside the readiness poll
    began = time.monotonic()
    await m.stop(record.id, "stopped by you")
    run = await _finished(m, record.id)
    assert run.status != "serving" and time.monotonic() - began < 15
    calls = _calls(fake)
    assert ["pull", IMAGE] not in calls  # present: no pull
    assert ["rm", "-f", container_name(INSTALL, record.id, "web")] in calls
    assert not await asyncio.to_thread(_connects, _host_port(calls))


async def test_a_stop_during_run_d_waits_for_it_then_removes_the_container(setup, fake):
    m, _ = setup
    (fake / "image").touch()
    (fake / "slow-run").touch()
    record = await _start(m, {"image": IMAGE, "ports": [8080], "network": True, "start_timeout_s": 60})

    async def running():
        return any(c[:2] == ["run", "-d"] for c in _calls(fake))
    await _until(running)
    await m.stop(record.id, "stopped by you")
    await _finished(m, record.id)
    calls = _calls(fake)
    name = container_name(INSTALL, record.id, "web")
    # the remove comes after `run -d` created the container, never before it
    assert calls.index(["run-done", name]) < calls.index(["rm", "-f", name]), calls
    assert not await asyncio.to_thread(_connects, _host_port(calls))


async def test_a_failed_run_fails_the_node_with_podmans_error(setup, fake):
    m, _ = setup
    (fake / "image").touch()
    (fake / "fail-run").touch()
    record = await _start(m, {"image": IMAGE, "ports": [8080], "network": True})
    assert (await _finished(m, record.id)).status == "failed"
    [error] = await _failures(m, record.id)
    assert "no such entrypoint" in error and "126" in error, error
    assert ["rm", "-f", container_name(INSTALL, record.id, "web")] in _calls(fake)


async def test_a_listening_container_serves_and_a_crash_fails_the_node(setup, fake):
    m, services = setup
    (fake / "image").touch()
    (fake / "listen").touch()
    outside = _free_port()
    record = await _start(m, {"image": IMAGE, "ports": [8080], "network": True,
                              "expose": [{"port": outside, "reach": "machine", "container_port": 8080}]})

    async def serving():
        live = m._live.get(record.id)
        if live is None:
            raise AssertionError(f"the run ended: {await _failures(m, record.id)}")
        return live.scheduler.status == "serving"
    await _until(serving)
    [started] = [e for e in await m.run_store.events(record.id) if e.type == "service_started"]
    host = _host_port(_calls(fake))
    assert started.payload["addresses"] == {"address": f"http://127.0.0.1:{host}",
                                            "8080": f"http://127.0.0.1:{host}"}
    assert await asyncio.to_thread(_connects, outside)  # the proxy reaches the container's host port
    name = container_name(INSTALL, record.id, "web")
    (fake / f"{name}.exit").write_text("3")
    run = await _finished(m, record.id)
    assert run.status == "failed"
    assert await _failures(m, record.id) == ["the service exited with code 3"]
    assert ["rm", "-f", name] in _calls(fake)


async def test_a_restart_removes_the_container_and_runs_it_again_on_the_same_ports(setup, fake):
    m, services = setup
    (fake / "image").touch()
    (fake / "listen").touch()
    outside = _free_port()
    record = await _start(m, {"image": IMAGE, "ports": [8080], "network": True,
                              "expose": [{"port": outside, "reach": "machine", "container_port": 8080}]})

    async def serving():
        live = m._live.get(record.id)
        if live is None:
            raise AssertionError(f"the run ended: {await _failures(m, record.id)}")
        return live.scheduler.status == "serving"
    await _until(serving)
    host = _host_port(_calls(fake))
    name = container_name(INSTALL, record.id, "web")

    addresses = await services.restart(record.id, "web")

    calls = _calls(fake)
    runs = [i for i, c in enumerate(calls) if c[:2] == ["run", "-d"]]
    assert len(runs) == 2 and calls[runs[0]] == calls[runs[1]]  # same name, image and host port
    assert ["rm", "-f", name] in calls[runs[0]:runs[1]]  # the old one removed first
    assert addresses == {"address": f"http://127.0.0.1:{host}", "8080": f"http://127.0.0.1:{host}"}
    assert await asyncio.to_thread(_connects, outside)
    started = [e for e in await m.run_store.events(record.id) if e.type == "service_started"]
    assert len(started) == 2 and started[0].payload == started[1].payload
    assert m._live[record.id].scheduler.status == "serving" and await _failures(m, record.id) == []
    await services.stop(record.id, "web", "stopped by you")
    assert (await _finished(m, record.id)).status == "completed"


# --- volumes: managed Storage mounted as a named Podman volume -------------------

VOL_CFG = {"image": IMAGE, "ports": [], "network": False,
           "volumes": [{"port": "data", "path": "/qdrant/storage"}]}


def _vol_wf(storage_id="s1", access="read-write", **storage) -> Workflow:
    return Workflow(name="D", slug="d", nodes=[
        Node(id=storage_id, type="storage", config={"access": access, **storage}),
        Node(id="web", type="docker_service", config=VOL_CFG)],
        edges=[Edge(id="e", source=storage_id, source_port="files", target="web", target_port="data")])


async def _vol_start(m, wf):
    await m.code_gate.approve_workflow(wf, m.registry, "owner")
    return await m.start(wf)


async def _serve_and_stop(m, services, wf):
    record = await _vol_start(m, wf)
    await _serving(m, record.id)
    await services.stop(record.id, "web", "stopped by you")
    assert (await _finished(m, record.id)).status == "completed"
    return record


def _creates(calls):
    return [c for c in calls if c[:2] == ["volume", "create"]]


def _mounts(calls):
    return [[c[i + 1] for i, a in enumerate(c) if a == "-v"] for c in calls if c[:2] == ["run", "-d"]]


async def test_the_first_run_makes_the_volume_and_a_later_run_reuses_it(setup, fake):
    m, services = setup
    (fake / "image").touch()
    await _serve_and_stop(m, services, _vol_wf())
    name = m.volumes.get("d", "s1")
    assert name and name.startswith(f"teamai-{INSTALL}-v-")
    await _serve_and_stop(m, services, _vol_wf())
    calls = _calls(fake)
    assert _creates(calls) == [["volume", "create", "--label", f"teamai.install={INSTALL}",
                                "--label", "teamai.slug=d", "--label", "teamai.storage=s1", name]]
    assert ["volume", "exists", name] in calls  # the second run checked it is still there
    assert _mounts(calls) == [[f"{name}:/qdrant/storage:rw"], [f"{name}:/qdrant/storage:rw"]]
    assert m.volumes.get("d", "s1") == name
    assert not (m.settings.data_dir / "storage").exists()  # wires checked, no managed folder made


async def test_a_renamed_workflow_mounts_the_same_volume_and_makes_none(setup, fake):
    # the API's rename moves the record with VolumeRecord.rename_workflow (tests/api/test_workflows_api.py)
    m, services = setup
    (fake / "image").touch()
    await _serve_and_stop(m, services, _vol_wf())
    name = m.volumes.get("d", "s1")
    m.volumes.rename_workflow("d", "e")
    await _serve_and_stop(m, services, _vol_wf().model_copy(update={"slug": "e"}))
    calls = _calls(fake)
    assert len(_creates(calls)) == 1  # only the first run's
    assert _mounts(calls) == [[f"{name}:/qdrant/storage:rw"], [f"{name}:/qdrant/storage:rw"]]
    assert m.volumes.get("e", "s1") == name


async def test_a_read_only_storage_mounts_its_volume_read_only(setup, fake):
    m, services = setup
    (fake / "image").touch()
    await _serve_and_stop(m, services, _vol_wf(access="read"))
    assert _mounts(_calls(fake)) == [[f"{m.volumes.get('d', 's1')}:/qdrant/storage:ro"]]


async def test_a_recorded_volume_that_is_gone_fails_the_node_and_is_not_made_again(setup, fake):
    m, _ = setup
    (fake / "image").touch()
    v = m.volumes.make("d", "s1", INSTALL)  # recorded, but the fake has no such volume
    record = await _vol_start(m, _vol_wf())
    assert (await _finished(m, record.id)).status == "failed"
    assert await _failures(m, record.id) == [
        f"the data of Storage s1 (volume {v}) is missing; it is not made again empty"]
    calls = _calls(fake)
    assert _creates(calls) == [] and not [c for c in calls if c[:2] == ["run", "-d"]]
    assert m.volumes.get("d", "s1") == v


async def test_a_duplicated_storage_box_gets_a_new_empty_volume(setup, fake):
    m, services = setup
    (fake / "image").touch()
    await _serve_and_stop(m, services, _vol_wf("s1"))
    await _serve_and_stop(m, services, _vol_wf("s2"))  # the copy: same config, a new id
    first, second = m.volumes.get("d", "s1"), m.volumes.get("d", "s2")
    assert first and second and first != second
    assert [c[-1] for c in _creates(_calls(fake))] == [first, second]
    assert _mounts(_calls(fake))[1] == [f"{second}:/qdrant/storage:rw"]


async def test_a_failed_volume_create_fails_the_node_and_forgets_the_name(setup, fake):
    m, _ = setup
    (fake / "image").touch()
    (fake / "fail-create").touch()
    record = await _vol_start(m, _vol_wf())
    assert (await _finished(m, record.id)).status == "failed"
    [error] = await _failures(m, record.id)
    assert "podman volume create failed (exit 125)" in error and "volume store is broken" in error, error
    assert m.volumes.get("d", "s1") is None  # never made: the next run may make it
    assert not [c for c in _calls(fake) if c[:2] == ["run", "-d"]]


def _labelled(fake: Path, name: str, slug: str, storage: str) -> None:
    (fake / f"{name}.volume").write_text(json.dumps({"teamai.install": INSTALL, "teamai.slug": slug,
                                                     "teamai.storage": storage}))


async def test_an_unrecorded_volume_of_the_storage_refuses_and_none_is_made(setup, fake):
    # The record was lost (a data dir restored without volumes.json): the old data is not replaced with an empty one.
    m, _ = setup
    (fake / "image").touch()
    _labelled(fake, "teamai-old-v-1", "d", "s1")
    record = await _vol_start(m, _vol_wf())
    assert (await _finished(m, record.id)).status == "failed"
    assert await _failures(m, record.id) == [
        "a volume made for Storage s1 exists (teamai-old-v-1) but TeamAI's record does not name it; "
        "it is not replaced with an empty one"]
    calls = _calls(fake)
    assert ["volume", "ls", "-q", "--filter", "label=teamai.slug=d", "--filter", "label=teamai.storage=s1"] in calls
    assert _creates(calls) == [] and not [c for c in calls if c[:2] == ["run", "-d"]]
    assert m.volumes.get("d", "s1") is None


async def test_a_failing_volume_list_refuses_and_none_is_made(setup, fake):
    m, _ = setup
    (fake / "image").touch()
    (fake / "fail-volume").touch()
    record = await _vol_start(m, _vol_wf())
    assert (await _finished(m, record.id)).status == "failed"
    [error] = await _failures(m, record.id)
    assert "podman volume ls failed (exit 125)" in error, error
    assert _creates(_calls(fake)) == [] and m.volumes.get("d", "s1") is None


async def test_a_volume_the_record_names_for_a_renamed_workflow_does_not_block_a_new_one(setup, fake):
    m, services = setup
    (fake / "image").touch()
    moved = m.volumes.make("e", "s1", INSTALL)  # made as d, then renamed to e: its label still says d
    _labelled(fake, moved, "d", "s1")
    await _serve_and_stop(m, services, _vol_wf())
    assert m.volumes.get("d", "s1") not in (None, moved)


async def test_an_unreadable_record_fails_the_node_and_makes_nothing(setup, fake):
    m, _ = setup
    (fake / "image").touch()
    m.volumes.path.parent.mkdir(parents=True, exist_ok=True)
    m.volumes.path.write_text("{oops")
    record = await _vol_start(m, _vol_wf())
    assert (await _finished(m, record.id)).status == "failed"
    [error] = await _failures(m, record.id)
    assert "cannot be read" in error, error
    assert _creates(_calls(fake)) == []


async def test_volumes_without_a_volume_record_fail_the_node(setup, fake):
    m, _ = setup
    (fake / "image").touch()
    m.volumes = None
    record = await _vol_start(m, _vol_wf())
    assert (await _finished(m, record.id)).status == "failed"
    [error] = await _failures(m, record.id)
    assert "no volume record" in error, error
    assert _creates(_calls(fake)) == [] and not [c for c in _calls(fake) if c[:2] == ["run", "-d"]]


async def test_a_later_iteration_waits_for_the_previous_container_to_go(setup, fake):
    m, services = setup
    (fake / "image").touch()
    record = await _vol_start(m, _vol_wf())
    await _serving(m, record.id)
    node = m.registry.get("docker_service")
    ctx = NodeContext(m, m._live[record.id], "web", 2)  # the node runs again in the same run
    await node.run(ctx, {}, DockerConfig(**VOL_CFG))
    calls = _calls(fake)
    first, again = container_name(INSTALL, record.id, "web", 1), container_name(INSTALL, record.id, "web", 2)
    [second_run] = [i for i, c in enumerate(calls) if c[:2] == ["run", "-d"] and again in c]
    assert calls.index(["rm", "-f", first]) < second_run, calls
    assert len(_creates(calls)) == 1
    assert services.serves(record.id, "web")
    await services.stop(record.id, "web", "stopped by you")
    assert (await _finished(m, record.id)).status == "completed"


async def test_a_volume_removed_while_the_image_is_pulled_fails_the_node_before_run(setup, fake, monkeypatch):
    m, _ = setup
    v = m.volumes.make("d", "s1", INSTALL)
    (fake / f"{v}.volume").touch()  # there at the early check
    pull = DockerService._ensure_image

    async def pulling(self, image):
        await pull(self, image)
        (fake / f"{v}.volume").unlink()  # gone by the time the container would be made
    monkeypatch.setattr(DockerService, "_ensure_image", pulling)
    record = await _vol_start(m, _vol_wf())
    assert (await _finished(m, record.id)).status == "failed"
    assert await _failures(m, record.id) == [
        f"the data of Storage s1 (volume {v}) is missing; it is not made again empty"]
    calls = _calls(fake)
    assert ["pull", IMAGE] in calls and not [c for c in calls if c[:2] == ["run", "-d"]]
    assert _creates(calls) == [] and m.volumes.get("d", "s1") == v


async def test_a_restart_on_a_volume_that_is_gone_fails_and_runs_nothing(setup, fake):
    m, services = setup
    (fake / "image").touch()
    record = await _vol_start(m, _vol_wf())
    await _serving(m, record.id)
    v = m.volumes.get("d", "s1")
    (fake / f"{v}.volume").unlink()
    with pytest.raises(NodeError, match="is missing; it is not made again empty"):
        await services.restart(record.id, "web")
    assert len([c for c in _calls(fake) if c[:2] == ["run", "-d"]]) == 1
    assert (await _finished(m, record.id)).status == "failed"
    [error] = await _failures(m, record.id)
    assert f"the data of Storage s1 (volume {v}) is missing" in error, error


async def test_a_later_iteration_does_not_start_while_the_old_container_is_still_there(setup, fake):
    m, _ = setup
    (fake / "image").touch()
    record = await _vol_start(m, _vol_wf())
    await _serving(m, record.id)
    (fake / "fail-rm").touch()  # the old container cannot be removed
    first = container_name(INSTALL, record.id, "web", 1)
    with pytest.raises(NodeError, match=f"the previous container {first} is still there; "
                                        "not starting a second one on the same data"):
        await m.registry.get("docker_service").run(NodeContext(m, m._live[record.id], "web", 2), {},
                                                   DockerConfig(**VOL_CFG))
    assert len([c for c in _calls(fake) if c[:2] == ["run", "-d"]]) == 1
    (fake / "fail-rm").unlink()
    # The orphan is no longer tracked; iteration 3 finds it holding the volume all the same.
    v = m.volumes.get("d", "s1")
    with pytest.raises(NodeError, match=f"Storage s1 \\(volume {v}\\) is still used by container {first}; "
                                        "not starting a second one on the same data"):
        await m.registry.get("docker_service").run(NodeContext(m, m._live[record.id], "web", 3), {},
                                                   DockerConfig(**VOL_CFG))
    assert len([c for c in _calls(fake) if c[:2] == ["run", "-d"]]) == 1
    await m.stop(record.id, "stopped by you")
    await _finished(m, record.id)


def _orphan(fake: Path, name: str, volume: str) -> None:
    """A container the fake still has, holding the volume (say from a run whose remove failed)."""
    (fake / f"{name}.pid").write_text("")
    (fake / f"{name}.vols").write_text(volume + "\n")


async def test_a_container_of_another_run_holding_the_volume_refuses_the_launch(setup, fake):
    m, _ = setup
    (fake / "image").touch()
    v = m.volumes.make("d", "s1", INSTALL)
    (fake / f"{v}.volume").touch()
    _orphan(fake, "teamai-x-oldrun-web", v)
    record = await _vol_start(m, _vol_wf())
    assert (await _finished(m, record.id)).status == "failed"
    assert await _failures(m, record.id) == [
        f"Storage s1 (volume {v}) is still used by container teamai-x-oldrun-web; "
        "not starting a second one on the same data"]
    assert not [c for c in _calls(fake) if c[:2] == ["run", "-d"]]
    assert ["ps", "-a", "--filter", f"volume={v}", "--format", "{{.Names}}"] in _calls(fake)


async def test_a_failing_container_list_refuses_the_launch(setup, fake):
    m, _ = setup
    (fake / "image").touch()
    (fake / "fail-ps").touch()
    record = await _vol_start(m, _vol_wf())
    assert (await _finished(m, record.id)).status == "failed"
    [error] = await _failures(m, record.id)
    assert "could not list the containers using" in error and "cannot list containers" in error, error
    assert not [c for c in _calls(fake) if c[:2] == ["run", "-d"]]


async def test_a_restart_with_volumes_works_and_one_whose_remove_failed_is_refused(setup, fake):
    m, services = setup
    (fake / "image").touch()
    record = await _vol_start(m, _vol_wf())
    await _serving(m, record.id)
    v = m.volumes.get("d", "s1")
    await services.restart(record.id, "web")  # the old one is removed first: the check lets it through
    runs = [c for c in _calls(fake) if c[:2] == ["run", "-d"]]
    assert len(runs) == 2 and f"{v}:/qdrant/storage:rw" in runs[1]
    (fake / "fail-rm").touch()
    with pytest.raises(NodeError, match="is still used by container"):
        await services.restart(record.id, "web")
    assert len([c for c in _calls(fake) if c[:2] == ["run", "-d"]]) == 2
    assert (await _finished(m, record.id)).status == "failed"


async def test_folder_storage_cannot_be_mounted_in_a_container(setup, fake, tmp_path):
    m, _ = setup
    (fake / "image").touch()
    folder = tmp_path / "folder"
    folder.mkdir()
    record = await _vol_start(m, _vol_wf(kind="folder", path=str(folder)))
    assert (await _finished(m, record.id)).status == "failed"
    assert await _failures(m, record.id) == ["storage data: a Docker service can mount only managed Storage"]
    assert _creates(_calls(fake)) == [] and m.volumes.get("d", "s1") is None


def test_a_volumes_change_and_a_storage_access_change_each_ask_for_approval_again():
    registry = Registry()
    register_builtin(registry)

    def texts(wf):
        return set(dict(node_texts(wf, registry))["web"])
    base = texts(_vol_wf())
    assert any(t.startswith("storage-wire") and "access:read-write" in t for t in base)
    other = Workflow(**{**_vol_wf().model_dump(), "nodes": [
        _vol_wf().nodes[0], Node(id="web", type="docker_service",
                                 config={**VOL_CFG, "volumes": [{"port": "data", "path": "/elsewhere"}]})]})
    assert not texts(other) <= base
    assert not texts(_vol_wf(access="read")) <= base


async def test_an_unapproved_storage_wire_waits_for_approval(setup, fake):
    m, _ = setup
    (fake / "image").touch()
    await m.code_gate.approve_workflow(_vol_wf(), m.registry, "owner")
    record = await _vol_start(m, _vol_wf())
    await _serving(m, record.id)
    node = m.registry.get("docker_service")
    live = m._live[record.id]
    live.workflow = _vol_wf(access="read")  # replaced: the wire that would run is not approved
    with pytest.raises(NodeError, match=CODE_WAITS):
        await node.run(NodeContext(m, live, "web", 2), {}, DockerConfig(**VOL_CFG))
    assert len(_creates(_calls(fake))) == 1


class _Empty(BaseModel):
    pass


class _Sink(NodeType):
    name = "sink"
    title = "Sink"
    family = "test"
    inputs = [Port("events", "any")]
    Config = _Empty

    def __init__(self, seen: list):
        self.seen = seen

    async def run(self, ctx, inputs, config):
        self.seen.append(inputs.get("events"))  # every launch, None included
        return {}


async def _serving(m, run_id):
    async def serving():
        live = m._live.get(run_id)
        if live is None:
            raise AssertionError(f"the run ended: {await _failures(m, run_id)}")
        return live.scheduler.status == "serving"
    await _until(serving)


async def test_only_event_lines_reach_a_downstream_node(setup, fake):
    m, services = setup
    seen: list = []
    m.registry.register(_Sink(seen))
    (fake / "image").touch()
    (fake / "listen").touch()
    wf = Workflow(name="D", slug="d", nodes=[
        Node(id="web", type="docker_service", config={"image": IMAGE, "ports": [8080], "network": True}),
        Node(id="sink", type="sink")],
        edges=[Edge(id="e", source="web", source_port="events", target="sink", target_port="events")])
    await m.code_gate.approve_workflow(wf, m.registry, "owner")
    record = await m.start(wf)
    await _serving(m, record.id)
    await asyncio.sleep(0.3)  # anything the node's own finish delivers has launched by now
    (fake / "events.tmp").write_text('TEAMAI-EVENT {"n": 1}\nTEAMAI-EVENT {"n": 2}\n')
    (fake / "events.tmp").rename(fake / "events")

    async def both():
        return len(seen) >= 2
    await _until(both)
    await asyncio.sleep(0.3)
    await services.stop(record.id, "web", "stopped by you")
    assert (await _finished(m, record.id)).status == "completed"
    assert seen == [{"n": 1}, {"n": 2}]  # never once with None at the container's start


async def test_logs_that_end_while_the_container_runs_fail_the_node(setup, fake):
    m, _ = setup
    (fake / "image").touch()
    (fake / "listen").touch()
    record = await _start(m, {"image": IMAGE, "ports": [8080], "network": True})
    await _serving(m, record.id)
    (fake / "logs-end").touch()  # `podman logs -f` ends; the container is still up
    run = await _finished(m, record.id)
    assert run.status == "failed"
    [error] = await _failures(m, record.id)
    assert "reading the service's output failed" in error and "logs ended" in error, error
    assert ["rm", "-f", container_name(INSTALL, record.id, "web")] in _calls(fake)


async def test_a_run_rechecks_podman_when_it_was_not_set_up(monkeypatch):
    checks = []

    async def problem():
        checks.append(1)
        return "rootless Podman is not set up; run: setup"
    monkeypatch.setattr(docker_service, "podman_problem", problem)
    monkeypatch.setattr(podman, "WRAPPER", PY)  # exists, so the check runs (faked above)
    monkeypatch.setattr(docker_service, "_podman_status", "stale")
    with pytest.raises(NodeError, match="not set up"):
        await DockerService().run(SimpleNamespace(services=object()), {}, _cfg())
    assert checks == [1]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# --- a real container ----------------------------------------------------------

# busybox 1.37.0 (the multi-arch index on Docker Hub): small, and its httpd applet serves a folder.
BUSYBOX = "docker.io/library/busybox@sha256:a7dbc319b1438115a207e11930dc4bb3e643dcb3ec0bdd694bb36cd8fad289ec"


def _get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.read()


@pytest.mark.real_podman
async def test_a_real_container_serves_through_its_loopback_port(setup, monkeypatch):
    monkeypatch.setattr(docker_service, "_podman_status", docker_service._UNCHECKED)
    if why := await docker_service.podman_status(fresh=True):
        pytest.skip(why)
    m, services = setup
    record = await _start(m, {
        "image": BUSYBOX, "ports": [8080], "network": True, "memory_mb": 64, "cpus": 0.5,
        "start_timeout_s": 300,  # the first run pulls the image
        "command": ["sh", "-c", "mkdir -p /w && echo hello from the container > /w/index.html && "
                                "exec httpd -f -p 8080 -h /w"]})

    async def serving():
        live = m._live.get(record.id)
        if live is None:
            raise AssertionError(f"the run ended: {await _failures(m, record.id)}")
        return live.scheduler.status == "serving"
    await _until(serving, timeout=320)
    [started] = [e for e in await m.run_store.events(record.id) if e.type == "service_started"]
    address = started.payload["addresses"]["address"]
    assert address.startswith("http://127.0.0.1:")
    assert await asyncio.to_thread(_get, address) == b"hello from the container\n"
    await services.stop(record.id, "web", "stopped by you")
    assert (await _finished(m, record.id)).status == "completed"
    assert not await asyncio.to_thread(_connects, int(address.rsplit(":", 1)[1]))
    name = container_name(services.install_id, record.id, "web")
    proc = await asyncio.create_subprocess_exec(
        *podman.podman_argv(["ps", "-a", "--format", "{{.Names}}", "--filter", f"name={name}"]),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await proc.communicate()
    assert out.decode().strip() == ""


async def test_a_storage_folder_that_holds_files_is_refused_and_no_volume_is_made(setup, fake):
    m, _ = setup
    (fake / "image").touch()
    folder = m.settings.data_dir / "storage" / "d" / "s1"
    folder.mkdir(parents=True)
    (folder / "notes.txt").write_text("mine")
    record = await _vol_start(m, _vol_wf())
    assert (await _finished(m, record.id)).status == "failed"
    assert await _failures(m, record.id) == [
        "Storage s1 holds files; delete them first to mount it in a container"]
    assert m.volumes.get("d", "s1") is None
    assert _creates(_calls(fake)) == [] and not [c for c in _calls(fake) if c[:2] == ["run", "-d"]]


async def test_an_empty_storage_folder_does_not_block_the_volume(setup, fake):
    m, services = setup
    (fake / "image").touch()
    (m.settings.data_dir / "storage" / "d" / "s1").mkdir(parents=True)
    await _serve_and_stop(m, services, _vol_wf())
    assert m.volumes.get("d", "s1")


# --- the size watch: over the cap warns, never stops ------------------------------

GB = 1024 ** 3


@pytest.fixture
def watched(setup, fake, monkeypatch):
    """A serving container with a 1 GB Storage titled 'Qdrant data', checked every 0.05 s; notices collected."""
    m, services = setup
    (fake / "image").touch()
    monkeypatch.setattr(docker_service, "SIZE_CHECK_S", 0.05)
    sent: list[tuple[str, str]] = []

    async def notify(text, slug):
        sent.append((text, slug))
    services.notify = notify
    return m, services, sent


async def _watch_start(m):
    wf = _vol_wf(cap_gb=1)
    wf.nodes[0].title = "Qdrant data"
    record = await _vol_start(m, wf)
    await _serving(m, record.id)
    return record, m.volumes.get("d", "s1")


async def _logs(m, run_id, level="warning"):
    return [e.payload["message"] for e in await m.run_store.events(run_id)
            if e.type == "log" and e.payload.get("level") == level]


async def _size_checks(fake):
    return len([c for c in _calls(fake) if c[:2] == ["unshare", "du"]])


async def _ticks(fake, n):
    start = await _size_checks(fake)

    async def enough():
        return await _size_checks(fake) >= start + n
    await _until(enough, 10)


async def test_over_the_cap_warns_once_and_the_service_keeps_running(watched, fake):
    m, services, sent = watched
    record, vol = await _watch_start(m)
    await _ticks(fake, 2)
    assert sent == [] and await _logs(m, record.id) == []
    (fake / f"{vol}.size").write_text(str(2 * GB))

    async def warned():
        return bool(sent)
    await _until(warned, 10)
    await _ticks(fake, 3)
    assert sent == [("d: Storage Qdrant data is over its cap (2 GB of 1 GB)", "d")]
    assert await _logs(m, record.id) == ["Storage Qdrant data: 2 GB used, over its 1 GB cap"]
    assert services.serves(record.id, "web") and not (fake / f"{container_name(INSTALL, record.id, 'web')}.removed").exists()
    await services.stop(record.id, "web", "stopped by you")


async def test_back_under_and_over_again_warns_again(watched, fake):
    m, services, sent = watched
    record, vol = await _watch_start(m)
    size = fake / f"{vol}.size"
    size.write_text(str(2 * GB))

    async def n_sent(n):
        async def pred():
            return len(sent) >= n
        await _until(pred, 10)
    await n_sent(1)
    size.write_text(str(GB // 2))

    async def under():
        return "Storage Qdrant data is under its cap again" in await _logs(m, record.id, "info")
    await _until(under, 10)
    size.write_text(str(3 * GB))
    await n_sent(2)
    assert [t for t, _ in sent] == ["d: Storage Qdrant data is over its cap (2 GB of 1 GB)",
                                    "d: Storage Qdrant data is over its cap (3 GB of 1 GB)"]
    assert len(await _logs(m, record.id)) == 2
    await services.stop(record.id, "web", "stopped by you")


async def test_a_failing_or_hanging_measure_changes_nothing(watched, fake, monkeypatch, caplog):
    m, services, sent = watched
    record, vol = await _watch_start(m)
    (fake / f"{vol}.size").write_text(str(2 * GB))

    async def n_sent():
        return bool(sent)
    await _until(n_sent, 10)
    (fake / "fail-volume").touch()
    (fake / f"{vol}.size").write_text("0")  # under now, but nobody can see it
    with caplog.at_level("WARNING"):
        await asyncio.sleep(0.4)
    assert any("size" in r.getMessage() and vol in r.getMessage() for r in caplog.records)
    assert len(sent) == 1 and len(await _logs(m, record.id)) == 1
    assert "Storage Qdrant data is under its cap again" not in await _logs(m, record.id, "info")
    assert services.serves(record.id, "web")

    (fake / "fail-volume").unlink()
    hung = asyncio.Event()

    async def hang(name):
        hung.set()
        await asyncio.sleep(3600)
    monkeypatch.setattr(docker_service, "volume_bytes", hang)
    monkeypatch.setattr(docker_service, "SIZE_TIMEOUT_S", 0.05)
    await asyncio.wait_for(hung.wait(), 5)
    await asyncio.sleep(0.3)
    assert len(sent) == 1 and services.serves(record.id, "web")
    await services.stop(record.id, "web", "stopped by you")


async def test_the_watch_ends_with_the_container(watched, fake):
    m, services, sent = watched
    record, vol = await _watch_start(m)
    await _ticks(fake, 2)
    await services.stop(record.id, "web", "stopped by you")
    await _finished(m, record.id)
    seen = await _size_checks(fake)
    await asyncio.sleep(0.4)
    assert await _size_checks(fake) == seen


async def test_a_restart_while_over_the_cap_does_not_warn_again(watched, fake):
    m, services, sent = watched
    record, vol = await _watch_start(m)
    (fake / f"{vol}.size").write_text(str(2 * GB))

    async def n_sent():
        return bool(sent)
    await _until(n_sent, 10)
    await services.restart(record.id, "web")
    await _ticks(fake, 3)
    assert len(sent) == 1 and len(await _logs(m, record.id)) == 1
    await services.stop(record.id, "web", "stopped by you")


async def test_a_cap_raised_while_the_service_runs_clears_the_warning_without_a_notice(watched, fake):
    m, services, sent = watched
    record, vol = await _watch_start(m)
    (fake / f"{vol}.size").write_text(str(2 * GB))

    async def n_sent():
        return bool(sent)
    await _until(n_sent, 10)
    storage = next(n for n in m._live[record.id].workflow.nodes if n.id == "s1")
    storage.config = {**storage.config, "cap_gb": 5}

    async def under():
        return "Storage Qdrant data is under its cap again" in await _logs(m, record.id, "info")
    await _until(under, 10)
    await _ticks(fake, 2)
    assert len(sent) == 1 and len(await _logs(m, record.id)) == 1
    await services.stop(record.id, "web", "stopped by you")


async def test_a_hung_notice_does_not_stall_the_watch(watched, fake, monkeypatch):
    m, services, sent = watched

    async def hang(text, slug):
        await asyncio.sleep(3600)
    services.notify = hang
    monkeypatch.setattr(docker_service, "NOTICE_TIMEOUT_S", 0.1)
    record, vol = await _watch_start(m)
    (fake / f"{vol}.size").write_text(str(2 * GB))

    async def warned():
        return bool(await _logs(m, record.id))
    await _until(warned, 10)
    (fake / f"{vol}.size").write_text("0")

    async def under():
        return "Storage Qdrant data is under its cap again" in await _logs(m, record.id, "info")
    await _until(under, 10)
    await services.stop(record.id, "web", "stopped by you")
