"""A computer with a network of its own, for test_routes.py: run as root of a throwaway user and network namespace
(`podman unshare unshare -mn python fake_computer.py`), so nothing of the real computer's network is used or changed.

stdin: {"routes": "usual" | "odd" | "docker-ipv4" | "no-ipv4", "runs": {name: {"cmd": [...], "inbound": port or null}}}; each cmd starts
the network helper as a run does, as a user who is not root. stdout: {name: {"code", "out", "err", "inbound"}}.

The computer: lan0 and wlan0 in one home network, docker0, tailscale0. Every address answers on PORT (TCP: a greeting,
UDP: an echo), those of the computer itself too. "odd" is a table that NetworkManager can leave behind: the default route
of lan0 is there and works, the route to its own network is not (the address is `noprefixroute`). "docker-ipv4" has IPv4
only in docker0 and tailscale0, "no-ipv4" nowhere."""
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

PORT, LOCAL = 7000, 7001  # LOCAL listens on 127.0.0.1 only
HOST = ["192.168.77.75", "192.168.77.82", "198.51.100.7", "172.17.0.1", "100.119.0.1",
        "2001:db8:77::75", "2001:db8:77::82", "fd77::75", "fd7a:115c:a1e0::1"]
LAN = ["192.168.77.1", "172.17.0.2", "100.119.0.2", "fd77::1", "fd7a:115c:a1e0::2"]
INTERNET = ["203.0.113.9", "2001:db8:ffff::9"]
DNS = "127.0.0.53"

SERVE = """
import socket, sys, threading
def tcp():
    s = socket.socket(socket.AF_INET6); s.setsockopt(41, socket.IPV6_V6ONLY, 0)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("::", 7000)); s.listen(64)
    print("ready", flush=True)
    while True:
        c, _ = s.accept(); c.sendall(b"hello"); c.close()
def udp(family, any):
    s = socket.socket(family, socket.SOCK_DGRAM)
    if family == socket.AF_INET6: s.setsockopt(41, socket.IPV6_V6ONLY, 1)
    s.setsockopt(0, 8, 1) if family == socket.AF_INET else s.setsockopt(41, 49, 1)  # PKTINFO: answer from the asked address
    s.bind((any, 7000))
    while True:
        data, info, _, peer = s.recvmsg(99, 99)
        s.sendmsg([data], [(l, 50 if l == 41 else 8, d if l == 41 else b"\\0" * 4 + d[4:8] + b"\\0" * 4) for l, t, d in info], 0, peer)
for f, a in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")):
    threading.Thread(target=udp, args=(f, a), daemon=True).start()
tcp()
"""


def sh(*cmd, ns=None):
    where = ["nsenter", "-t", str(ns.pid), "-n"] if ns else []
    subprocess.run([*where, *" ".join(cmd).split()], check=True)


def new_ns():
    p = subprocess.Popen(["unshare", "-n", "sh", "-c", "echo; exec sleep 300"], stdout=subprocess.PIPE)
    p.stdout.readline()
    sh("ip link set lo up", ns=p)
    return p


def cable(ns, here, there):
    sh(f"ip link add name {here} type veth peer name {there} netns {ns.pid}")
    sh(f"ip link set {here} up")
    sh(f"ip link set {there} up", ns=ns)


def add(dev, *addresses, ns=None, flags=""):
    for a in addresses:
        sh(f"ip addr add {a} dev {dev}", flags, "nodad" if ":" in a else "", ns=ns)


