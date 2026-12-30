"""The parts of the Mac sandbox that need no Mac: the profile's text, the addresses a run may reach, its proxy, the
watcher's decisions (with made-up processes), the cleanup, and what the callers hand to such a sandbox."""
from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.nolinks import Folder
from app.sandbox import Limits, Mount, SandboxUnavailable, get_sandbox, set_sandbox
from app.sandbox import core, macos, macprocs, paths
from app.sandbox.macnet import Here, parse_ifconfig
from app.sandbox.macprofile import SANDBOX_EXEC, ancestors, command, links, profile
from app.sandbox.macprocs import Usage, folder_bytes, scratch_folders, wipe
from app.sandbox.macwatch import MB, Run, Watcher
from app.sandbox.netproxy import NetProxy, plain_request, reachable
from sandbox_fake import RecordingSandbox

MARKS = ["dev.teamai.sandbox.t-", "dev.teamai.sandbox.t-1-", "dev.teamai.sandbox.t-1-a"]


def _profile(**kw):
    args = dict(marks=MARKS, reads=["/Users/x/py"], writes=["/Users/x/store"], scratch="/private/tmp/t-1-a")
    return profile(**{**args, **kw})


def _rule(text: str, start: str) -> str:
    (line,) = [ln for ln in text.splitlines() if ln.startswith(start)]
    return line


# --- the profile

def test_profile_denies_first_and_opens_no_network_by_default():
    text, params = _profile()
    assert text.splitlines()[:2] == ["(version 1)", "(deny default)"]
    assert "localhost" not in text and "remote ip" not in text and "remote tcp" not in text
    assert "(allow default)" not in text and "no-sandbox" not in text


def test_what_only_some_macos_have_is_closed_where_it_is_known():
    """macOS refuses a whole profile that names an operation it does not know."""
    text, _ = _profile()
    for name in ("mach-kernel-endpoint", "asr-parser-enter", "coalition-info", "isp-command-send"):
        assert text.count(name) == 2 and f"(when (defined? '{name}) (deny {name}))" in text.splitlines()


def test_profile_writes_only_scratch_and_writable_mounts():
    text, params = _profile()
    names = {v: k for k, v in params.items()}
    rule = _rule(text, "(allow file-write* ")
    assert f'(param "{names["/Users/x/store"]}")' in rule and f'(param "{names["/private/tmp/t-1-a"]}")' in rule
    assert f'(param "{names["/Users/x/py"]}")' not in rule and rule.count("(subpath") == 2


def test_profile_keeps_the_given_folders_in_their_place():
    """A folder swapped for a link would be followed by the backend and by later runs."""
    text, params = _profile(reads=["/r"], writes=["/w"], scratch="/s")
    rule = _rule(text, "(deny file-write-unlink")
    names = {v: k for k, v in params.items()}
    assert all(f'(literal (param "{names[p]}"))' in rule for p in ("/w", "/s")) and "file-write-create" in rule
    assert text.index(rule) > text.index("(allow file-write* ")


def test_profile_never_puts_a_path_in_its_text():
    evil = '/Users/x/a") (allow default) ("'
    text, params = _profile(reads=[evil])
    assert "allow default" not in text and evil in params.values()


def test_profile_shows_neither_homebrew_nor_the_whole_data_volume():
    text, params = _profile()
    rule = _rule(text, "(allow file-read* ")
    given = {v for k, v in params.items() if f'(subpath (param "{k}"))' in rule}
    assert "/usr/lib" in given
    assert not given & {"/usr", "/usr/local", "/System", "/System/Volumes/Data", "/opt/homebrew", "/Library", "/private"}


def test_profile_lets_the_way_to_a_folder_be_looked_at_not_read():
    text, params = _profile()
    home = next(k for k, v in params.items() if v == "/Users/x")
    assert f'(literal (param "{home}"))' in _rule(text, "(allow file-read-metadata ")
    assert f'(param "{home}")' not in _rule(text, "(allow file-read* ")
    assert ancestors(["/a/b/c"]) == ["/", "/a", "/a/b"]


def test_profile_does_not_hand_out_other_processes_environments():
    text, _ = _profile()
    assert "(deny process-info*)" in text
    assert [ln for ln in text.splitlines() if "allow process-info" in ln] == ["(allow process-info-pidinfo (target self))"]
    rule = _rule(text, "(allow sysctl-read ")
    assert "procargs" not in rule and '"kern."' not in rule and rule != "(allow sysctl-read)"


def test_profile_ports_are_loopback_only():
    text, _ = _profile(connect=[5001], listen=[8501])
    assert '(allow network-outbound (remote tcp "localhost:5001"))' in text
    assert '(allow network-bind network-inbound (local tcp "localhost:8501"))' in text
    assert "*:" not in text


def test_profile_refuses_a_mark_that_is_not_a_plain_name():
    with pytest.raises(ValueError):
        _profile(marks=['a") (allow default) ("'])


def test_every_link_on_the_way_is_found(tmp_path):
    real = Path(os.path.realpath(tmp_path))
    (real / "py-3.13.1" / "bin").mkdir(parents=True)
    (real / "py-3.13.1" / "bin" / "python3.13").touch()
    (real / "py-3.13").symlink_to("py-3.13.1")
    (real / "env").mkdir()
    (real / "env" / "python3").symlink_to(real / "py-3.13" / "bin" / "python3.13")
    (real / "env" / "python").symlink_to("python3")
    assert links(str(real / "env" / "python")) == [str(real / p) for p in ("env/python", "env/python3", "py-3.13")]
    assert links(str(real / "env")) == []


