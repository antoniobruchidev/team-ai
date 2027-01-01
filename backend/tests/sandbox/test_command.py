from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import app.sandbox
from app.config import Settings
from app.sandbox import Limits, Mount, SandboxUnavailable, UnavailableSandbox, systemd
from app.sandbox.command import BLOCK_SCRIPT, FETCH_SCRIPT, build_command, env_args, lay_out
from sandbox_fake import PassthroughSandbox, as_run

PY = [Path("/opt/venv"), Path("/opt/python/3.13")]


def _cmd(**kw):
    args = dict(unit="teamai-sbx-abc", slice_="teamai-sandbox.slice", python_paths=PY, limits=Limits(),
                network=False, mounts=[], env={})
    args.update(kw)
    return as_run(build_command(["python", "-c", "pass"], **args))


def _has_seq(cmd, *seq):
    return any(cmd[i:i + len(seq)] == list(seq) for i in range(len(cmd)))


def test_command_has_limits():
    cmd = _cmd()
    assert cmd[:7] == ["systemd-run", "--user", "--pipe", "--wait", "--quiet",
                       "--unit=teamai-sbx-abc", "--slice=teamai-sandbox.slice"]
    assert "--collect" not in cmd
    for prop in ("MemoryMax=1024M", "MemorySwapMax=0", "CPUQuota=100%", "TasksMax=64", "OOMPolicy=continue",
                 "IgnoreSIGPIPE=no"):
        assert _has_seq(cmd, "-p", prop), prop
    assert cmd[-3:] == ["python", "-c", "pass"]


def test_command_no_network():
    cmd = _cmd(network=False)
    assert "--unshare-net" in cmd
    assert "pasta" not in cmd


def test_command_network():
    cmd = _cmd(network=True)
    assert "--unshare-net" not in cmd
    assert cmd.index("pasta") < cmd.index("bwrap")
    head = cmd[cmd.index("pasta"):cmd.index("bwrap")]
    assert "--config-net" in head and "--no-map-gw" in head
    for flag in ("-t", "-u", "-T", "-U"):
        assert _has_seq(head, flag, "none"), flag


def test_command_fetches_the_open_folders_just_before_bwrap():
    cmd = _cmd(mounts=[Mount(Path("/a"), "/storage/a"), Mount(Path("/b"), "/b", True)], network=True, env={"X": "1"},
               fetch=("/py", "/run/s"))
    at = cmd.index("bwrap")
    assert cmd[at - 7:at] == ["/py", "-I", "-S", "-c", FETCH_SCRIPT, "/run/s", "3"] and cmd.index("pasta") < at
    assert _has_seq(cmd, "--ro-bind-fd", "300", "/storage/a", "--bind-fd", "301", "/b") and _has_seq(cmd, "--args", "302")
    assert not any(a in ("/a", "/storage/a/..") for a in cmd)
    with pytest.raises(ValueError):
        _cmd(mounts=[Mount(Path("/a"), "/storage/a")])


def _m(host, inside=None, rw=False):
    return Mount(Path(host), inside or host, rw)


def test_no_mount_is_made_inside_another():
    outer, inner = _m("/x/top"), _m("/x/top/in")
    assert lay_out([inner, outer]) == lay_out([outer, inner]) == [outer]  # it shows the same already
    assert lay_out([_m("/x/top", "/storage/a"), _m("/x/top/in", "/storage/b", True)]) == [
        _m("/x/top/in", "/storage/b", True), _m("/x/top", "/storage/a")]  # side by side: what Storage nodes give
    assert lay_out([outer, outer]) == [outer] and lay_out([]) == []
    assert lay_out([_m("/x/a"), _m("/x/ab")]) == [_m("/x/a"), _m("/x/ab")]
    for bad in ([outer, _m("/x/top/in", rw=True)], [_m("/x/top", rw=True), inner], [outer, _m("/y", "/x/top/in")],
                [_m("/a", "/s"), _m("/b", "/s")], [outer, _m("/y", "/z/../x/top/in")], [_m("/a", "/s"), _m("/a", "/s", True)]):
        for order in (bad, bad[::-1]):
            with pytest.raises(ValueError, match="lies inside"):
                lay_out(order)


@pytest.mark.parametrize("inside", ["/", "/usr", "/usr/bin", "/lib64/x", "/etc/ssl", "/proc", "/dev/shm", "/tmp", "/tmp/..",
                                    "//usr/bin", "/a/../usr", "relative", "/opt/venv", "/opt/venv/lib", "/opt"])
