"""The real sandbox on this machine; skipped where its start check fails (e.g. cloud sessions)."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

import app.sandbox
from app.config import Settings
from app.sandbox import Limits, systemd

pytestmark = [pytest.mark.real_sandbox,
              pytest.mark.skipif(sys.platform == "darwin", reason="Linux's sandbox (systemd and bwrap): a Mac's is tried in test_mac_sandbox.py")]

PY = sys.executable


@pytest.fixture
async def make_sandbox(tmp_path):
    """Start sandboxes on a slice and unit prefix of their own, never the live backend's."""
    made = []

    async def make(**overrides):
        tag = secrets.token_hex(4)
        settings = Settings(data_dir=tmp_path / "data", sandbox_slice=f"teamai-sbxtest-{tag}.slice",
                            sandbox_unit_prefix=f"teamai-sbxtest-{tag}-", **overrides)
        sb = await app.sandbox.start_sandbox(settings)
        if not sb.available:
            pytest.skip(f"sandbox unavailable: {sb.reason}")
        made.append(sb)
        return sb

    yield make
    for sb in made:
        await sb.sweep()
        subprocess.run(["systemctl", "--user", "stop", sb.slice], capture_output=True)


async def _run(sb, code: str, *, limits=Limits(), network=False, lan=False, mounts=(), timeout=60):
    spawned = await sb.spawn([PY, "-I", "-c", code], python=PY, limits=limits, network=network, lan=lan,
                             mounts=list(mounts), timeout_s=timeout)
    try:
        out, err = await asyncio.wait_for(spawned.proc.communicate(), timeout)
    except asyncio.TimeoutError:
        await spawned.kill()
        raise
    return spawned, out.decode(), err.decode()


def _units(sb) -> str:
    return subprocess.run(["systemctl", "--user", "list-units", "--all", "--no-legend", f"{sb.prefix}*"],
                          capture_output=True, text=True).stdout.strip()


async def test_runs_code(make_sandbox):
    sb = await make_sandbox()
    spawned, out, err = await _run(sb, "print(6 * 7)")
    assert (spawned.proc.returncode, out) == (0, "42\n"), err
    assert await spawned.outcome() is None
    assert _units(sb) == ""


async def test_memory_limit(make_sandbox):
    sb = await make_sandbox()
    spawned, out, err = await _run(sb, "b = b'x' * (300 * 1024 * 1024); print('survived')",
                                   limits=Limits(memory_mb=128))
    assert "survived" not in out
    assert await spawned.outcome() == "out of memory (limit 128 MB)"
    os.kill(os.getpid(), 0)  # the test process itself is still here


def _journal(unit: str) -> str:
    return subprocess.run(["journalctl", "--user", "-u", f"{unit}.service", "--no-pager", "-o", "cat"],
                          capture_output=True, text=True).stdout


async def test_memory_limit_leaves_no_oom_kill_result(make_sandbox):
    """GNOME shows "forced to stop" for every user unit that fails with result 'oom-kill'; the cap must not."""
    sb = await make_sandbox()
    spawned, out, err = await _run(sb, "b = b'x' * (300 * 1024 * 1024); print('survived')",
                                   limits=Limits(memory_mb=128))
    assert await spawned.outcome() == "out of memory (limit 128 MB)"
    for _ in range(50):  # the journal lags the unit a little
        log = _journal(spawned.unit)
        if "OOM killer" in log and ("Failed with result" in log or "Deactivated" in log or "Stopped" in log):
            break
        await asyncio.sleep(0.1)
    else:
        pytest.skip("the user journal does not show the unit")
    assert "oom-kill" not in log, log


async def test_memory_limit_in_a_helper_ends_the_whole_run(make_sandbox):
    """A helper process over the cap ends the run at once, not when the main process finishes."""
    sb = await make_sandbox()
    code = ("import subprocess, sys, time\n"
            "subprocess.run([sys.executable, '-I', '-c', \"b = b'x' * (300 * 1024 * 1024)\"])\n"
            "time.sleep(20); print('survived')\n")
    start = asyncio.get_running_loop().time()
    spawned, out, err = await _run(sb, code, limits=Limits(memory_mb=128))
    assert "survived" not in out
    assert asyncio.get_running_loop().time() - start < 10
    assert await spawned.outcome() == "out of memory (limit 128 MB)"