def test_command_runs_the_code_only_through_sandbox_exec():
    cmd = command(["/py", "-c", "x"], "PROFILE", {"P0": "/a"}, 700)
    assert cmd[:5] == [SANDBOX_EXEC, "-D", "P0=/a", "-p", "PROFILE"]
    assert cmd[-5:] == ["sh", "700", "/py", "-c", "x"]


# --- addresses

IFCONFIG = """lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384
\tinet 127.0.0.1 netmask 0xff000000
\tinet6 ::1 prefixlen 128
\tinet6 fe80::1%lo0 prefixlen 64 scopeid 0x1
en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500
\tether 02:00:00:00:00:01
\tinet6 fe80::10:2:3%en0 prefixlen 64 secured scopeid 0xb
\tinet 192.168.7.20 netmask 0xffffff00 broadcast 192.168.7.255
\tinet6 2001:db8:7::20 prefixlen 64 autoconf secured
utun3: flags=8051<UP,POINTOPOINT,RUNNING,MULTICAST> mtu 1380
\tinet 100.64.3.4 --> 100.64.3.4 netmask 0xffffffff
"""


def test_ifconfig_gives_addresses_and_networks():
    here = parse_ifconfig(IFCONFIG)
    assert [str(a) for a in here.addresses] == ["127.0.0.1", "::1", "fe80::1", "fe80::10:2:3", "192.168.7.20",
                                                "2001:db8:7::20", "100.64.3.4"]
    assert ipaddress.ip_network("2001:db8:7::/64") in here.networks
    assert ipaddress.ip_network("192.168.7.0/24") in here.networks
    for text in ("", "ifconfig: broken", "\tinet nonsense netmask 0xff"):
        with pytest.raises(ValueError):
            parse_ifconfig(text)


HERE = parse_ifconfig(IFCONFIG)
PUBLIC = ["1.1.1.1", "2606:4700::1111"]
LAN = ["10.1.2.3", "172.16.0.1", "192.168.7.1", "100.64.9.9", "169.254.169.254", "fd00::1", "fe80::2",
       "2001:db8:7::99", "::ffff:192.168.7.1", "64:ff9b::c0a8:701", "2002:c0a8:701::1"]
OWN = ["127.0.0.1", "127.9.9.9", "::1", "192.168.7.20", "2001:db8:7::20", "100.64.3.4", "::ffff:127.0.0.1",
       "::ffff:192.168.7.20", "64:ff9b::7f00:1"]
NEVER = ["0.0.0.0", "::", "224.0.0.251", "ff02::fb", "255.255.255.255", "240.0.0.1", "198.18.0.1", "2001:0:1::1"]


def _may(address, port=443, lan=False, host_ports=()):
    return reachable(ipaddress.ip_address(address), port, here=HERE, lan=lan, host_ports=frozenset(host_ports))


@pytest.mark.parametrize("lan", [False, True])
def test_the_internet_is_reachable_and_this_machine_never(lan):
    assert all(_may(a, lan=lan) for a in PUBLIC)
    assert not [a for a in OWN + NEVER if _may(a, lan=lan)]


def test_the_home_network_needs_lan():
    assert not [a for a in LAN if _may(a)]
    assert not [a for a in LAN if not _may(a, lan=True)]


def test_host_ports_open_only_those_ports_of_this_machine():
    assert _may("192.168.7.20", 5432, host_ports=[5432]) and _may("127.0.0.1", 5432, host_ports=[5432])
    assert not _may("192.168.7.20", 5433, host_ports=[5432])
    assert not _may("192.168.7.1", 5432, host_ports=[5432])  # another machine


# --- the proxy

class Upstream:
    """Stands for the whole internet: records where the proxy connected, and echoes."""

    def __init__(self):
        self.to, self.got = [], b""

    async def __aenter__(self):
        async def serve(reader, writer):
            data = await reader.read(65536)
            self.got += data
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nhi")
            await writer.drain()
            writer.close()

        self.server = await asyncio.start_server(serve, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *_):
        self.server.close()

    async def connect(self, address, port):
        self.to.append((address, port))
        return await asyncio.open_connection("127.0.0.1", self.server.sockets[0].getsockname()[1])


def _basic(words: str) -> str:
    return "Basic " + base64.b64encode(words.encode()).decode()


async def _ask(names, request, *, lan=False, host_ports=(), here=None, auth=None):
    """auth: the Proxy-Authorization lines for a password; as a client given the proxy's address by default."""
    async def resolve(host):
        return names.get(host, [host] if host[0].isdigit() or ":" in host else [])

    async def where():
        if here is not None:
            raise here
        return HERE

    async with Upstream() as up:
        proxy = NetProxy(lan=lan, host_ports=list(host_ports), here=where, resolve=resolve, connect=up.connect)
        port = await proxy.start()
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            head, _, rest = request.partition("|")
            given = (auth or (lambda p: [f"Proxy-Authorization: {_basic('teamai:' + p)}"]))(proxy.password)
            head = head.removesuffix("\r\n") + "".join(f"{line}\r\n" for line in given) + "\r\n"
            writer.write(head.encode())
            answer = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
            if rest:
                writer.write(rest.encode())
                answer += await asyncio.wait_for(reader.read(), 5)
            writer.close()
        finally:
            await proxy.close()
        return answer.decode(), up


async def test_connect_goes_to_the_address_that_was_judged():
    answer, up = await _ask({"example.com": ["1.1.1.1"]}, "CONNECT example.com:8443 HTTP/1.1\r\n\r\n|ping")
    assert answer.startswith("HTTP/1.1 200") and answer.endswith("hi")
    assert up.to == [("1.1.1.1", 8443)] and up.got == b"ping"


