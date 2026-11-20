import asyncio

import pytest

from app.serving.proxy import Exposure, ReachProxy, bind_hosts


async def _echo_server():
    async def handle(reader, writer):
        data = await reader.read(100)
        writer.write(data.upper())
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


def _free_port() -> int:
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_bytes_pass_through_both_ways_and_each_connection_is_counted():
    server, target = await _echo_server()
    port = _free_port()
    seen = []
    proxy = ReachProxy(Exposure(port=port, reach="machine", target=target), ["127.0.0.1"],
                       lambda: seen.append(1))
    await proxy.start()
    try:
        for _ in range(2):
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"hello")
            await writer.drain()
            assert await asyncio.wait_for(reader.read(100), 5) == b"HELLO"
            writer.close()
        assert proxy.count == 2 and len(seen) == 2
    finally:
        await proxy.stop()
        server.close()
        await server.wait_closed()
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", port)


def test_bind_hosts_never_opens_a_public_or_wildcard_address():
    addrs = ["127.0.0.1", "192.168.1.5", "203.0.113.7", "0.0.0.0", "10.1.2.3", "172.32.0.1", "fe80::1"]
    assert bind_hosts("machine", addrs) == ["127.0.0.1"]
    assert bind_hosts("home", ["127.0.0.1", "192.168.1.5", "203.0.113.7"]) == ["127.0.0.1", "192.168.1.5"]
    assert bind_hosts("home", addrs) == ["127.0.0.1", "192.168.1.5", "10.1.2.3"]


async def test_a_taken_port_fails_with_its_number():
    server, taken = await _echo_server()
    try:
        proxy = ReachProxy(Exposure(port=taken, reach="machine", target=1), ["127.0.0.1"], lambda: None)
        with pytest.raises(OSError, match=f"port {taken} is already in use on this machine"):
            await proxy.start()
        await proxy.stop()
    finally:
        server.close()
        await server.wait_closed()
