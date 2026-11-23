from __future__ import annotations

import asyncio
import json
import stat
from pathlib import Path

import pytest

from app.sandbox import hostproxy
from app.sandbox.hostproxy import PROXY_PORT, SOCKET_INSIDE, HostProxy

PUBLIC = "203.0.113.7"
# What the frontend's TestResults test renders: kept equal to a real reached() here.
REACHED_FIXTURE = Path(__file__).parents[3] / "frontend/src/test/fixtures/proxy-reached.json"


class Upstream:
    """A local echo server standing in for every site; records each connect the proxy makes."""

    def __init__(self):
        self.calls: list[tuple[str, int]] = []
        self.server = None

    async def start(self):
        async def echo(reader, writer):
            try:
                while data := await reader.read(65536):
                    writer.write(data)
                    await writer.drain()
            finally:
                writer.close()

        self.server = await asyncio.start_server(echo, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def connect(self, address, port):
        self.calls.append((address, port))
        return await asyncio.open_connection("127.0.0.1", self.port)

    async def stop(self):
        self.server.close()
        await self.server.wait_closed()


def _resolver(table):
    async def resolve(host):
        return table[host]
    return resolve


async def _no_blocked():
    return []


@pytest.fixture
async def upstream():
    up = await Upstream().start()
    yield up
    await up.stop()


async def _proxy(tmp_path, upstream, *, sites=("example.com",), table=None, blocked=_no_blocked, log=None):
    proxy = HostProxy(list(sites), blocked=blocked, resolve=_resolver(table or {"example.com": [PUBLIC]}),
                      connect=upstream.connect, log=log or (lambda m: None))
    sock = await proxy.start(tmp_path / "proxy")
    return proxy, sock


async def _ask(sock, head: bytes):
    reader, writer = await asyncio.open_unix_connection(str(sock))
    writer.write(head)
    await writer.drain()
    status = await asyncio.wait_for(reader.readline(), 5)
    return reader, writer, status


async def _refused(sock, head: bytes) -> bytes:
    reader, writer, status = await _ask(sock, head)
    rest = await asyncio.wait_for(reader.read(), 5)  # the proxy closes after a refusal
    writer.close()
    return status + rest


def _connect(host: str) -> bytes:
    return f"CONNECT {host} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode()


async def test_constants():
    assert PROXY_PORT == 3128
    assert SOCKET_INSIDE == "/run/teamai-proxy/proxy.sock"


async def test_allowed_host_tunnels_bytes(tmp_path, upstream):
    lines = []
    proxy, sock = await _proxy(tmp_path, upstream, log=lines.append)
    try:
        reader, writer, status = await _ask(sock, _connect("example.com:443"))
        assert status == b"HTTP/1.1 200 Connection established\r\n"
        assert await asyncio.wait_for(reader.readline(), 5) == b"\r\n"
        writer.write(b"ping")
        await writer.drain()
        assert await asyncio.wait_for(reader.readexactly(4), 5) == b"ping"
        assert upstream.calls == [(PUBLIC, 443)]
        assert len(lines) == 1 and "example.com" in lines[0] and "ping" not in lines[0]
        writer.close()
    finally:
        await proxy.close()


async def test_bytes_sent_with_the_head_are_relayed(tmp_path, upstream):
    proxy, sock = await _proxy(tmp_path, upstream)
    try:
        reader, writer, status = await _ask(sock, _connect("example.com:443") + b"hello")
        assert status.startswith(b"HTTP/1.1 200")
        await reader.readline()
        assert await asyncio.wait_for(reader.readexactly(5), 5) == b"hello"
        writer.close()
    finally:
        await proxy.close()


async def test_host_not_in_sites_is_refused(tmp_path, upstream):
    lines = []
    proxy, sock = await _proxy(tmp_path, upstream, log=lines.append,
                               table={"example.org": [PUBLIC], "example.com": [PUBLIC]})
    try:
        answer = await _refused(sock, _connect("example.org:443"))
        assert answer.startswith(b"HTTP/1.1 403 Forbidden\r\n")
        assert upstream.calls == []
        assert len(lines) == 1 and "example.org" in lines[0]
    finally:
        await proxy.close()


async def test_host_matching_is_case_and_dot_insensitive(tmp_path, upstream):
    proxy, sock = await _proxy(tmp_path, upstream)
    try:
        reader, writer, status = await _ask(sock, _connect("Example.COM.:443"))
        assert status.startswith(b"HTTP/1.1 200")
        writer.close()
        assert proxy.reached()[0]["host"] == "example.com"
    finally:
        await proxy.close()


async def test_port_other_than_443_is_refused(tmp_path, upstream):
    proxy, sock = await _proxy(tmp_path, upstream)
    try:
        answer = await _refused(sock, _connect("example.com:80"))
        assert answer.startswith(b"HTTP/1.1 403 Forbidden\r\n")
        assert upstream.calls == []
    finally:
        await proxy.close()


async def test_plain_http_request_is_refused(tmp_path, upstream):
    proxy, sock = await _proxy(tmp_path, upstream)
    try:
        answer = await _refused(sock, b"GET http://example.com/ HTTP/1.1\r\nHost: example.com\r\n\r\n")
        assert answer.startswith(b"HTTP/1.1 403 Forbidden\r\n")
        assert upstream.calls == []
    finally:
        await proxy.close()


@pytest.mark.parametrize("target", ["203.0.113.7:443", "[2001:db8::1]:443"])
async def test_ip_literal_is_refused(tmp_path, upstream, target):
    proxy, sock = await _proxy(tmp_path, upstream, sites=("example.com", "203.0.113.7"))
    try:
        answer = await _refused(sock, _connect(target))
        assert answer.startswith(b"HTTP/1.1 403 Forbidden\r\n")
        assert upstream.calls == []
    finally:
        await proxy.close()


async def test_allowed_host_resolving_to_private_address_is_refused(tmp_path, upstream):
    proxy, sock = await _proxy(tmp_path, upstream, table={"example.com": ["192.168.1.5"]})
    try:
        answer = await _refused(sock, _connect("example.com:443"))
        assert answer.startswith(b"HTTP/1.1 403 Forbidden\r\n")
        assert upstream.calls == []
    finally:
        await proxy.close()


@pytest.mark.parametrize("address", ["127.0.0.1", "127.8.8.8", "::1", "0.1.2.3", "224.0.0.1", "ff02::1",
                                     "10.1.2.3", "172.16.0.1", "100.64.0.1", "169.254.169.254", "fd00::1",
                                     "fe80::1", "::ffff:10.0.0.1", "::", "not-an-address",
                                     "240.0.0.1", "255.255.255.255", "198.18.0.1", "192.0.0.8",
                                     "2002:7f00:1::", "2002:a00:1::1", "64:ff9b::a00:1", "64:ff9b::7f00:1",
                                     "64:ff9b:1:a00:1:100::", "64:ff9b:1:cb00:71:300:a00:1", "::10.0.0.1",
                                     "::127.0.0.1", "2001:0:4136:e378::1"])
async def test_every_blocked_category_is_refused(tmp_path, upstream, address):
    proxy, sock = await _proxy(tmp_path, upstream, table={"example.com": [address]})
    try:
        answer = await _refused(sock, _connect("example.com:443"))
        assert answer.startswith(b"HTTP/1.1 403 Forbidden\r\n")
        assert upstream.calls == []
    finally:
        await proxy.close()


async def test_documentation_addresses_count_as_public(tmp_path, upstream):
    table = {"example.com": ["192.0.2.1", "198.51.100.2", "203.0.113.3", "2001:db8::4",
                             "2002:cb00:7103::", "64:ff9b::cb00:7103"]}
    proxy, sock = await _proxy(tmp_path, upstream, table=table)
    try:
        reader, writer, status = await _ask(sock, _connect("example.com:443"))
        assert status.startswith(b"HTTP/1.1 200")
        assert upstream.calls == [("192.0.2.1", 443)]
        writer.close()
    finally:
        await proxy.close()


async def test_allowed_host_resolving_to_this_machine_is_refused(tmp_path, upstream):
    asked = []

    async def blocked():
        asked.append(1)
        return ["198.51.100.9"]

    proxy, sock = await _proxy(tmp_path, upstream, blocked=blocked, table={"example.com": ["198.51.100.9"]})
    try:
        answer = await _refused(sock, _connect("example.com:443"))
        assert answer.startswith(b"HTTP/1.1 403 Forbidden\r\n")
        assert upstream.calls == []
        await _refused(sock, _connect("example.com:443"))
        assert len(asked) == 2  # asked again on every CONNECT
    finally:
        await proxy.close()


async def test_failing_blocked_or_resolve_refuses(tmp_path, upstream):
    async def broken():
        raise OSError("no")

    proxy, sock = await _proxy(tmp_path, upstream, blocked=broken)
    try:
        assert (await _refused(sock, _connect("example.com:443"))).startswith(b"HTTP/1.1 403")
    finally:
        await proxy.close()
    proxy, sock = await _proxy(tmp_path, upstream, table={"example.com": []})
    try:
        assert (await _refused(sock, _connect("example.com:443"))).startswith(b"HTTP/1.1 403")
    finally:
        await proxy.close()
    assert upstream.calls == []


async def test_any_bad_address_refuses_the_host(tmp_path, upstream):
    proxy, sock = await _proxy(tmp_path, upstream, table={"example.com": ["203.0.113.14", "10.0.0.1"]})
    try:
        answer = await _refused(sock, _connect("example.com:443"))
        assert answer.startswith(b"HTTP/1.1 403 Forbidden\r\n")
        assert upstream.calls == []
    finally:
        await proxy.close()


@pytest.mark.parametrize("head", [b"\x00garbage\r\n\r\n", b"CONNECT example.com:443\r\n\r\n",
                                  b"CONNECT example.com:443 HTTP/1.1\r\n\x01bad: header\r\n\r\n",
                                  b"CONNECT " + b"a" * 9000 + b" HTTP/1.1\r\n\r\n"])
async def test_malformed_head_is_a_400(tmp_path, upstream, head):
    proxy, sock = await _proxy(tmp_path, upstream)
    try:
        answer = await _refused(sock, head)
        assert answer.startswith(b"HTTP/1.1 400 Bad Request\r\n")
        assert upstream.calls == []
    finally:
        await proxy.close()


async def test_slow_head_is_cut(tmp_path, upstream, monkeypatch):
    monkeypatch.setattr(hostproxy, "HEAD_TIMEOUT", 0.2)
    proxy, sock = await _proxy(tmp_path, upstream)
    try:
        reader, writer = await asyncio.open_unix_connection(str(sock))
        writer.write(b"CONNECT example.com:443 HTTP/1.1\r\n")
        await writer.drain()
        await asyncio.wait_for(reader.read(), 5)  # closed without a tunnel
        writer.close()
        assert upstream.calls == []
    finally:
        await proxy.close()


async def test_close_cuts_open_tunnels(tmp_path, upstream):
    proxy, sock = await _proxy(tmp_path, upstream)
    reader, writer, status = await _ask(sock, _connect("example.com:443"))
    assert status.startswith(b"HTTP/1.1 200")
    await reader.readline()
    await asyncio.wait_for(proxy.close(), 5)
    assert await asyncio.wait_for(reader.read(), 5) == b""
    writer.close()
    assert not sock.exists()


async def test_socket_folder_is_private(tmp_path, upstream):
    proxy, sock = await _proxy(tmp_path, upstream)
    try:
        assert sock == tmp_path / "proxy" / "proxy.sock"
        assert stat.S_IMODE((tmp_path / "proxy").stat().st_mode) == 0o700
        assert stat.S_ISSOCK(sock.stat().st_mode)
    finally:
        await proxy.close()


async def test_reached_counts_connections_bytes_and_refusals(tmp_path, upstream):
    proxy, sock = await _proxy(tmp_path, upstream, sites=("example.com", "*.example.com"),
                               table={"example.com": [PUBLIC], "a.example.com": ["10.0.0.1"]})
    try:
        for payload in (b"ping", b"hello"):
            reader, writer, status = await _ask(sock, _connect("example.com:443"))
            await reader.readline()
            writer.write(payload)
            await writer.drain()
            await reader.readexactly(len(payload))
            writer.close()
            await writer.wait_closed()
        await _refused(sock, _connect("example.org:443"))
        await _refused(sock, _connect("example.com:80"))
        await _refused(sock, _connect("a.example.com:443"))
        for _ in range(50):  # the tunnels finish counting once both sides are closed
            if sum(e.get("connections", 0) for e in proxy.reached()) == 2:
                break
            await asyncio.sleep(0.02)
        assert proxy.reached() == [
            {"host": "a.example.com", "refused": 1},
            {"host": "example.com", "connections": 2, "bytes_up": 9, "bytes_down": 9, "refused": 1},
            {"host": "example.org", "refused": 1},
        ]
        assert proxy.reached() == json.loads(REACHED_FIXTURE.read_text())
    finally:
        await proxy.close()


async def test_ip_literal_with_a_scope_suffix_never_reaches_log_or_reached(tmp_path, upstream):
    lines = []
    proxy, sock = await _proxy(tmp_path, upstream, log=lines.append)
    try:
        suffix = "SECRET\tpayload" + "x" * 200
        answer = await _refused(sock, _connect(f"1.2.3.4%{suffix}:443"))
        assert answer.startswith(b"HTTP/1.1 400 Bad Request\r\n")
        assert b"SECRET" not in answer
        assert not any("SECRET" in line for line in lines)
        assert "SECRET" not in repr(proxy.reached())
        assert upstream.calls == []
    finally:
        await proxy.close()


async def test_ip_literal_is_recorded_as_its_normalised_address(tmp_path, upstream):
    lines = []
    proxy, sock = await _proxy(tmp_path, upstream, log=lines.append)
    try:
        await _refused(sock, _connect("[2001:0DB8:0::1]:443"))
        assert proxy.reached() == [{"host": "2001:db8::1", "refused": 1}]
        assert "2001:db8::1" in lines[0] and "0DB8" not in lines[0]
    finally:
        await proxy.close()


async def test_overlong_name_is_a_400(tmp_path, upstream):
    proxy, sock = await _proxy(tmp_path, upstream)
    try:
        answer = await _refused(sock, _connect("a" * 254 + ":443"))
        assert answer.startswith(b"HTTP/1.1 400 Bad Request\r\n")
        assert proxy.reached() == []
    finally:
        await proxy.close()


async def test_connection_over_the_cap_gets_503(tmp_path, upstream):
    assert hostproxy.MAX_CONNECTIONS == 32
    proxy, sock = await _proxy(tmp_path, upstream)
    held = []
    try:
        for _ in range(32):
            reader, writer, status = await _ask(sock, _connect("example.com:443"))
            assert status.startswith(b"HTTP/1.1 200")
            held.append(writer)
        answer = await _refused(sock, _connect("example.com:443"))
        assert answer.startswith(b"HTTP/1.1 503 Service Unavailable\r\n")
        assert {"host": "(too many connections)", "refused": 1} in proxy.reached()
        assert len(upstream.calls) == 32
        held.pop().close()
        for _ in range(100):  # a freed slot takes a new connection again
            reader, writer, status = await _ask(sock, _connect("example.com:443"))
            if status.startswith(b"HTTP/1.1 200"):
                held.append(writer)
                break
            writer.close()
            await asyncio.sleep(0.02)
        else:
            pytest.fail("the freed slot was never reused")
    finally:
        for writer in held:
            writer.close()
        await proxy.close()


async def test_resolver_that_never_returns_is_refused(tmp_path, upstream, monkeypatch):
    assert hostproxy.RESOLVE_TIMEOUT_S == 5
    monkeypatch.setattr(hostproxy, "RESOLVE_TIMEOUT_S", 0.2)

    async def hang(host):
        await asyncio.Event().wait()

    proxy = HostProxy(["example.com"], blocked=_no_blocked, resolve=hang, connect=upstream.connect)
    sock = await proxy.start(tmp_path / "proxy")
    try:
        answer = await asyncio.wait_for(_refused(sock, _connect("example.com:443")), 3)
        assert answer.startswith(b"HTTP/1.1 403 Forbidden\r\n")
        assert b"cannot resolve" in answer
        assert upstream.calls == []
    finally:
        await proxy.close()


async def test_connect_that_never_returns_is_a_502(tmp_path, upstream, monkeypatch):
    assert hostproxy.CONNECT_TIMEOUT_S == 10
    monkeypatch.setattr(hostproxy, "CONNECT_TIMEOUT_S", 0.2)

    async def hang(address, port):
        await asyncio.Event().wait()

    proxy = HostProxy(["example.com"], blocked=_no_blocked, resolve=_resolver({"example.com": [PUBLIC]}),
                      connect=hang)
    sock = await proxy.start(tmp_path / "proxy")
    try:
        answer = await asyncio.wait_for(_refused(sock, _connect("example.com:443")), 3)
        assert answer.startswith(b"HTTP/1.1 502 Bad Gateway\r\n")
    finally:
        await proxy.close()


async def test_distinct_hosts_past_the_cap_fold_into_other(tmp_path, upstream):
    assert hostproxy.MAX_HOSTS == 50
    proxy, sock = await _proxy(tmp_path, upstream)
    try:
        for i in range(60):
            await _refused(sock, _connect(f"h{i:02d}.example.org:443"))
        reached = proxy.reached()
        assert len(reached) == 51
        assert {"host": "(other)", "refused": 10} in reached
        assert {e["host"] for e in reached} - {"(other)"} == {f"h{i:02d}.example.org" for i in range(50)}
    finally:
        await proxy.close()


async def test_a_flood_past_both_caps_holds_at_most_the_cap_draining(tmp_path, upstream):
    cap = hostproxy.MAX_CONNECTIONS
    proxy, sock = await _proxy(tmp_path, upstream)
    held, silent, peak = [], [], [0]

    async def watch():
        while True:
            peak[0] = max(peak[0], len(proxy._overflow))
            await asyncio.sleep(0)

    watcher = asyncio.ensure_future(watch())
    try:
        for _ in range(cap):
            reader, writer, status = await _ask(sock, _connect("example.com:443"))
            assert status.startswith(b"HTTP/1.1 200")
            held.append(writer)
        for _ in range(100):  # silent: they never send a head
            silent.append(await asyncio.open_unix_connection(str(sock)))
        for _ in range(100):  # until the proxy has seen all of them
            if {"host": "(too many connections)", "refused": 100} in proxy.reached():
                break
            await asyncio.sleep(0.02)
        assert {"host": "(too many connections)", "refused": 100} in proxy.reached()
        assert peak[0] <= cap
        for _, writer in silent:
            writer.close()
        held.pop().close()
        for _ in range(100):
            reader, writer, status = await _ask(sock, _connect("example.com:443"))
            if status.startswith(b"HTTP/1.1 200"):
                held.append(writer)
                break
            writer.close()
            await asyncio.sleep(0.02)
        else:
            pytest.fail("the proxy no longer answers after the flood")
        assert peak[0] <= cap
    finally:
        watcher.cancel()
        for writer in held:
            writer.close()
        await proxy.close()


async def test_longest_name_with_a_trailing_dot_is_accepted(tmp_path, upstream):
    name = "a" * 63 + "." + "b" * 63 + "." + "c" * 63 + "." + "d" * 61
    assert len(name) == 253
    proxy, sock = await _proxy(tmp_path, upstream, sites=(name,), table={name: [PUBLIC]})
    try:
        reader, writer, status = await _ask(sock, _connect(name + ".:443"))
        assert status.startswith(b"HTTP/1.1 200")
        writer.close()
        answer = await _refused(sock, _connect(name + "e.:443"))
        assert answer.startswith(b"HTTP/1.1 400 Bad Request\r\n")
    finally:
        await proxy.close()


async def test_blocked_that_never_returns_is_refused(tmp_path, upstream, monkeypatch):
    monkeypatch.setattr(hostproxy, "RESOLVE_TIMEOUT_S", 0.2)

    async def hang():
        await asyncio.Event().wait()

    proxy, sock = await _proxy(tmp_path, upstream, blocked=hang)
    try:
        answer = await asyncio.wait_for(_refused(sock, _connect("example.com:443")), 3)
        assert answer.startswith(b"HTTP/1.1 403 Forbidden\r\n")
        assert upstream.calls == []
    finally:
        await proxy.close()