async def test_a_name_that_leads_home_is_refused_and_a_mixed_one_uses_the_public_address():
    for bad in ("192.168.7.1", "127.0.0.1", "192.168.7.20", "::1", "2001:db8:7::99"):
        answer, up = await _ask({"evil.test": [bad]}, "CONNECT evil.test:443 HTTP/1.1\r\n\r\n")
        assert answer.startswith("HTTP/1.1 403") and up.to == [], bad
    answer, up = await _ask({"mixed.test": ["127.0.0.1", "1.1.1.1"]}, "CONNECT mixed.test:443 HTTP/1.1\r\n\r\n")
    assert up.to == [("1.1.1.1", 443)]


@pytest.mark.parametrize("target", ["127.0.0.1:7440", "[::1]:7440", "[::ffff:127.0.0.1]:7440", "192.168.7.20:22",
                                    "192.168.7.1:80", "0.0.0.0:7440", "169.254.169.254:80"])
async def test_addresses_of_this_machine_and_the_home_network_are_refused(target):
    answer, up = await _ask({}, f"CONNECT {target} HTTP/1.1\r\n\r\n")
    assert answer.startswith("HTTP/1.1 403") and up.to == []


async def test_lan_and_host_ports_open_what_they_say():
    _, up = await _ask({}, "CONNECT 192.168.7.1:80 HTTP/1.1\r\n\r\n", lan=True)
    assert up.to == [("192.168.7.1", 80)]
    _, up = await _ask({}, "CONNECT 192.168.7.20:5432 HTTP/1.1\r\n\r\n", host_ports=[5432])
    assert up.to == [("192.168.7.20", 5432)]
    answer, up = await _ask({}, "CONNECT 192.168.7.20:7440 HTTP/1.1\r\n\r\n", lan=True, host_ports=[5432])
    assert answer.startswith("HTTP/1.1 403") and up.to == []


async def test_a_plain_request_is_judged_too_and_sent_on_for_one_answer():
    request = "GET http://example.com:8080/a?b=1 HTTP/1.1\r\nHost: example.com\r\nProxy-Connection: keep-alive\r\n\r\n"
    answer, up = await _ask({"example.com": ["1.1.1.1"]}, request)
    assert answer.startswith("HTTP/1.1 200") and up.to == [("1.1.1.1", 8080)]
    assert up.got == b"GET /a?b=1 HTTP/1.1\r\nHost: example.com\r\nConnection: close\r\n\r\n"
    answer, up = await _ask({}, "GET http://127.0.0.1:7440/ HTTP/1.1\r\n\r\n")
    assert answer.startswith("HTTP/1.1 403") and up.to == []
    assert plain_request(b"GET http://a@[::1]/ HTTP/1.1\r\n\r\n", "GET", "http://a@[::1]/")[:2] == ("::1", 80)


@pytest.mark.parametrize("request_", ["nonsense\r\n\r\n", "GET / HTTP/1.1\r\n\r\n", "CONNECT example.com HTTP/1.1\r\n\r\n",
                                      "CONNECT a b:1 HTTP/1.1\r\n\r\n", "CONNECT x:0 HTTP/1.1\r\n\r\n",
                                      "GET file:///etc/passwd HTTP/1.1\r\n\r\n", "CONNECT [x]:1 HTTP/1.1\r\n\r\n"])
async def test_what_is_not_a_proxy_request_is_a_400(request_):
    answer, up = await _ask({}, request_)
    assert answer.startswith("HTTP/1.1 400") and up.to == []


@pytest.mark.parametrize("auth", [
    lambda p: [], lambda p: ["Proxy-Authorization: "], lambda p: [f"Proxy-Authorization: Bearer {p}"],
    lambda p: [f"Proxy-Authorization: {_basic('teamai:' + p[:-1])}"], lambda p: [f"Proxy-Authorization: {_basic(p)}"],
    lambda p: [f"Authorization: {_basic('teamai:' + p)}"],
    lambda p: ["Proxy-Authorization: Basic x", f"Proxy-Authorization: {_basic('teamai:' + p)}"]])
@pytest.mark.parametrize("request_", ["CONNECT example.com:443 HTTP/1.1\r\n\r\n", "GET http://example.com/ HTTP/1.1\r\n\r\n",
                                      "CONNECT 127.0.0.1:7440 HTTP/1.1\r\n\r\n"])
async def test_the_proxy_serves_only_who_knows_its_password(request_, auth):
    answer, up = await _ask({"example.com": ["1.1.1.1"]}, request_, auth=auth)
    assert answer.startswith("HTTP/1.1 407") and "Proxy-Authenticate: Basic" in answer and up.to == []


async def test_the_password_is_new_each_time_and_goes_nowhere(caplog):
    caplog.set_level("DEBUG")
    seen = []

    def auth(password):
        seen.append(password)
        return [f"proxy-authorization: basic {_basic('teamai:' + password)[6:]}"]

    for target in ("http://example.com/", "http://127.0.0.1/"):
        answer, up = await _ask({"example.com": ["1.1.1.1"]}, f"GET {target} HTTP/1.1\r\n\r\n", auth=auth)
        told = answer + up.got.decode() + caplog.text
        assert seen[-1] not in told and _basic("teamai:" + seen[-1])[6:] not in told and "authorization" not in told.lower()
    assert len(set(seen)) == 2 and all(len(s) >= 32 for s in seen)
    proxy = NetProxy(lan=False, host_ports=[], here=None)
    port = await proxy.start()
    assert proxy.url == f"http://teamai:{proxy.password}@127.0.0.1:{port}" and proxy.password not in repr(proxy)
    await proxy.close()


async def test_nothing_passes_when_the_own_addresses_are_unknown():
    answer, up = await _ask({"example.com": ["1.1.1.1"]}, "CONNECT example.com:443 HTTP/1.1\r\n\r\n",
                            here=SandboxUnavailable("cannot read"))
    assert answer.startswith("HTTP/1.1 403") and up.to == []