def build(routes):
    sh("ip link set lo up")
    router, docker, tail = new_ns(), new_ns(), new_ns()
    sh("ip link add name hub type bridge", ns=router)
    sh("ip link set hub up", ns=router)
    for here in ("lan0", "wlan0"):
        cable(router, here, f"r-{here}")
        sh(f"ip link set r-{here} master hub", ns=router)
    add("hub", "192.168.77.1/24", "fd77::1/64", "2001:db8:77::1/64", "fe80::77/64", ns=router)
    add("lo", "203.0.113.9/32", "2001:db8:ffff::9/128", ns=router)
    cable(docker, "docker0", "eth0")
    v4 = routes != "no-ipv4"
    add("docker0", *["172.17.0.1/16"][:v4])
    add("eth0", "172.17.0.2/16", ns=docker)
    cable(tail, "tailscale0", "t0")
    add("tailscale0", *["100.119.0.1/10"][:v4], "fd7a:115c:a1e0::1/64")
    add("t0", "100.119.0.2/10", "fd7a:115c:a1e0::2/64", ns=tail)
    if routes in ("usual", "odd"):
        add("lan0", "192.168.77.75/24", flags="noprefixroute" if routes == "odd" else "")
        if routes == "odd":  # the gateway was reachable when the route was made
            sh("ip route add 192.168.77.0/24 dev lan0")
        sh("ip route add default via 192.168.77.1 dev lan0 metric 100")
        if routes == "odd":
            sh("ip route del 192.168.77.0/24 dev lan0")
        add("wlan0", "192.168.77.82/24", "198.51.100.7/32")
        sh("ip route add default via 192.168.77.1 dev wlan0 metric 20600")
    add("lan0", "2001:db8:77::75/64", "fd77::75/64")
    add("wlan0", "2001:db8:77::82/64")
    sh("ip -6 route add default via fe80::77 dev lan0")
    servers = [subprocess.Popen([*(["nsenter", "-t", str(ns.pid), "-n"] if ns else []), sys.executable, "-I", "-c", SERVE],
                                stdout=subprocess.PIPE) for ns in (None, router, docker, tail)]
    for s in servers:
        s.stdout.readline()
    servers.append(subprocess.Popen(["nsenter", "-t", str(router.pid), "-n", sys.executable, "-I", __file__, LAN[0]]))
    return [router, docker, tail, *servers]


def local_service():
    s = socket.create_server(("127.0.0.1", LOCAL))
    while True:
        c, _ = s.accept()
        c.sendall(b"hello")
        c.close()


def name_server(address):
    """Answers every question with 203.0.113.9."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((address, 53))
    while True:
        q, peer = s.recvfrom(999)
        end = q.index(b"\0", 12) + 5
        answer = b"\xc0\x0c\0\1\0\1\0\0\0\x3c\0\4" + socket.inet_aton("203.0.113.9") if q[end - 4:end] == b"\0\1\0\1" else b""
        s.sendto(q[:2] + b"\x81\x80\0\1" + (b"\0\1" if answer else b"\0\0") + b"\0\0\0\0" + q[12:end] + answer, peer)


def connect(port):
    for _ in range(100):
        try:
            with socket.create_connection(("127.0.0.1", port), 2) as s:
                s.settimeout(2)
                if data := s.recv(99):
                    return data.decode()
        except OSError:
            pass
        time.sleep(0.05)
    return None


def main():
    spec = json.load(sys.stdin)
    resolv = tempfile.NamedTemporaryFile("w", suffix=".conf")
    resolv.write(f"nameserver {DNS}\n")
    resolv.flush()
    os.chmod(resolv.name, 0o644)
    sh(f"mount --bind {resolv.name} {os.path.realpath('/etc/resolv.conf')}")
    others = build(spec["routes"])
    threading.Thread(target=local_service, daemon=True).start()
    threading.Thread(target=name_server, args=(DNS,), daemon=True).start()
    done = {}
    for name, run in spec["runs"].items():
        p = subprocess.Popen(["setpriv", "--reuid=1", "--regid=1", "--clear-groups", *run["cmd"]], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        answer = connect(run["inbound"]) if run.get("inbound") else None
        try:
            out, err = p.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            p.kill()
            out, err = p.communicate()
        done[name] = {"code": p.returncode, "out": out, "err": err, "inbound": answer}
    for p in others:
        p.send_signal(signal.SIGKILL)
    print(json.dumps(done))


if __name__ == "__main__":
    name_server(sys.argv[1]) if len(sys.argv) > 1 else main()