async def test_memory_limit_message_is_own(make_sandbox):
    """The node's own limit is named every time, never the limit of all sandboxes together."""
    sb = await make_sandbox()
    outcomes = []
    for _ in range(10):
        spawned, out, err = await _run(sb, "b = b'x' * (300 * 1024 * 1024); print('survived')",
                                       limits=Limits(memory_mb=128))
        assert "survived" not in out
        outcomes.append(await spawned.outcome())
    assert outcomes == ["out of memory (limit 128 MB)"] * 10, outcomes


async def test_tasks_limit(make_sandbox):
    sb = await make_sandbox()
    code = (
        "import subprocess\n"
        "ps = []\n"
        "try:\n"
        "    while True: ps.append(subprocess.Popen(['sleep', '30']))\n"
        "except OSError as e: print('stopped at', len(ps), e)\n"
    )
    spawned, out, err = await _run(sb, code, limits=Limits(tasks=16))
    assert "stopped at" in out, err
    assert await spawned.outcome() == "too many processes (limit 16)"


async def test_kill_leaves_nothing(make_sandbox):
    sb = await make_sandbox()
    spawned = await sb.spawn(["sh", "-c", "sleep 300 & sleep 300"], python=PY, limits=Limits(), network=False,
                             mounts=[], timeout_s=300)
    await asyncio.sleep(1)
    assert _units(sb) != ""
    await spawned.kill()
    await spawned.kill()  # idempotent
    await asyncio.wait_for(spawned.proc.wait(), 10)
    assert _units(sb) == ""


async def test_hidden_files(make_sandbox, tmp_path, monkeypatch):
    sb = await make_sandbox()
    secret = tmp_path / "secret.txt"
    secret.write_text("host only")
    home = Path.home()
    # The interpreter's own folders may sit under the home; nothing else of it may show.
    allowed = {p.relative_to(home).parts[0] for p in await sb.python_paths(PY) if p.is_relative_to(home)}
    repo_app = Path(app.sandbox.__file__).resolve().parents[1]
    code = (
        "import os, json\n"
        f"secret, home, repo_app = {str(secret)!r}, {str(home)!r}, {str(repo_app)!r}\n"
        "try:\n"
        "    open(secret).read(); seen = True\n"
        "except OSError: seen = False\n"
        "print(json.dumps({'seen': seen, 'home': sorted(os.listdir(home)) if os.path.exists(home) else None,\n"
        "  'repo_app': os.path.exists(repo_app), 'harness': [k for k in os.environ if k.startswith('HARNESS_')],\n"
        "  'env': sorted(os.environ)}))\n"
    )
    spawned, out, err = await _run(sb, code)
    assert spawned.proc.returncode == 0, err
    seen = json.loads(out)
    assert seen["seen"] is False
    assert seen["home"] is None or set(seen["home"]) <= allowed
    assert seen["repo_app"] is False
    assert seen["harness"] == []
    assert set(seen["env"]) <= {"PATH", "HOME", "LANG", "PYTHONDONTWRITEBYTECODE", "PWD"}


async def test_no_network(make_sandbox):
    sb = await make_sandbox()
    code = (
        "import socket\n"
        "try:\n"
        "    socket.create_connection(('1.1.1.1', 443), 3); print('connected')\n"
        "except OSError as e: print('blocked', e)\n"
    )
    spawned, out, err = await _run(sb, code)
    assert out.startswith("blocked"), out + err


async def test_network_internet_only(make_sandbox):
    sb = await make_sandbox()
    if not sb.network:
        pytest.skip(sb.network_reason)
    # One listener on every host address, IPv4 and IPv6: the sandbox must reach none of them.
    listener = socket.socket(socket.AF_INET6)
    listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    listener.bind(("::", 0))
    listener.listen()
    port = listener.getsockname()[1]
    targets = ["127.0.0.1", *await sb.host_addresses()]
    code = (
        "import socket, struct\n"
        "print('dns', socket.gethostbyname('example.com'))\n"
        "gw = None\n"
        "for line in open('/proc/net/route').read().splitlines()[1:]:\n"
        "    f = line.split()\n"
        "    if f[1] == '00000000': gw = socket.inet_ntoa(struct.pack('<L', int(f[2], 16)))\n"
        f"for host in [gw, *{targets!r}]:\n"
        "    try:\n"
        f"        socket.create_connection((host, {port}), 3); print('reached', host)\n"
        "    except OSError: print('refused', host)\n"
    )
    try:
        spawned, out, err = await _run(sb, code, network=True, timeout=120)
    finally:
        listener.close()
    assert spawned.proc.returncode == 0, err
    assert "dns " in out
    assert "reached" not in out, out
    assert out.count("refused") == len(targets) + 1, out