# --- the watcher

class FakeProcs:
    def __init__(self):
        self.table: dict[int, tuple[str, Usage]] = {}
        self.deleted: dict[int, dict] = {}
        self.signals: list[tuple[int, int]] = []
        self.asked = 0
        self.exposed = {}

    def pids(self):
        return [1, *self.table]

    def belongs(self, pid, mark):
        self.asked += 1
        return pid in self.table and self.table[pid][0].startswith(mark)

    def usage(self, pid):
        return self.table[pid][1] if pid in self.table else None

    def deleted_files(self, pid):
        return self.deleted.get(pid, {})

    def exposed_ports(self, pid):
        return self.exposed.get(pid, set())

    def signal(self, pid, number):
        self.signals.append((pid, number))

    def kill_all(self, mark, seconds):
        self.table = {p: v for p, v in self.table.items() if not v[0].startswith(mark)}
        return True


@pytest.fixture
def watch(tmp_path):
    procs = FakeProcs()
    watcher = Watcher(procs, mark="m.", memory_max_mb=300, tasks_max=20)

    def run(name, pids, limits=Limits(memory_mb=200, tasks=10, scratch_mb=1), **kw):
        (tmp_path / name).mkdir()
        for pid, usage in pids.items():
            procs.table[pid] = (f"m.{name}", Usage(*usage))
        return Run(f"m.{name}", limits, tmp_path / name, **kw)

    return procs, watcher, run


def test_memory_of_all_processes_of_a_run_counts_together(watch):
    procs, watcher, run = watch
    a = run("a", {10: (150 * MB, 1, 0), 11: (60 * MB, 1, 0)})
    watcher.look([a], 1.0)
    assert a.hit == "out of memory (limit 200 MB)" and not procs.table


def test_processes_and_threads_count_as_on_linux(watch):
    procs, watcher, run = watch
    a, b = run("a", {10: (0, 6, 0), 11: (0, 5, 0)}), run("b", {20: (0, 5, 0), 21: (0, 5, 0)})
    watcher.look([a, b], 1.0)
    assert (a.hit, b.hit) == ("too many processes (limit 10)", None) and list(procs.table) == [20, 21]


def test_all_runs_together_over_memory_end_the_largest(watch):
    procs, watcher, run = watch
    a, b = run("a", {10: (140 * MB, 1, 0)}), run("b", {20: (180 * MB, 1, 0)})
    watcher.look([a, b], 1.0)
    assert (a.hit, b.hit) == (None, "out of memory (all sandboxes together, limit 300 MB)")


def test_all_runs_together_over_processes_end_the_largest(watch):
    procs, watcher, run = watch
    runs = [run("a", {10: (0, 9, 0)}), run("b", {20: (0, 8, 0)}), run("c", {30: (0, 7, 0)})]
    watcher.look(runs, 1.0)
    assert [r.hit for r in runs] == ["too many processes (all sandboxes together, limit 20)", None, None]


def test_scratch_counts_files_whose_name_is_gone(watch):
    procs, watcher, run = watch
    a = run("a", {10: (0, 1, 0), 11: (0, 1, 0)})
    procs.deleted = {10: {(1, 5): MB}, 11: {(1, 5): MB}}  # one file, open in both
    for i in range(5):
        watcher.look([a], 1.0 + i / 20)
    assert a.hit is None
    procs.deleted[11] = {(1, 6): MB}
    for i in range(5):
        watcher.look([a], 2.0 + i / 20)
    assert a.hit == "scratch space full (limit 1 MB)"


def test_an_inbound_port_off_the_loopback_ends_the_run(watch):
    procs, watcher, run = watch
    a, b = run("a", {10: (0, 1, 0)}, ports=frozenset({8501})), run("b", {20: (0, 1, 0)}, ports=frozenset({8502}))
    procs.exposed = {10: {8501}, 20: {8501}}
    watcher.look([a, b], 1.0)
    assert "127.0.0.1 only" in a.hit and b.hit is None


def test_a_run_past_its_deadline_ends_without_a_limits_message(watch):
    procs, watcher, run = watch
    a = run("a", {10: (0, 1, 0)}, deadline=5.0)
    watcher.look([a], 4.9)
    assert not a.ending
    watcher.look([a], 5.1)
    assert a.ending and a.hit is None and not procs.table


def test_a_run_over_its_cpus_is_paused_until_its_time_has_come(watch):
    procs, watcher, run = watch
    a = run("a", {10: (0, 1, 0.0)}, limits=Limits(cpus=1))
    watcher.look([a], 0.0)
    procs.table[10] = ("m.a", Usage(0, 1, 2.0))  # 2 s of processor time within 1 s
    watcher.look([a], 1.0)
    assert procs.signals == [(10, signal.SIGSTOP)]
    watcher.look([a], 1.7)
    assert procs.signals[-1] == (10, signal.SIGCONT) and a.hit is None


def test_one_busy_process_is_never_paused(watch):
    procs, watcher, run = watch
    a = run("a", {10: (0, 1, 0.0)}, limits=Limits(cpus=1))
    for i in range(200):
        procs.table[10] = ("m.a", Usage(0, 1, i * 0.05))
        watcher.look([a], i * 0.05)
    assert procs.signals == []


def test_strangers_are_asked_about_once(watch):
    procs, watcher, run = watch
    a = run("a", {10: (0, 1, 0)})
    watcher.look([a], 1.0)
    asked = procs.asked
    watcher.look([a], 1.1)
    assert procs.asked == asked


