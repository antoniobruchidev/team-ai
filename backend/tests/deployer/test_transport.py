import json
import os
import stat
from pathlib import Path

import pytest

from app.deployer import transport as T


def fake(bin_dir: Path, name: str, body: str) -> None:
    p = bin_dir / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(0o755)


def recorder(bin_dir: Path, name: str, code=0, out="", err="", sleep=0) -> Path:
    log = bin_dir / f"{name}.argv"
    fake(bin_dir, name,
         f'for a in "$@"; do printf "%s\\n" "$a" >> "{log}"; done\n'
         f'cat > "{bin_dir}/{name}.stdin"\n'
         f'sleep {sleep}\n'
         f'printf %b {json.dumps(out)}\nprintf %b {json.dumps(err)} >&2\nexit {code}\n')
    return log


@pytest.fixture
def bindir(tmp_path, monkeypatch):
    d = tmp_path / "bin"
    d.mkdir()
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    return d


def key_in(tmp_path):
    k = T.DeployKey(tmp_path / "deploy")
    return k


async def test_ssh_argv_is_exact(bindir, tmp_path):
    log = recorder(bindir, "ssh", out='{"ok": 1}')
    k = key_in(tmp_path)
    kh = tmp_path / "kh"
    res = await T.SshTransport(k, "server.example", 2222, kh).run(["runs", "abc-1"], b"in")
    assert res.code == 0
    assert log.read_text().splitlines() == [
        "-F", "/dev/null", "-i", str(k.private_path), "-p", "2222",
        "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=yes", "-o", f"UserKnownHostsFile={kh}",
        "-o", "GlobalKnownHostsFile=/dev/null", "-o", "UpdateHostKeys=no",
        "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15",
        "team-ai@server.example", "--", "runs", "abc-1"]
    assert (bindir / "ssh.stdin").read_bytes() == b"in"


async def test_verb_items_are_refused_when_not_plain(bindir, tmp_path):
    recorder(bindir, "ssh")
    t = T.SshTransport(key_in(tmp_path), "server.example", 22, tmp_path / "kh")
    for bad in ["a b", "-o", "a;b", "$(x)", "'x'", "a\nb", "", "a|b"]:
        with pytest.raises(ValueError):
            await t.run(["run", bad])
    with pytest.raises(ValueError):
        await T.LocalTransport().run(["run", "a b"])


@pytest.mark.parametrize("text", ["Host key verification failed.",
                                  "WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!"])
async def test_host_key_changed_is_its_own_error(bindir, tmp_path, text):
    recorder(bindir, "ssh", code=255, err=text)
    t = T.SshTransport(key_in(tmp_path), "server.example", 22, tmp_path / "kh")
    with pytest.raises(T.HostKeyChanged):
        await t.run(["status"])


async def test_unreachable_and_timeout_messages(bindir, tmp_path):
    recorder(bindir, "ssh", code=255, err="warn\nssh: connect to host server.example port 22: Connection refused\n")
    t = T.SshTransport(key_in(tmp_path), "server.example", 22, tmp_path / "kh")
    with pytest.raises(T.TransportError) as e:
        await t.run(["status"])
    assert not isinstance(e.value, T.HostKeyChanged)
    assert str(e.value) == ("could not reach server.example:22: "
                            "ssh: connect to host server.example port 22: Connection refused")
    recorder(bindir, "ssh", sleep=5)
    import time
    t0 = time.monotonic()
    with pytest.raises(T.TransportError, match=r"timed out after 0\.3 s"):
        await t.run(["status"], timeout=0.3)
    assert time.monotonic() - t0 < 2.5


async def test_local_transport_unset_up_message(bindir):
    log = recorder(bindir, "sudo", code=1, err="sudo: a password is required\n")
    with pytest.raises(T.TransportError, match="this machine is not set up: run Set up this machine"):
        await T.LocalTransport().run(["status"])
    assert log.read_text().splitlines() == [
        "-n", "-u", "team-ai", "/usr/local/lib/teamai/teamai-deploy", "status"]