async def test_slice_limit(make_sandbox):
    sb = await make_sandbox(sandbox_memory_max="256M")
    code = "import time; b = b'x' * (200 * 1024 * 1024); time.sleep(3); print('survived')"
    runs = await asyncio.gather(*(_run(sb, code, limits=Limits(memory_mb=256)) for _ in range(2)))
    outcomes = [await spawned.outcome() for spawned, _, _ in runs]
    assert "out of memory (all sandboxes together, limit 256 MB)" in outcomes, outcomes
    assert "out of memory (limit 256 MB)" not in outcomes


def _default_gateway() -> str | None:
    routes = json.loads(subprocess.run(["ip", "-j", "route", "show", "default"], capture_output=True,
                                       text=True).stdout or "[]")
    return next((r["gateway"] for r in routes if "gateway" in r), None)


def _answers(host: str, port: int) -> bool:
    try:
        socket.create_connection((host, port), 3).close()
        return True
    except OSError:
        return False


async def test_network_lan_blocked(make_sandbox):
    sb = await make_sandbox()
    if not sb.network:
        pytest.skip(sb.network_reason)
    gw = _default_gateway()
    if gw is None or not ipaddress.ip_address(gw).is_private:
        pytest.skip("no private default gateway on this machine")
    open_ports = [p for p in (53, 80) if _answers(gw, p)]
    code = (
        "import socket\n"
        "print('dns', socket.gethostbyname('example.com'))\n"
        f"for port in (53, 80):\n"
        "    try:\n"
        f"        socket.create_connection(({gw!r}, port), 3); print('reached', port)\n"
        "    except OSError: print('refused', port)\n"
    )
    spawned, out, err = await _run(sb, code, network=True, timeout=120)
    assert spawned.proc.returncode == 0, err
    assert "dns " in out, out
    assert "reached" not in out and out.count("refused") == 2, out
    if not open_ports:
        return
    # On request, the home network opens; this machine's own addresses stay blocked.
    listener = socket.socket(socket.AF_INET6)
    listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    listener.bind(("::", 0))
    listener.listen()
    hosts = await sb.host_addresses()
    code = (
        "import socket\n"
        "try:\n"
        f"    socket.create_connection(({gw!r}, {open_ports[0]}), 3); print('gateway reached')\n"
        "except OSError as e: print('gateway refused', e)\n"
        f"for host in {hosts!r}:\n"
        "    try:\n"
        f"        socket.create_connection((host, {listener.getsockname()[1]}), 3); print('reached', host)\n"
        "    except OSError: print('refused', host)\n"
    )
    try:
        spawned, out, err = await _run(sb, code, network=True, lan=True, timeout=120)
    finally:
        listener.close()
    assert spawned.proc.returncode == 0, err
    assert "gateway reached" in out, out
    assert out.count("refused") == len(hosts) and "\nreached" not in "\n" + out, out


async def test_names_without_pastas_forwarding(make_sandbox):
    """As on Debian 12, where pasta finds no name server: names work, and the server itself stays closed."""
    sb = await make_sandbox()
    server = systemd.nameserver()
    if not sb.network or server is None or server in await sb.host_addresses():
        pytest.skip(sb.network_reason if not sb.network else "no name server on another machine")
    sb.pasta_finds_dns = False
    code = (
        "import socket, struct\n"
        "print('dns', socket.gethostbyname('example.com'))\n"
        "query = struct.pack('>HHHHHH', 7, 256, 1, 0, 0, 0) + b'\\x07example\\x03com\\0' + struct.pack('>HH', 1, 1)\n"
        f"for to in ('169.254.1.1', {server!r}):\n"
        "    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(3)\n"
        "    try: s.sendto(query, (to, 53)); s.recv(600); print('udp', to)\n"
        "    except OSError: print('refused udp', to)\n"
        f"try: socket.create_connection(({server!r}, 53), 3); print('tcp reached')\n"
        "except OSError: print('refused tcp')\n"
    )
    spawned, out, err = await _run(sb, code, network=True, timeout=120)
    assert spawned.proc.returncode == 0, err
    assert "dns " in out and "\nudp 169.254.1.1" in out, out
    if ipaddress.ip_address(server) in ipaddress.ip_network("100.64.0.0/10") or ipaddress.ip_address(server).is_private:
        assert f"refused udp {server}" in out and "refused tcp" in out, out


