#!/usr/bin/env python3
"""Stands in for `codex` in tests: `app-server` (JSON-RPC over WebSocket) and the pane form
(`--remote ADDR resume ID`). Imitates the shapes recorded in docs/superpowers/spikes/2026-11-16-codex-2b.md.

Needs `websockets` (the venv's Python). Environment knobs: FAKE_CODEX_LOG (a JSON line per request,
flushed as it arrives, plus the argv once: `argv` for the server, `pane_argv` for the pane), FAKE_CODEX_VERSION (0.169.1: a Mac takes only one that was checked there), FAKE_CODEX_TURN_S (0.3),
FAKE_CODEX_SIGNED_OUT, FAKE_CODEX_TOOL_ONLY=<n> (the first n turns end with a tool item and no
reply), FAKE_CODEX_LIMIT, FAKE_CODEX_SIDE_THREAD (a side thread goes active with each turn, and
again after it, with a reply of its own), FAKE_CODEX_STALE_ONCE (the first steer waits for its turn
to end and is then refused as stale), FAKE_CODEX_STARTED_DELAY_S (between a turn's active status and
its turn/started), FAKE_CODEX_EXIT_AT_START, FAKE_CODEX_SERVER_REQUEST (an approval request to the client on each turn),
FAKE_CODEX_STALL=<method> (that request is logged and never answered), FAKE_CODEX_HISTORY=<file> (its
JSON is what every thread/resume answers as `thread.turns`; null: the field is left out).
Known thread ids, and their turns with the items of each, are kept in JSON files under CODEX_HOME (else
$HOME/.codex). The items' field names are those a real resume answered
(docs/superpowers/spikes/2026-12-19-transcripts.md).
"""

import asyncio
import hashlib
import hmac
import json
import os
import signal
import sys
import time
import uuid
from http import HTTPStatus
from pathlib import Path

VERSION = os.environ.get("FAKE_CODEX_VERSION", "0.169.1")
TURN_S = float(os.environ.get("FAKE_CODEX_TURN_S", "0.3"))
STARTED_DELAY_S = float(os.environ.get("FAKE_CODEX_STARTED_DELAY_S") or 0)
TOOL_ONLY = int(os.environ.get("FAKE_CODEX_TOOL_ONLY") or 0)
LIMIT_ERROR = {"message": "You've hit your usage limit.", "codexErrorInfo": "usageLimitExceeded",
               "additionalDetails": None}


def flag(name: str) -> bool:
    return os.environ.get(name) == "1"


def log(entry: dict) -> None:
    path = os.environ.get("FAKE_CODEX_LOG")
    if path:
        with open(path, "a") as f:
            f.write(json.dumps(entry) + "\n")
            f.flush()


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path(os.environ.get("HOME", ".")) / ".codex")


def known_threads() -> set[str]:
    try:
        return set(json.loads((codex_home() / "fake-threads.json").read_text()))
    except (OSError, ValueError):
        return set()


def remember_thread(tid: str) -> None:
    ids = known_threads() | {tid}
    home = codex_home()
    home.mkdir(parents=True, exist_ok=True)
    (home / "fake-threads.json").write_text(json.dumps(sorted(ids)))


def kept_turns() -> dict[str, list]:
    try:
        return json.loads((codex_home() / "fake-turns.json").read_text())
    except (OSError, ValueError):
        return {}


def keep_turn(turn: dict, status: str) -> None:
    turns = kept_turns()
    turns.setdefault(turn["thread"], []).append(
        {"id": turn["id"], "status": status, "error": None, "items": turn["items"]})
    codex_home().mkdir(parents=True, exist_ok=True)
    (codex_home() / "fake-turns.json").write_text(json.dumps(turns))


def resumed(tid: str) -> dict:
    thread = {"id": tid, "status": {"type": "idle"}}
    path = os.environ.get("FAKE_CODEX_HISTORY")
    turns = json.loads(Path(path).read_text()) if path else kept_turns().get(tid, [])
    return thread if turns is None else {**thread, "turns": turns}


def text_of(inputs) -> str:
    return "".join(p.get("text", "") for p in inputs or [] if isinstance(p, dict) and p.get("type") == "text")


