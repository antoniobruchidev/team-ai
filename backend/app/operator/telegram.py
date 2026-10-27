"""The harness bot: a dedicated Telegram bot that pages the owner. Transport only;
escalations and routing sit on top of `send`, `on_message` and `on_callback`."""

import asyncio
import hmac
import logging
import secrets
from collections.abc import Awaitable, Callable

import httpx

from app.config import Settings
from app.store.runs import RunStore
from app.tokens import _write_secret

log = logging.getLogger(__name__)
# httpx logs every request URL at INFO, and the bot token is part of the URL.
logging.getLogger("httpx").setLevel(logging.WARNING)

MAX_WRONG_PAIRS = 10
PAIRED_REPLY = "Paired with Harness. Messages here reach your workflows' operators."


def _toast(data: object) -> str:
    """What the bot answers a button tap with: the decision for Approve/Reject, else Acknowledged."""
    if isinstance(data, str):
        prefix, _, rest = data.partition(":")
        if prefix in ("wr", "prop"):
            return {"a": "Approved", "r": "Rejected"}.get(rest.partition(":")[0], "Acknowledged")
    return "Acknowledged"


class TelegramError(Exception):
    pass


class NotPaired(Exception):
    pass


class TelegramApi:
    def __init__(self, token: str, *, base: str, transport: httpx.AsyncBaseTransport | None = None):
        self._url = f"{base.rstrip('/')}/bot{token}/"
        self._client = httpx.AsyncClient(transport=transport, timeout=15.0)

    async def _call(self, method: str, payload: dict, timeout_s: float = 15.0) -> object:
        try:
            r = await self._client.post(self._url + method, json=payload, timeout=timeout_s)
        except RuntimeError:  # the client was closed under us (stop/forget racing a send)
            raise TelegramError("telegram client closed") from None
        except httpx.HTTPError as e:
            # Never format the exception itself: some carry the request URL, which holds the token.
            raise TelegramError(f"telegram unreachable ({type(e).__name__})") from None
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code != 200 or not isinstance(body, dict) or not body.get("ok"):
            desc = body.get("description") if isinstance(body, dict) else None
            raise TelegramError(str(desc or f"HTTP {r.status_code}"))
        return body.get("result")

    async def get_me(self) -> dict:
        return await self._call("getMe", {})  # type: ignore[return-value]

    async def get_updates(self, offset: int | None, timeout_s: int) -> list[dict]:
        payload: dict = {"timeout": timeout_s, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            payload["offset"] = offset
        result = await self._call("getUpdates", payload, timeout_s + 10)
        if not isinstance(result, list):
            raise TelegramError("malformed getUpdates result")
        return result

    async def send_message(self, chat_id: int, text: str, *, reply_markup: dict | None = None) -> int:
        payload: dict = {"chat_id": chat_id, "text": text}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        result = await self._call("sendMessage", payload)
        return result["message_id"]  # type: ignore[index]

    async def answer_callback(self, callback_id: str, text: str) -> None:
        await self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})

    async def aclose(self) -> None:
        await self._client.aclose()