@pytest.mark.parametrize("network", [False, True])
async def test_the_sandbox_has_no_capabilities(make_sandbox, network):
    sb = await make_sandbox()
    if network and not sb.network:
        pytest.skip(sb.network_reason)
    code = "print(open('/proc/self/status').read().split('CapEff:')[1].split()[0])"
    spawned, out, err = await _run(sb, code, network=network)
    assert spawned.proc.returncode == 0, err
    assert out.strip() == "0000000000000000", out


async def test_a_network_run_cannot_undo_its_own_block(make_sandbox):
    """With full caps it could flush the nft block; the rules live in pasta's namespace, which a new user
    namespace of the code does not own."""
    sb = await make_sandbox()
    if not sb.network:
        pytest.skip(sb.network_reason)
    nft = shutil.which("nft", path="/usr/sbin:/sbin:/usr/bin:/bin")  # PATH in the sandbox may lack sbin
    assert nft
    for argv in ([nft, "flush", "ruleset"], ["/usr/bin/unshare", "-Ur", nft, "flush", "ruleset"]):
        code = (f"import socket, subprocess\ndone = subprocess.run({argv!r}, capture_output=True, text=True)\n"
                "print('exit', done.returncode, done.stderr)\n"
                "try: socket.create_connection(('10.255.255.1', 80), 2); print('REACHED')\n"
                "except OSError: print('blocked')\n")
        spawned, out, err = await _run(sb, code, network=True)
        assert "blocked" in out and "REACHED" not in out, (argv, out, err)
        assert "exit 0" not in out and "ermi" in out, (argv, out, err)  # it ran, and was refused


async def test_storage_full(make_sandbox, tmp_path, monkeypatch):
    """A node writing past its managed Storage cap is killed with the storage message."""
    from app.nodes.base import NodeError, StorageMount
    from app.nodes.subprocess_runner import run_python

    sb = await make_sandbox()
    monkeypatch.setattr(app.sandbox, "_sandbox", sb)
    host = tmp_path / "store"
    host.mkdir()
    mount = StorageMount("media", host, "/storage/media", True, int(0.01 * 1024 ** 3), "managed")
    code = ("import time\n"
            "with open(inputs['media'] + '/big', 'wb') as f:\n"
            "    for _ in range(20): f.write(b'x' * (1024 * 1024)); f.flush()\n"
            "time.sleep(60)\nresult = 1")
    with pytest.raises(NodeError, match=r"^storage full \(limit 10 MB\)$"):
        await run_python(code, {}, ["result"], 60, on_log=lambda m: None, cancelled=lambda: False,
                         python=PY, storage=[mount])
    assert (host / "big").stat().st_size == 20 * 1024 * 1024
    assert _units(sb) == ""


async def test_an_env_interpreter_is_never_run_on_the_host(make_sandbox, tmp_path):
    """An install could replace env/bin/python with a script; inspecting it must not run it here."""
    sb = await make_sandbox()
    env = tmp_path / "env"
    (env / "bin").mkdir(parents=True)
    (env / "pyvenv.cfg").write_text(f"home = {Path(PY).parent}\n")
    marker = tmp_path / "ran-on-host"
    fake = env / "bin" / "python"
    fake.write_text(f"#!/bin/sh\ntouch {marker}\nexec {PY} \"$@\"\n")
    fake.chmod(0o755)
    with pytest.raises(app.sandbox.SandboxUnavailable, match="not the backend's interpreter"):
        await sb.spawn([str(fake), "-I", "-c", "print(1)"], python=str(fake), limits=Limits(), network=False,
                       mounts=[], timeout_s=30)
    assert not marker.exists()
    assert _units(sb) == ""