def test_a_process_number_of_a_removed_run_counts_for_the_run_that_has_it_now(watch):
    procs, watcher, run = watch
    a, b = run("a", {10: (0, 1, 0)}), run("b", {20: (0, 1, 0)})
    watcher.look([a, b], 1.0)
    procs.table[10] = ("m.b", Usage(250 * MB, 1, 0))
    watcher.look([b], 1.05)
    assert b.hit == "out of memory (limit 200 MB)"


@pytest.mark.parametrize("name", ["b", "stranger"])
def test_a_process_number_used_again_between_two_looks_is_asked_about_again(watch, name):
    procs, watcher, run = watch
    a, b = run("a", {10: (0, 1, 0, 111)}), run("b", {20: (0, 1, 0)})
    watcher.look([a, b], 1.0)
    procs.table[10] = (f"m.{name}", Usage(250 * MB, 1, 0, 222))
    watcher.look([a, b], 1.05)
    assert a.hit is None and (b.hit is not None) == (name == "b")


def test_strangers_are_asked_about_again_after_a_break(watch):
    procs, watcher, run = watch
    a = run("a", {10: (0, 1, 0)})
    procs.table[30] = ("other", Usage(0, 1, 0))
    watcher.look([a], 1.0)
    procs.table[30] = ("m.a", Usage(250 * MB, 1, 0))
    watcher.look([a], 60.0)
    assert a.hit == "out of memory (limit 200 MB)"


def test_a_run_is_watched_as_soon_as_its_first_process_has_its_profile(watch):
    """sandbox-exec is an ordinary process for a moment, and a look may fall into it."""
    procs, watcher, run = watch
    a, b = run("a", {}, pid=10), run("b", {20: (0, 1, 0)})
    procs.table[10] = ("", Usage(0, 1, 0))
    watcher.look([a, b], 1.0)
    procs.table[10] = ("m.a", Usage(250 * MB, 1, 0))
    watcher.look([a, b], 1.05)
    assert a.hit == "out of memory (limit 200 MB)"


def test_a_run_that_is_not_added_yet_is_not_taken_for_a_stranger(watch):
    procs, watcher, run = watch
    a, b = run("a", {10: (0, 1, 0)}), run("b", {20: (250 * MB, 1, 0)})
    watcher.look([a], 1.0)
    watcher.look([a, b], 1.05)
    assert b.hit == "out of memory (limit 200 MB)"


def test_a_failing_watch_stops_the_runs(watch):
    procs, watcher, run = watch
    a = run("a", {10: (0, 1, 0)})

    def broken():
        raise OSError("no list")

    procs.pids = broken
    watcher.add(a)
    for _ in range(100):
        if a.ending:
            break
        __import__("time").sleep(0.02)
    watcher.remove(a)
    assert a.hit == "the sandbox could not watch its limits" and not procs.table


# --- the folders of a run

@pytest.fixture
def mac(settings, tmp_path, monkeypatch):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    if sys.platform != "darwin":
        monkeypatch.setattr(macos, "name_of", lambda fd: os.readlink(f"/proc/self/fd/{fd}"))
    return macos.MacSandbox(settings, procs=FakeProcs(), scratch_root=scratch.resolve())


def test_the_very_folder_that_was_opened_is_given(mac, tmp_path):
    """The sandbox goes by paths. Another real folder at the path, with no link, must not pass for the one checked."""
    top = tmp_path.resolve()
    (top / "store").mkdir()
    (top / "other").mkdir()
    with Folder(top / "store") as opened:
        mount = Mount(top / "store", "/storage/s", True, opened)
        reads, writes, held = mac._folders([mount, Mount(top / "other", "/o")])
        assert (reads, writes) == ([str(top / "other")], [str(top / "store")])
        assert [path for path, _ in held] == [str(top / "store")] and not macos.moved(held)
        (top / "store").rename(top / "aside")
        for put_there in (lambda: None, lambda: (top / "other").rename(top / "store")):
            put_there()
            assert macos.moved(held) == str(top / "store")
            with pytest.raises(SandboxUnavailable, match="does not exist|another folder"):
                mac._folders([mount])
        (top / "store").rename(top / "other")
        (top / "store").symlink_to(top / "other")
        assert macos.moved(held) == str(top / "store")
        with pytest.raises(SandboxUnavailable, match="leads through a link"):
            mac._folders([mount])
        (top / "store").unlink()
        (top / "aside").rename(top / "store")
        assert not macos.moved(held) and mac._folders([mount])[1] == writes


async def test_a_run_whose_folder_is_replaced_ends_and_says_so(mac, tmp_path, monkeypatch):
    monkeypatch.setattr(macos, "FOLDER_POLL_S", 0.01)
    monkeypatch.setattr(mac._procs, "kill_all", lambda mark, seconds: True, raising=False)
    top = tmp_path.resolve()
    (top / "store").mkdir()
    (tmp_path / "scratch/run").mkdir()
    st = (top / "store").stat()
    proc = await asyncio.create_subprocess_exec("/bin/sleep", "60")
    run = Run("m.run", Limits(), tmp_path / "scratch/run")
    spawned = macos.MacSpawned(mac, proc, run, [], set(), [(str(top / "store"), (st.st_dev, st.st_ino))])
    await asyncio.sleep(0.1)
    assert proc.returncode is None
    (top / "store").rename(top / "aside")
    (top / "store").mkdir()
    assert "was moved or replaced" in await asyncio.wait_for(spawned.outcome(), 5)
    await spawned.kill()


# --- the network check, made again

