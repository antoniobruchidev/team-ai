"""The command line for one sandboxed run: systemd-run (limits) around [pasta] around bwrap (view)."""
from __future__ import annotations

from pathlib import Path

from .core import Limits, Mount

ETC = ["ssl", "ca-certificates", "resolv.conf", "hosts", "nsswitch.conf", "localtime", "ld.so.cache",
       "alternatives", "passwd", "group"]
TOP_DIRS = ["bin", "lib", "lib64", "sbin"]
PATH = "/usr/local/bin:/usr/bin:/bin"
# pasta forwards DNS queries sent here to the host's resolver (which is often loopback-only).
DNS_FORWARD = "169.254.1.1"


# Runs as root of pasta's namespace, before bwrap: every host address gets a blackhole route, so
# code reaches the internet but never this machine through one of its own addresses. Any failure
# exits 125 before bwrap runs (fail closed). Addresses are arguments, never part of the script.
BLOCK_SCRIPT = (
    'ip=$1; shift\n'
    'while [ "$1" != -- ]; do\n'
    '  case $1 in\n'
    '    *:*) "$ip" -6 route add blackhole "$1" ;;\n'
    '    *) "$ip" route add blackhole "$1" ;;\n'
    '  esac || { echo "sandbox: cannot block host address $1" >&2; exit 125; }\n'
    '  shift\n'
    'done\n'
    'shift; exec "$@"\n'
)


def _top_dir(name: str) -> list[str]:
    """A merged-usr /bin is a symlink into /usr; anything else is bound as it is."""
    p = Path("/") / name
    if p.is_symlink():
        return ["--symlink", str(p.readlink()), str(p)]
    return ["--ro-bind-try", str(p), str(p)]


def build_command(argv: list[str], *, unit: str, slice_: str, python_paths: list[Path], limits: Limits,
                  network: bool, mounts: list[Mount], env: dict[str, str], resolv_conf: Path | None = None,
                  runtime_max_s: int | None = None, blocked: list[str] | None = None, ip: str = "ip") -> list[str]:
    """argv run in a transient service with the limits, seeing only the system, its Python and mounts."""
    cmd = ["systemd-run", "--user", "--pipe", "--wait", "--quiet", f"--unit={unit}", f"--slice={slice_}"]
    props = [f"MemoryMax={limits.memory_mb}M", "MemorySwapMax=0", f"CPUQuota={round(limits.cpus * 100)}%",
             f"TasksMax={limits.tasks}", "OOMPolicy=kill"]
    if runtime_max_s is not None:
        props.append(f"RuntimeMaxSec={runtime_max_s}")
    for prop in props:
        cmd += ["-p", prop]
    cmd.append("--")
    if network:
        cmd += ["pasta", "--quiet", "--foreground", "--config-net", "--no-map-gw",
                "-t", "none", "-u", "none", "-T", "none", "-U", "none", "--dns-forward", DNS_FORWARD, "--",
                "sh", "-c", BLOCK_SCRIPT, "sh", ip, *(blocked or []), "--"]
    cmd += ["bwrap", "--die-with-parent", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--new-session",
            "--clearenv"]
    if not network:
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
    for m in mounts:
        cmd += ["--bind" if m.writable else "--ro-bind", str(m.host), m.inside]
    base = {"PATH": PATH, "HOME": "/tmp", "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
    for key, value in {**base, **env}.items():
        cmd += ["--setenv", key, value]
    cmd += ["--chdir", "/tmp", "--"]
    return cmd + list(argv)