async def test_an_env_linked_to_the_base_interpreter_runs(make_sandbox, tmp_path):
    sb = await make_sandbox()
    env = tmp_path / "env"
    (env / "bin").mkdir(parents=True)
    (env / "pyvenv.cfg").write_text(f"home = {Path(PY).parent}\n")
    (env / "bin" / "python").symlink_to(os.path.realpath(PY))
    py = str(env / "bin" / "python")
    spawned = await sb.spawn([py, "-I", "-c", "print(6 * 7)"], python=py, limits=Limits(), network=False,
                             mounts=[], timeout_s=30)
    out, err = await asyncio.wait_for(spawned.proc.communicate(), 60)
    assert out.decode().strip() == "42", err.decode()
    assert env.absolute() in await sb.python_paths(py)


async def test_a_no_network_run_reaches_its_local_service_and_nothing_else(make_sandbox):
    from app.nodes.subprocess_runner import run_python
    from app.sandbox import get_sandbox, set_sandbox

    async def echo(reader, writer):
        try:
            while data := await reader.read(65536):
                writer.write(data)
                await writer.drain()
        finally:
            writer.close()

    service = await asyncio.start_server(echo, "127.0.0.1", 0)
    other = await asyncio.start_server(echo, "127.0.0.1", 0)
    other_port = other.sockets[0].getsockname()[1]
    sb = await make_sandbox()
    code = (
        "import socket\n"
        "s = socket.create_connection((local['echo']['host'], local['echo']['port']), timeout=10)\n"
        "s.sendall(b'ping')\n"
        "got = s.recv(10)\n"
        "try:\n"
        f"    socket.create_connection(('127.0.0.1', {other_port}), timeout=3)\n"
        "    direct = 'reached'\n"
        "except OSError:\n"
        "    direct = 'refused'\n"
        "result = [got.decode(), direct]\n"
    )
    previous = get_sandbox()
    set_sandbox(sb)
    try:
        out = await run_python(code, {}, ["result"], 30, on_log=lambda _l: None, cancelled=lambda: False,
                               local={"echo": {"host": "127.0.0.1", "port": service.sockets[0].getsockname()[1],
                                               "settings": {}, "key": None}})
    finally:
        set_sandbox(previous)
        for server in (service, other):
            server.close()
            await server.wait_closed()
    assert out == {"result": ["ping", "refused"]}


async def test_inbound_port_answers_and_nothing_goes_out(make_sandbox):
    """A service with no network: the host's loopback reaches it, it reaches nothing. Measured here: pasta's
    forward arrives on the namespace's own address, so a service bound to 127.0.0.1 inside is reset; the App node
    must tell apps to bind 0.0.0.0 (the namespace is private, the port is only forwarded from the host's loopback)."""
    bind = "0.0.0.0"
    sb = await make_sandbox()
    if not sb.network:
        pytest.skip(sb.network_reason)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    host_listener = socket.socket()
    host_listener.bind(("127.0.0.1", 0))
    host_listener.listen()
    host_port = host_listener.getsockname()[1]
    code = (
        "import socket, struct, sys\n"
        f"srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
        f"srv.bind(({bind!r}, {port})); srv.listen(); srv.settimeout(40)\n"
        "gw = None\n"
        "for line in open('/proc/net/route').read().splitlines()[1:]:\n"
        "    f = line.split()\n"
        "    if f[1] == '00000000': gw = socket.inet_ntoa(struct.pack('<L', int(f[2], 16)))\n"
        f"for host, p in [('192.0.2.1', 80), ('1.1.1.1', 443), (gw, 80), ('127.0.0.1', {host_port})]:\n"
        "    if host is None: continue\n"
        "    try:\n"
        "        socket.create_connection((host, p), 2); print('reached', host, flush=True)\n"
        "    except OSError as e: print('refused' if isinstance(e, ConnectionRefusedError) and host != '127.0.0.1' else 'blocked', host, type(e).__name__, flush=True)\n"
        "while True:\n"
        "    conn, _ = srv.accept(); data = conn.recv(100); print('got', data, flush=True)\n"
        "    conn.sendall(data.upper()); conn.close(); print('served', flush=True)\n"
    )
    spawned = await sb.spawn([PY, "-I", "-c", code], python=PY, limits=Limits(), network=False, mounts=[],
                             timeout_s=60, inbound_ports=[port])
    reply, errors = None, []
    try:
        for _ in range(100):
            try:
                with socket.create_connection(("127.0.0.1", port), 2) as c:
                    c.settimeout(5)
                    c.sendall(b"ping")
                    reply = c.recv(100)
                if reply:
                    break
            except OSError as e:
                errors.append(repr(e))
            await asyncio.sleep(0.3)
    finally:
        host_listener.close()
        await spawned.kill()
    out, err = (b.decode() for b in await spawned.proc.communicate())
    print(out)
    assert reply == b"PING", out + err + str(errors[-3:])
    assert "reached" not in out, out
    # dropped means a timeout, or no route; a refusal (RST) would mean something answered, so it is not "blocked"
    assert "refused" not in out and out.count("blocked") >= 3 and "served" in out, out