class _Answers:
    """A run of the network check that says these, one after the other; None: it is still at it."""

    def __init__(self, sb, monkeypatch, *answers):
        self.sb, self.answers, self.runs, self.killed = sb, list(answers), 0, 0

        async def spawn(argv, **kw):
            assert kw["network"] and not sb.network  # nobody else gets a network before the check has passed
            self.runs += 1
            answer = self.answers.pop(0)

            async def communicate():
                await asyncio.sleep(60 if answer is None else 0)
                return answer.encode(), b""

            async def kill():
                self.killed += 1

            return SimpleNamespace(proc=SimpleNamespace(communicate=communicate), kill=kill)

        monkeypatch.setattr(sb, "_spawn", spawn)

    def due(self):
        self.sb._network_checked -= core.CHECK_AGAIN_S + 1


async def _wants_network(sb):
    await sb.spawn(["/x"], python="none", limits=Limits(), network=True, mounts=[], timeout_s=1)


async def test_a_failed_network_check_is_made_again_on_a_mac_when_a_run_needs_it(mac, monkeypatch):
    net = _Answers(mac, monkeypatch, "direct open", "ok", "the run itself")
    await mac._check_network()
    assert not mac.network and "direct open" in mac.network_reason
    with pytest.raises(SandboxUnavailable, match="direct open"):  # not at once
        await _wants_network(mac)
    assert net.runs == 1
    net.due()
    monkeypatch.setattr(mac, "_spawn", _until_open(mac, mac._spawn))
    await _wants_network(mac)
    assert mac.network and net.runs == net.killed == 2


def _until_open(sb, spawn):
    """The check goes to `spawn`; the run after it, which has its network, is not looked at."""
    async def either(argv, **kw):
        return None if sb.network else await spawn(argv, **kw)
    return either


async def test_the_status_has_the_network_of_a_mac_looked_at_again(mac, monkeypatch):
    net = _Answers(mac, monkeypatch, "no", "no", "ok")
    await mac._check_network()
    mac.look_again()
    await asyncio.sleep(0.02)
    assert net.runs == 1  # not at once
    for runs, network in ((2, False), (3, True), (3, True)):
        net.due()
        mac.look_again()
        mac.look_again()
        await asyncio.sleep(0.02)
        assert (net.runs, mac.network) == (runs, network)


async def test_a_network_check_on_a_mac_ends_with_the_backend(mac, monkeypatch):
    net = _Answers(mac, monkeypatch, None)
    await mac.close()  # nothing to end
    net.due()
    mac.look_again()
    await asyncio.sleep(0.02)
    await asyncio.wait_for(mac.close(), 2)
    assert mac._again.cancelled() and net.killed == 1 and not mac.network


def test_every_sandbox_has_all_that_the_backend_calls():
    from sandbox_fake import PassthroughSandbox

    from app.sandbox import UnavailableSandbox
    from app.sandbox.systemd import SystemdSandbox

    needed = [n for n in vars(core.Sandbox) if not n.startswith("_")]
    assert {"look_again", "close", "spawn", "sweep", "path_inside"} <= set(needed)
    for kind in (macos.MacSandbox, SystemdSandbox, UnavailableSandbox, PassthroughSandbox):
        assert not [n for n in needed if not callable(getattr(kind, n, None))], kind


# --- text of a run

HOSTILE = {"DYLD_INSERT_LIBRARIES": "/x.dylib", "MallocLogFile": "/x", "SHELLOPTS": "xtrace", "ENV": "/x", "PATH": "/x",
           "BASH_FUNC_ulimit%%": "() { :; }", "$HOME": "k", "T": "$HOME `id` ${HOME}\n\\ é \udcff", "EMPTY": ""}


# A Mac's loader ends a program that is given a library which is not there. The other one is in every program already.
@pytest.mark.parametrize("library", ["/usr/lib/libSystem.B.dylib", "/x.dylib"])
async def test_the_values_of_a_run_come_only_after_its_profile(mac, tmp_path, monkeypatch, library):
    """What starts a run (sandbox-exec, still outside the sandbox, a shell, and the starter) must not take a run's values
    for its own. The starter has what the shell gave it, and nothing but the program is started after its record."""
    seen, started, py = tmp_path / "seen", tmp_path / "started", sys.executable
    values = {**HOSTILE, "DYLD_INSERT_LIBRARIES": library}
    monkeypatch.setattr(macos, "WITH_VALUES", "import json, os, sys\n"
                        f"json.dump([dict(os.environ), sys.argv], open({str(started)!r}, 'w'))\n" + macos.WITH_VALUES)
    fake = tmp_path / "sandbox-exec"
    fake.write_text(f"#!{py} -IS\nimport json, os, sys\n"
                    f"json.dump([dict(os.environ), sys.argv], open({str(seen)!r}, 'w'))\n"
                    "at = sys.argv.index('-p') + 2\nos.execv(sys.argv[at], sys.argv[at:])\n")
    fake.chmod(0o755)
    monkeypatch.setattr("app.sandbox.macprofile.SANDBOX_EXEC", str(fake))
    monkeypatch.setattr(mac, "_start_guard", lambda: None)
    monkeypatch.setattr(mac, "_process_ceiling", lambda limits: 0)
    monkeypatch.setattr(mac._procs, "kill_all", lambda mark, seconds: True, raising=False)
    show = "import json, os, sys; print(json.dumps([dict(os.environ), sys.argv[1:], os.listdir('.')]))"
    words = ["$HOME", "${HOME}", "`id`", "$(id)", "--", "-c", "", "two\nlines", "a=b"]
    folder = tmp_path / "a=b $HOME"
    folder.mkdir()
    (folder / "python").symlink_to(py)
    spawned = await mac.spawn([str(folder / "python"), "-IS", "-c", show, *words], python=py, limits=Limits(), network=False,
                              mounts=[], timeout_s=20, env=values)
    out, err = await spawned.proc.communicate()
    await spawned.outcome()
    for who, record in (("sandbox-exec", seen), ("the starter", started)):  # before the program's own answer
        assert record.exists(), f"{who} did not start: {err.decode()}"
        before, command_line = json.loads(record.read_text())
        assert not set(before) & (set(values) - {"PATH"}), who
        assert before["PATH"] == "/usr/bin:/bin:/usr/sbin:/sbin", who
        assert library not in "".join(command_line), who  # other users can read a command line
    if library == "/x.dylib" and sys.platform == "darwin":
        assert spawned.proc.returncode == -signal.SIGABRT and library in err.decode() and not out, err.decode()
        return
    assert spawned.proc.returncode == 0, err.decode()
    env, args, files = json.loads(out)
    assert args == words and files == []
    assert {k: env[k] for k in values} == values and env["HOME"].startswith(str(mac.scratch_root))


