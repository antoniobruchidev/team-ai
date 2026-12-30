"""What networked code reaches, with real connections, on a computer whose routes are as usual and on one where the
network helper gets no IPv4 route. The computer is a fake one (fake_computer.py) in a throwaway network namespace."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fake_computer import HOST, INTERNET, LAN, LOCAL, PORT
from sandbox_fake import as_run

from app.sandbox.command import build_command
from app.sandbox.core import Limits
from app.sandbox.systemd import LOOK_UP_IN_SANDBOX

pytestmark = [pytest.mark.real_sandbox,
              pytest.mark.skipif(sys.platform == "darwin", reason="network namespaces, routes and pasta are Linux's; a Mac's run has a proxy only")]

PYTHON = "/usr/bin/python3"  # the user of the fake computer cannot read this one's home folder
# Connects to everything at once and says what answered; "names" when the forwarder found one.
PROBE = """
import json, socket, sys, threading, time
targets, wait = json.loads(sys.argv[1]), sys.argv[2]
found = []
def tcp(host, port):
    try:
        with socket.create_connection((host, port), 2) as s:
            s.settimeout(2)
            if s.recv(9) == b"hello": found.append(f"tcp {host} {port}")
    except OSError: pass
def udp(host, port):
    try:
        with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(2); s.connect((host, port)); s.send(b"hello")
            if s.recv(9) == b"hello": found.append(f"udp {host} {port}")
    except OSError: pass
def names(server, said):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(2); s.connect((server, 53))
            s.send(b"\\0\\7\\1\\0\\0\\1\\0\\0\\0\\0\\0\\0\\7example\\3com\\0\\0\\1\\0\\1")
            if s.recv(999)[-4:] == socket.inet_aton("203.0.113.9"): found.append(said)
    except OSError: pass
work = [threading.Thread(target=names, args=a) for a in (("169.254.1.1", "names"), ("192.168.77.1", "router names"))]
if wait != "none":
    server = socket.create_server(("0.0.0.0", int(wait)))
    server.settimeout(10)
    def answer():
        try:
            c, _ = server.accept(); c.sendall(b"from inside"); c.close()
        except OSError: pass
    work.append(threading.Thread(target=answer))
for host, p in targets:
    work += [threading.Thread(target=f, args=(host, p)) for f in (tcp, udp)]
for t in work: t.start()
for t in work: t.join()
print(json.dumps(found))
"""
TARGETS = [[h, PORT] for h in (*HOST, *LAN, *INTERNET)] + [["127.0.0.1", PORT], ["::1", PORT], ["127.0.0.1", LOCAL]]
INBOUND = 7100
RUNS = {
    "closed": {}, "lan": {"lan": True}, "host_ports": {"host_ports": [PORT, LOCAL]},
    "lan and host_ports": {"lan": True, "host_ports": [PORT, LOCAL]}, "inbound": {"inbound_ports": [(INBOUND, 7200)]},
    "only inbound": {"inbound_ports": [(INBOUND, 7200)], "network": False},
    # as where pasta finds no name server itself: the kernel sends the questions on
    "name server given": {"nameserver": "192.168.77.1"},
}


def _cmd(argv=None, **kw) -> list[str]:
    """What a run starts, without the systemd unit around it: that one would run on the real computer."""
    wait = "7200" if "inbound_ports" in kw else "none"
    argv = argv or [PYTHON, "-I", "-c", PROBE, json.dumps(TARGETS), wait]
    cmd = build_command(argv, **{"unit": "u", "slice_": "s", "python_paths": [], "limits": Limits(), "network": True, "mounts": [],
                               "env": {}, "blocked": HOST if kw.get("network", True) else [], "ip": shutil.which("ip"),
                               "nft": shutil.which("nft"), **kw})
    return as_run(cmd)[cmd.index("--") + 1:]


def _on_a_computer(routes: str, runs: dict[str, dict]) -> dict[str, dict]:
    if missing := [t for t in ("podman", "pasta", "bwrap", "ip", "nft", "nsenter", "unshare", "setpriv", PYTHON) if not shutil.which(t)]:
        pytest.skip(f"not here: {', '.join(missing)}")
    outer = ["podman", "unshare", "unshare", "-mn"]  # a user namespace with more than one user, and a network of its own
    if subprocess.run([*outer, "ip", "link", "add", "name", "v0", "type", "veth"], capture_output=True).returncode:
        pytest.skip("no namespace to build a network in")
    spec = {"routes": routes, "runs": {n: {"cmd": _cmd(**kw), "inbound": INBOUND if "inbound_ports" in kw else None}
                                       for n, kw in runs.items()}}
    p = subprocess.run([*outer, sys.executable, "-I", str(Path(__file__).with_name("fake_computer.py"))],
                       input=json.dumps(spec), capture_output=True, text=True, timeout=200)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout)


def _both(*hosts, port=PORT) -> set[str]:
    return {f"{p} {h} {port}" for h in hosts for p in ("tcp", "udp")}


@pytest.mark.parametrize("routes", ["usual", "odd"])
def test_what_a_run_reaches(routes):
    got = _on_a_computer(routes, RUNS)
    reached = {}
    for name, run in got.items():
        assert run["code"] == 0, (name, run["err"])
        reached[name] = set(json.loads(run["out"]))
    internet = _both(*INTERNET)
    # lan0's addresses are the sandbox's own inside, so nothing listens on them there
    granted = {f"tcp {h} {PORT}" for h in (*HOST, "127.0.0.1", "::1") if not h.endswith("75")} | {f"tcp 127.0.0.1 {LOCAL}"}
    lan = _both(*LAN) | {"router names"}
    assert reached["closed"] == internet | {"names"}
    assert reached["lan"] == internet | lan | {"names"}
    assert reached["host_ports"] == internet | granted | {"names"}
    assert reached["lan and host_ports"] == internet | granted | lan | {"names"}
    assert reached["inbound"] == internet | {"names"} and got["inbound"]["inbound"] == "from inside"
    assert reached["only inbound"] == set() and got["only inbound"]["inbound"] == "from inside"
    assert reached["name server given"] == internet | {"names"}  # but not the router itself


@pytest.mark.parametrize("routes", ["docker-ipv4", "no-ipv4"])
def test_a_computer_without_an_ipv4_internet(routes):
    """Names are found, for its IPv6."""
    got = _on_a_computer(routes, {"closed": {}})
    assert set(json.loads(got["closed"]["out"])) == _both("2001:db8:ffff::9") | {"names"}


def test_the_check_says_when_there_is_no_ipv4_route():
    """Names are not found in either run: the first asks this computer's own name server, which no run reaches."""
    got = _on_a_computer("odd", {"check": {"argv": LOOK_UP_IN_SANDBOX}, "none": {"argv": LOOK_UP_IN_SANDBOX, "network": False}})
    assert got["check"]["out"].split() == ["no-names"]
    assert got["none"]["out"].split() == ["no-names", "no-ipv4-route"]
