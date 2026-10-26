import asyncio
import json

import httpx


class FakeTelegram:
    """The Bot API behind httpx.MockTransport: records calls, serves queued updates."""

    def __init__(self, token: str = "123:abc"):
        self.token = token
        self.updates: list[dict] = []
        self.sent: list[tuple[int, str]] = []
        self.sent_markup: list[dict | None] = []
        self.answered: list[tuple[str, str]] = []
        self.offsets: list[int | None] = []
        self.fail_next: list[tuple[int, dict]] = []  # (status, body) served before normal replies
        self.me: dict | None = {"id": 1, "username": "harness_bot"}  # None: getMe is rejected
        self.fail_answer = False
        self._next_id = 1
        self._next_msg = 100

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def factory(self):
        from app.operator.telegram import TelegramApi

        return lambda token, *, base: TelegramApi(token, base=base, transport=self.transport())

    def _push(self, **update) -> int:
        update["update_id"] = self._next_id
        self._next_id += 1
        self.updates.append(update)
        return update["update_id"]

    def push_message(self, chat_id: int, text: str, username: str | None = "owner", reply_to: int | None = None,
                     chat_type: str = "private") -> int:
        self._next_msg += 1
        msg = {
            "message_id": self._next_msg, "chat": {"id": chat_id, "type": chat_type}, "text": text,
            "from": {"id": chat_id, "first_name": "Owner", **({"username": username} if username else {})},
        }
        if reply_to is not None:
            msg["reply_to_message"] = {"message_id": reply_to}
        return self._push(message=msg)

    def push_callback(self, chat_id: int, data: str, callback_id: str = "cb1") -> int:
        return self._push(callback_query={"id": callback_id, "data": data, "message": {"chat": {"id": chat_id}}})

    async def drain(self, svc) -> None:
        while await svc.poll_once():
            pass

    async def _handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path.startswith(f"/bot{self.token}/"), request.url.path
        method = request.url.path.rsplit("/", 1)[1]
        body = json.loads(request.content or b"{}")
        if self.fail_next:
            status, payload = self.fail_next.pop(0)
            return httpx.Response(status, json=payload)
        if method == "getMe":
            if self.me is None:
                return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})
            return httpx.Response(200, json={"ok": True, "result": self.me})
        if method == "getUpdates":
            offset = body.get("offset")
            self.offsets.append(offset)
            due = [u for u in self.updates if offset is None or u.get("update_id", offset) >= offset]
            self.updates[:] = [u for u in self.updates if "update_id" in u]  # id-less ones are served once
            if not due:
                await asyncio.sleep(0.005)  # a long poll that found nothing
            return httpx.Response(200, json={"ok": True, "result": due})
        if method == "sendMessage":
            self.sent.append((body["chat_id"], body["text"]))
            self.sent_markup.append(body.get("reply_markup"))
            self._next_msg += 1
            return httpx.Response(200, json={"ok": True, "result": {"message_id": self._next_msg}})
        if method == "answerCallbackQuery":
            if self.fail_answer:
                return httpx.Response(400, json={"ok": False, "description": "query is too old"})
            self.answered.append((body["callback_query_id"], body["text"]))
            return httpx.Response(200, json={"ok": True, "result": True})
        return httpx.Response(404, json={"ok": False, "description": "no such method"})
