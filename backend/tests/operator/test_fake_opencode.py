import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from app.operator.agents.opencode_client import OpenCodeClient

FAKE = Path(__file__).parent / "fake_opencode.py"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def spawn(args, tmp_path, **env):
    full = {**os.environ, "OPENCODE_PASSWORD": "pw", **env}
    return subprocess.Popen([sys.executable, str(FAKE), *args], env=full,
                            stdout=subprocess.PIPE, stdin=subprocess.PIPE, text=True)


@pytest.fixture
def server(tmp_path):
    log = tmp_path / "log.jsonl"
    port = free_port()
    proc = spawn(["serve", "--hostname", "127.0.0.1", "--port", str(port)], tmp_path,
                 FAKE_OPENCODE_LOG=str(log), OPENAI_API_KEY="sk-secret-value",
                 OPENCODE_CONFIG_CONTENT="{}", XDG_DATA_HOME="/x/data")
    try:
        assert "listening" in proc.stdout.readline()
        yield f"http://127.0.0.1:{port}", log, proc
    finally:
        proc.kill()
        proc.wait()


async def test_round_trip_auth_and_env_log(server, tmp_path):
    url, log, _ = server
    client = OpenCodeClient(url, "pw")
    try:
        assert await client.healthy()
        sid = await client.create_session(tmp_path, "t")
        assert sid.startswith("ses_")
        assert await client.session_exists(sid)
        assert not await client.session_exists("ses_nope")
        await client.synthetic(sid, "hello", "d", "queue", {})
        assert sid in await client.active()
        await asyncio.sleep(0.6)
        assert sid not in await client.active()
        _, text = await client.last_assistant_text(sid)
        assert text == "reply to: hello"
        assert await client.pending_permissions(sid) == []
    finally:
        await client.aclose()
    async with httpx.AsyncClient(auth=("opencode", "wrong")) as bad:
        assert (await bad.get(url + "/api/session")).status_code == 401
    raw = log.read_text()
    assert "sk-secret-value" not in raw
    lines = [json.loads(x) for x in raw.splitlines()]
    env = lines[0]["env"]
    assert env["API_KEY_NAMES"] == ["OPENAI_API_KEY"]
    assert env["XDG_DATA_HOME"] == "/x/data" and env["OPENCODE_CONFIG_CONTENT"] == "{}"
    assert any(x.get("path", "").endswith("/synthetic") for x in lines[1:])


def test_down_for_returns_503(tmp_path):
    port = free_port()
    proc = spawn(["serve", "--hostname", "127.0.0.1", "--port", str(port)], tmp_path,
                 FAKE_OPENCODE_DOWN_FOR_S="60")
    try:
        proc.stdout.readline()
        auth = ("opencode", "pw")
        base = f"http://127.0.0.1:{port}"
        sid = httpx.post(base + "/api/session", auth=auth, json={}).json()["data"]["id"]
        r = httpx.post(f"{base}/api/session/{sid}/synthetic", auth=auth, json={"text": "x"})
        assert r.status_code == 503
    finally:
        proc.kill()
        proc.wait()


def test_sigterm_exits_promptly(server):
    _, _, proc = server
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=3) == 0


def test_stubborn_ignores_sigterm_but_not_sigkill(tmp_path):
    proc = spawn(["serve", "--hostname", "127.0.0.1", "--port", str(free_port())], tmp_path,
                 FAKE_OPENCODE_STUBBORN="1")
    try:
        proc.stdout.readline()
        proc.send_signal(signal.SIGTERM)
        time.sleep(0.5)
        assert proc.poll() is None
        proc.kill()
        proc.wait(timeout=3)
    finally:
        proc.kill()
        proc.wait()


def test_pane_prints_banner_and_echoes(tmp_path):
    proc = spawn(["--server", "http://x", "--session", "ses_abc", str(tmp_path)], tmp_path)
    try:
        assert proc.stdout.readline().strip() == "fake-opencode tui ses_abc"
        proc.stdin.write("hi\n")
        proc.stdin.flush()
        assert proc.stdout.readline().strip() == "echo:hi"
    finally:
        proc.kill()
        proc.wait()