async def test_scan_returns_line_and_fingerprint(bindir):
    line = "server.example ssh-ed25519 AAAAC3Nza"
    log = recorder(bindir, "ssh-keyscan", out="# server.example:22 SSH-2.0\n" + line + "\n")
    recorder(bindir, "ssh-keygen", out="256 SHA256:abc123 server.example (ED25519)\n")
    got = await T.scan_host_key("server.example", 22)
    assert got == (line, "SHA256:abc123")
    assert log.read_text().splitlines() == ["-T", "10", "-t", "ed25519", "-p", "22", "server.example"]
    assert (bindir / "ssh-keygen.stdin").read_text() == line + "\n"
    recorder(bindir, "ssh-keyscan", out="")
    with pytest.raises(T.TransportError, match="no ed25519 host key from server.example:22"):
        await T.scan_host_key("server.example", 22)


def test_parse_error_and_garbage():
    assert T.parse(T.Result(0, b'{"a": 1}', b"")) == {"a": 1}
    with pytest.raises(T.TransportError, match="^boom$"):
        T.parse(T.Result(2, b'{"error": "boom"}', b""))
    for r in (T.Result(0, b"nope", b""), T.Result(0, b"[1]", b""), T.Result(1, b'{"a":1}', b""),
              T.Result(2, b"x", b"")):
        with pytest.raises(T.TransportError, match="answered something else"):
            T.parse(r)


