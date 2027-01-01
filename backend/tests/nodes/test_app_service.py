"""The App node: an installed program served from the sandbox, for as long as its run lives."""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import socket
import subprocess
import sys
import time
import urllib.request

import pytest
from pydantic import BaseModel

import app.sandbox
from app.config import Settings
from app.engine.codegate import CodeGate
from app.engine.graph import Edge, Node, Workflow
from app.engine.runner import RunManager
from app.nodes.base import NodeType, Port
from app.nodes.builtin import register_builtin
from app.nodes.builtin.app_service import AppConfig, AppService
from app.nodes.registry import Registry
from app.providers.catalog import Catalog
from app.serving.manager import ServiceManager
from app.store.runs import RunStore
from sandbox_fake import _keys

PY = sys.executable
INSIDE = 8501
MAC = sys.platform == "darwin"
# On a Mac /opt is Homebrew's and refused, and a program may listen on 127.0.0.1 only (docs/guide/security.md).
PROGRAM = "/Users/Shared/app/bin/app" if MAC else "/opt/app/bin/app"
LISTEN = "127.0.0.1" if MAC else "0.0.0.0"


# --- config ------------------------------------------------------------------

def _cfg(**kw) -> AppConfig:
    base = dict(program=PROGRAM, port=INSIDE)
    base.update(kw)
    return AppConfig(**base)


def test_the_node_is_the_app_write_node_with_an_address_and_events():
    node = AppService()
    assert node.name == "app_service" and node.title == "App"
    assert node.effect(_cfg()) == "write"
    ins, outs = node.ports(_cfg(storage=["media"]))
    assert [(p.name, p.type) for p in ins] == [("media", "storage")]
    assert [(p.name, p.type) for p in outs] == [("address", "text"), ("events", "any")]
    assert node.ports(None)[1] == outs  # the palette's default config
    assert "0.0.0.0" in node.description and "on a Mac on 127.0.0.1" in node.description


def test_code_texts_is_one_sorted_json_of_every_field():
    [text] = AppService().code_texts(_cfg())
    assert json.loads(text) == _cfg().model_dump(mode="json")
    assert text == json.dumps(_cfg().model_dump(mode="json"), sort_keys=True)


def test_code_texts_hold_the_real_paths(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "link").symlink_to(real)
    [text] = AppService().code_texts(_cfg(mounts=[str(tmp_path / "link")]))
    assert json.loads(text)["mounts"] == [str(real)]


@pytest.mark.parametrize("change", [
    {"program": "/opt/other/bin/app"}, {"args": ["--x"]}, {"env": {"A": "1"}}, {"port": 8502},
    {"expose": [{"port": 9000, "reach": "machine"}]}, {"network": True}, {"network": True, "lan": True},
    {"limits": {"memory_mb": 2048}}, {"start_timeout_s": 5}, {"mounts": ["/opt/app"]}, {"storage": ["media"]},
])
def test_code_texts_change_when_any_field_changes(change):
    assert AppService().code_texts(_cfg(**change)) != AppService().code_texts(_cfg())


def test_every_field_is_in_the_code_text():
    fields = set(AppConfig.model_fields)
    assert set(json.loads(AppService().code_texts(_cfg())[0])) == fields


def test_a_good_config_has_no_problems(tmp_path):
    assert AppService().problems(_cfg(expose=[{"port": 9000, "reach": "machine"},
                                              {"port": 9001, "reach": "home"}],
                                      network=True, lan=True, mounts=[str(tmp_path)])) == []


def test_an_unset_program_is_missing_not_a_problem():
    """A new App node saves; only a run asks for its program."""
    assert AppService().problems(_cfg(program="")) == []
    assert AppService().missing(_cfg(program="")) == ["set the program the app runs (an absolute path)"]
    assert AppService().missing(_cfg()) == []


