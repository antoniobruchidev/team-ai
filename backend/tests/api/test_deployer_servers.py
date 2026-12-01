"""The servers API: add a server, prepare it, pin the host key the owner confirmed, connect.
Every host-side binary (ssh, ssh-keyscan, ssh-keygen, sudo, pkexec) is a fake first on PATH."""

import json
import threading
import time
import os
import pwd

import pytest

from app.deployer import servers as S
from app.deployer import transport as T
from app.deployer.remote.teamai_deploy import HELPER_VERSION

DEPLOY = "/usr/local/lib/teamai/teamai-deploy"


def _fake(bin_dir, name, body):
    p = bin_dir / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(0o755)


@pytest.fixture
def host(tmp_path, monkeypatch):
    """A pretend server: `hostkey` is the key it presents now, `info.json` what its deploy
    command answers. ssh checks the pinned file it is given against the key presented."""
    d = tmp_path / "bin"
    d.mkdir()
    (d / "hostkey").write_text("AAAAKEYONE")
    (d / "info.json").write_text(json.dumps({"helper": HELPER_VERSION, "distro": "debian"}))
    _fake(d, "ssh-keygen", f"""
if [ "$1" = "-lf" ]; then
  blob=$(cat | awk '{{print $3}}')
  echo "256 SHA256:$blob no comment (ED25519)"
  exit 0
fi
while [ $# -gt 0 ]; do [ "$1" = "-f" ] && f=$2; shift; done
echo PRIVATE > "$f"
echo "ssh-ed25519 AAAAC3NzaTEAMAI teamai" > "$f.pub"
""")
    _fake(d, "ssh-keyscan", f"""
echo scan >> "{d}/keyscan.calls"
for a in "$@"; do addr=$a; done
echo "# $addr:22 SSH-2.0-OpenSSH_9.6"
echo "$addr ssh-ed25519 $(cat "{d}/hostkey")"
""")
    _fake(d, "ssh", f"""
printf '%s\\n' "$*" >> "{d}/ssh.calls"
if [ -f "{d}/down" ]; then
  echo "ssh: connect to host server.example port 22: Connection refused" >&2
  exit 255
fi
kh=""
for a in "$@"; do case "$a" in UserKnownHostsFile=*) kh=${{a#UserKnownHostsFile=}};; esac; done
if [ -z "$kh" ] || ! grep -q " ssh-ed25519 $(cat "{d}/hostkey")$" "$kh" 2>/dev/null; then
  echo "Host key verification failed." >&2
  exit 255
fi
cat "{d}/info.json"
""")
    _fake(d, "sudo", f"""
printf '%s\\n' "$*" >> "{d}/sudo.calls"
if [ -f "{d}/sudo_ok" ]; then cat "{d}/info.json"; exit 0; fi
echo "sudo: a password is required" >&2
exit 1
""")
    _fake(d, "pkexec", f"""
printf '%s\\n' "$@" > "{d}/pkexec.argv"
cp "$2" "{d}/pkexec.script"
code=$(cat "{d}/pkexec.code" 2>/dev/null || echo 0)
if [ -f "{d}/pkexec.hold" ]; then
  touch "{d}/pkexec.started"
  n=0; while [ ! -f "{d}/pkexec.release" ] && [ $n -lt 100 ]; do sleep 0.05; n=$((n+1)); done
fi
i=0; while [ $i -lt 30 ]; do echo "line $i"; i=$((i+1)); done
echo "teamai setup: done" >&2
exit $code
""")
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    return d


def _add(client, name="web1", **kw):
    return client.post("/api/deployer/servers", json={"name": name, "address": "server.example", **kw})


def _pin(client, name="web1"):
    return T.known_hosts_path(client.app.state.settings.tokens_dir / "deploy", name)


def _connect(client, name="web1"):
    assert _add(client, name).status_code == 201
    fp = client.post(f"/api/deployer/servers/{name}/scan").json()["fingerprint"]
    r = client.post(f"/api/deployer/servers/{name}/confirm", json={"fingerprint": fp})
    assert r.status_code == 200, r.text
    return r.json()