def test_key_made_once_with_0600(bindir, tmp_path):
    log = bindir / "calls"
    fake(bindir, "ssh-keygen",
         f'echo "$@" >> "{log}"\n'
         'while [ $# -gt 0 ]; do [ "$1" = -f ] && f="$2"; shift; done\n'
         'echo PRIVATE > "$f"; chmod 644 "$f"; echo "ssh-ed25519 AAAA teamai" > "$f.pub"\n')
    k = T.DeployKey(tmp_path / "deploy")
    k.ensure()
    k.ensure()
    assert len(log.read_text().splitlines()) == 1
    assert log.read_text().split() == ["-t", "ed25519", "-N", "", "-C", "teamai", "-f", str(k.private_path)] \
        or "-t ed25519 -N  -C teamai -f" in log.read_text()
    assert stat.S_IMODE(k.private_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(k.dir.stat().st_mode) == 0o700
    assert k.public() == "ssh-ed25519 AAAA teamai"


def test_known_hosts_files_are_private(tmp_path):
    p = T.known_hosts_path(tmp_path / "deploy", "web1")
    T.write_known_hosts(p, "h ssh-ed25519 AAAA")
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert stat.S_IMODE(p.parent.stat().st_mode) == 0o700
    with pytest.raises(ValueError):
        T.known_hosts_path(tmp_path, "../x")
    for bad in ["Web1", "a_b", "a.b", "1web", "a" * 17, "web1\n", "-x"]:  # server names, not verb items
        with pytest.raises(ValueError):
            T.known_hosts_path(tmp_path, bad)


def test_check_address():
    for ok in ["2001:db8::1", "192.0.2.1", "server.example"]:
        assert T.check_address(ok) == ok
    for bad in ["-oFoo", "a b", "a_b", ".", "", "[::1]", ".x"]:
        with pytest.raises(ValueError):
            T.check_address(bad)
    with pytest.raises(ValueError):
        T.SshTransport(T.DeployKey(Path("/x")), "-oFoo", 22, Path("/kh"))


# ------------------------------------------------------------------ output caps (stdout 2 MB, stderr 64 KB)

@pytest.mark.parametrize("flood", ["exec yes", "exec yes >&2"])
async def test_a_server_that_floods_is_killed(bindir, tmp_path, flood):
    import time
    fake(bindir, "ssh", f"cat >/dev/null\n{flood}\n")
    t = T.SshTransport(key_in(tmp_path), "server.example", 22, tmp_path / "kh", name="box")
    t0 = time.monotonic()
    with pytest.raises(T.TransportError) as e:
        await t.run(["status"], timeout=30)
    assert str(e.value) == "box sent too much output"
    assert time.monotonic() - t0 < 10


async def test_output_under_the_caps_is_read_whole(bindir, tmp_path):
    fake(bindir, "ssh", "cat >/dev/null\nhead -c 2000000 /dev/zero\nhead -c 60000 /dev/zero >&2\n")
    res = await T.SshTransport(key_in(tmp_path), "server.example", 22, tmp_path / "kh").run(["status"], b"x" * 300000)
    assert (res.code, len(res.out), len(res.err)) == (0, 2000000, 60000)


async def test_this_machine_flooding_is_named_local(bindir):
    fake(bindir, "sudo", "exec yes\n")
    with pytest.raises(T.TransportError, match="^local sent too much output$"):
        await T.LocalTransport().run(["status"], timeout=30)


async def test_a_long_ssh_error_is_clipped(bindir, tmp_path):
    recorder(bindir, "ssh", code=255, err="ssh: " + "x" * 20000 + "\n")
    t = T.SshTransport(key_in(tmp_path), "server.example", 22, tmp_path / "kh")
    with pytest.raises(T.TransportError) as e:
        await t.run(["status"])
    assert len(str(e.value)) <= T.TEXT_MAX


async def test_tailscale_ssh_answering_port_22_says_so(bindir, tmp_path):
    recorder(bindir, "ssh", code=255, err=(
        'tailscale: tailnet policy does not permit you to SSH as user "team-ai"\n'
        "Connection closed by 100.64.0.7 port 22\n"))
    t = T.SshTransport(key_in(tmp_path), "box.example.ts.net", 22, tmp_path / "kh")
    with pytest.raises(T.TransportError) as e:
        await t.run(["info"])
    assert str(e.value) == (
        "could not reach box.example.ts.net:22: Tailscale SSH answered instead of the server's own sshd "
        '(tailscale: tailnet policy does not permit you to SSH as user "team-ai"). '
        "TeamAI logs in with its key through sshd: on the server run `tailscale set --ssh=false`, "
        "or use an address where port 22 is the server's sshd")


# ------------------------------------------------------------------ fetch: a stream into a file

async def test_fetch_writes_the_stream_to_dest(bindir, tmp_path):
    log = recorder(bindir, "ssh", out="TARBYTES\\0\\001")
    k = key_in(tmp_path)
    dest = tmp_path / "out.tar"
    await T.SshTransport(k, "server.example", 22, tmp_path / "kh").fetch(["folderget"], b'{"p": 1}', dest, cap=100)
    assert dest.read_bytes() == b"TARBYTES\0\1"
    assert stat.S_IMODE(dest.stat().st_mode) == 0o600
    assert log.read_text().splitlines()[-3:] == ["team-ai@server.example", "--", "folderget"]
    assert (bindir / "ssh.stdin").read_bytes() == b'{"p": 1}'


async def test_fetch_streams_more_than_a_run_answer_may_hold(bindir, tmp_path):
    fake(bindir, "ssh", "cat >/dev/null\nhead -c 5000000 /dev/zero\n")
    dest = tmp_path / "out.tar"
    await T.SshTransport(key_in(tmp_path), "server.example", 22, tmp_path / "kh").fetch(
        ["folderget"], b"", dest, cap=5000000)
    assert dest.stat().st_size == 5000000


async def test_fetch_refusal_raises_the_helpers_text_and_leaves_no_file(bindir, tmp_path):
    recorder(bindir, "ssh", code=2, out='{"error": "/etc: /etc is a system folder"}\\n')
    dest = tmp_path / "out.tar"
    with pytest.raises(T.TransportError, match="^/etc: /etc is a system folder$"):
        await T.SshTransport(key_in(tmp_path), "server.example", 22, tmp_path / "kh").fetch(
            ["folderget"], b"", dest, cap=100)
    assert not dest.exists()


async def test_fetch_a_failure_mid_stream_leaves_no_file(bindir, tmp_path):
    recorder(bindir, "ssh", code=2, out="half a tar")
    dest = tmp_path / "out.tar"
    with pytest.raises(T.TransportError, match="answered something else"):
        await T.SshTransport(key_in(tmp_path), "server.example", 22, tmp_path / "kh").fetch(
            ["folderget"], b"", dest, cap=100)
    assert not dest.exists()


async def test_fetch_over_the_cap_raises_and_leaves_no_file(bindir, tmp_path):
    fake(bindir, "ssh", f"cat >/dev/null\nhead -c {T.FETCH_SLACK + 101} /dev/zero\n")
    dest = tmp_path / "out.tar"
    with pytest.raises(T.TransportError, match="^box sent too much output$"):
        await T.SshTransport(key_in(tmp_path), "server.example", 22, tmp_path / "kh", name="box").fetch(
            ["folderget"], b"", dest, cap=100, timeout=60)
    assert not dest.exists()


async def test_fetch_exactly_the_cap_and_slack_is_kept(bindir, tmp_path):
    fake(bindir, "ssh", f"cat >/dev/null\nhead -c {T.FETCH_SLACK + 100} /dev/zero\n")
    dest = tmp_path / "out.tar"
    await T.SshTransport(key_in(tmp_path), "server.example", 22, tmp_path / "kh").fetch(
        ["folderget"], b"", dest, cap=100, timeout=60)
    assert dest.stat().st_size == T.FETCH_SLACK + 100


async def test_fetch_maps_ssh_failures_and_timeouts(bindir, tmp_path):
    t = T.SshTransport(key_in(tmp_path), "server.example", 22, tmp_path / "kh")
    dest = tmp_path / "out.tar"
    recorder(bindir, "ssh", code=255, err="Host key verification failed.\n")
    with pytest.raises(T.HostKeyChanged):
        await t.fetch(["folderget"], b"", dest, cap=100)
    assert not dest.exists()
    recorder(bindir, "ssh", code=255, err="ssh: connect to host server.example port 22: Connection refused\n")
    with pytest.raises(T.TransportError, match="^could not reach server.example:22: ssh: connect"):
        await t.fetch(["folderget"], b"", dest, cap=100)
    assert not dest.exists()
    fake(bindir, "ssh", "printf partial\nsleep 5\n")
    with pytest.raises(T.TransportError, match=r"timed out after 0\.3 s"):
        await t.fetch(["folderget"], b"", dest, cap=100, timeout=0.3)
    assert not dest.exists()


async def test_fetch_checks_the_verb(bindir, tmp_path):
    recorder(bindir, "ssh")
    with pytest.raises(ValueError):
        await T.SshTransport(key_in(tmp_path), "server.example", 22, tmp_path / "kh").fetch(
            ["folderget", "a b"], b"", tmp_path / "out.tar", cap=100)
    with pytest.raises(ValueError):
        await T.LocalTransport().fetch(["folderget", "-x"], b"", tmp_path / "out.tar", cap=100)
    assert not (tmp_path / "out.tar").exists()


async def test_local_fetch(bindir, tmp_path):
    log = recorder(bindir, "sudo", out="LOCALTAR")
    dest = tmp_path / "out.tar"
    await T.LocalTransport().fetch(["folderget"], b"{}", dest, cap=100)
    assert dest.read_bytes() == b"LOCALTAR" and stat.S_IMODE(dest.stat().st_mode) == 0o600
    assert log.read_text().splitlines() == [
        "-n", "-u", "team-ai", "/usr/local/lib/teamai/teamai-deploy", "folderget"]
    recorder(bindir, "sudo", code=1, err="sudo: a password is required\n")
    with pytest.raises(T.TransportError, match="this machine is not set up"):
        await T.LocalTransport().fetch(["folderget"], b"{}", dest, cap=100)
    assert not dest.exists()
    recorder(bindir, "sudo", code=2, out='{"error": "nope"}')
    with pytest.raises(T.TransportError, match="^nope$"):
        await T.LocalTransport().fetch(["folderget"], b"{}", dest, cap=100)
    assert not dest.exists()