def test_no_mount_is_made_over_the_sandboxs_own_places(inside):
    with pytest.raises(ValueError, match="own"):
        lay_out([_m("/x", inside)], PY)


async def test_a_bwrap_without_descriptors_refuses_mounts(tmp_path, monkeypatch):
    sb, seen = _capture(monkeypatch, tmp_path, network=False)
    answers = [(0, "    --ro-bind SRC DEST", "")]

    async def run(*cmd, **kw):
        return answers[-1]

    monkeypatch.setattr(systemd, "_run", run)
    kw = dict(python="python", limits=Limits(), network=False, timeout_s=10)
    with pytest.raises(SandboxUnavailable, match="bubblewrap"):
        await sb.spawn(["true"], mounts=[Mount(tmp_path, "/s")], **kw)
    assert seen == {}
    await sb.spawn(["true"], mounts=[], **kw)
    answers.append((0, "    --ro-bind-fd FD DEST  Bind", ""))  # updated meanwhile
    await sb.spawn(["true"], mounts=[Mount(tmp_path, "/s")], **kw)
    assert seen["fetch"][0] == sb.base_python


def test_command_view():
    rw = Mount(Path("/data/storage/a"), "/storage/a", writable=True)
    ro = Mount(Path("/data/storage/b"), "/storage/b")
    cmd = _cmd(mounts=[rw, ro], fetch=("/py", "/run/s"))
    for flag in ("--die-with-parent", "--unshare-pid", "--new-session", "--clearenv"):
        assert flag in cmd, flag
    assert _has_seq(cmd, "--size", "536870912", "--tmpfs", "/tmp")
    for p in PY:
        assert _has_seq(cmd, "--ro-bind", str(p), str(p))
    assert _has_seq(cmd, "--bind-fd", "300", "/storage/a")
    assert _has_seq(cmd, "--ro-bind-fd", "301", "/storage/b")
    assert _has_seq(cmd, "--ro-bind", "/usr", "/usr")
    assert _has_seq(cmd, "--chdir", "/tmp")
    home = str(Path.home())
    sources = [cmd[i + 1] for i, a in enumerate(cmd) if a in ("--bind", "--ro-bind", "--ro-bind-try", "--bind-try")]
    assert home not in sources
    assert not any(s.startswith(home + "/") for s in sources)
    assert "/etc" not in sources


def test_command_env():
    cmd = _cmd(env={"FOO": "bar-value"}, fetch=("/py", "/run/s"))
    pairs = {cmd[i + 1]: cmd[i + 2] for i, a in enumerate(cmd) if a == "--setenv"}
    assert set(pairs) == {"PATH", "HOME", "LANG", "PYTHONDONTWRITEBYTECODE"}
    assert pairs["HOME"] == "/tmp" and pairs["LANG"] == "C.UTF-8"
    assert pairs["PYTHONDONTWRITEBYTECODE"] == "1"
    assert not any("bar-value" in a for a in cmd) and _has_seq(cmd, "--args", "300")  # every user can read a command line
    assert env_args({"FOO": "bar", "B": ""}) == b"--setenv\0FOO\0bar\0--setenv\0B\0\0"
    with pytest.raises(ValueError):
        env_args({"FOO": "x\0--bind\0/\0/"})
    with pytest.raises(ValueError):
        _cmd(env={"FOO": "bar"})


async def test_unavailable_sandbox_refuses():
    with pytest.raises(SandboxUnavailable, match="not started"):
        await UnavailableSandbox("not started").spawn(
            ["true"], python="python", limits=Limits(), network=False, mounts=[], timeout_s=1)


@pytest.mark.real_sandbox
async def test_start_names_the_missing_tool(monkeypatch, tmp_path):
    monkeypatch.setattr(systemd.shutil, "which", lambda name: None)
    sb = await app.sandbox.start_sandbox(Settings(data_dir=tmp_path))
    assert (sb.available, sb.reason) == (False, "bubblewrap not installed")