class TelegramService:
    def __init__(
        self, settings: Settings, run_store: RunStore, *,
        api_factory: Callable[..., TelegramApi] = TelegramApi, backoff_s: float = 5.0,
        autostart: bool = True,
    ):
        self._settings = settings
        self._store = run_store
        self._api_factory = api_factory
        self._backoff_s = backoff_s
        self._autostart = autostart
        self._api: TelegramApi | None = None
        self._task: asyncio.Task | None = None
        self._hooks: set[asyncio.Task] = set()  # on_paired runs beside the poller, not in it
        self._error: str | None = None
        self._wrong_pairs = 0
        # status() is synchronous, so the keys it shows are mirrored in memory.
        self._state: dict[str, str | None] = dict.fromkeys(("chat_id", "chat_label", "bot", "pairing_code"))
        self.on_message: Callable[[dict], Awaitable[object]] | None = None
        self.on_callback: Callable[[str], Awaitable[object]] | None = None
        self.on_paired: Callable[[], Awaitable[object]] | None = None

    @property
    def _token_file(self):
        return self._settings.tokens_dir / "telegram_bot_token"

    def _make_api(self, token: str) -> TelegramApi:
        return self._api_factory(token, base=self._settings.telegram_api_base)

    def _current_api(self) -> TelegramApi:
        if self._api is None:
            if not self._token_file.is_file():
                raise TelegramError("no bot token configured")
            self._api = self._make_api(self._token_file.read_text().strip())
        return self._api

    def status(self) -> dict:
        s = self._state
        return {
            "configured": self._token_file.is_file(),
            "paired": s.get("chat_id") is not None,
            "bot": s.get("bot"),
            "chat": s.get("chat_label"),
            "pairing_code": s.get("pairing_code"),
            "error": self._error,
        }

    async def _load_state(self) -> None:
        self._state = {k: await self._store.tg_state_get(k) for k in ("chat_id", "chat_label", "bot", "pairing_code")}

    async def _set(self, key: str, value: str | None) -> None:
        await self._store.tg_state_set(key, value)
        if key in self._state:
            self._state[key] = value

    async def start(self) -> None:
        """At boot: poll only if a token is already stored."""
        await self._load_state()
        if self._token_file.is_file() and self._autostart:
            self._task = asyncio.create_task(self.run_poller())

    async def settle(self) -> None:
        """Wait for the hooks already started (the first pages after a pairing)."""
        if self._hooks:
            await asyncio.gather(*self._hooks, return_exceptions=True)

    async def _paired(self) -> None:
        try:
            await self.on_paired()  # type: ignore[misc]
        except Exception:  # noqa: BLE001 - pairing stands even if the first page fails
            log.exception("telegram on_paired hook failed")

    async def stop(self) -> None:
        for hook in self._hooks:
            hook.cancel()
        await self.settle()
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self._api is not None:
            await self._api.aclose()
            self._api = None

    async def configure(self, bot_token: str) -> dict:
        probe = self._make_api(bot_token)
        try:
            me = await probe.get_me()
        except TelegramError as e:
            raise ValueError(str(e)) from None
        finally:
            await probe.aclose()
        await self.stop()
        await self._load_state()
        bot = me.get("username") or str(me.get("id"))
        if self._state["bot"] != bot:
            await self._store.tg_state_set("offset", None)  # update ids are per bot
        _write_secret(self._token_file, bot_token)
        await self._set("chat_id", None)
        await self._set("chat_label", None)
        await self._set("bot", bot)
        await self._set("pairing_code", f"{secrets.randbelow(10**6):06d}")
        self._error = None
        self._wrong_pairs = 0
        if self._autostart:
            self._task = asyncio.create_task(self.run_poller())
        return self.status()

    async def forget(self) -> None:
        await self.stop()
        self._token_file.unlink(missing_ok=True)
        for key in ("chat_id", "chat_label", "bot", "pairing_code", "last_selected"):
            await self._store.tg_state_set(key, None)
        await self._load_state()
        self._error = None

    async def send(
        self, text: str, *, slug: str | None = None, escalation_id: int | None = None,
        run_id: str | None = None, buttons: list[tuple[str, str]] | None = None,
    ) -> int:
        chat = await self._store.tg_state_get("chat_id")
        if chat is None:
            raise NotPaired("the harness bot is not paired with a chat")
        markup = None
        if buttons:
            markup = {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in buttons]]}
        try:
            tg_id = await self._current_api().send_message(int(chat), text, reply_markup=markup)
        except TelegramError as e:
            self._error = str(e)
            raise
        self._error = None
        return await self._store.tg_add(
            "out", text, tg_message_id=tg_id, chat_id=int(chat), slug=slug, escalation_id=escalation_id,
            run_id=run_id,
        )

    async def poll_once(self) -> int:
        """One getUpdates round; returns how many updates it handled, 0 on error."""
        try:
            api = self._current_api()
            offset = await self._store.tg_state_get("offset")
            updates = await api.get_updates(int(offset) if offset is not None else None, 25)
            self._error = None
        except (TelegramError, httpx.HTTPError) as e:
            self._error = str(e)
            return 0
        for update in updates:
            uid = update.get("update_id") if isinstance(update, dict) else None
            if not isinstance(uid, int):
                continue
            try:
                await self._handle(update)
            except Exception as e:
                log.error("telegram update %s failed (%s)", uid, type(e).__name__)
            await self._store.tg_state_set("offset", str(uid + 1))
        return len(updates)

    async def run_poller(self) -> None:
        while True:
            try:
                handled = await self.poll_once()
            except Exception as e:  # never let the loop die; cancellation is not an Exception
                self._error = f"unexpected poll failure ({type(e).__name__})"
                log.error("telegram poll failed (%s)", type(e).__name__)
                handled = 0
            if handled == 0 and self._error is not None:
                await asyncio.sleep(self._backoff_s)

    async def _handle(self, update: dict) -> None:
        chat = await self._store.tg_state_get("chat_id")
        api = self._current_api()
        if (msg := update.get("message")) is not None:
            text = msg.get("text")
            msg_chat = (msg.get("chat") or {}).get("id")
            if not isinstance(text, str) or msg_chat is None:
                return
            if chat is None:
                code = await self._store.tg_state_get("pairing_code")
                if code is None or (msg.get("chat") or {}).get("type") != "private":
                    return
                if not hmac.compare_digest(text.encode(), f"/pair {code}".encode()):
                    if text.startswith("/pair "):
                        self._wrong_pairs += 1
                        if self._wrong_pairs >= MAX_WRONG_PAIRS:  # guessing: close the window
                            await self._set("pairing_code", None)
                    return
                sender = msg.get("from") or {}
                label = sender.get("username") or sender.get("first_name") or str(msg_chat)
                await self._set("chat_id", str(msg_chat))
                await self._set("chat_label", label)
                await self._set("pairing_code", None)
                await api.send_message(msg_chat, PAIRED_REPLY)
                if self.on_paired is not None:  # paging may be slow: keep polling meanwhile
                    hook = asyncio.create_task(self._paired())
                    self._hooks.add(hook)
                    hook.add_done_callback(self._hooks.discard)
                return
            if msg_chat != int(chat):
                return
            row_id = await self._store.tg_add(
                "in", text, tg_message_id=msg.get("message_id"), chat_id=msg_chat,
                reply_to_tg=(msg.get("reply_to_message") or {}).get("message_id"),
            )
            if self.on_message is not None:
                await self.on_message(await self._store.tg_get(row_id))  # type: ignore[arg-type]
        elif (cb := update.get("callback_query")) is not None:
            cb_chat = ((cb.get("message") or {}).get("chat") or {}).get("id")
            if chat is None or cb_chat != int(chat):
                return
            data = cb.get("data")
            if self.on_callback is not None and isinstance(data, str):
                await self.on_callback(data)
            try:  # best effort: Telegram refuses answers to queries older than ~15 s
                await api.answer_callback(cb["id"], _toast(data))
            except TelegramError as e:
                log.warning("telegram callback answer failed (%s)", e)
