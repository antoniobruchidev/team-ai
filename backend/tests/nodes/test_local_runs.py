"""Runs with local services: each reaches its service through a relay socket, forwarded on 127.0.0.1 inside."""
from __future__ import annotations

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