@pytest.mark.parametrize("change, words", [
    ({"program": "bin/app"}, "absolute"),
    ({"mounts": ["opt/app"]}, "absolute"),
    ({"expose": [{"port": 9000, "reach": "machine"}, {"port": 9000, "reach": "home"}]}, "twice"),
    ({"expose": [{"port": 80, "reach": "machine"}]}, "1024"),
    ({"expose": [{"port": 7440, "reach": "machine"}]}, "TeamAI"),
    ({"expose": [{"port": 7441, "reach": "home"}]}, "TeamAI"),
    ({"expose": [{"port": 70000, "reach": "home"}]}, "65535"),
    ({"lan": True}, "network"),
])
def test_problems_refuse(change, words):
    problems = AppService().problems(_cfg(**change))
    assert len(problems) == 1 and words in problems[0], problems


def _home_dir(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / "apps").mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


def test_a_plain_folder_may_be_mounted(tmp_path, monkeypatch):
    home = _home_dir(tmp_path, monkeypatch)
    (tmp_path / "app").mkdir()
    assert AppService().problems(_cfg(mounts=[str(tmp_path / "app"), str(home / "apps")])) == []


@pytest.mark.parametrize("where, words", [
    ("/run/user/1000", "system folder"),
    ("/", "hide the sandbox's own"),
    ("HOME", "home folder"),
    ("HOME/.ssh", "hidden folder"),
    ("LINK", "hidden folder"),
    ("/tmp", "hide the sandbox's own /tmp"),
    ("/tmp/.X11-unix", "/private is a system folder" if MAC else "programs you run keep their sockets"),
    ("/proc/1", "system folder"),
    ("/dev", "hide the sandbox's own /dev"),
    ("/usr/lib", "system folder"),
])
def test_a_mount_that_passes_the_path_guard_only(where, words, tmp_path, monkeypatch):
    home = _home_dir(tmp_path, monkeypatch)
    (tmp_path / "link").symlink_to(home / ".ssh")
    path = where.replace("HOME", str(home)).replace("LINK", str(tmp_path / "link"))
    problems = AppService().problems(_cfg(mounts=[path]))
    assert len(problems) == 1 and words in problems[0] and path in problems[0], problems


@pytest.mark.skipif(not MAC, reason="on Linux /opt is where apps are installed")
def test_homebrews_folder_is_refused_on_a_mac():
    [problem] = AppService().problems(_cfg(program="/opt/app/bin/app"))
    assert "/opt is a system folder" in problem


def test_a_program_in_a_refused_folder_is_refused(tmp_path, monkeypatch):
    home = _home_dir(tmp_path, monkeypatch)
    (home / ".ssh" / "app").write_text("")
    (tmp_path / "app").symlink_to(home / ".ssh" / "app")
    for program in (str(home / ".ssh" / "app"), str(tmp_path / "app")):
        problems = AppService().problems(_cfg(program=program))
        assert len(problems) == 1 and "hidden folder" in problems[0], problems
    # what every sandbox shows read-only anyway, and the backend's own interpreter, may run
    assert AppService().problems(_cfg(program="/usr/bin/env")) == []
    assert AppService().problems(_cfg(program=PY)) == []