async def _both_ways(mac, tmp_path, monkeypatch, script: str):
    """What a program answers without values of its own, and with them: sandbox-exec is left out."""
    fake, program = tmp_path / "sandbox-exec", tmp_path / "program"
    fake.write_text('#!/bin/sh\nwhile [ "$1" != -p ]; do shift; done\nshift 2\nexec "$@"\n')
    program.write_text(script)
    fake.chmod(0o755)
    program.chmod(0o755)
    monkeypatch.setattr("app.sandbox.macprofile.SANDBOX_EXEC", str(fake))
    monkeypatch.setattr(mac, "_start_guard", lambda: None)
    monkeypatch.setattr(mac, "_process_ceiling", lambda limits: 0)
    monkeypatch.setattr(mac._procs, "kill_all", lambda mark, seconds: True, raising=False)
    answers = []
    for env in (None, {"A": "b"}):
        spawned = await mac.spawn([str(program), "$HOME", "two words"], python=sys.executable, limits=Limits(), network=False,
                                  mounts=[], timeout_s=20, env=env)
        out, err = await spawned.proc.communicate()
        await spawned.outcome()
        answers.append((spawned.proc.returncode, out.decode(), err.decode()))
    return answers


async def test_a_pipe_that_is_closed_ends_a_program_quietly_also_with_values(mac, tmp_path, monkeypatch):
    # The second line: every signal that is ignored, on a system that tells it.
    plain, with_values = await _both_ways(mac, tmp_path, monkeypatch,
                                          "#!/bin/sh\nyes | head -1\n"
                                          "[ ! -e /proc/self/status ] || grep SigIgn /proc/self/status\n")
    assert plain[0] == 0 and plain[1].startswith("y\n") and plain[2] == ""
    assert with_values == plain


async def test_a_script_that_names_no_program_runs_also_with_values(mac, tmp_path, monkeypatch):
    plain, with_values = await _both_ways(mac, tmp_path, monkeypatch, 'printf "%s|" "$0" "$@"\nexit 3\n')
    assert plain == (3, f"{tmp_path / 'program'}|$HOME|two words|", "")
    assert with_values == plain


@pytest.mark.parametrize("values", [{"A": "\ud800"}, {"\ud800": "a"}])
def test_a_value_that_is_no_text_is_told_in_one_line(tmp_path, values):
    (tmp_path / "values").write_text(json.dumps(values))
    p = subprocess.run([sys.executable, "-IS", "-c", macos.WITH_VALUES, str(tmp_path / "values"), sys.executable, "-c", ""],
                       capture_output=True, text=True)
    assert p.returncode == 127 and len(p.stderr.splitlines()) == 1 and "variable" in p.stderr, p.stderr
    assert not (tmp_path / "values").exists()


async def test_a_program_that_cannot_be_started_is_told_in_one_line(tmp_path):
    p = subprocess.run([sys.executable, "-IS", "-c", macos.WITH_VALUES, str(tmp_path / "values"), "/none/x"],
                       capture_output=True, text=True)
    assert p.returncode and "values" in p.stderr
    (tmp_path / "values").write_text("{}")
    p = subprocess.run([sys.executable, "-IS", "-c", macos.WITH_VALUES, str(tmp_path / "values"), "/none/x"],
                       capture_output=True, text=True)
    assert (p.returncode, p.stderr) == (127, "/none/x: No such file or directory\n") and not (tmp_path / "values").exists()


@pytest.mark.parametrize("name, value", [("a=b", "x"), ("", "x"), ("a\0", "x"), ("a", "\0")])
async def test_a_value_that_no_program_can_have_is_refused(mac, name, value):
    with pytest.raises(SandboxUnavailable, match="variable"):
        await mac.spawn([sys.executable], python=sys.executable, limits=Limits(), network=False, mounts=[], timeout_s=1,
                        env={name: value})


# --- cleanup and paths