class Server:
    def __init__(self, token_ok):
        self.token_ok = token_ok
        self.conns: set = set()
        self.turn: dict | None = None  # the active turn: thread, id, texts, task
        self.replies: dict[str, asyncio.Future] = {}
        self.srv_n = 0
        self.turn_n = 0
        self.stale_once = flag("FAKE_CODEX_STALE_ONCE")

    async def notify(self, method: str, params: dict) -> None:
        msg = json.dumps({"jsonrpc": "2.0", "method": method, "params": params})
        for ws in list(self.conns):
            try:
                await ws.send(msg)
            except Exception:
                self.conns.discard(ws)

    async def item(self, turn: dict, type_: str, *, start: dict | None = None, **fields) -> None:
        """One item of a turn: told as it starts (with `start` over its fields), then whole."""
        item = {"type": type_, "id": str(uuid.uuid4()), "startedAtMs": int(time.time() * 1000), **fields}
        params = {"threadId": turn["thread"], "turnId": turn["id"]}
        await self.notify("item/started", {**params, "item": {**item, **(start or {})}})
        item["completedAtMs"] = int(time.time() * 1000)
        turn["items"].append(item)
        await self.notify("item/completed", {**params, "item": item})

    def user_item(self, turn: dict, text: str):
        return self.item(turn, "userMessage", clientId=None, content=[{"type": "text", "text": text}])

    def status(self, tid: str, kind: str):
        return self.notify("thread/status/changed", {"threadId": tid, "status": {"type": kind}})

    async def run_turn(self, turn: dict) -> None:
        tid, turn_id = turn["thread"], turn["id"]
        self.turn_n += 1
        tool_only = self.turn_n <= TOOL_ONLY
        body = lambda status, error=None: {"id": turn_id, "status": status, "error": error, "items": []}  # noqa: E731
        side = uuid.uuid4().hex if flag("FAKE_CODEX_SIDE_THREAD") else None
        await self.status(tid, "active")
        if side:
            await self.status(side, "active")
        if STARTED_DELAY_S:
            await asyncio.sleep(STARTED_DELAY_S)
        await self.notify("turn/started", {"threadId": tid, "turn": body("inProgress")})
        if flag("FAKE_CODEX_SERVER_REQUEST"):
            await self.server_request(tid, turn_id)
        first = turn["texts"][0]
        await self.user_item(turn, first)
        if not flag("FAKE_CODEX_LIMIT"):
            await self.item(turn, "agentMessage", start={"text": ""}, phase="commentary", text=f"working: {first}")
        await asyncio.sleep(TURN_S)
        if flag("FAKE_CODEX_LIMIT"):
            await self.notify("error", {"threadId": tid, "turnId": turn_id, "willRetry": False,
                                        "error": LIMIT_ERROR})
            done = body("failed", LIMIT_ERROR)
        elif tool_only:
            await self.item(turn, "commandExecution", command="true", cwd="/", status="completed", exitCode=0,
                            aggregatedOutput="",
                            start={"status": "inProgress", "exitCode": None, "aggregatedOutput": None})
            done = body("completed")
        else:
            await self.item(turn, "agentMessage", start={"text": ""}, phase="final_answer",
                            text="echo: " + " | ".join(turn["texts"]))
            done = body("completed")
        self.turn = None
        keep_turn(turn, done["status"])
        await self.notify("turn/completed", {"threadId": tid, "turn": done})
        await self.status(tid, "idle")
        if side:  # still working after the main thread is idle, and replying in its own turn
            await self.status(side, "active")
            side_turn = uuid.uuid4().hex
            await self.notify("item/completed", {"threadId": side, "turnId": side_turn, "item": {
                "type": "agentMessage", "id": uuid.uuid4().hex, "phase": "final_answer", "text": "side reply"}})
            await self.notify("turn/completed", {"threadId": side, "turn": {
                "id": side_turn, "status": "completed", "error": None, "items": []}})

    async def server_request(self, tid: str, turn_id: str) -> None:
        self.srv_n += 1
        rid = f"srv-{self.srv_n}"
        fut = self.replies[rid] = asyncio.get_running_loop().create_future()
        msg = json.dumps({"jsonrpc": "2.0", "id": rid, "method": "item/commandExecution/requestApproval",
                          "params": {"threadId": tid, "turnId": turn_id, "command": "true"}})
        for ws in list(self.conns):
            await ws.send(msg)
        try:
            await asyncio.wait_for(fut, 2)
        except TimeoutError:
            pass

    async def interrupted(self, turn: dict) -> None:
        tid = turn["thread"]
        keep_turn(turn, "interrupted")
        done = {"id": turn["id"], "status": "interrupted", "error": None, "items": []}
        await self.notify("turn/completed", {"threadId": tid, "turn": done})
        await self.status(tid, "idle")

    async def handle(self, method: str, p: dict):
        """Returns the result; raises RpcError for a JSON-RPC error."""
        if method == "initialize":
            name = (p.get("clientInfo") or {}).get("name", "client")
            return {"userAgent": f"{name}/{VERSION} (fake)", "codexHome": str(codex_home()),
                    "platformFamily": "unix", "platformOs": "linux"}
        if method == "account/read":
            acct = None if flag("FAKE_CODEX_SIGNED_OUT") else {"type": "chatgpt", "planType": "plus"}
            return {"account": acct, "requiresOpenaiAuth": True}
        if method == "skills/extraRoots/set":
            return {}
        if method == "thread/start":
            # As the real one: no rollout is written until the thread is named or has a turn, and
            # until then thread/resume fails with "no rollout found".
            return {"thread": {"id": str(uuid.uuid4()), "status": {"type": "idle"}}}
        if method == "thread/name/set":
            remember_thread(p.get("threadId"))
            return {}
        if method == "thread/resume":
            tid = p.get("threadId")
            if tid not in known_threads():
                raise RpcError(-32600, f"no rollout found for thread id {tid}")
            return {"thread": resumed(tid)}
        if method == "turn/start":
            remember_thread(p.get("threadId"))
            turn = {"thread": p.get("threadId"), "id": str(uuid.uuid4()), "texts": [text_of(p.get("input"))],
                    "items": []}
            self.turn = turn
            turn["task"] = asyncio.create_task(self.run_turn(turn))
            return {"turn": {"id": turn["id"], "status": "inProgress", "error": None, "items": []}}
        if method == "turn/steer":
            t = self.turn
            if t and self.stale_once:  # the turn ends just as the steer arrives
                self.stale_once = False
                await asyncio.wait({t["task"]})
                raise RpcError(-32600, "no active turn to steer")
            if not t or t["thread"] != p.get("threadId") or t["id"] != p.get("expectedTurnId"):
                raise RpcError(-32600, "no active turn to steer")
            t["texts"].append(text_of(p.get("input")))
            await self.user_item(t, t["texts"][-1])
            return {"turnId": t["id"]}
        if method == "turn/interrupt":
            t = self.turn
            if t and t["thread"] == p.get("threadId") and t["id"] == p.get("turnId"):
                self.turn = None
                t["task"].cancel()
                asyncio.create_task(self.interrupted(t))
            return {}
        raise RpcError(-32601, f"method not found: {method}")

    async def connection(self, ws) -> None:
        self.conns.add(ws)
        try:
            async for raw in ws:
                msg = json.loads(raw)
                method = msg.get("method")
                if method is None:  # a reply to a server-to-client request
                    log({"reply_to": msg.get("id"), "result": msg.get("result"), "error": msg.get("error")})
                    fut = self.replies.pop(msg.get("id"), None)
                    if fut and not fut.done():
                        fut.set_result(msg)
                    continue
                params = msg.get("params") or {}
                log({"method": method, "params": params})
                if method == os.environ.get("FAKE_CODEX_STALL"):
                    continue
                if "id" not in msg:  # notification, e.g. `initialized`
                    if method == "initialized":
                        plan = None if flag("FAKE_CODEX_SIGNED_OUT") else "plus"
                        await ws.send(json.dumps({"jsonrpc": "2.0", "method": "account/updated", "params": {
                            "authMode": "chatgpt" if plan else None, "planType": plan}}))
                    continue
                try:
                    out = {"jsonrpc": "2.0", "id": msg["id"], "result": await self.handle(method, params)}
                except RpcError as e:
                    out = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": e.code, "message": e.message}}
                await ws.send(json.dumps(out))
        finally:
            self.conns.discard(ws)


