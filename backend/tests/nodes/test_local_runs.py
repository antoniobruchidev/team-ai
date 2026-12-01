"""Runs with local services: each reaches its service through a relay socket, forwarded on 127.0.0.1 inside."""
from __future__ import annotations

import asyncio
import socket
import subprocess
import sys

import pytest

import app.nodes.subprocess_runner as runner
from app.nodes.subprocess_runner import BOOTSTRAP, FORWARDER, LOCAL_DIR, run_python
from app.sandbox import get_sandbox, set_sandbox
from sandbox_fake import RecordingSandbox

LOOPBACK_DIRECT = {"NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}
REDIS = {"host": "127.0.0.1", "port": 6379, "settings": {"db": 0}, "key": "s3cret-value"}


@pytest.fixture
def use_sandbox():
    previous = get_sandbox()
    yield set_sandbox
    set_sandbox(previous)


async def _go(code="result = 1", logs=None, **kw):
    on_log = logs.append if logs is not None else (lambda _l: None)
    return await run_python(code, {}, ["result"], 10, on_log=on_log, cancelled=lambda: False, **kw)


async def test_a_run_with_local_mounts_the_relay_and_sets_TEAMAI_LOCAL(use_sandbox):
    sb = RecordingSandbox()
    use_sandbox(sb)
    pg = {"host": "::1", "port": 5432, "settings": {}, "key": None}
    assert await _go(local={"redis": REDIS, "pg": pg}) == {"result": 1}
    (call,) = sb.calls
    assert call["network"] is False
    (mount,) = [m for m in call["mounts"] if m.inside == LOCAL_DIR]
    assert LOCAL_DIR == "/run/teamai-local" and mount.writable is False
    assert not mount.host.exists()  # the relay's folder goes when the run ends
    # sorted ids: pg is 0, redis is 1
    assert call["env"]["TEAMAI_LOCAL"] == "41000=/run/teamai-local/0.sock,41001=/run/teamai-local/1.sock"


async def test_local_combines_with_hosts_and_network(use_sandbox):
    sb = RecordingSandbox()
    use_sandbox(sb)
    await _go(local={"redis": REDIS}, hosts=["example.com"])
    await _go(local={"redis": REDIS}, network=True)
    hosts_call, net_call = sb.calls
    assert hosts_call["network"] is False and "TEAMAI_PROXY_SOCKET" in hosts_call["env"]
    assert {m.inside for m in hosts_call["mounts"]} == {LOCAL_DIR, "/run/teamai-proxy"}
    assert hosts_call["env"]["TEAMAI_LOCAL"] == "41000=/run/teamai-local/0.sock"
    assert net_call["network"] is True
    assert net_call["env"] == {"TEAMAI_LOCAL": "41000=/run/teamai-local/0.sock", **LOOPBACK_DIRECT}


async def test_a_run_with_sites_and_local_services_calls_local_ones_directly(use_sandbox):
    """HTTPS_PROXY points at the sites proxy; the local services' inside ports are on loopback and must not
    go through it, or urllib and requests send them to a proxy that refuses them."""
    import urllib.request

    sb = RecordingSandbox()
    use_sandbox(sb)
    await _go(local={"redis": REDIS}, hosts=["example.com"])
    (call,) = sb.calls
    env = call["env"]
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:3128"
    assert {k: env[k] for k in LOOPBACK_DIRECT} == LOOPBACK_DIRECT
    with pytest.MonkeyPatch.context() as mp:
        for k in ("NO_PROXY", "no_proxy"):
            mp.setenv(k, env[k])
        assert urllib.request.proxy_bypass_environment("127.0.0.1:41000")
        assert urllib.request.proxy_bypass_environment("localhost")
        assert not urllib.request.proxy_bypass_environment("huggingface.co")


async def test_no_local_keeps_the_spawn_as_it_was(use_sandbox):
    sb = RecordingSandbox()
    use_sandbox(sb)
    await _go(local={})
    await _go()
    for call in sb.calls:
        assert "env" not in call and call["mounts"] == []


async def test_the_code_reads_local_with_the_inside_port_and_its_key_masked(use_sandbox):
    use_sandbox(RecordingSandbox())
    logs = []
    out = await _go('print(local["redis"])\nresult = [local["redis"]["host"], local["redis"]["port"], '
                    'local["redis"]["settings"]]', logs=logs, local={"redis": REDIS})
    assert out == {"result": ["127.0.0.1", 41000, {"db": 0}]}
    assert len(logs) == 1 and "***" in logs[0] and "s3cret-value" not in logs[0]
    assert "6379" not in logs[0]  # the code sees the inside port, never the service's own


async def test_local_keys_stay_out_of_secrets(use_sandbox):
    use_sandbox(RecordingSandbox())
    out = await _go('result = "secrets" in globals()', local={"redis": REDIS})
    assert out == {"result": False}


def test_bootstrap_forwards_each_TEAMAI_LOCAL_entry(tmp_path):
    socks, servers = [], []
    for i in range(2):
        path = tmp_path / f"{i}.sock"
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(path))
        server.listen(4)
        server.settimeout(10)
        socks.append(path)
        servers.append(server)
    ports = []
    for _ in range(2):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        ports.append(s.getsockname()[1])
        s.close()
    parsing = BOOTSTRAP[BOOTSTRAP.index("for _teamai_entry"):BOOTSTRAP.index("\nimport io, json")]
    assert "TEAMAI_PROXY_SOCKET" not in parsing and "_teamai_forward" in parsing
    env = {"TEAMAI_LOCAL": ",".join(f"{p}={s}" for p, s in zip(ports, socks))}
    child = subprocess.Popen(
        [sys.executable, "-I", "-c", FORWARDER + parsing + "\nimport sys\nsys.stderr.write('up\\n')\n"
         "sys.stderr.flush()\nsys.stdin.read()\n"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    try:
        assert child.stderr.readline() == b"up\n"
        for port, server in zip(ports, servers):
            client = socket.create_connection(("127.0.0.1", port), timeout=10)
            conn, _ = server.accept()
            conn.settimeout(10)
            client.sendall(f"to {port}".encode())
            want = f"to {port}".encode()
            got = b""
            while len(got) < len(want):
                got += conn.recv(100)
            assert got == want
            conn.sendall(b"back")
            conn.close()
            client.settimeout(10)
            back = b""
            while chunk := client.recv(100):
                back += chunk
            assert back == b"back"
            client.close()
        child.stdin.close()
        assert child.wait(10) == 0
        assert child.stdout.read() == b""
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        for server in servers:
            server.close()


def test_bootstrap_forwards_local_before_the_code():
    assert BOOTSTRAP.index("TEAMAI_LOCAL") < BOOTSTRAP.index('exec(compile(payload["code"]')
    assert runner.LOCAL_DIR == "/run/teamai-local"


# Isolation in the real sandbox: the code reaches the services it was given and nothing else.
class _Listener:
    """An HTTP-ish listener on the host's 127.0.0.1; it answers every request with 200 and counts connections."""

    def __init__(self) -> None:
        self.connections = 0
        self.last_headers: dict[str, str] = {}
        self.port = 0
        self._server = None

    async def _serve(self, reader, writer):
        self.connections += 1
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            for line in head.decode("latin-1").split("\r\n")[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    self.last_headers[k.strip().lower()] = v.strip()
            writer.write(b"HTTP/1.0 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            await writer.drain()
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    async def start(self) -> "_Listener":
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        self._server.close()
        await self._server.wait_closed()


@pytest.fixture
async def real_sandbox(tmp_path):
    import secrets as secrets_mod

    import app.sandbox
    from app.config import Settings
    tag = secrets_mod.token_hex(4)
    settings = Settings(data_dir=tmp_path / "data", sandbox_slice=f"teamai-sbxtest-{tag}.slice",
                        sandbox_unit_prefix=f"teamai-sbxtest-{tag}-")
    sb = await app.sandbox.start_sandbox(settings)
    if not sb.available:
        pytest.skip(f"sandbox unavailable: {sb.reason}")
    previous = get_sandbox()
    set_sandbox(sb)
    try:
        yield sb
    finally:
        set_sandbox(previous)
        await sb.sweep()
        subprocess.run(["systemctl", "--user", "stop", sb.slice], capture_output=True)


@pytest.fixture
async def listener():
    item = await _Listener().start()
    yield item
    await item.stop()


@pytest.fixture
async def other_listener():
    item = await _Listener().start()
    yield item
    await item.stop()


@pytest.mark.real_sandbox
async def test_only_the_listed_service_is_reachable(real_sandbox, listener, other_listener):
    from app.nodes.subprocess_runner import LOCAL_PORT_BASE
    local = {"svc": {"host": "127.0.0.1", "port": listener.port, "settings": {}, "key": "k" * 20}}
    code = f"""
import socket, urllib.request
svc = local["svc"]
req = urllib.request.Request(f"http://{{svc['host']}}:{{svc['port']}}/", headers={{"api-key": svc["key"]}})
status = urllib.request.urlopen(req, timeout=5).status

def attempt(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
        return "connected"
    except ConnectionRefusedError:
        return "refused"
    except Exception as e:
        return type(e).__name__

out = {{"status": status, "other_host_port": attempt({other_listener.port}),
        "next_inside_port": attempt({LOCAL_PORT_BASE + 1})}}
"""
    out = (await run_python(code, {}, ["out"], 30, on_log=lambda _l: None, cancelled=lambda: False,
                            local=local))["out"]
    assert out["status"] == 200 and listener.last_headers["api-key"] == "k" * 20
    assert out["other_host_port"] == "refused" and out["next_inside_port"] == "refused"
    assert other_listener.connections == 0


@pytest.mark.real_sandbox
async def test_a_node_cannot_reach_the_hosts_own_address_or_the_tailnet(real_sandbox):
    """A listener on one of the host's own non-loopback addresses (its tailnet address if it has one) is
    reachable from here, and from the sandboxed code with network=True and no lan it is not: the block, not an
    unroutable address, is what stops the node."""
    import ipaddress
    if not real_sandbox.network:
        pytest.skip(f"sandbox has no network: {real_sandbox.network_reason}")
    v4 = [a for a in await real_sandbox.host_addresses() if ipaddress.ip_address(a).version == 4]
    tailnet = ipaddress.ip_network("100.64.0.0/10")
    v4.sort(key=lambda a: ipaddress.ip_address(a) not in tailnet)
    if not v4:
        pytest.skip("the host has no non-loopback IPv4 address")
    addr = v4[0]
    item = _Listener()
    item._server = await asyncio.start_server(item._serve, addr, 0)
    item.port = item._server.sockets[0].getsockname()[1]
    try:
        # control: from outside the sandbox the listener is reachable
        _, w = await asyncio.open_connection(addr, item.port)
        w.write(b"GET / HTTP/1.0\r\n\r\n")
        await w.drain()
        w.close()
        for _ in range(50):
            if item.connections:
                break
            await asyncio.sleep(0.05)
        assert item.connections == 1
        item.connections = 0
        code = f"""
import socket
try:
    socket.create_connection(({addr!r}, {item.port}), timeout=3).close()
    outcome = "connected"
except Exception as e:
    outcome = type(e).__name__
out = {{"outcome": outcome}}
"""
        out = (await run_python(code, {}, ["out"], 30, on_log=lambda _l: None, cancelled=lambda: False,
                                network=True))["out"]
        await asyncio.sleep(0.3)
        assert out["outcome"] != "connected"
        assert item.connections == 0
    finally:
        await item.stop()


def _package_folder(tmp_path):
    from app.config import Settings
    from app.engine.wiring import StorageWire, wire_mount
    folder = tmp_path / "srv" / "content"
    folder.mkdir(parents=True)
    (folder / "embargo.yaml").write_text("active: true\n")
    outside = tmp_path / "srv" / "outside.txt"
    outside.write_text("outside-secret")
    (folder / "escape").symlink_to(outside)  # absolute
    (folder / "rel").symlink_to("../outside.txt")  # relative, out of the folder
    settings = Settings(package_folders={"site-content": str(folder)})
    mount = wire_mount(StorageWire("src", "files", "server", "", "read", 1, "site", "site-content"), settings, "s")
    assert mount.writable is False
    return mount, folder, outside


async def _run_storage(code, *mounts):
    out = await run_python(code, {}, ["out"], 30, on_log=lambda _l: None, cancelled=lambda: False,
                           storage=list(mounts))
    return out["out"]


WRITES = """
import errno
def attempt(path):
    try:
        open(path, "w").close()
        return "written"
    except OSError as e:
        return e.errno
src = inputs["src"]
out = {"new": attempt(src + "/new.txt"), "old": attempt(src + "/embargo.yaml")}
"""


@pytest.mark.real_sandbox
async def test_a_package_folder_is_read_only_in_the_node(real_sandbox, tmp_path, monkeypatch):
    import dataclasses
    import errno
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")
    mount, folder, _ = _package_folder(tmp_path)
    out = await _run_storage(WRITES, mount)
    assert out["new"] == errno.EROFS and out["old"] == errno.EROFS, out
    assert not (folder / "new.txt").exists() and (folder / "embargo.yaml").read_text() == "active: true\n"
    # control: the same folder mounted read-write takes the same writes, so the flag is what stopped them
    control = await _run_storage(WRITES, dataclasses.replace(mount, writable=True, kind="folder"))
    assert control["new"] == "written" and control["old"] == "written", control
    (folder / "new.txt").unlink()


READS = """
def read(path):
    try:
        return open(path).read()
    except OSError as e:
        return e.errno
src = inputs["src"]
out = {"escape": read(src + "/escape"), "rel": read(src + "/rel"),
       "direct": read(inputs["par"] + "/outside.txt") if "par" in inputs else None}
"""


@pytest.mark.real_sandbox
async def test_a_link_in_a_package_folder_gives_the_node_nothing_outside_it(real_sandbox, tmp_path, monkeypatch):
    """The claim: a link inside the folder (absolute, or relative out of it) does not hand the node the
    host file it points at. The control mounts the folder's parent too, so the host file is readable by the
    sandbox when its folder is mounted: the mount is the only difference."""
    import dataclasses
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")
    mount, folder, outside = _package_folder(tmp_path)
    assert outside.read_text() == "outside-secret"  # readable by this process
    parent = dataclasses.replace(mount, port="par", host=outside.parent.resolve(), inside="/storage/par",
                                 kind="folder")
    control = await _run_storage(READS, mount, parent)
    assert control["direct"] == "outside-secret", control  # the sandbox reads it when it is mounted
    out = await _run_storage(READS, mount)
    assert out["escape"] != "outside-secret" and out["rel"] != "outside-secret", out
    assert isinstance(out["escape"], int) and isinstance(out["rel"], int), out  # both fail to open