@pytest.mark.parametrize("network", [False, True])
async def test_an_inbound_pair_reaches_another_port_inside(make_sandbox, network):
    """(host port, port inside): the host's loopback port reaches the app on its own port inside. Before the app
    listens pasta still accepts on the host and closes at once; the App node's readiness check relies on that."""
    sb = await make_sandbox()
    if not sb.network:
        pytest.skip(sb.network_reason)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        host_port = s.getsockname()[1]
    inside = 8501 if host_port != 8501 else 8502
    code = (
        "import socket, time\n"
        "time.sleep(3)\n"
        "srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
        f"srv.bind(('0.0.0.0', {inside})); srv.listen()\n"
        "print('listening', flush=True)\n"
        "while True:\n"
        "    conn, _ = srv.accept(); data = conn.recv(100); conn.sendall(data.upper()); conn.close()\n"
    )
    spawned = await sb.spawn([PY, "-I", "-c", code], python=PY, limits=Limits(), network=network, mounts=[],
                             timeout_s=None, inbound_ports=[(host_port, inside)])

    def dial() -> bytes | None:
        with socket.create_connection(("127.0.0.1", host_port), 2) as c:
            c.settimeout(5)
            c.sendall(b"ping")
            return c.recv(100)

    early, reply, errors = [], None, []
    try:
        for _ in range(100):
            try:
                got = await asyncio.to_thread(dial)
                if got:
                    reply = got
                    break
                early.append(got)  # pasta accepted and closed: nothing listens inside yet
            except OSError as e:
                errors.append(repr(e))
            await asyncio.sleep(0.3)
    finally:
        await spawned.kill()
    out, err = (b.decode() for b in await spawned.proc.communicate())
    assert reply == b"PING", out + err + str(errors[-3:])
    # before the app listens a dial is accepted, then closed or reset (sending into the closed connection)
    assert early or any("ConnectionReset" in e or "BrokenPipe" in e for e in errors), (early, errors)
    assert all(g == b"" for g in early), early


@pytest.mark.parametrize("cancel", [True, False])
async def test_a_network_check_that_is_given_up_leaves_nothing_running(make_sandbox, monkeypatch, cancel):
    sb = await make_sandbox()
    if not sb.network:
        pytest.skip(sb.network_reason)
    monkeypatch.setattr(systemd, "LOOK_UP_IN_SANDBOX", ["sleep", "20"])
    real, limits = systemd._run, []

    async def run(*cmd, **kw):
        if cmd[0] == "systemd-run":
            limits.extend(w for w in cmd if w.startswith("RuntimeMaxSec="))
            kw = {} if cancel else {"timeout": 2}
        return await real(*cmd, **kw)

    monkeypatch.setattr(systemd, "_run", run)
    async with asyncio.timeout(12):
        check = asyncio.ensure_future(sb._look_up(await sb.host_addresses()))
        while "running" not in _units(sb):
            await asyncio.sleep(0.05)
        if cancel:
            check.cancel()
            with pytest.raises(asyncio.CancelledError):
                await check
        else:
            assert (await check)[0] == -1
    assert _units(sb) == "" and len(limits) == 1