@pytest.mark.parametrize("bus", [False, True])
async def test_start_says_what_to_do_without_the_users_bus(monkeypatch, tmp_path, bus):
    async def no_scope(*cmd, **kw):
        return 1, "", "Failed to connect to user scope bus via local transport: No such file or directory"

    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    if bus:
        (tmp_path / "bus").touch()
    monkeypatch.setattr(systemd, "_run", no_scope)
    monkeypatch.setattr(systemd.shutil, "which", lambda name: name)
    with pytest.raises(SandboxUnavailable) as e:
        await systemd.SystemdSandbox.start(Settings(data_dir=tmp_path))
    if bus:  # another cause: systemd's own words
        assert str(e.value).startswith("test sandbox failed: Failed to connect")
    else:
        for part in ("dbus-user-session", "systemctl --user start dbus.socket", "systemctl --user restart teamai"):
            assert part in str(e.value)


async def test_spawn_refuses_network_and_memory_it_cannot_give(tmp_path):
    sb = systemd.SystemdSandbox(Settings(data_dir=tmp_path, sandbox_memory_max="2G"))
    with pytest.raises(SandboxUnavailable, match=r"^no network helper \(install passt\)$"):
        await sb.spawn(["true"], python="python", limits=Limits(), network=True, mounts=[], timeout_s=1)
    with pytest.raises(SandboxUnavailable) as e:
        await sb.spawn(["true"], python="python", limits=Limits(memory_mb=4096), network=False, mounts=[],
                       timeout_s=1)
    assert str(e.value) == "memory limit 4 GB is above the limit of all sandboxes together (2 GB)"


def test_path_inside():
    m = Mount(Path("/data/x"), "/storage/in")
    assert systemd.SystemdSandbox(Settings()).path_inside(m) == "/storage/in"
    assert PassthroughSandbox().path_inside(m) == "/data/x"


def test_command_network_blocks_host_addresses():
    cmd = _cmd(network=True, blocked=["192.168.50.82", "100.101.102.81", "fd7a:115c:a1e0::beef:81"], ip="/usr/sbin/ip")
    pasta, bwrap = cmd.index("pasta"), cmd.index("bwrap")
    wrapper = cmd[cmd.index("--", pasta) + 1:bwrap]
    assert wrapper[:2] == ["sh", "-c"]
    script = wrapper[2]
    assert '"$ip" route add blackhole "$1"' in script and '"$ip" -6 route add blackhole "$1"' in script
    assert "exit 125" in script and 'exec "$@"' in script
    args = wrapper[3:]
    assert args[:2] == ["sh", "/usr/sbin/ip"]
    assert args[4:] == ["192.168.50.82", "100.101.102.81", "fd7a:115c:a1e0::beef:81", "default-route", "--"]


@pytest.mark.parametrize("kw", [{}, dict(network=True), dict(inbound_ports=[8501]),
                                dict(network=True, host_ports=[8188], blocked=["1.2.3.4"])])
def test_every_mode_drops_all_capabilities(kw):
    cmd = _cmd(**kw)
    assert _has_seq(cmd, "--cap-drop", "ALL")
    i = cmd.index("bwrap")
    assert cmd.index("--cap-drop", i) < cmd.index("--clearenv", i)  # before the mounts and the program


def test_command_no_network_has_no_wrapper():
    assert "sh" not in _cmd(network=False, blocked=["192.168.50.82"])


def test_host_addresses_skip_loopback():
    text = json.dumps([
        {"ifname": "lo", "addr_info": [{"family": "inet", "local": "127.0.0.1"}, {"family": "inet6", "local": "::1"}]},
        {"ifname": "wlo1", "addr_info": [{"family": "inet", "local": "192.168.50.61"},
                                         {"family": "inet6", "local": "fe80::d76:9d1b:ccc0:7dae"}]},
        {"ifname": "tailscale0", "addr_info": [{"family": "inet", "local": "100.101.102.81"},
                                               {"family": "inet6", "local": "fd7a:115c:a1e0::beef:81"}]},
        {"ifname": "veth0"},
    ])
    assert systemd.host_addresses(text) == ["192.168.50.61", "fe80::d76:9d1b:ccc0:7dae", "100.101.102.81",
                                            "fd7a:115c:a1e0::beef:81"]


async def test_spawn_with_network_fails_closed_without_host_addresses(tmp_path, monkeypatch):
    sb = systemd.SystemdSandbox(Settings(data_dir=tmp_path))
    sb.network = True

    async def run(*cmd, timeout=30):
        return 1, "", "ip: cannot list addresses"

    monkeypatch.setattr(systemd, "_run", run)
    with pytest.raises(SandboxUnavailable, match="cannot read this machine's addresses"):
        await sb.spawn(["true"], python="python", limits=Limits(), network=True, mounts=[], timeout_s=1)


