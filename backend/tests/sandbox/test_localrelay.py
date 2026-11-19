"""The relay a run reaches its local services through: one unix socket per target, piped to that address only."""
from __future__ import annotations

import asyncio
import socket

from app.sandbox import localrelay
from app.sandbox.localrelay import LocalRelay


async def _echo_server():
    async def echo(reader, writer):
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(echo, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


def _closed_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def _closed_by_relay(reader) -> bool:
    """Whether the relay ended the connection (EOF or reset) without sending anything."""
    try:
        return await asyncio.wait_for(reader.read(100), 5) == b""
    except ConnectionError:
        return True


async def test_relay_pipes_to_the_configured_address(tmp_path):
    server, port = await _echo_server()
    relay = LocalRelay([("127.0.0.1", port)], log=lambda m: None)
    try:
        socks = await relay.start(tmp_path / "local")
        assert [p.name for p in socks] == ["0.sock"]
        reader, writer = await asyncio.open_unix_connection(str(socks[0]))
        writer.write(b"ping")
        await writer.drain()
        assert await asyncio.wait_for(reader.readexactly(4), 5) == b"ping"
        writer.close()
    finally:
        await relay.close()
        server.close()
        await server.wait_closed()
    assert not (tmp_path / "local" / "0.sock").exists()


async def test_relay_names_one_socket_per_target_in_order(tmp_path):
    seen = []

    async def connect(host, port):
        seen.append((host, port))
        raise OSError("no")

    relay = LocalRelay([("127.0.0.1", 6379), ("::1", 5432)], log=lambda m: None, connect=connect)
    try:
        socks = await relay.start(tmp_path / "local")
        assert [p.name for p in socks] == ["0.sock", "1.sock"]
        for path in reversed(socks):
            reader, writer = await asyncio.open_unix_connection(str(path))
            assert await _closed_by_relay(reader)
            writer.close()
    finally:
        await relay.close()
    assert seen == [("::1", 5432), ("127.0.0.1", 6379)]  # the address as configured, IPv6 as-is


async def test_relay_logs_a_refused_connection_once(tmp_path):
    port = _closed_port()
    lines = []
    relay = LocalRelay([("127.0.0.1", port)], log=lines.append)
    try:
        (sock,) = await relay.start(tmp_path / "local")
        for _ in range(2):
            reader, writer = await asyncio.open_unix_connection(str(sock))
            assert await _closed_by_relay(reader)
            writer.close()
    finally:
        await relay.close()
    assert lines == [f"local: 127.0.0.1:{port} refused the connection"]
    assert sum("refused" in line for line in lines) == 1


async def test_relay_connects_before_reading_the_client(tmp_path):
    connected = asyncio.Event()

    async def connect(host, port):
        connected.set()
        raise OSError("no")

    relay = LocalRelay([("127.0.0.1", 6379)], log=lambda m: None, connect=connect)
    try:
        (sock,) = await relay.start(tmp_path / "local")
        reader, writer = await asyncio.open_unix_connection(str(sock))  # sends nothing at all
        await asyncio.wait_for(connected.wait(), 5)
        writer.close()
    finally:
        await relay.close()


async def test_relay_caps_connections(tmp_path, monkeypatch):
    assert localrelay.MAX_CONNECTIONS == 32 and localrelay.CONNECT_TIMEOUT_S == 10.0
    monkeypatch.setattr(localrelay, "MAX_CONNECTIONS", 1)
    server, port = await _echo_server()
    relay = LocalRelay([("127.0.0.1", port)], log=lambda m: None)
    try:
        (sock,) = await relay.start(tmp_path / "local")
        r1, w1 = await asyncio.open_unix_connection(str(sock))
        w1.write(b"one")
        await w1.drain()
        assert await asyncio.wait_for(r1.readexactly(3), 5) == b"one"  # the first holds the only slot
        r2, w2 = await asyncio.open_unix_connection(str(sock))
        w2.write(b"two")
        assert await _closed_by_relay(r2)
        w2.close()
        w1.write(b"still")
        await w1.drain()
        assert await asyncio.wait_for(r1.readexactly(5), 5) == b"still"
        w1.close()
    finally:
        await relay.close()
        server.close()
        await server.wait_closed()


async def test_a_connect_that_never_returns_is_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(localrelay, "CONNECT_TIMEOUT_S", 0.2)
    lines = []

    async def hang(host, port):
        await asyncio.Event().wait()

    relay = LocalRelay([("127.0.0.1", 6379)], log=lines.append, connect=hang)
    try:
        (sock,) = await relay.start(tmp_path / "local")
        reader, writer = await asyncio.open_unix_connection(str(sock))
        assert await _closed_by_relay(reader)
        writer.close()
    finally:
        await relay.close()
    assert lines == ["local: 127.0.0.1:6379 refused the connection"]


async def _reply_after_eof_server(reply_after: bool = True):
    """Reads to EOF, then (if reply_after) answers with what it got; otherwise it stays open, silent."""
    async def serve(reader, writer):
        try:
            data = await reader.read()
            if reply_after:
                writer.write(b"got " + data)
                await writer.drain()
            else:
                await asyncio.sleep(3)  # longer than the half-closed bound the test sets
        finally:
            writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def test_a_client_that_half_closes_still_gets_the_reply(tmp_path):
    # The in-sandbox forwarder sends, shuts down its write side, then reads the answer.
    server, port = await _reply_after_eof_server()
    relay = LocalRelay([("127.0.0.1", port)], log=lambda m: None)
    try:
        socks = await relay.start(tmp_path / "local")
        reader, writer = await asyncio.open_unix_connection(str(socks[0]))
        writer.write(b"ping")
        await writer.drain()
        writer.write_eof()
        assert await asyncio.wait_for(reader.read(), 5) == b"got ping"
        writer.close()
    finally:
        await relay.close()
        server.close()
        await server.wait_closed()


async def test_a_half_closed_connection_ends_when_the_peer_stays_silent(tmp_path, monkeypatch):
    from app.sandbox import hostproxy
    monkeypatch.setattr(hostproxy, "HALF_CLOSED_S", 0.2)
    server, port = await _reply_after_eof_server(reply_after=False)
    relay = LocalRelay([("127.0.0.1", port)], log=lambda m: None)
    try:
        socks = await relay.start(tmp_path / "local")
        reader, writer = await asyncio.open_unix_connection(str(socks[0]))
        writer.write(b"ping")
        await writer.drain()
        writer.write_eof()
        assert await _closed_by_relay(reader)
        writer.close()
    finally:
        await relay.close()
        server.close()
        await server.wait_closed()