def test_wipe_takes_away_closed_folders_and_never_follows_a_link(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir(mode=0o755)
    (outside / "keep").write_text("x")
    scratch = tmp_path / "s"
    (scratch / "deep").mkdir(parents=True)
    (scratch / "deep" / "f").write_text("x")
    (scratch / "link").symlink_to(outside)
    (scratch / "deep").chmod(0)
    assert wipe(scratch) and not scratch.exists()
    assert (outside / "keep").read_text() == "x" and outside.stat().st_mode & 0o777 == 0o755
    (tmp_path / "l").symlink_to(outside)
    assert wipe(tmp_path / "l") and (outside / "keep").exists()


def test_scratch_folders_are_found_by_the_start_of_their_name_links_left_out(tmp_path):
    for name in ("sbx-1", "sbx-2", "other"):
        (tmp_path / name).mkdir()
    (tmp_path / "sbx-link").symlink_to(tmp_path / "other")
    assert sorted(p.name for p in scratch_folders(tmp_path, "sbx-")) == ["sbx-1", "sbx-2"]


def test_folder_bytes_counts_the_disk_not_the_length(tmp_path):
    with open(tmp_path / "holes", "wb") as f:
        f.truncate(50 * MB)
    assert folder_bytes(tmp_path) < MB


def test_the_guard_file_needs_nothing_of_the_app():
    text = Path(macprocs.__file__).read_text()
    assert "import app" not in text and "from ." not in text and "from app" not in text


def test_the_owners_library_is_refused_on_a_mac(monkeypatch, settings, tmp_path):
    home = tmp_path / "home"
    (home / "Library" / "LaunchAgents").mkdir(parents=True)
    (home / "stuff").mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(paths, "REPO", tmp_path / "repo")  # the tests' folder may be in the real one
    monkeypatch.setattr(sys, "platform", "darwin")
    assert "apps" in paths.refused_reason(home / "Library" / "LaunchAgents", settings)
    assert paths.refused_reason(Path("/opt/homebrew/bin"), settings) == "/opt is a system folder"
    assert paths.refused_reason(home / "stuff", settings) is None


def test_an_env_interpreter_in_capitals_is_checked_on_a_mac(monkeypatch, tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "python3").symlink_to(sys.executable)
    (tmp_path / "bin" / "Python").write_text("#!/bin/sh\n")
    monkeypatch.setattr(sys, "platform", "darwin")
    assert "Python in the environment" in core.env_interpreter_problem(tmp_path, sys.executable)


# --- the callers

class SharedLoopback(RecordingSandbox):
    """Like a Mac: mounts at the host's paths, relays on this machine's loopback."""
    shares_loopback = True

    async def spawn(self, argv, *, relay_ports=None, **kw):
        kw["argv"] = argv
        self.relay_ports = relay_ports
        self.calls.append(kw)
        return await super(RecordingSandbox, self).spawn(argv, **{k: v for k, v in kw.items() if k != "argv"})


@pytest.fixture
def shared():
    before = get_sandbox()
    sb = SharedLoopback()
    set_sandbox(sb)
    yield sb
    set_sandbox(before)


async def test_local_services_are_reached_on_the_relays_own_port(shared):
    from app.nodes.subprocess_runner import run_python

    async def echo(reader, writer):
        writer.write(await reader.read(100))
        await writer.drain()
        writer.close()

    service = await asyncio.start_server(echo, "127.0.0.1", 0)
    port = service.sockets[0].getsockname()[1]
    code = ("import socket\ns = socket.create_connection((local['e']['host'], local['e']['port']), 5)\n"
            "s.sendall(b'ping'); result = [s.recv(10).decode(), local['e']['port']]")
    try:
        out = await run_python(code, {}, ["result"], 20, on_log=lambda _l: None, cancelled=lambda: False,
                               local={"e": {"host": "127.0.0.1", "port": port, "settings": {}, "key": None}})
    finally:
        service.close()
    (call,) = shared.calls
    assert out["result"] == ["ping", shared.relay_ports[0]] and shared.relay_ports != [port]
    assert call["mounts"] == [] and "TEAMAI_LOCAL" not in call["env"]


async def test_a_hosts_only_run_gets_the_proxys_port(shared):
    from app.nodes.subprocess_runner import run_python

    code = "import os\nresult = [os.environ.get('HTTPS_PROXY'), os.environ.get('TEAMAI_PROXY_SOCKET')]"
    out = await run_python(code, {}, ["result"], 20, on_log=lambda _l: None, cancelled=lambda: False,
                           hosts=["example.com"])
    (port,) = shared.relay_ports
    assert out["result"] == [f"http://127.0.0.1:{port}", None]
    with pytest.raises(OSError):  # it closed with the run
        await asyncio.open_connection("127.0.0.1", port)


async def test_pip_needs_no_forwarder_there(shared, tmp_path):
    from app.library.envs import LibraryEnvs

    async def refuse(argv, *, relay_ports=None, **kw):
        shared.calls.append({"argv": argv, "relay_ports": relay_ports, **kw})
        raise SandboxUnavailable("recorded")

    shared.spawn = refuse
    with pytest.raises(Exception, match="recorded"):
        await LibraryEnvs(tmp_path)._sandboxed(["/env/bin/python", "-m", "pip", "install", "six"], tmp_path / "e",
                                               ["pypi.org"])
    (call,) = shared.calls
    assert call["argv"] == ["/env/bin/python", "-m", "pip", "install", "six"]
    assert call["env"]["HTTPS_PROXY"] == f"http://127.0.0.1:{call['relay_ports'][0]}"


def test_an_apps_storage_paths_become_the_ones_it_sees():
    from app.nodes.builtin.app_service import with_storage_paths

    paths_ = {"/storage/media": "/Users/x/My \\1 files", "/storage/med": "/Users/x/other"}
    seen = with_storage_paths("--dir=/storage/media/in:/storage/med /storage/media2 http://h/storage/med", paths_)
    assert seen == "--dir=/Users/x/My \\1 files/in:/Users/x/other /storage/media2 http://h/storage/med"
    assert with_storage_paths("/storage/a", {"/storage/a": "/storage/a"}) == "/storage/a"


async def test_start_sandbox_takes_the_mac_one_on_a_mac_and_never_falls_back(monkeypatch, settings, request):
    import app.sandbox
    from app.sandbox import macos

    async def fail(_settings):
        raise SandboxUnavailable("no seatbelt")

    monkeypatch.undo()  # conftest's fake start_sandbox
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(macos.MacSandbox, "start", fail)
    sb = await app.sandbox.start_sandbox(settings)
    assert not sb.available and sb.reason == "no seatbelt"
    with pytest.raises(SandboxUnavailable):
        await sb.spawn(["x"], python="x", limits=Limits(), network=False, mounts=[Mount(Path("/x"), "/x")], timeout_s=1)