async def test_python_paths_never_run_site(tmp_path):
    venv = tmp_path / "venv"
    subprocess.run([sys._base_executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    site = next(venv.glob("lib/python*/site-packages"))
    marker = tmp_path / "marker"
    (site / "evil.pth").write_text(f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')\n")
    python = str(venv / "bin" / "python")
    paths = await systemd.SystemdSandbox(Settings(data_dir=tmp_path)).python_paths(python)
    assert not marker.exists()
    assert venv in paths
    assert Path(sys.base_prefix) in paths or any(Path(sys.base_prefix).is_relative_to(p) for p in paths)


def test_block_script_fails_closed(tmp_path):
    """A block that cannot be applied stops the run before the sandboxed command starts."""
    ran = tmp_path / "ran"
    failed = subprocess.run(["sh", "-c", BLOCK_SCRIPT, "sh", "/bin/false", "/bin/true", "", "192.168.50.82", "--",
                             "touch", str(ran)],
                            capture_output=True, text=True)
    assert failed.returncode == 125 and not ran.exists()
    assert "cannot block host address 192.168.50.82" in failed.stderr
    ok = subprocess.run(["sh", "-c", BLOCK_SCRIPT, "sh", "/bin/true", "/bin/true", "", "192.168.50.82", "fd00::1", "--",
                         "touch", str(ran)])
    assert ok.returncode == 0 and ran.exists()


def _fake_ip(tmp_path, routes: str) -> tuple[str, Path]:
    """An `ip` with one interface, that gives `routes` as the default routes and notes what it is asked to add."""
    ip, noted = tmp_path / "ip", tmp_path / "noted"
    ip.write_text(f"""#!/bin/sh
case "$*" in
  "-4 route show default") printf '%s' '{routes}' ;;
  "-o -4 addr show scope global up") printf '2: lan0    inet 192.168.7.5/24 scope global lan0\\n2: lan0    inet 192.168.7.6/24 x\\n' ;;
  *) echo "$*" >> {noted} ;;
esac
""")
    ip.chmod(0o755)
    return str(ip), noted


@pytest.mark.parametrize("routes, added", [("", ["-4 route add default via 169.254.1.1 dev lan0 onlink"]),
                                           ("default via 192.168.7.1 dev lan0", [])])
def test_a_default_route_is_added_only_where_none_is(tmp_path, routes, added):
    """After everything is closed."""
    ip, noted = _fake_ip(tmp_path, routes)
    subprocess.run(["sh", "-c", BLOCK_SCRIPT, "sh", ip, "/bin/true", "", "192.168.7.5", "default-route", "--", "true"], check=True)
    assert noted.read_text().splitlines() == ["route add blackhole 192.168.7.5", *added]


def test_only_a_run_with_network_gets_a_default_route():
    assert "default-route" not in _cmd(inbound_ports=[8501]) and "default-route" not in _cmd(network=False)


LAN_RANGES = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16",
              "fc00::/7", "fe80::/10"]


def _wrapper(cmd):
    pasta, bwrap = cmd.index("pasta"), cmd.index("bwrap")
    return cmd[cmd.index("--", pasta) + 1:bwrap]


def test_command_lan_blocked_by_default():
    hosts = ["192.168.50.82", "fd7a:115c:a1e0::beef:81"]
    wrapper = _wrapper(_cmd(network=True, blocked=hosts, ip="/usr/sbin/ip", nft="/usr/sbin/nft"))
    assert wrapper[3:6] == ["sh", "/usr/sbin/ip", "/usr/sbin/nft"]
    rules = wrapper[6]
    for r in LAN_RANGES:
        assert r in rules, r
    # pasta's DNS forwarder is accepted before anything is dropped.
    assert "169.254.1.1" in rules and rules.index("169.254.1.1") < rules.index("drop")
    assert "hook output" in rules
    assert wrapper[7:] == [*hosts, "default-route", "--"]  # the host's own addresses are blocked as before
    assert '"$nft" -f -' in wrapper[2] and "exit 125" in wrapper[2]


def test_command_lan_on():
    hosts = ["192.168.50.82", "100.101.102.81"]
    wrapper = _wrapper(_cmd(network=True, lan=True, blocked=hosts, ip="/usr/sbin/ip", nft="/usr/sbin/nft"))
    assert wrapper[3:7] == ["sh", "/usr/sbin/ip", "/usr/sbin/nft", ""]
    assert not any(r in " ".join(wrapper[3:]) for r in LAN_RANGES)
    assert wrapper[7:] == [*hosts, "default-route", "--"]


def test_command_lan_needs_network():
    with pytest.raises(ValueError):
        _cmd(network=False, lan=True)


def test_block_script_fails_closed_without_lan_drop(tmp_path):
    """A LAN drop that cannot be installed stops the run; with the LAN open nft is never called."""
    ran = tmp_path / "ran"
    failed = subprocess.run(["sh", "-c", BLOCK_SCRIPT, "sh", "/bin/true", "/bin/false", "table inet x {}",
                             "192.168.50.82", "--", "touch", str(ran)], capture_output=True, text=True)
    assert failed.returncode == 125 and not ran.exists()
    assert "cannot block the home network" in failed.stderr
    ok = subprocess.run(["sh", "-c", BLOCK_SCRIPT, "sh", "/bin/true", "/bin/false", "", "192.168.50.82", "--",
                         "touch", str(ran)])
    assert ok.returncode == 0 and ran.exists()


def test_command_host_ports_accept_before_drop():
    hosts = ["192.168.50.82", "fd7a:115c:a1e0::beef:81"]
    wrapper = _wrapper(_cmd(network=True, lan=True, blocked=hosts, host_ports=[8188], nft="/usr/sbin/nft"))
    rules = wrapper[6]
    accept4 = "ip daddr { 192.168.50.82 } tcp dport { 8188 } accept"
    accept6 = "ip6 daddr { fd7a:115c:a1e0::beef:81 } tcp dport { 8188 } accept"
    assert rules.index(accept4) < rules.index("ip daddr { 192.168.50.82 } drop")
    assert rules.index(accept6) < rules.index("ip6 daddr { fd7a:115c:a1e0::beef:81 } drop")
    assert not any(r in rules for r in LAN_RANGES)  # lan is on
    assert wrapper[7:] == ["default-route", "--"]  # the nft drop replaces the blackhole routes


def test_command_host_ports_keep_lan_drop():
    rules = _wrapper(_cmd(network=True, blocked=["192.168.50.82"], host_ports=[8188]))[6]
    assert rules.index("tcp dport { 8188 } accept") < rules.index("192.168.50.82 } drop") < rules.index("10.0.0.0/8")


def test_lookups_can_go_to_the_name_server_and_nothing_else_there_opens():
    """For a pasta that cannot read the name servers. The server itself stays as closed as any other
    address: only what was sent to the forwarder reaches it."""
    [table] = [a for a in _cmd(network=True, blocked=["192.168.1.5"], nameserver="192.168.1.1") if "teamai_lan" in a]
    lan, nat = table.split("table ip teamai_dns")
    assert "ip daddr 169.254.1.1 udp dport 53 dnat to 192.168.1.1" in nat and nat.count("192.168.1.1") == 1
    accept = "ct original ip daddr 169.254.1.1 udp dport 53 accept"
    assert lan.index(accept) < lan.index("192.168.0.0/16") and "192.168.1.1" not in lan and "accept" not in nat.replace(
        "policy accept", "")
    [opened] = [a for a in _cmd(network=True, lan=True, nameserver="192.168.1.1") if "teamai_dns" in a]
    assert "teamai_lan" not in opened
    ports = [a for a in _cmd(network=True, host_ports=[8188], blocked=["10.0.0.5"], nameserver="10.0.0.1") if "teamai_dns" in a]
    assert accept in ports[0] and "tcp dport { 8188 }" in ports[0]


def test_without_a_name_server_the_rules_are_as_they_were():
    assert not [a for a in _cmd(network=True) if "teamai_dns" in a or "ct original" in a]
    assert not [a for a in _cmd(inbound_ports=[8501], nameserver="10.0.0.1") if "teamai_dns" in a]


@pytest.mark.parametrize("files, found", [
    ({"etc/resolv.conf": "# mine\nsearch x\nnameserver 192.168.1.1\nnameserver 9.9.9.9\n"}, "192.168.1.1"),
    ({"etc/resolv.conf": "nameserver 192.168.1.1 # the router\n"}, "192.168.1.1"),
    # systemd-resolved's own address is on the loopback, which the sandbox cannot reach: its other file has the real ones.
    ({"etc/resolv.conf": "nameserver 127.0.0.53\n", "run/systemd/resolve/resolv.conf": "nameserver 10.0.0.1\n"}, "10.0.0.1"),
    ({"etc/resolv.conf": "nameserver fe80::1\nnameserver nonsense; drop\nnameserver\n"}, None),
    ({}, None)])
def test_the_name_server_is_read_from_the_system(tmp_path, monkeypatch, files, found):
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    monkeypatch.setattr(systemd, "RESOLV_CONFS", [tmp_path / "etc/resolv.conf", tmp_path / "run/systemd/resolve/resolv.conf"])
    assert systemd.nameserver() == found


class _Network:
    """The answers of the helper commands of _check_network. `sandbox` is what each run in it does."""
    WARNS = "Couldn't get any nameserver address\n"

    def __init__(self, monkeypatch, tmp_path, *sandbox, host_finds=True, server="10.0.0.1"):
        self.runs, self.host = [], 0
        self.sb = systemd.SystemdSandbox(Settings(data_dir=tmp_path))
        self.sb.ip, self.sb.nft = "ip", "nft"
        answers = list(sandbox)

        async def run(*cmd, **kw):
            if cmd[:2] == ("ip", "-j"):
                return 0, "[]", ""
            if cmd[0] == "systemd-run":
                self.runs.append(cmd)
                return answers.pop(0)
            if "getent" in cmd:
                self.host += 1
                return (0, "", "") if host_finds else (2, "", "")
            return 0, "", ""

        monkeypatch.setattr(systemd, "_run", run)
        monkeypatch.setattr(systemd.shutil, "which", lambda name: name)
        monkeypatch.setattr(systemd, "nameserver", lambda: server)

    async def check(self):
        await self.sb._check_network()
        return self.sb.network

    def direct(self) -> list[bool]:
        return [any("teamai_dns" in word for word in cmd) for cmd in self.runs]


GOOD, NO_NAMES = (0, "", ""), (0, "no-names\n", "")


async def test_the_check_looks_up_a_name_once_when_all_is_well(monkeypatch, tmp_path):
    net = _Network(monkeypatch, tmp_path, GOOD)
    assert await net.check() and net.direct() == [False] and net.host == 0


async def test_a_pasta_that_finds_no_name_server_gets_help_also_in_later_runs(monkeypatch, tmp_path):
    net = _Network(monkeypatch, tmp_path, (0, "no-names\n", _Network.WARNS), GOOD)
    assert await net.check() and net.direct() == [False, True]

    sb, seen = _capture(monkeypatch, tmp_path, network=True)
    for helped, server in ((False, None), (True, "10.0.0.1")):
        sb.pasta_finds_dns = not helped
        await sb.spawn(["true"], python="python", limits=Limits(), network=True, mounts=[], timeout_s=1)
        assert seen["nameserver"] == server


async def test_the_help_is_chosen_also_when_the_computer_is_offline(monkeypatch, tmp_path):
    """TeamAI may start before the network does, and looks only then."""
    net = _Network(monkeypatch, tmp_path, (0, "no-names\n", _Network.WARNS), NO_NAMES, host_finds=False)
    assert await net.check() and not net.sb.pasta_finds_dns


async def test_an_offline_computer_is_not_a_broken_sandbox(monkeypatch, tmp_path):
    net = _Network(monkeypatch, tmp_path, NO_NAMES, host_finds=False)
    assert await net.check() and len(net.runs) == 1


async def test_names_that_only_the_computer_finds_are_a_broken_network(monkeypatch, tmp_path):
    net = _Network(monkeypatch, tmp_path, NO_NAMES, NO_NAMES)
    assert not await net.check() and "names" in net.sb.network_reason
    assert "route" not in net.sb.network_reason
    no_route = (0, "no-names\nno-ipv4-route\n", "")
    net = _Network(monkeypatch, tmp_path, no_route, no_route)
    assert not await net.check() and "no IPv4 default route" in net.sb.network_reason
    net = _Network(monkeypatch, tmp_path, NO_NAMES, GOOD)  # it came up meanwhile
    assert await net.check()


async def test_a_failed_check_is_made_again_when_a_run_needs_the_network(monkeypatch, tmp_path):
    net = _Network(monkeypatch, tmp_path, NO_NAMES, NO_NAMES, GOOD)
    assert not await net.check()

    async def spawn():
        await net.sb.spawn(["true"], python="none", limits=Limits(), network=True, mounts=[], timeout_s=1)

    with pytest.raises(SandboxUnavailable, match="names"):  # not at once
        await spawn()
    assert len(net.runs) == 2
    net.sb._network_checked -= systemd.CHECK_AGAIN_S + 1
    with pytest.raises(SandboxUnavailable, match="interpreter"):  # past the network
        await spawn()
    assert net.sb.network and len(net.runs) == 3


async def test_the_status_starts_the_check_again_in_the_background(monkeypatch, tmp_path):
    net = _Network(monkeypatch, tmp_path, NO_NAMES, NO_NAMES, NO_NAMES, NO_NAMES, GOOD)
    assert not await net.check()
    net.sb.look_again()
    await asyncio.sleep(0.05)
    assert len(net.runs) == 2  # not at once
    for runs, network in ((4, False), (5, True), (5, True)):
        net.sb._network_checked -= systemd.CHECK_AGAIN_S + 1
        net.sb.look_again()
        net.sb.look_again()
        assert len(net.runs) < runs or network and net.sb.network  # it did not wait for the check
        await asyncio.sleep(0.05)
        assert (len(net.runs), net.sb.network) == (runs, network)


async def test_a_check_in_the_background_ends_with_the_backend(monkeypatch, tmp_path):
    net, begun = _Network(monkeypatch, tmp_path), asyncio.Event()

    async def check():
        begun.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(net.sb, "_check_network", check)
    net.sb._network_checked -= systemd.CHECK_AGAIN_S + 1
    net.sb.look_again()
    await begun.wait()
    task = net.sb._again
    await net.sb.close()
    assert task.cancelled()


@pytest.mark.parametrize("cancel", [True, False])
async def test_a_helper_command_that_is_given_up_does_not_go_on(tmp_path, cancel):
    """Also when something it started, as a unit of systemd-run, still holds its output."""
    pid = tmp_path / "pid"
    helper = asyncio.ensure_future(systemd._run("sh", "-c", f"sleep 5 & echo $$ >{pid}; wait", timeout=60 if cancel else 1))
    async with asyncio.timeout(3):
        while not (pid.exists() and pid.read_text().strip()):
            await asyncio.sleep(0.01)
        if cancel:
            helper.cancel()
            with pytest.raises(asyncio.CancelledError):
                await helper
        else:
            assert await helper == (-1, "", "sh timed out")
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)


async def test_a_network_that_does_not_start_is_told_as_before(monkeypatch, tmp_path):
    net = _Network(monkeypatch, tmp_path, (1, "", "pasta: no\n"))
    assert not await net.check() and net.sb.network_reason == "network helper failed: pasta: no"


def test_command_without_host_ports_unchanged():
    hosts = ["192.168.50.82"]
    assert _cmd(network=True, blocked=hosts, host_ports=[]) == _cmd(network=True, blocked=hosts)
    assert "dport { " not in _wrapper(_cmd(network=True, blocked=hosts))[6]


def test_command_host_ports_forward_loopback():
    head = lambda cmd: cmd[cmd.index("pasta"):cmd.index("bwrap")]
    assert _has_seq(head(_cmd(network=True, host_ports=[8188, 8188])), "-T", "8188")
    assert _has_seq(head(_cmd(network=True, host_ports=[9000, 8188])), "-T", "8188,9000")
    assert _has_seq(head(_cmd(network=True)), "-T", "none")


def test_command_host_ports_need_network():
    with pytest.raises(ValueError):
        _cmd(network=False, host_ports=[8188])


async def test_spawn_lan_needs_network(tmp_path):
    sb = systemd.SystemdSandbox(Settings(data_dir=tmp_path))
    with pytest.raises(ValueError):
        await sb.spawn(["true"], python="python", limits=Limits(), network=False, lan=True, mounts=[], timeout_s=1)


def test_inbound_ports_forward_into_the_sandbox_and_nothing_else_is_reachable():
    cmd = _cmd(network=False, inbound_ports=[8502, 8501, 8501], ip="/usr/sbin/ip", nft="/usr/sbin/nft")
    head = cmd[cmd.index("pasta"):cmd.index("bwrap")]
    # forwarded from the host's loopback only, no UDP, no outbound loopback forward
    assert _has_seq(head, "-t", "127.0.0.1/8501,8502")
    assert _has_seq(head, "-u", "none")
    assert _has_seq(head, "-T", "none")
    # the sandbox shares pasta's namespace, or the forward would not reach it
    assert "--unshare-net" not in cmd
    rules = _wrapper(cmd)[6]
    assert "ct state established,related accept" in rules
    assert rules.index("ct state established,related accept") < rules.index("drop")
    assert rules.index("ct state established,related accept") < rules.index("    drop\n")
    assert rules.endswith("    drop\n  }\n}\n")  # a bare drop closes the chain
    assert "169.254.1.1" not in rules and "dport 53" not in rules  # no DNS forwarder accept
    assert _wrapper(cmd)[7:] == ["--"]  # no routes: nothing outbound is reachable anyway


def test_inbound_ports_with_network_only_add_the_forward():
    cmd = _cmd(network=True, inbound_ports=[8501], blocked=["192.168.50.82"], ip="ip", nft="nft")
    head = cmd[cmd.index("pasta"):cmd.index("bwrap")]
    assert _has_seq(head, "-t", "127.0.0.1/8501")
    rules = _wrapper(cmd)[6]
    assert rules.index("ct state established,related accept") < rules.index("drop")
    assert _wrapper(cmd)[7:] == ["192.168.50.82", "default-route", "--"]


def test_no_inbound_ports_keeps_code_nodes_as_they_were():
    head = lambda cmd: cmd[cmd.index("pasta"):cmd.index("bwrap")]
    assert _has_seq(head(_cmd(network=True)), "-t", "none")
    assert "pasta" not in _cmd(network=False)
    assert "--unshare-net" in _cmd(network=False)


def test_no_timeout_leaves_out_runtime_max():
    assert not any(a.startswith("RuntimeMaxSec") for a in _cmd(runtime_max_s=None))
    assert "RuntimeMaxSec=90" in _cmd(runtime_max_s=90)


def test_an_inbound_pair_maps_a_host_port_to_another_port_inside():
    cmd = _cmd(network=False, inbound_ports=[(40123, 8501), 8502, (40123, 8501)])
    head = cmd[cmd.index("pasta"):cmd.index("bwrap")]
    # pasta's SPEC: <host port>:<port in the namespace>, still bound to the host's loopback only
    assert _has_seq(head, "-t", "127.0.0.1/8502,40123:8501")


@pytest.mark.parametrize("bad", [(0, 8501), (8501, 65536), (8501,), (8501, 8502, 8503), ("1", 2), (True, 8501),
                                 [40000, 8501]])
def test_inbound_pairs_are_validated(bad):
    with pytest.raises(ValueError):
        _cmd(network=False, inbound_ports=[8501, bad])


@pytest.mark.parametrize("bad", [0, 65536, -1, "8501", 8501.0, True])
def test_inbound_ports_are_validated(bad):
    with pytest.raises(ValueError):
        _cmd(network=False, inbound_ports=[8501, bad])


def _capture(monkeypatch, tmp_path, *, network):
    sb = systemd.SystemdSandbox(Settings(data_dir=tmp_path))
    sb.network = network
    seen = {}

    async def host_addresses():
        return []

    async def python_paths(python):
        return []

    async def slice_oom():
        return None

    class Proc:
        async def wait(self):
            return 0

    async def fake_exec(*cmd, **kw):
        return Proc()

    def fake_build(argv, **kw):
        seen.update(kw)
        return ["true"]

    monkeypatch.setattr(sb, "host_addresses", host_addresses)
    monkeypatch.setattr(sb, "python_paths", python_paths)
    monkeypatch.setattr(sb, "_slice_oom", slice_oom)
    monkeypatch.setattr(systemd, "build_command", fake_build)
    monkeypatch.setattr(systemd.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(systemd.SystemdSpawned, "_watch_cgroup", lambda self: asyncio.sleep(0))
    return sb, seen


async def test_spawn_without_timeout_has_no_runtime_max(tmp_path, monkeypatch):
    sb, seen = _capture(monkeypatch, tmp_path, network=True)
    await sb.spawn(["true"], python="python", limits=Limits(), network=False, mounts=[], timeout_s=None,
                   inbound_ports=[8501])
    assert seen["runtime_max_s"] is None and seen["inbound_ports"] == [8501]
    await sb.spawn(["true"], python="python", limits=Limits(), network=False, mounts=[], timeout_s=10)
    assert seen["runtime_max_s"] == 10 + systemd.RUNTIME_SLACK_S


async def test_spawn_with_inbound_ports_needs_pasta(tmp_path, monkeypatch):
    sb, seen = _capture(monkeypatch, tmp_path, network=False)
    sb.network_reason = "no network helper (install passt)"
    with pytest.raises(SandboxUnavailable, match="install passt"):
        await sb.spawn(["true"], python="python", limits=Limits(), network=False, mounts=[], timeout_s=None,
                       inbound_ports=[8501])
    assert seen == {}
