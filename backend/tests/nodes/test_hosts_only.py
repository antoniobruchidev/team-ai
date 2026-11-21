"""Hosts-only runs: no network of their own, the internet only through the host proxy."""
from __future__ import annotations

import asyncio
import secrets
import socket
import subprocess
import sys
from pathlib import Path

import pytest

import app.nodes.subprocess_runner as runner
from app.config import Settings
from app.nodes.base import NodeError
from app.nodes.subprocess_runner import BOOTSTRAP, FORWARDER, run_python
from app.sandbox import get_sandbox, set_sandbox
from app.sandbox.hostproxy import PROXY_PORT, SOCKET_INSIDE, HostProxy
from sandbox_fake import RecordingSandbox

PROXY_ENV = {
    "TEAMAI_PROXY_SOCKET": "/run/teamai-proxy/proxy.sock",
    "HTTPS_PROXY": "http://127.0.0.1:3128", "https_proxy": "http://127.0.0.1:3128",
    "HTTP_PROXY": "http://127.0.0.1:3128", "http_proxy": "http://127.0.0.1:3128",
    "NO_PROXY": "",
}


@pytest.fixture
def use_sandbox():
    previous = get_sandbox()
    yield set_sandbox
    set_sandbox(previous)


class TrackedProxy(HostProxy):
    """A HostProxy that records what the run did with it."""

    made: list[TrackedProxy] = []

    def __init__(self, sites, **kw):
        super().__init__(sites, **kw)
        self.sites = list(sites)
        self.kw = kw
        self.folder: Path | None = None
        self.closed = False
        self.reached_calls = 0
        TrackedProxy.made.append(self)

    async def start(self, folder):
        self.folder = folder
        return await super().start(folder)

    def reached(self):
        self.reached_calls += 1
        assert not self.closed, "reached() after close()"
        return [{"host": "example.com", "refused": 1}]

    async def close(self):
        self.closed = True
        await super().close()


@pytest.fixture
def tracked(monkeypatch):
    TrackedProxy.made = []
    monkeypatch.setattr(runner, "HostProxy", TrackedProxy)
    return TrackedProxy.made


async def _go(code="result = 1", **kw):
    return await run_python(code, {}, ["result"], 10, on_log=lambda _l: None, cancelled=lambda: False, **kw)


async def test_hosts_spawn_without_network_and_with_the_proxy_mount(use_sandbox, tracked):
    sb = RecordingSandbox()
    use_sandbox(sb)
    reached = []
    assert await _go(hosts=["example.com"], on_reach=reached.append) == {"result": 1}
    (call,) = sb.calls
    assert call["network"] is False
    assert not call.get("lan") and not call.get("host_ports")
    (proxy,) = tracked
    assert proxy.sites == ["example.com"]
    proxy_mounts = [m for m in call["mounts"] if m.inside == "/run/teamai-proxy"]
    assert [(m.host, m.writable) for m in proxy_mounts] == [(proxy.folder, False)]
    assert call["env"] == PROXY_ENV
    assert SOCKET_INSIDE == PROXY_ENV["TEAMAI_PROXY_SOCKET"]
    assert reached == [[{"host": "example.com", "refused": 1}]]


async def test_draft_without_proxy_env_has_no_network(use_sandbox, tracked):
    sb = RecordingSandbox()
    use_sandbox(sb)
    reached = []
    assert await _go(hosts=[], on_reach=reached.append) == {"result": 1}
    (call,) = sb.calls
    assert call["network"] is False and call["mounts"] == []
    assert not any(k in (call.get("env") or {}) for k in PROXY_ENV)
    assert tracked == []
    assert reached == [[]]


async def test_hosts_none_keeps_the_spawn_as_it_was(use_sandbox, tracked):
    sb = RecordingSandbox()
    use_sandbox(sb)
    assert await _go(network=True) == {"result": 1}
    (call,) = sb.calls
    assert call["network"] is True and "env" not in call
    assert tracked == []


@pytest.mark.parametrize("extra", [{"network": True}, {"lan": True}, {"host_ports": [8188]}])
async def test_hosts_with_lan_or_host_ports_is_a_value_error(use_sandbox, tracked, extra):
    sb = RecordingSandbox()
    use_sandbox(sb)
    for hosts in (["example.com"], []):
        with pytest.raises(ValueError):
            await _go(hosts=hosts, **extra)
    assert sb.calls == [] and tracked == []


async def test_the_proxy_is_closed_when_the_run_ends(use_sandbox, tracked):
    use_sandbox(RecordingSandbox())
    reached = []
    await _go(hosts=["example.com"], on_reach=reached.append)
    with pytest.raises(NodeError):
        await _go("raise RuntimeError('boom')", hosts=["example.com"], on_reach=reached.append)
    assert [p.closed for p in tracked] == [True, True]
    assert [p.reached_calls for p in tracked] == [1, 1]  # on_reach got the list before close
    assert len(reached) == 2
    for p in tracked:
        assert not p.folder.exists()  # the socket's folder goes with the proxy