async def test_a_mount_swapped_for_a_link_after_approval_is_refused_at_run(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.nodes.base import NodeError
    from app.nodes.builtin import app_service

    home = _home_dir(tmp_path, monkeypatch)
    folder = tmp_path / "app"
    folder.mkdir()
    config = _cfg(program=PY, mounts=[str(folder)])
    assert AppService().problems(config) == []
    folder.rmdir()
    folder.symlink_to(home / ".ssh")
    sb = _HostSandbox()
    monkeypatch.setattr(app_service, "get_sandbox", lambda: sb)
    with pytest.raises(NodeError, match="hidden folder"):
        await AppService().run(SimpleNamespace(services=object()), {}, config)
    assert sb.calls == []


async def test_a_mount_that_leads_elsewhere_than_approved_is_refused_at_run(tmp_path, monkeypatch):
    """The gate saw the folder; the link came after it, and leads to a folder that is not refused by itself."""
    from types import SimpleNamespace
    from app.nodes.base import NodeError
    from app.nodes.builtin import app_service

    _home_dir(tmp_path, monkeypatch)
    folder, other = tmp_path / "app", tmp_path / "other"
    folder.mkdir()
    other.mkdir()
    config = _cfg(program=PY, mounts=[str(folder)])
    seen = AppService().code_texts(config)
    folder.rmdir()
    folder.symlink_to(other)
    sb = _HostSandbox()
    monkeypatch.setattr(app_service, "get_sandbox", lambda: sb)
    with pytest.raises(NodeError, match="leads elsewhere"):
        await AppService().run(SimpleNamespace(services=object(), approved=lambda texts: texts == seen), {}, config)
    assert sb.calls == []


def test_the_config_rejects_values_no_app_could_use():
    for bad in ({"port": 0}, {"port": 65536}, {"start_timeout_s": 0}, {"limits": {"memory_mb": -1}},
                {"storage": ["not a name"]}, {"expose": [{"port": 9000, "reach": "internet"}]}):
        with pytest.raises(ValueError):
            _cfg(**bad)


class _HostSandbox:
    """Runs a server on the host loopback port the node asked to have forwarded (no sandbox, no mapping)."""

    def __init__(self):
        self.calls: list[dict] = []

    async def spawn(self, argv, **kw):
        from sandbox_fake import PassthroughSpawned
        self.calls.append({"argv": argv, **kw})
        [(host_port, _inside)] = kw["inbound_ports"]
        code = SERVER.replace(f"'{LISTEN}'", "'127.0.0.1'")
        proc = await asyncio.create_subprocess_exec(
            PY, "-I", "-c", code, str(host_port), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        self.proc = proc
        return PassthroughSpawned(proc)


async def test_a_failed_start_kills_the_app_and_the_spawn_is_a_service(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.nodes.builtin import app_service

    sb = _HostSandbox()
    monkeypatch.setattr(app_service, "get_sandbox", lambda: sb)

    class Refusing:
        async def start(self, ctx, service, *, exposed, relaunch=None):
            self.exposed = exposed
            raise RuntimeError("the run is ending; the service was stopped")

    services = Refusing()
    ctx = SimpleNamespace(services=services, storage_mounts=lambda *a: [], approved=lambda texts: True)
    mount = tmp_path / "app"
    mount.mkdir()
    config = _cfg(program=PY, args=["-x"], env={"A": "1"}, mounts=[str(mount)],
                  expose=[{"port": 9000, "reach": "home"}])
    with pytest.raises(RuntimeError, match="the run is ending"):
        await AppService().run(ctx, {}, config)
    assert sb.proc.returncode is not None  # killed, nothing left running
    [call] = sb.calls
    [(loopback, inside)] = call["inbound_ports"]
    assert inside == INSIDE and loopback != INSIDE
    assert call["argv"] == [PY, "-x"] and call["timeout_s"] is None and call["env"] == {"A": "1"}
    assert [(str(m.host), m.inside, m.writable) for m in call["mounts"]] == [(str(mount), str(mount), False)]
    [e] = services.exposed
    assert (e.port, e.reach, e.target) == (9000, "home", loopback)


async def test_the_relaunch_spawns_the_same_app_on_the_same_port(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.nodes.builtin import app_service
    from app.nodes.builtin.service_common import accepts

    sb = _HostSandbox()
    monkeypatch.setattr(app_service, "get_sandbox", lambda: sb)

    class Keeping:
        async def start(self, ctx, service, *, exposed, relaunch=None):
            self.service, self.relaunch = service, relaunch
            return dict(service.addresses)

    services = Keeping()
    mount = tmp_path / "app"
    mount.mkdir()
    config = _cfg(program=PY, args=["-x"], env={"A": "1"}, mounts=[str(mount)])
    out = await AppService().run(SimpleNamespace(services=services, storage_mounts=lambda *a: [], approved=lambda texts: True), {}, config)
    first = services.service
    await first.stop()
    again = await services.relaunch()
    try:
        assert again is not first and again.addresses == first.addresses == {"address": out["address"]}
        [one, two] = sb.calls
        assert one["inbound_ports"] == two["inbound_ports"] and one["argv"] == two["argv"]
        assert [(m.host, m.inside, m.writable) for m in one["mounts"]] == [
            (m.host, m.inside, m.writable) for m in two["mounts"]]
        [(loopback, _)] = two["inbound_ports"]
        assert await accepts(loopback)
    finally:
        await again.stop()


async def test_the_size_limit_is_counted_in_the_folder_that_the_app_gets(monkeypatch, tmp_path):
    """Another run may put another real folder in its place at any moment, also between two starts of the app."""
    from types import SimpleNamespace
    from app.nodes.base import StorageMount
    from app.nodes.builtin import app_service

    top = tmp_path.resolve()
    for name, size in (("s", 10), ("other", 5000)):
        (top / name).mkdir()
        (top / name / "f").write_bytes(b"x" * size)
    own = (top / "s").stat().st_ino
    seen = []

    class Sandbox(_HostSandbox):
        def path_inside(self, mount):
            return mount.inside

        async def spawn(self, argv, **kw):
            [mount] = kw["mounts"]
            seen.append(os.fstat(mount.folder.fd).st_ino)
            return await super().spawn(argv, **kw)

    class Keeping:
        async def start(self, ctx, service, *, exposed, relaunch=None):
            self.service, self.relaunch = service, relaunch
            return dict(service.addresses)

    monkeypatch.setattr(app_service, "get_sandbox", lambda sb=Sandbox(): sb)
    real, bases = app_service.SandboxedApp, []
    monkeypatch.setattr(app_service, "SandboxedApp", lambda s, a, watched, folders: bases.append(watched[0][1]) or real(
        s, a, watched, folders))
    sm = StorageMount("s", top / "s", "/storage/s", True, 10 ** 9, "folder")
    services, config = Keeping(), _cfg(program=PY, args=["-x"], storage=["s"])
    ctx = SimpleNamespace(services=services, storage_mounts=lambda *a: [sm], approved=lambda texts: True)
    await AppService().run(ctx, {}, config)
    await services.service.stop()
    (top / "s/f").write_bytes(b"x" * 700)  # what the app wrote still counts after a restart
    await (await services.relaunch()).stop()
    (top / "s").rename(top / "aside")
    (top / "other").rename(top / "s")
    await (await services.relaunch()).stop()
    (top / "s").rename(top / "other")
    (top / "aside").rename(top / "s")
    await (await services.relaunch()).stop()
    assert seen == [own, own, (top / "other").stat().st_ino, own] and bases == [10, 10, 5000, 10]


class _MacLike(_HostSandbox):
    """As a Mac's: the program's port is one of this computer's, and the relay in front of it takes a connection
    before anything listens there. macOS leaves a call to a held port without an answer, so the relay keeps it open."""
    shares_loopback = True
    listen_host = "127.0.0.1"
    code = NEVER = "import time; print('starting', flush=True); time.sleep(60)"

    async def spawn(self, argv, **kw):
        from sandbox_fake import PassthroughSpawned
        [(host_port, _inside)] = kw["inbound_ports"]

        async def hold(reader, writer):
            await reader.read()
            writer.close()
        self.relay = await asyncio.start_server(hold, "127.0.0.1", host_port)
        self.proc = await asyncio.create_subprocess_exec(PY, "-I", "-c", self.code, stdin=asyncio.subprocess.DEVNULL,
                                                         stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        return PassthroughSpawned(self.proc)


@pytest.mark.parametrize("code, words", [
    (_MacLike.NEVER, "did not listen on port"),
    ("raise SystemExit('OSError: [Errno 48] Address already in use')", "exited with code 1")])
async def test_a_relay_that_answers_for_the_app_is_not_the_app(monkeypatch, code, words):
    from types import SimpleNamespace
    from app.nodes.base import NodeError
    from app.nodes.builtin import app_service

    class Services:
        async def start(self, ctx, service, **kw):
            await service.stop()
            raise AssertionError("it counts as serving")

    sb, port = _MacLike(), _free_port()
    sb.code = code
    monkeypatch.setattr(app_service, "get_sandbox", lambda: sb)
    try:
        with pytest.raises(NodeError, match=words) as failed:
            await AppService().run(SimpleNamespace(services=Services(), approved=lambda texts: True), {},
                                   _cfg(program=PY, port=port, start_timeout_s=2))
    finally:
        sb.relay.close()
    assert f"must listen on 127.0.0.1:{port} inside the sandbox" in str(failed.value)
    assert sb.proc.returncode is not None


async def test_a_config_with_problems_never_spawns(monkeypatch):
    from types import SimpleNamespace
    from app.nodes.base import NodeError
    from app.nodes.builtin import app_service

    sb = _HostSandbox()
    monkeypatch.setattr(app_service, "get_sandbox", lambda: sb)
    with pytest.raises(NodeError, match="absolute"):
        await AppService().run(SimpleNamespace(services=object()), {}, _cfg(program="app"))
    assert sb.calls == []


# --- runs, in the real sandbox ----------------------------------------------

SERVER = (
    "import http.server, sys, time\n"
    "class H(http.server.BaseHTTPRequestHandler):\n"
    "    def do_GET(self):\n"
    "        body = b'hello from the app'\n"
    "        self.send_response(200); self.send_header('Content-Length', str(len(body))); self.end_headers()\n"
    "        self.wfile.write(body)\n"
    "    def log_message(self, *a): pass\n"
    f"srv = http.server.HTTPServer(('{LISTEN}', int(sys.argv[1])), H)\n"
    "print('TEAMAI-EVENT {\"ready\": true}', flush=True) if '--event' in sys.argv else None\n"
    "srv.serve_forever()\n"
)
NEVER = "import time\nprint('starting', flush=True)\ntime.sleep(3600)\n"


class _Cfg(BaseModel):
    pass


class Sink(NodeType):
    name = "sink"
    title = "Sink"
    family = "test"
    inputs = [Port("events", "any")]
    Config = _Cfg

    def __init__(self, seen: list):
        self.seen = seen

    async def run(self, ctx, inputs, config):
        self.seen.append(inputs.get("events"))  # every launch, None included
        return {}


@pytest.fixture
async def setup(tmp_path):
    tag = secrets.token_hex(4)
    settings = Settings(data_dir=tmp_path / "data", sandbox_slice=f"teamai-sbxtest-{tag}.slice",
                        sandbox_unit_prefix=f"teamai-sbxtest-{tag}-")
    sb = await app.sandbox.start_sandbox(settings)
    if not sb.available:
        pytest.skip(f"sandbox unavailable: {sb.reason}")
    if not sb.network:
        pytest.skip(sb.network_reason)
    previous = app.sandbox.get_sandbox()
    app.sandbox.set_sandbox(sb)
    store = RunStore(tmp_path / "runs.sqlite")
    await store.open()
    seen: list = []
    registry = Registry()
    register_builtin(registry)
    registry.register(Sink(seen))
    m = RunManager(registry, store, Catalog(Settings().models_yaml), _keys())
    m.settings = settings
    gate = CodeGate()
    await gate.load(store)
    m.code_gate = gate

    async def approve_writes(*a, **kw):
        return True, None
    m.write_gate = approve_writes
    services = ServiceManager(m, "0123456789abcdef")
    m.service_manager = services
    m.on_run_finished = services.on_run_finished
    apps = tmp_path / "apps"
    apps.mkdir()
    (apps / "server.py").write_text(SERVER)
    (apps / "never.py").write_text(NEVER)
    yield m, services, sb, apps, seen
    await m.shutdown()
    await services.close()
    await store.close()
    app.sandbox.set_sandbox(previous)
    await sb.sweep()
    if not MAC:
        subprocess.run(["systemctl", "--user", "stop", sb.slice], capture_output=True)


def _units(sb) -> str:
    """What is left of the sandbox's runs: on a Mac its processes and scratch folders."""
    if MAC:
        pids = [f"process {p}" for p in sb._procs.pids() if sb._procs.belongs(p, sb._mark(sb.prefix))]
        return "\n".join(pids + [n for n in os.listdir(sb.scratch_root) if n.startswith(sb.prefix)])
    return subprocess.run(["systemctl", "--user", "list-units", "--all", "--no-legend", f"{sb.prefix}*"],
                          capture_output=True, text=True).stdout.strip()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _workflow(m, config: dict, *, sink=False) -> Workflow:
    nodes = [Node(id="app", type="app_service", config=config)]
    edges = []
    if sink:
        nodes.append(Node(id="sink", type="sink"))
        edges.append(Edge(id="e", source="app", source_port="events", target="sink", target_port="events"))
    wf = Workflow(name="A", slug="a", nodes=nodes, edges=edges)
    await m.code_gate.approve_workflow(wf, m.registry, "owner")
    return wf


async def _until(pred, timeout=30.0):
    async with asyncio.timeout(timeout):
        while not await pred():
            await asyncio.sleep(0.05)


async def _serving(m, run_id):
    async def ok():
        live = m._live.get(run_id)
        if live is None:
            raise AssertionError(f"the run ended: {await _failures(m, run_id)}")
        return live.scheduler.status == "serving"
    await _until(ok)


async def _finished(m, run_id):
    async def done():
        return not m.is_live(run_id)
    await _until(done)
    return await m.run_store.get_run(run_id)


async def _failures(m, run_id):
    return [e.payload.get("error") for e in await m.run_store.events(run_id) if e.type == "node_failed"]


def _get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.read()


def _connects(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), 1).close()
        return True
    except OSError:
        return False


@pytest.mark.real_sandbox
async def test_an_app_serves_its_port_and_the_run_is_serving(setup):
    m, services, sb, apps, _ = setup
    outside = _free_port()
    wf = await _workflow(m, {"program": PY, "args": ["-I", str(apps / "server.py"), str(INSIDE)], "port": INSIDE,
                             "mounts": [str(apps)], "expose": [{"port": outside, "reach": "machine"}]})
    record = await m.start(wf)
    await _serving(m, record.id)
    [started] = [e for e in await m.run_store.events(record.id) if e.type == "service_started"]
    address = started.payload["addresses"]["address"]
    assert address.startswith("http://127.0.0.1:") and address != f"http://127.0.0.1:{INSIDE}"
    assert await asyncio.to_thread(_get, address) == b"hello from the app"
    assert await asyncio.to_thread(_get, f"http://127.0.0.1:{outside}") == b"hello from the app"
    assert _units(sb)

    await services.stop(record.id, "app", "stopped by you")
    run = await _finished(m, record.id)
    assert run.status == "completed"
    loopback = int(address.rsplit(":", 1)[1])
    assert not await asyncio.to_thread(_connects, loopback)
    assert not await asyncio.to_thread(_connects, outside)
    assert _units(sb) == ""


@pytest.mark.real_sandbox
async def test_an_app_that_never_listens_fails_within_its_timeout_and_is_killed(setup):
    m, _, sb, apps, _ = setup
    wf = await _workflow(m, {"program": PY, "args": ["-I", str(apps / "never.py")], "port": INSIDE,
                             "mounts": [str(apps)], "start_timeout_s": 2})
    began = time.monotonic()
    record = await m.start(wf)
    run = await _finished(m, record.id)
    took = time.monotonic() - began
    assert run.status == "failed"
    [error] = await _failures(m, record.id)
    # pasta answers the host port from the start, so a bare connect would have passed at once
    assert error.startswith(f"the app did not listen on port {INSIDE} within 2 s"), error
    assert f"{LISTEN}:{INSIDE}" in error
    assert 2 <= took < 15, took
    assert _units(sb) == ""


@pytest.mark.real_sandbox
async def test_an_app_that_listens_on_the_wrong_address_is_told_the_right_one(setup):
    """On Linux 127.0.0.1 is the sandbox's own loopback, which nothing reaches; on a Mac 0.0.0.0 is held by TeamAI."""
    m, _, sb, apps, _ = setup
    (apps / "local.py").write_text(SERVER.replace(f"'{LISTEN}'", "'0.0.0.0'" if MAC else "'127.0.0.1'"))
    wf = await _workflow(m, {"program": PY, "args": ["-I", str(apps / "local.py"), str(INSIDE)], "port": INSIDE,
                             "mounts": [str(apps)], "start_timeout_s": 2})
    record = await m.start(wf)
    assert (await _finished(m, record.id)).status == "failed"
    [error] = await _failures(m, record.id)
    assert f"must listen on {LISTEN}:{INSIDE} inside the sandbox" in error
    assert _units(sb) == ""


@pytest.mark.real_sandbox
async def test_an_app_that_exits_before_it_listens_fails_with_its_output(setup):
    m, _, sb, apps, _ = setup
    (apps / "crash.py").write_text("import sys\nsys.stderr.write('no config file\\n')\nsys.exit(4)\n")
    wf = await _workflow(m, {"program": PY, "args": ["-I", str(apps / "crash.py")], "port": INSIDE,
                             "mounts": [str(apps)], "start_timeout_s": 30})
    began = time.monotonic()
    record = await m.start(wf)
    assert (await _finished(m, record.id)).status == "failed"
    assert time.monotonic() - began < 15
    [error] = await _failures(m, record.id)
    assert "exited with code 4" in error and "no config file" in error, error
    assert _units(sb) == ""


@pytest.mark.real_sandbox
async def test_an_event_line_starts_a_downstream_round(setup):
    m, services, _, apps, seen = setup
    wf = await _workflow(m, {"program": PY, "args": ["-I", str(apps / "server.py"), str(INSIDE), "--event"],
                             "port": INSIDE, "mounts": [str(apps)]}, sink=True)
    record = await m.start(wf)
    await _serving(m, record.id)

    async def got():
        return {"ready": True} in seen
    await _until(got)
    await services.stop(record.id, "app", "stopped by you")
    assert (await _finished(m, record.id)).status == "completed"
    assert seen == [{"ready": True}]  # the sink ran only for the event, never at the app's start


@pytest.mark.real_sandbox
async def test_a_stop_while_the_app_starts_leaves_nothing_running(setup):
    m, _, sb, apps, _ = setup
    wf = await _workflow(m, {"program": PY, "args": ["-I", str(apps / "never.py")], "port": INSIDE,
                             "mounts": [str(apps)], "start_timeout_s": 60})
    record = await m.start(wf)

    async def spawned():
        return bool(_units(sb))
    await _until(spawned)
    await asyncio.sleep(0.5)  # well inside the readiness poll
    began = time.monotonic()
    await m.stop(record.id, "stopped by you")
    run = await _finished(m, record.id)
    assert run.status != "serving" and time.monotonic() - began < 20
    assert _units(sb) == ""


@pytest.mark.real_sandbox
async def test_a_writable_storage_keeps_its_cap_while_the_app_serves(setup, tmp_path):
    m, _, sb, apps, _ = setup
    folder = tmp_path / "media"
    folder.mkdir()
    (apps / "grow.py").write_text(SERVER.replace(
        "srv.serve_forever()\n",
        "import threading\n"
        "def grow():\n"
        "    time.sleep(1.5)\n"
        "    open(sys.argv[2], 'wb').write(b'x' * 200_000)\n"
        "threading.Thread(target=grow, daemon=True).start()\n"
        "srv.serve_forever()\n"))
    nodes = [Node(id="media", type="storage", config={"kind": "folder", "path": str(folder),
                                                       "access": "read-write", "cap_gb": 0.0001}),
             Node(id="app", type="app_service",
                  config={"program": PY, "args": ["-I", str(apps / "grow.py"), str(INSIDE), "/storage/media/big"], "port": INSIDE,
                          "mounts": [str(apps)], "storage": ["media"]})]
    edges = [Edge(id="s", source="media", source_port="files", target="app", target_port="media")]
    wf = Workflow(name="A", slug="a", nodes=nodes, edges=edges)
    await m.code_gate.approve_workflow(wf, m.registry, "owner")
    record = await m.start(wf)
    await _serving(m, record.id)
    run = await _finished(m, record.id)
    assert run.status == "failed"
    errors = await _failures(m, record.id)
    assert errors == ["storage full (limit 0 MB)"], errors
    assert _units(sb) == ""
