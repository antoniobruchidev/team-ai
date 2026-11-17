"""A JSON-RPC client for the Codex app-server, over its WebSocket.

Never logs a token or a result (account/read carries an email)."""

import asyncio
import json
import logging
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

log = logging.getLogger(__name__)


def error_kind(err: dict | None) -> str | None:
    """"limit" for a usage-limit TurnError or JSON-RPC error, "stale_turn" for a steer or
    interrupt of a turn that is gone; None otherwise."""
    if not isinstance(err, dict):
        return None
    data = err.get("data")
    info = err.get("codexErrorInfo") or (data.get("codexErrorInfo") if isinstance(data, dict) else None)
    if info == "usageLimitExceeded":
        return "limit"
    if err.get("code") == -32600 and "no active turn" in str(err.get("message", "")):
        return "stale_turn"
    return None


class CodexError(Exception):
    def __init__(self, message: str, code: int | None = None, kind: str | None = None):
        super().__init__(message)
        self.message, self.code, self.kind = message, code, kind


def _version(user_agent: str) -> str:
    # "<name>/<version> (<details>)": the initialize result has no version field.
    return user_agent.partition("/")[2].partition(" ")[0]


class CodexClient:
    def __init__(self, ws: ClientConnection):
        self._ws = ws
        self._next_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._events: asyncio.Queue[dict] = asyncio.Queue()
        self._reader: asyncio.Task | None = None
        self._refusals: set[asyncio.Task] = set()  # held until done: the loop keeps only weak refs
        self.closed = asyncio.Event()
        self.version = ""

    @classmethod
    async def connect(cls, url: str, token: str, timeout: float) -> "CodexClient":
        ws = await connect(url, additional_headers={"Authorization": f"Bearer {token}"},
                           open_timeout=timeout, max_size=None)
        client = cls(ws)
        client._reader = asyncio.create_task(client._read())
        try:
            init = await asyncio.wait_for(
                client.call("initialize", {"clientInfo": {"name": "harness", "version": "1"}}), timeout)
            client.version = _version(str(init.get("userAgent", "")))
            await ws.send(json.dumps({"jsonrpc": "2.0", "method": "initialized"}))
        except BaseException:
            await client.aclose()
            raise
        return client

    def events(self) -> "asyncio.Queue[dict]":
        return self._events

    async def call(self, method: str, params: dict) -> dict:
        if self.closed.is_set():
            raise CodexError("the Codex connection is closed")
        self._next_id += 1
        rid = self._next_id
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        try:
            await self._ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}))
            return await fut
        except CodexError:
            raise
        except Exception as e:
            raise CodexError(f"the Codex connection failed: {type(e).__name__}") from e
        finally:
            self._pending.pop(rid, None)

    async def _read(self) -> None:
        try:
            async for raw in self._ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    log.warning("codex frame that is not JSON skipped")
                    continue
                if not isinstance(msg, dict):
                    log.warning("codex frame that is not an object skipped")
                    continue
                self._dispatch(msg)
        except ConnectionClosed as e:
            log.info("codex connection ended: %s", type(e).__name__)
        except Exception as e:
            log.warning("codex connection failed: %s", type(e).__name__)
        finally:
            self.closed.set()
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(CodexError("the Codex connection closed"))

    def _dispatch(self, msg: dict[str, Any]) -> None:
        if "method" in msg and "id" in msg:
            # A server request (an approval, say): nothing here can answer it.
            log.warning("codex server request %s refused", msg["method"])
            task = asyncio.get_running_loop().create_task(self._refuse(msg["id"]))
            self._refusals.add(task)
            task.add_done_callback(self._refusals.discard)
        elif "method" in msg:
            self._events.put_nowait({"method": msg["method"], "params": msg.get("params") or {}})
        else:
            fut = self._pending.get(msg.get("id"))
            if fut is None or fut.done():
                return
            err = msg.get("error")
            if err is None:
                fut.set_result(msg.get("result") or {})
            elif not isinstance(err, dict):
                log.warning("codex reply with a malformed error")
                fut.set_exception(CodexError("the Codex server sent a malformed error"))
            else:
                fut.set_exception(CodexError(str(err.get("message", "")), err.get("code"), error_kind(err)))

    async def _refuse(self, rid) -> None:
        try:
            await self._ws.send(json.dumps({"jsonrpc": "2.0", "id": rid, "error": {
                "code": -32601, "message": "the harness answers no server requests"}}))
        except Exception:
            pass

    async def aclose(self) -> None:
        try:
            await self._ws.close()
        except Exception:
            pass
        if self._reader is not None:
            self._reader.cancel()
            await asyncio.gather(self._reader, return_exceptions=True)
        self.closed.set()