class RpcError(Exception):
    def __init__(self, code: int, message: str):
        self.code, self.message = code, message


def arg(argv: list[str], name: str) -> str | None:
    return argv[argv.index(name) + 1] if name in argv else None


async def serve(argv: list[str]) -> None:
    from websockets.asyncio.server import serve as ws_serve

    listen = arg(argv, "--listen") or "ws://127.0.0.1:0"
    host, _, port = listen.removeprefix("ws://").rpartition(":")
    token_file, digest = arg(argv, "--ws-token-file"), arg(argv, "--ws-token-sha256")
    want = digest.lower() if digest else None
    if want is None and token_file:
        want = hashlib.sha256(Path(token_file).read_text().strip().encode()).hexdigest()

    def token_ok(header: str | None) -> bool:
        if want is None or not header or not header.startswith("Bearer "):
            return False
        return hmac.compare_digest(hashlib.sha256(header[7:].strip().encode()).hexdigest(), want)

    server = Server(token_ok)

    def check(connection, request):
        if not server.token_ok(request.headers.get("Authorization")):
            return connection.respond(HTTPStatus.UNAUTHORIZED, "unauthorized\n")

    async with ws_serve(server.connection, host, int(port), process_request=check):
        print(f"listening on: {listen}", flush=True)
        await asyncio.Future()


def main(argv: list[str]) -> None:
    if "--version" in argv:
        print(f"codex-cli {VERSION}")
        return
    if "--remote" in argv:
        addr = arg(argv, "--remote")
        log({"pane_argv": argv})
        keys = [argv[i + 1].split("=", 1)[0] for i, a in enumerate(argv[:-1]) if a == "-c"]
        permission = ("approval_policy", "sandbox_mode", "default_permissions", "permissions.")
        if any(k.startswith(permission) for k in keys):  # as the real 0.169 TUI does when resuming a remote thread
            print("Error: Permission overrides are not supported when resuming a remote task.", flush=True)
            sys.exit(1)
        print(f"pane: {addr} {argv[argv.index('resume') + 1]}", flush=True)
        signal.pause()
        return
    log({"argv": argv})
    if flag("FAKE_CODEX_EXIT_AT_START"):
        print("fatal: bad config", file=sys.stderr, flush=True)
        sys.exit(1)
    if argv[:1] == ["app-server"]:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        asyncio.run(serve(argv))


if __name__ == "__main__":
    main(sys.argv[1:])