def _row(client, name):
    return next(r for r in client.get("/api/deployer/servers").json() if r["name"] == name)


def test_the_wizard_order(client, host):
    r = _add(client, port=2222)
    assert r.status_code == 201, r.text
    assert r.json()["state"] == "new" and r.json()["port"] == 2222 and "host_key" not in r.json()

    script = client.get("/api/deployer/servers/web1/setup").json()["script"]
    assert f'restrict,command="{DEPLOY}" ssh-ed25519 AAAAC3NzaTEAMAI teamai' in script

    r = client.post("/api/deployer/servers/web1/scan")
    assert r.status_code == 200, r.text
    assert r.json() == {"fingerprint": "SHA256:AAAAKEYONE"}
    assert _row(client, "web1")["state"] == "scanned"

    r = client.post("/api/deployer/servers/web1/confirm", json={"fingerprint": "SHA256:OTHER"})
    assert r.status_code == 409
    assert not _pin(client, "web1").exists() and not (host / "ssh.calls").exists()

    r = client.post("/api/deployer/servers/web1/confirm", json={"fingerprint": "SHA256:AAAAKEYONE"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "connected" and body["helper"] == HELPER_VERSION
    assert body["info"]["distro"] == "debian" and "host_key" not in body
    assert _pin(client, "web1").read_text() == "server.example ssh-ed25519 AAAAKEYONE\n"
    assert "info" in (host / "ssh.calls").read_text().split()

    row = _row(client, "web1")
    assert row["state"] == "connected" and row["fingerprint"] == "SHA256:AAAAKEYONE"
    assert "host_key" not in row


def test_a_key_changed_between_scan_and_confirm_is_refused(client, host):
    """Only the key that was scanned and shown is pinned: confirm never scans again."""
    _add(client)
    assert client.post("/api/deployer/servers/web1/scan").json()["fingerprint"] == "SHA256:AAAAKEYONE"
    (host / "hostkey").write_text("AAAAKEYTWO")  # the host now presents another key

    # The new key's fingerprint is not the one shown: refused, nothing pinned, nothing run.
    r = client.post("/api/deployer/servers/web1/confirm", json={"fingerprint": "SHA256:AAAAKEYTWO"})
    assert r.status_code == 409
    assert not _pin(client, "web1").exists() and not (host / "ssh.calls").exists()

    # The shown fingerprint pins the scanned key, which the host no longer presents: refused.
    r = client.post("/api/deployer/servers/web1/confirm", json={"fingerprint": "SHA256:AAAAKEYONE"})
    assert r.status_code == 409, r.text
    assert "host key" in r.json()["detail"]
    assert (host / "keyscan.calls").read_text().count("scan") == 1
    assert not _pin(client, "web1").exists()  # the refused key is not left pinned
    assert _row(client, "web1")["state"] != "connected"
    with pytest.raises(T.TransportError, match="web1 is not connected"):
        _transport_for(client, "web1")


async def _transport(client, name):
    return await S.transport_for(client.app.state, name)


def _transport_for(client, name):
    return client.portal.call(_transport, client, name)


def test_transport_for_needs_a_connected_server(client, host):
    _add(client)
    with pytest.raises(T.TransportError, match="web1 is not connected"):
        _transport_for(client, "web1")
    with pytest.raises(T.TransportError, match="nope is not connected"):
        _transport_for(client, "nope")
    client.post("/api/deployer/servers/web1/scan")
    (host / "hostkey").write_text("AAAAKEYTWO")
    client.post("/api/deployer/servers/web1/confirm", json={"fingerprint": "SHA256:AAAAKEYONE"})
    with pytest.raises(T.TransportError, match="web1 is not connected"):
        _transport_for(client, "web1")
    (host / "hostkey").write_text("AAAAKEYONE")
    client.post("/api/deployer/servers/web1/confirm", json={"fingerprint": "SHA256:AAAAKEYONE"})
    t = _transport_for(client, "web1")
    assert isinstance(t, T.SshTransport) and t.address == "server.example" and t.known_hosts == _pin(client, "web1")
    assert isinstance(_transport_for(client, "local"), T.LocalTransport)


def test_host_key_changed_marks_the_server(client, host):
    _connect(client)
    (host / "hostkey").write_text("AAAAKEYTWO")
    r = client.post("/api/deployer/servers/web1/test")
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "host_key_changed" and "not the one pinned" in r.json()["error"]
    assert _row(client, "web1")["state"] == "host_key_changed"
    assert _pin(client, "web1").read_text() == "server.example ssh-ed25519 AAAAKEYONE\n"  # the pin stays
    with pytest.raises(T.TransportError, match="web1 is not connected"):
        _transport_for(client, "web1")

    (host / "hostkey").write_text("AAAAKEYONE")
    r = client.post("/api/deployer/servers/web1/test")
    assert r.json()["state"] == "connected" and r.json()["info"]["helper"] == HELPER_VERSION


def test_unreachable_server_shows_the_message(client, host):
    _connect(client)
    (host / "down").write_text("")
    r = client.post("/api/deployer/servers/web1/test")
    assert r.json()["state"] == "unreachable" and "Connection refused" in r.json()["error"]
    assert _row(client, "web1")["state"] == "unreachable"


def test_test_needs_a_finished_setup(client, host):
    _add(client)
    assert client.post("/api/deployer/servers/web1/test").status_code == 409
    assert client.post("/api/deployer/servers/nope/test").status_code == 404
    assert client.post("/api/deployer/servers/web1/confirm", json={"fingerprint": "SHA256:X"}).status_code == 409


def test_old_helper_marks_setup_old(client, host):
    (host / "info.json").write_text(json.dumps({"helper": HELPER_VERSION - 1}))
    body = _connect(client)
    assert body["state"] == "setup_old" and body["helper"] == HELPER_VERSION - 1
    assert isinstance(_transport_for(client, "web1"), T.SshTransport)
    (host / "info.json").write_text(json.dumps({"helper": HELPER_VERSION}))
    assert client.post("/api/deployer/servers/web1/test").json()["state"] == "connected"


def test_add_validates(client, host):
    assert _add(client).status_code == 201
    assert _add(client).status_code == 409
    for bad in ["Web1", "1web", "local", "a" * 17, "a_b", "", "a/b"]:
        assert _add(client, bad).status_code == 422, bad
    for port in [0, 65536, -1]:
        assert _add(client, "web2", port=port).status_code == 422, port
    for addr in ["ssh://server.example", "root@server.example", "server.example/x", "-oProxy=x",
                 "server.example:22", "[2001:db8::1]", "server example", ""]:
        r = client.post("/api/deployer/servers", json={"name": "web2", "address": addr})
        assert r.status_code == 422, addr
    r = client.post("/api/deployer/servers", json={"name": "web2", "address": "2001:db8::1"})
    assert r.status_code == 201
    assert [r["name"] for r in client.get("/api/deployer/servers").json()] == ["web1", "web2", "local"]
    for path in ["/api/deployer/servers/Bad/setup", "/api/deployer/servers/nope/setup"]:
        assert client.get(path).status_code == 404


def test_teamai_url_and_delete(client, host):
    _connect(client)
    r = client.put("/api/deployer/servers/web1", json={"teamai_url": "https://teamai.example.ts.net:7440"})
    assert r.status_code == 200 and r.json()["teamai_url"] == "https://teamai.example.ts.net:7440"
    for bad in ["ftp://x.example", "https://u:p@x.example", "https://user@x.example", "x.example",
                "https://", "javascript:alert(1)", "https://x.example/\nx"]:
        assert client.put("/api/deployer/servers/web1", json={"teamai_url": bad}).status_code == 422, bad
    assert client.put("/api/deployer/servers/nope", json={"teamai_url": "http://x.example"}).status_code == 404

    store = client.app.state.run_store
    client.portal.call(store.deployment_put, {"server": "web1", "slug": "flow", "version": 1, "state": "running",
                                              "updated_at": 1.0})
    assert client.delete("/api/deployer/servers/web1").status_code == 409
    client.portal.call(store.deployment_delete, "web1", "flow")
    assert client.delete("/api/deployer/servers/web1").status_code == 204
    assert client.delete("/api/deployer/servers/web1").status_code == 404
    assert not _pin(client, "web1").exists()
    assert [r["name"] for r in client.get("/api/deployer/servers").json()] == ["local"]


def test_operator_token_is_refused(client, operator, host):
    _connect(client)
    calls = [
        ("POST", "/api/deployer/servers", {"name": "web2", "address": "server.example"}),
        ("GET", "/api/deployer/servers/web1/setup", None),
        ("POST", "/api/deployer/servers/web1/scan", None),
        ("POST", "/api/deployer/servers/web1/confirm", {"fingerprint": "SHA256:AAAAKEYONE"}),
        ("POST", "/api/deployer/servers/web1/test", None),
        ("PUT", "/api/deployer/servers/web1", {"teamai_url": "https://x.example"}),
        ("DELETE", "/api/deployer/servers/web1", None),
        ("POST", "/api/deployer/local/setup", None),
    ]
    for method, url, body in calls:
        kw = {"json": body} if body is not None else {}
        assert operator.request(method, url, **kw).status_code == 403, (method, url)
    # The list is the Operator's too, as names and states only (tests/operator/test_deploy_tools.py).
    assert operator.get("/api/deployer/servers").json() == [
        {"name": "web1", "state": "connected"}, {"name": "local", "state": "unknown"}]
    assert not (host / "pkexec.argv").exists()
    assert _row(client, "web1")["state"] == "connected"


def test_local_row_and_setup_via_pkexec(client, host):
    owner = pwd.getpwuid(os.getuid()).pw_name
    assert _row(client, "local") == {"name": "local", "state": "new"}
    assert f"-n -u team-ai {DEPLOY} info" in (host / "sudo.calls").read_text()

    script = client.get("/api/deployer/servers/local/setup").json()["script"]
    rule = f"{owner} ALL=(team-ai) NOPASSWD: {DEPLOY}"
    assert rule in script and "ssh-ed25519 AAAAC3NzaTEAMAI" not in script  # no SSH key here

    r = client.post("/api/deployer/local/setup")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    lines = body["output"].splitlines()
    assert len(lines) == 20 and lines[-1] == "teamai setup: done" and lines[0] == "line 11"
    argv = (host / "pkexec.argv").read_text().splitlines()
    assert argv[0] == "/bin/bash" and len(argv) == 2
    assert rule in (host / "pkexec.script").read_text()
    assert not os.path.exists(argv[1])  # the script file is gone after

    (host / "pkexec.code").write_text("1")
    assert client.post("/api/deployer/local/setup").json()["ok"] is False
    for code in ("126", "127"):
        (host / "pkexec.code").write_text(code)
        r = client.post("/api/deployer/local/setup")
        assert r.status_code == 409, code
        assert r.json()["detail"] == "the password prompt was dismissed or no polkit agent answered"

    (host / "sudo_ok").write_text("")
    assert _row(client, "local") == {"name": "local", "state": "connected"}


def test_one_local_setup_at_a_time(client, host):
    """A second click while the first setup runs gets 409, not a second root script."""
    (host / "pkexec.hold").write_text("")
    first = {}
    t = threading.Thread(target=lambda: first.update(r=client.post("/api/deployer/local/setup")))
    t.start()
    try:
        deadline = time.monotonic() + 10
        while not (host / "pkexec.started").exists():
            assert time.monotonic() < deadline, "the first setup never reached pkexec"
            time.sleep(0.02)
        r = client.post("/api/deployer/local/setup")
        assert r.status_code == 409 and r.json()["detail"] == "the setup is already running"
    finally:
        (host / "pkexec.release").write_text("")
        t.join(15)
    assert first["r"].status_code == 200 and first["r"].json()["ok"] is True
    (host / "pkexec.hold").unlink()
    assert client.post("/api/deployer/local/setup").status_code == 200  # free again after


def test_bad_names_make_no_lock(client, host):
    for bad in ["Bad", "a_b", "x" * 40, "local"]:
        for method, suffix, body in [("POST", "/scan", None), ("POST", "/confirm", {"fingerprint": "SHA256:X"}),
                                     ("POST", "/test", None), ("PUT", "", {"teamai_url": "https://x.example"}),
                                     ("DELETE", "", None)]:
            kw = {"json": body} if body is not None else {}
            assert client.request(method, f"/api/deployer/servers/{bad}{suffix}", **kw).status_code == 404
    assert set(client.app.state.deploy_server_locks) == set()


def test_a_server_lists_its_services(client, operator, host):
    _connect(client)
    url = "/api/deployer/servers/web1/services/site-qdrant"
    r = client.put(url, json={"address": "127.0.0.1:6343", "takes_key": True})
    assert r.status_code == 200
    assert r.json() == {"id": "site-qdrant", "address": "127.0.0.1:6343", "takes_key": True, "absent": False}
    assert _row(client, "web1")["services"] == [r.json()]
    bad = client.put(url, json={"address": "192.168.1.10:80"})
    assert bad.status_code == 422 and bad.json()["detail"]
    assert client.put(url, json={}).status_code == 422
    assert client.put("/api/deployer/servers/nope/services/x", json={"absent": True}).status_code == 404
    assert operator.put(url, json={"absent": True}).status_code == 403
    assert operator.delete(url).status_code == 403
    assert client.delete(url).status_code == 204
    assert client.delete(url).status_code == 404
    assert _row(client, "web1")["services"] == []


def test_a_server_lists_its_folders(client, operator, host):
    _connect(client)
    url = "/api/deployer/servers/web1/folders/site-content"
    r = client.put(url, json={"path": "/srv/site/content/"})
    assert r.status_code == 200
    assert r.json() == {"name": "site-content", "path": "/srv/site/content"}
    assert _row(client, "web1")["folders"] == [r.json()]
    for bad in ("relative", "/", "/srv/../etc"):
        assert client.put(url, json={"path": bad}).status_code == 422
    assert client.put(url, json={}).status_code == 422
    assert client.put("/api/deployer/servers/nope/folders/x", json={"path": "/srv"}).status_code == 404
    assert operator.put(url, json={"path": "/srv"}).status_code == 403
    assert operator.delete(url).status_code == 403
    assert client.delete(url).status_code == 204
    assert client.delete(url).status_code == 404
    assert _row(client, "web1")["folders"] == []


def _snapshot(client, folder):
    from app.deployer.folders import snapshot_dir
    snap = snapshot_dir(client.app.state.settings, "web1", folder)
    (snap / "v-1").mkdir(parents=True)
    (snap / "v-1" / "a.txt").write_text("a")
    (snap / "state.json").write_text('{"version": "v-1"}')
    return snap


def test_unlisting_a_folder_or_changing_its_path_removes_its_copy(client, host):
    _connect(client)
    url = "/api/deployer/servers/web1/folders/site"
    assert client.put(url, json={"path": "/srv/site"}).status_code == 200
    snap = _snapshot(client, "site")
    assert client.put(url, json={"path": "/srv/site"}).status_code == 200  # the same path: kept
    assert (snap / "v-1").is_dir()
    assert client.put(url, json={"path": "/srv/other"}).status_code == 200
    assert not (snap / "v-1").exists() and "error" in json.loads((snap / "state.json").read_text())
    (snap / "state.json").unlink()
    snap = _snapshot(client, "site")
    assert client.delete(url).status_code == 204
    assert not (snap / "v-1").exists() and "error" in json.loads((snap / "state.json").read_text())


def test_deleting_a_server_removes_its_copies(client, host):
    _connect(client)
    for name in ("one", "two"):
        assert client.put(f"/api/deployer/servers/web1/folders/{name}", json={"path": f"/srv/{name}"}).status_code == 200
    snaps = [_snapshot(client, "one"), _snapshot(client, "two")]
    assert client.delete("/api/deployer/servers/web1").status_code == 204
    for snap in snaps:
        assert not (snap / "v-1").exists()
        assert "error" in json.loads((snap / "state.json").read_text())