async def test_the_proxy_is_closed_when_the_run_is_cancelled(use_sandbox, tracked):
    use_sandbox(RecordingSandbox())
    reached = []
    task = asyncio.ensure_future(_go("import time; time.sleep(30)", hosts=["example.com"], on_reach=reached.append))
    await asyncio.sleep(0.5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    (proxy,) = tracked
    assert proxy.closed and proxy.reached_calls == 1 and len(reached) == 1


async def test_blocked_defaults_to_the_sandbox_host_addresses(use_sandbox, tracked):
    class WithHosts(RecordingSandbox):
        async def host_addresses(self):
            return ["198.51.100.4"]

    use_sandbox(WithHosts())
    await _go(hosts=["example.com"])
    use_sandbox(RecordingSandbox())
    await _go(hosts=["example.com"])
    blocked = [await p.kw["blocked"]() for p in tracked]
    assert blocked == [["198.51.100.4"], []]

    async def mine():
        return ["203.0.113.9"]

    await _go(hosts=["example.com"], blocked=mine)
    assert tracked[-1].kw["blocked"] is mine


async def test_proxy_refusals_reach_the_warn_log(use_sandbox, tracked):
    use_sandbox(RecordingSandbox())
    warned = []
    await _go(hosts=["example.com"], on_warn=warned.append)
    tracked[0].kw["log"]("proxy refused 192.0.2.1: x")
    assert warned == ["proxy: proxy refused 192.0.2.1: x"]


def test_bootstrap_starts_the_forwarder_before_the_code():
    assert BOOTSTRAP.startswith(FORWARDER)
    start = BOOTSTRAP.index("_teamai_forward(", len(FORWARDER))
    assert start < BOOTSTRAP.index('exec(compile(payload["code"]')
    assert f"{PROXY_PORT}" in BOOTSTRAP[start:start + 200] and "TEAMAI_PROXY_SOCKET" in BOOTSTRAP


def test_bootstrap_forwarder_pipes_loopback_to_the_socket(tmp_path):
    path = tmp_path / "echo.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(4)
    server.settimeout(10)

    child = subprocess.Popen(
        [sys.executable, "-I", "-c",
         FORWARDER + "import sys\nsys.stderr.write(str(_teamai_forward(sys.argv[1], 0)) + '\\n')\n"
                     "sys.stderr.flush()\nsys.stdin.read()\n", str(path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        port = int(child.stderr.readline())
        client = socket.create_connection(("127.0.0.1", port), timeout=10)
        conn, _ = server.accept()
        conn.settimeout(10)
        client.sendall(b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
        got = b""
        while len(got) < 36:
            got += conn.recv(100)
        assert got == b"CONNECT example.com:443 HTTP/1.1\r\n\r\n"
        conn.sendall(b"HTTP/1.1 200 ok\r\n\r\n")
        conn.close()  # the socket's end closes: the loopback client sees EOF after the reply
        client.settimeout(10)
        back = b""
        while chunk := client.recv(100):
            back += chunk
        assert back == b"HTTP/1.1 200 ok\r\n\r\n"
        client.close()
        child.stdin.close()
        assert child.wait(10) == 0
        assert child.stdout.read() == b""  # stdout carries the runner's protocol: nothing from the forwarder
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        server.close()


def test_the_forwarder_never_keeps_the_process_alive(tmp_path):
    out = subprocess.run(
        [sys.executable, "-I", "-c", FORWARDER + "_teamai_forward(" + repr(str(tmp_path / "none.sock")) + ", 0)\n"],
        capture_output=True, timeout=10)
    assert out.returncode == 0 and out.stdout == b"" and out.stderr == b""


@pytest.mark.real_sandbox
async def test_a_real_hosts_only_run_reaches_only_the_proxy(tmp_path, use_sandbox):
    import app.sandbox
    tag = secrets.token_hex(4)
    settings = Settings(data_dir=tmp_path / "data", sandbox_slice=f"teamai-sbxtest-{tag}.slice",
                        sandbox_unit_prefix=f"teamai-sbxtest-{tag}-")
    sb = await app.sandbox.start_sandbox(settings)
    if not sb.available:
        pytest.skip(f"sandbox unavailable: {sb.reason}")
    use_sandbox(sb)
    code = (
        "import os, socket\n"
        "s = socket.create_connection(('127.0.0.1', 3128), timeout=10)\n"
        "s.sendall(b'CONNECT 192.0.2.1:443 HTTP/1.1\\r\\n\\r\\n')\n"
        "answer = s.recv(200).decode().split('\\r\\n')[0]\n"
        "try:\n"
        "    socket.create_connection(('192.0.2.1', 443), timeout=3)\n"
        "    direct = 'reached'\n"
        "except OSError:\n"
        "    direct = 'no route'\n"
        "result = [answer, direct, os.environ['HTTPS_PROXY']]\n"
    )
    reached = []
    try:
        out = await run_python(code, {}, ["result"], 30, on_log=lambda _l: None, cancelled=lambda: False,
                               hosts=["example.com"], on_reach=reached.append)
    finally:
        await sb.sweep()
        subprocess.run(["systemctl", "--user", "stop", sb.slice], capture_output=True)
    assert out == {"result": ["HTTP/1.1 403 Forbidden", "no route", "http://127.0.0.1:3128"]}
    assert reached == [[{"host": "192.0.2.1", "refused": 1}]]
