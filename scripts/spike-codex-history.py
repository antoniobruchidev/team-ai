#!/usr/bin/env python
"""Spike: what does a Codex thread's history hold? Prints counts and field names only.

Usage (from the repo root, owner's machine, Operator user set up, Codex signed in there):
    backend/.venv/bin/python scripts/spike-codex-history.py THREAD_ID

THREAD_ID is a Codex Operator's thread id (the Operator's session id) that has run commands.
It starts a Codex app-server as the Operator OS user (as app/operator/agents/codex.py does),
resumes the thread (no turn is started), prints, and stops the server. It prints no text, no
command, no output and no account data: only item type counts and which fields exist.
"""
import asyncio
import hashlib
import secrets
import subprocess
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "backend"))

from app.config import Settings  # noqa: E402
from app.operator.agents import server_proc  # noqa: E402
from app.operator.agents.codex import CodexAgent  # noqa: E402
from app.operator.agents.codex_client import CodexClient, CodexError  # noqa: E402


def _turns(result) -> list | None:
    thread = result.get("thread") if isinstance(result, dict) else None
    turns = thread.get("turns") if isinstance(thread, dict) else None
    return turns if isinstance(turns, list) else None


def report(turns: list) -> None:
    types: Counter = Counter()
    keys: dict[str, Counter] = {}
    cmd_items = with_command = with_output = 0
    for turn in turns:
        items = turn.get("items") if isinstance(turn, dict) else None
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                types["(not an object)"] += 1
                continue
            t = str(item.get("type"))[:40]
            types[t] += 1
            keys.setdefault(t, Counter()).update(str(k)[:40] for k in item)
            if t == "commandExecution":
                cmd_items += 1
                with_command += isinstance(item.get("command"), str)
                with_output += isinstance(item.get("aggregatedOutput"), str)
    print(f"turns: {len(turns)}")
    print("item types:", dict(types))
    for t, c in keys.items():
        print(f"  fields of {t}:", dict(c))
    print(f"commandExecution items: {cmd_items}; with command: {with_command}; with aggregatedOutput: {with_output}")


async def main(thread_id: str) -> int:
    settings = Settings()
    agent = CodexAgent(settings)
    if not agent.valid_session_id(thread_id):
        print("not a thread id")
        return 2
    os_user = settings.operator_os_user
    port, token = server_proc.free_port(), secrets.token_urlsafe(32)
    url = f"ws://127.0.0.1:{port}"
    cmd = agent._command(os_user, [])
    digest = hashlib.sha256(token.encode()).hexdigest()
    server = await asyncio.create_subprocess_exec(
        *cmd, "app-server", "--listen", url, "--ws-auth", "capability-token", "--ws-token-sha256", digest,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        cwd=REPO, env=agent._base_env(), start_new_session=True)
    client = None
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 30
        last = None
        while client is None and server.returncode is None and loop.time() < deadline:
            try:
                client = await CodexClient.connect(url, token, 5.0)
            except Exception as exc:  # noqa: BLE001 - not listening yet
                last = exc
                await asyncio.sleep(0.2)
        if client is None:
            print("server did not accept a connection:", type(last).__name__ if last else "exited")
            return 1
        print("codex version:", client.version)
        for method, params in (("thread/resume", {"threadId": thread_id}),
                               ("thread/read", {"threadId": thread_id, "includeTurns": True})):
            try:
                result = await asyncio.wait_for(client.call(method, params), 30)
            except (CodexError, TimeoutError) as exc:
                print(f"{method}: failed ({type(exc).__name__})")
                continue
            turns = _turns(result)
            print(f"{method}: thread.turns {'present' if turns is not None else 'absent'}")
            if turns:
                report(turns)
                return 0
        return 1
    finally:
        if client is not None:
            await client.aclose()
        await server_proc.stop_server(settings, server, os_user, None, "Codex")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__.split("\n\n")[0] + "\n" + "Usage: backend/.venv/bin/python scripts/spike-codex-history.py THREAD_ID")
    sys.exit(asyncio.run(main(sys.argv[1])))
