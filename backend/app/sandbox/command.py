"""The command line for one sandboxed run: systemd-run (limits) around [pasta] around bwrap (view)."""
from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

from .core import Limits, Mount

ETC = ["ssl", "ca-certificates", "resolv.conf", "hosts", "nsswitch.conf", "localtime", "ld.so.cache",
       "alternatives", "passwd", "group"]
TOP_DIRS = ["bin", "lib", "lib64", "sbin"]
PATH = "/usr/local/bin:/usr/bin:/bin"
BASE_ENV = {"PATH": PATH, "HOME": "/tmp", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
# pasta forwards DNS queries sent here to the host's resolver (which is often loopback-only).
DNS_FORWARD = "169.254.1.1"


# The home network, dropped by default. pasta copies the host's connected routes (e.g. a /24) into
# the namespace, and they would beat a wider blackhole route, so the drop is an nft output chain.
# Neighbour discovery and pasta's DNS forwarder are accepted first.
LAN_V4 = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16"]
LAN_V6 = ["fc00::/7", "fe80::/10"]
LAN_HEAD = (
    "table inet teamai_lan {\n"
    "  chain out {\n"
    "    type filter hook output priority 0; policy accept;\n"
    f"    ip daddr {DNS_FORWARD} udp dport 53 accept\n"
    f"    ip daddr {DNS_FORWARD} tcp dport 53 accept\n"
    "    icmpv6 type { nd-router-solicit, nd-neighbor-solicit, nd-neighbor-advert } accept\n"
)
LAN_DROP = (
    f"    ip daddr {{ {', '.join(LAN_V4)} }} drop\n"
    f"    ip6 daddr {{ {', '.join(LAN_V6)} }} drop\n"
)
LAN_TAIL = "  }\n}\n"
ESTABLISHED = "    ct state established,related accept\n"
# pasta makes a forwarded connection to the namespace's own address, a copy of the host's, so mostly one of the
# home network. That way is the namespace's loopback, where only the sandbox itself listens.
TO_ITSELF = '    oifname "lo" accept\n'
# A run with inbound ports and no network: it answers connections made to it and dials nothing. Loopback
# (the app's own processes) and neighbour discovery are accepted, replies on established connections
# too, and every new outbound connection is dropped.
INBOUND_ONLY_RULES = (
    "table inet teamai_lan {\n"
    "  chain out {\n"
    "    type filter hook output priority 0; policy accept;\n"
    + TO_ITSELF +
    "    icmpv6 type { nd-router-solicit, nd-neighbor-solicit, nd-neighbor-advert } accept\n"
    + ESTABLISHED +
    "    drop\n" + LAN_TAIL
)
LAN_RULES = LAN_HEAD + LAN_DROP + LAN_TAIL
# For a pasta that cannot find this machine's name servers (Debian 12: its AppArmor profile keeps it from
# /etc/resolv.conf when that is a link into /run), so that its own forwarding leads nowhere. The kernel
# then sends on what goes to the forwarder. The address of the name server itself stays closed: the
# accept is only for packets that were sent to the forwarder.
SENT_TO_FORWARDER = f"    ct original ip daddr {DNS_FORWARD} udp dport 53 accept\n"


def forwarder_rules(nameserver: str) -> str:
    return ("table ip teamai_dns {\n"
            "  chain out {\n"
            "    type nat hook output priority -100; policy accept;\n"
            f"    ip daddr {DNS_FORWARD} udp dport 53 dnat to {nameserver}\n" + LAN_TAIL)


def host_port_rules(lan: bool, hosts: list[str], ports: list[int]) -> str:
    """The nft rules of a run that may reach some TCP ports of this machine: accept those ports on each
    host address, drop every other port on them, then the home network unless it is open."""
    families = (("ip", [a for a in hosts if ":" not in a]), ("ip6", [a for a in hosts if ":" in a]))
    dports = f"tcp dport {{ {', '.join(str(p) for p in ports)} }}"
    accept = "".join(f"    {f} daddr {{ {', '.join(a)} }} {dports} accept\n" for f, a in families if a)
    drop = "".join(f"    {f} daddr {{ {', '.join(a)} }} drop\n" for f, a in families if a)
    return LAN_HEAD + accept + drop + ("" if lan else LAN_DROP) + LAN_TAIL


# Runs as root of pasta's namespace, before bwrap (used with network, or with inbound ports and no network,
# where the rules are the drop-all of INBOUND_ONLY_RULES and there are no routes): unless the LAN is open, the nft rules above drop
# the home network; then every host address gets a blackhole route, so code reaches the internet but
# never this machine through one of its own addresses (LAN open or not). A node with host_ports gets
# accept rules for those TCP ports on the host addresses and a drop for the rest instead of the routes. Any failure exits 125 before
# bwrap runs (fail closed). Rules and addresses are arguments, never part of the script.
#
# `default-route` gives the namespace an IPv4 default route when it has an IPv4 address and no such route. pasta copies
# the address and the routes of the host's interface, and the kernel then refuses a default route whose gateway no other
# route reaches, which pasta does not say. That is so where the host itself has no route to its own network, as
# NetworkManager can leave it with two interfaces in one network. pasta answers for every gateway, and the host decides
# where a connection goes, so any will do. It comes last: what is closed is closed by then. Without it a run has what
# pasta gave it, so a failure here does not stop the run.
BLOCK_SCRIPT = (
    'second() { echo "$2"; }\n'
    'ip=$1; nft=$2; rules=$3; shift 3\n'
    'if [ -n "$rules" ]; then\n'
    '  printf \'%s\' "$rules" | "$nft" -f - || { echo "sandbox: cannot block the home network" >&2; exit 125; }\n'
    'fi\n'
    'while [ "$1" != -- ]; do\n'
    '  case $1 in\n'
    '    default-route)\n'
    '      if [ -z "$("$ip" -4 route show default)" ]; then\n'
    '        dev=$(second $("$ip" -o -4 addr show scope global up))\n'
    f'        [ -z "$dev" ] || "$ip" -4 route add default via {DNS_FORWARD} dev "$dev" onlink || :\n'
    '      fi ;;\n'
    '    *:*) "$ip" -6 route add blackhole "$1" ;;\n'
    '    *) "$ip" route add blackhole "$1" ;;\n'
    '  esac || { echo "sandbox: cannot block host address $1" >&2; exit 125; }\n'
    '  shift\n'
    'done\n'
    'shift; exec "$@"\n'
)


# Runs in the unit just before bwrap, outside the sandbox: gets the open folders of the mounts from the backend, by
# its socket (pasta closes inherited descriptors, and hides /proc), and leaves them open for bwrap at FIRST_FD and up.
FIRST_FD = 300
MAX_MOUNTS = 200  # descriptors in one message: the kernel takes 253
FETCH_SCRIPT = f"""
import os, signal, socket, sys
path, count, *argv = sys.argv[1:]
try:
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(60)
        s.connect(path)
        fds = socket.recv_fds(s, 1, int(count))[1]
    if len(fds) != int(count):
        raise OSError("not every folder arrived")
    for n, fd in enumerate(fds):
        os.dup2(fd, {FIRST_FD} + n)
        os.close(fd)
except OSError as e:
    print("sandbox: the folders of this run cannot be opened:", e, file=sys.stderr)
    sys.exit(125)
for name in ("SIGPIPE", "SIGXFSZ"):  # Python ignores them, and a program started from it would too
    signal.signal(getattr(signal, name), signal.SIG_DFL)
os.execvp(argv[0], argv)
"""
# What a mount may not cover, lie in or lie around: a link in one place could otherwise lead to the other.
OWN_DIRS = ["/usr", "/etc", "/proc", "/dev", *(f"/{d}" for d in TOP_DIRS)]


def _under(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def lay_out(mounts: list[Mount], python_paths: list[Path] = ()) -> list[Mount]:
    """The mounts to make, none inside another: bwrap walks the way to each place inside, and in another mount that
    way is made of what other runs may write. One that shows what the mount around it already shows there is left
    out. ValueError for every other nesting, and for a place of the sandbox's own."""
    own = [*OWN_DIRS, *(str(p) for p in python_paths)]
    kept: list[Mount] = []
    places = [(os.path.normpath("/" + m.inside.lstrip("/")), m) for m in mounts]
    for place, m in sorted(places, key=lambda pm: (len(Path(pm[0]).parts), not pm[1].writable)):
        if not m.inside.startswith("/") or _under("/tmp", place) \
                or any(_under(place, o) or _under(o, place) for o in own):
            raise ValueError(f"{m.inside} is a place of the sandbox's own")
        around = next((k for k in kept if _under(place, k.inside)), None)
        if around is None:
            kept.append(replace(m, inside=place))
        elif os.path.normpath(around.host / os.path.relpath(place, around.inside)) != os.path.normpath(m.host) \
                or around.writable != m.writable:
            raise ValueError(f"{m.inside} lies inside {around.inside}, which is another folder of this run")
    return kept


def _top_dir(name: str) -> list[str]:
    """A merged-usr /bin is a symlink into /usr; anything else is bound as it is."""
    p = Path("/") / name
    if p.is_symlink():
        return ["--symlink", str(p.readlink()), str(p)]
    return ["--ro-bind-try", str(p), str(p)]


def _port(port: object) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError(f"inbound port must be an integer from 1 to 65535, got {port!r}")
    return port


def _inbound_forwards(inbound_ports: list[int | tuple[int, int]]) -> list[tuple[int, int]]:
    """(host port, port inside) for each inbound port, sorted by host port; a host port forwards to one port."""
    forwards: dict[int, int] = {}
    for entry in inbound_ports:
        if isinstance(entry, tuple):
            if len(entry) != 2:
                raise ValueError(f"an inbound pair is (host port, port inside), got {entry!r}")
            host, inside = _port(entry[0]), _port(entry[1])
        else:
            host = inside = _port(entry)
        if forwards.setdefault(host, inside) != inside:
            raise ValueError(f"inbound host port {host} is forwarded to two ports inside")
    return sorted(forwards.items())


def env_args(env: dict[str, str]) -> bytes:
    """The environment as bwrap reads options from a file: each word ends with a NUL."""
    words = [w for key, value in env.items() for w in ("--setenv", key, value)]
    if any("\0" in w for w in words):  # it would end the word, and the rest would be an option of bwrap
        raise ValueError("a name or value in env holds a NUL")
    return b"".join(os.fsencode(w) + b"\0" for w in words)


def as_it_is(words: list[str]) -> list[str]:
    """The words of a unit's command, for systemd to pass on unchanged. In every word but the program's path it puts
    values of its own environment for `$NAME` and `${NAME}`, and a word that is only `$NAME` becomes several or none,
    so that the ones after it move up; `$$` is a `$`. (Its --expand-environment=no needs systemd 254; Debian 12 has 252.)"""
    if "$" in words[0]:  # the program's name for itself is changed too, and doubled it would not be found
        words = ["sh", "-c", 'exec "$@"', "sh", *words]
    return [words[0], *(w.replace("$", "$$") for w in words[1:])]


def build_command(argv: list[str], *, unit: str, slice_: str, python_paths: list[Path], limits: Limits,
                  network: bool, mounts: list[Mount], env: dict[str, str], resolv_conf: Path | None = None,
                  runtime_max_s: int | None = None, blocked: list[str] | None = None, ip: str = "ip",
                  lan: bool = False, nft: str = "nft", host_ports: list[int] | None = None,
                  inbound_ports: list[int | tuple[int, int]] | None = None,
                  nameserver: str | None = None, fetch: tuple[str, str] | None = None) -> list[str]:
    """argv run in a transient service with the limits, seeing only the system, its Python and mounts.
    `mounts` as lay_out gives them, and with any `fetch`: the trusted Python and the socket that FETCH_SCRIPT gets
    their open folders from, in the same order. `env` too: it may hold keys, and every user of the machine can read a
    command line. It comes as one more open file, env_args() of it, after the folders.
    `nameserver` is for a pasta that finds none itself (forwarder_rules)."""
    forwards = _inbound_forwards(inbound_ports or [])
    if lan and not network:
        raise ValueError("lan needs network")
    if host_ports and not network:
        raise ValueError("host_ports needs network")
    cmd = ["systemd-run", "--user", "--pipe", "--wait", "--quiet", f"--unit={unit}", f"--slice={slice_}"]
    props = [f"MemoryMax={limits.memory_mb}M", "MemorySwapMax=0", f"CPUQuota={round(limits.cpus * 100)}%",
             f"TasksMax={limits.tasks}", "OOMPolicy=continue",
             "IgnoreSIGPIPE=no"]  # systemd's default is yes, and with it Debian 12's pasta does not start
    if runtime_max_s is not None:
        props.append(f"RuntimeMaxSec={runtime_max_s}")
    for prop in props:
        cmd += ["-p", prop]
    unit_options, cmd = [*cmd, "--"], []  # from here on: what the unit runs
    rules, routes = ("" if lan else LAN_RULES), list(blocked or [])
    if host_ports and routes:
        rules, routes = host_port_rules(lan, routes, sorted(set(host_ports))), []
    # -T forwards the node's own 127.0.0.1:<port> to the host's loopback, for exactly the host_ports.
    loopback = ",".join(str(p) for p in sorted(set(host_ports))) if host_ports else "none"
    # inbound_ports: pasta forwards them from the host's loopback only (never another host interface).
    # A pair is pasta's <host port>:<port inside>; a plain port is the same number on both sides.
    inbound = "127.0.0.1/" + ",".join(str(h) if h == i else f"{h}:{i}" for h, i in forwards) if forwards else "none"
    if inbound_ports and network:  # the forwarded connections and the replies to them must never meet the LAN drop
        rules = rules.replace(LAN_HEAD, LAN_HEAD + TO_ITSELF + ESTABLISHED, 1)
    if nameserver and network:
        rules = rules.replace(LAN_HEAD, LAN_HEAD + SENT_TO_FORWARDER, 1) + forwarder_rules(nameserver)
    if inbound_ports and not network:
        rules, routes = INBOUND_ONLY_RULES, []
    if network:
        routes.append("default-route")
    shared_ns = network or bool(inbound_ports)  # the sandbox lives in pasta's namespace
    if shared_ns:
        cmd += ["pasta", "--quiet", "--foreground", "--config-net", "--no-map-gw",
                "-t", inbound, "-u", "none", "-T", loopback, "-U", "none", "--dns-forward", DNS_FORWARD, "--",
                "sh", "-c", BLOCK_SCRIPT, "sh", ip, nft, rules, *routes, "--"]
    # --cap-drop ALL: in a network run the code shares pasta's namespaces, where it is uid 0; without this it
    # keeps CAP_NET_ADMIN and could flush the nft block or delete a blackhole route. A new user namespace
    # (unshare -Ur) only grants caps over that child namespace, never over pasta's, so the block holds.
    if mounts or env:
        if fetch is None:
            raise ValueError("mounts need their open folders, and env its open file")
        cmd += [fetch[0], "-I", "-S", "-c", FETCH_SCRIPT, fetch[1], str(len(mounts) + bool(env))]
    cmd += ["bwrap", "--die-with-parent", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--new-session",
            "--cap-drop", "ALL", "--clearenv"]
    if not shared_ns:
        cmd.append("--unshare-net")
    cmd += ["--ro-bind", "/usr", "/usr"]
    for name in TOP_DIRS:
        cmd += _top_dir(name)
    for name in ETC:
        if name == "resolv.conf" and network and resolv_conf is not None:
            cmd += ["--ro-bind", str(resolv_conf), "/etc/resolv.conf"]
        else:
            cmd += ["--ro-bind-try", f"/etc/{name}", f"/etc/{name}"]
    cmd += ["--proc", "/proc", "--dev", "/dev", "--size", str(limits.scratch_mb * 1024 * 1024), "--tmpfs", "/tmp"]
    for p in python_paths:
        cmd += ["--ro-bind", str(p), str(p)]
    # By descriptor: bwrap compares what it mounted with the open folder, and ends when it is another one.
    for n, m in enumerate(mounts, FIRST_FD):
        cmd += ["--bind-fd" if m.writable else "--ro-bind-fd", str(n), m.inside]
    for key, value in BASE_ENV.items():
        cmd += ["--setenv", key, value]
    if env:
        cmd += ["--args", str(FIRST_FD + len(mounts))]
    cmd += ["--chdir", "/tmp", "--"]
    return unit_options + as_it_is([*cmd, *argv])
