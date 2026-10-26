# Harness Canvas Stage 2b (Away Mode) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** While the owner is away a workflow stays safe and reachable: Guards stop runs on owner-set rules in either mode, the backend pages the owner over a dedicated Telegram bot until they acknowledge, the owner's Telegram replies reach the operator and can be relayed verbatim into a waiting Human input, the owner opens the whole canvas from the phone with a remote token, and the operator runs as its own OS user so it cannot read the owner's token.

**Architecture:** The engine gains a stop reason, per-run node state and a `guard_tripped` hook; the Guard node uses them. A `TelegramService` owns the harness bot (pairing, long polling, a message store), an `EscalationService` owns re-send timers persisted in SQLite, and a `Router` turns each inbound owner message into an informational operator wake that `relay` can cite by id. The identity layer resolves a second long-lived remote token as the owner and accepts operator tokens only from this machine. The launcher can cross into a `harness-operator` OS user through one sudo rule; because that user's Claude Code files are unreadable to the backend, the operator's own MCP server reports its session state over the existing channel.

**Tech Stack:** Python 3.13, FastAPI, asyncio, aiosqlite, httpx 0.28 (Telegram Bot API, no framework), sudo and a system user. Frontend: React 19, zustand 5, vitest; no new dependencies.

**Spec:** `docs/superpowers/specs/2026-10-26-harness-canvas-stage2-operator-design.md`. §17 item 2 is this plan's scope; §7.1, §7.5–7.7, §8, §9 layer 4, §11, §12 and §14 define the contracts. Stage 2a (`docs/superpowers/plans/2026-10-26-harness-canvas-stage2a-operator-core.md`) is merged; its names (`TokenStore`, `Principal`, `WakeService`, `OperatorService`, `PtyProcess`, `SpawnSpec`, `RunManager`, `Scheduler`, `useOperator`) are used unchanged.

## Global Constraints

- Cloud sessions cannot create OS users, use the owner's Telegram bot, or reach a phone: they skip eyeball filing (listing the claims in the commit body), the manual step of Task 7, and Task 11, which a local session completes. Every other task is fully testable in the cloud.
- Tests run **only** through `scripts/test.sh` (backend) and `scripts/test-web.sh` (frontend): **3 GB**, **4** workers. Never run `pytest` or `vitest` bare.
- Python `backend/.venv` on pyenv 3.13.13; Node via `source ~/.nvm/nvm.sh`; Claude Code CLI 2.1.310.
- Ports: backend **7440**, Vite **7441**. The phone reaches the backend through `tailscale serve` proxying to `localhost:7440`, with the UI built into `frontend/dist`.
- Secrets live in `tokens_dir` (default `~/.config/harness`), mode 600: `owner_token`, `remote_token`, `telegram_bot_token`. The cookie `harness_owner` may hold the owner or the remote token. No route ever returns the bot token.
- The remote token resolves to `Principal(kind="owner", via="remote")`. An operator token is accepted only when the client host is in `Settings.operator_hosts` (default `["127.0.0.1", "::1"]`) **and** the request carries none of `X-Forwarded-For`, `Forwarded`, `Tailscale-User-Login`; otherwise the request is nobody (`401`, WebSocket close `4401`).
- Mode values and the 2a `monitor_mode` 403 body are unchanged. In `monitor` the operator may still call `notify` and `relay`; acknowledging is owner-only.
- Telegram: Bot API base `https://api.telegram.org/bot<token>/` (`Settings.telegram_api_base`), httpx only, long poll `timeout=25` s, back-off **5 s** after an error. Only the paired chat is heard.
- Escalation timer: send at open, then gaps of **300 s** doubling to a **1800 s** cap (300, 600, 1200, 1800, 1800, ...). Per workflow: operator node config `escalation_interval_s`, `escalation_cap_s`. Times are wall clock (`time.time`) so they survive restarts.
- A Guard stop reason is `guard:<message>`, carried as `reason` in the `run_finished` payload.
- New event types, exactly: `guard_tripped`, `notified`, `acknowledged`. `node_input_received` payload gains `by` (`"owner"` | `"operator"` | `"telegram"`) and, for `telegram`, `message_id`.
- Informational wake ports: `run_end` (2a), `guard`, `telegram`, `waiting_input`. They close on delivery and are never closed by the end of their run.
- OS user `harness-operator`, home `/var/lib/harness-operator`; operator files directory `/var/lib/harness/operator` (owner:harness-operator, mode 2750, files 0640). With `Settings.operator_os_user` unset, everything behaves exactly as in 2a.
- Commit after every task with the message the task gives. UI is verified with eyeball tasks filed after the commit, one claim per task; never claim a UI works.

## Review Focus

1. A backend restart with an escalation open resumes re-sends from the stored `next_send` (at once if overdue) and keeps its back-off; it never goes silent and never restarts at 300 s. → Task 4.
2. A Guard rule naming an input that has not arrived, or comparing `None` or a string with a number, neither trips nor fails the run. → Task 2.
3. A Telegram update from any chat but the paired one, or before pairing (except a correct `/pair <code>`), is ignored: not stored, not routed, never acknowledges, gets no reply. → Task 3.
4. `relay` naming an outbound message, another workflow's message, or an unknown id returns `404`, and the Human input keeps waiting. → Task 5.
5. Telegram unreachable or the bot token revoked: sends fail without raising out of the timer or poll loops, the escalation stays open and retries on schedule, and `GET /api/telegram` reports the error. → Tasks 3 and 4.

---

### Task 1: Remote token, phone access, operator tokens only from this machine

**Files:**
- Modify: `backend/app/tokens.py`, `backend/app/api/identity.py`, `backend/app/api/login.py`, `backend/app/config.py`, `backend/tests/conftest.py`, `backend/tests/api/test_operator_api.py` (its `settings` fixture), `scripts/login.sh`, `README.md`
- Test: `backend/tests/api/test_identity.py`

**Interfaces:**
- Produces: `Principal.via: Literal["local", "remote"] = "local"`. `TokenStore.remote_token() -> str` (created on first call at `<tokens_dir>/remote_token`), `TokenStore.rotate_remote() -> str`; `resolve()` maps the remote token to `Principal(kind="owner", via="remote")`. `Settings.operator_hosts: list[str]`. `identity.from_this_machine(conn: Request | WebSocket) -> bool`. `origin_allowed` also passes when `Origin` equals `f"{scheme}://{Host header}"`.
- CLI: `python -m app.tokens url [--port N] [--remote] [--base URL]` (`--base` replaces `http://localhost:<port>`), `python -m app.tokens rotate-remote`. `scripts/login.sh` keeps `[port]` and passes any other arguments through.

- [x] **Step 1: Failing tests** in `test_identity.py`:

```python
def test_remote_token_is_the_owner_via_remote(client):
    remote = client.app.state.tokens.remote_token()
    assert client.get("/api/workflows", headers={"Authorization": f"Bearer {remote}"}).status_code == 200
    assert client.app.state.tokens.resolve(remote) == Principal(kind="owner", via="remote")

def test_operator_token_refused_from_another_host(settings):
    with TestClient(create_app(settings), client=("100.64.0.7", 41000)) as c:
        op = c.app.state.tokens.issue_operator("flow")
        assert c.get("/api/workflows/flow/operator", headers={"Authorization": f"Bearer {op}"}).status_code == 401
        owner = c.app.state.tokens.owner_token()
        assert c.get("/api/workflows", headers={"Authorization": f"Bearer {owner}"}).status_code == 200

@pytest.mark.parametrize("header", ["X-Forwarded-For", "Forwarded", "Tailscale-User-Login"])
def test_operator_token_refused_when_forwarded(client, operator, header):
    assert operator.get("/api/workflows/flow/operator", headers={header: "x"}).status_code == 401

def test_login_accepts_the_remote_token(client): ...      # /login?token=<remote> → 303, cookie harness_owner == remote
def test_rotate_remote_invalidates_the_old_one(client): ...  # new != old; resolve(old) is None
def test_same_origin_cookie_write_is_allowed(client): ...    # cookie-only POST with Origin "http://testserver" is not 403; Origin "http://evil.example" is 403
def test_operator_channel_ws_refused_from_another_host(settings): ...  # close 4401
def test_cli_prints_the_remote_url(settings, capsys): ...  # main(["url", "--remote", "--base", "https://b.ts.net"], settings) prints "https://b.ts.net/login?token=<remote>"
```

- [x] **Step 2: Run** `scripts/test.sh tests/api/test_identity.py -q` → the new tests fail.
- [x] **Step 3: Implement.** In `conftest.py::settings` and `test_operator_api.py::settings` add `operator_hosts=["127.0.0.1", "::1", "testclient"]` (Starlette's `TestClient` reports the client host `testclient`). Apply `from_this_machine` inside `_resolve` only to operator principals. README gains a "Phone access" section: `npm run build`, `tailscale serve --bg 7440`, `scripts/login.sh --remote --base https://<machine>.<tailnet>.ts.net`, open the printed URL on the phone, `python -m app.tokens rotate-remote` if the phone is lost.
- [x] **Step 4: Run** `scripts/test.sh -q` → all pass.
- [x] **Step 5: Commit**: `git commit -m "feat(identity): remote token for the phone; operator tokens only from this machine"`

### Task 2: Guard node: stop the run, record the trip, wake the operator

**Files:**
- Create: `backend/app/nodes/builtin/guard.py`, `backend/tests/nodes/test_guard.py`
- Modify: `backend/app/engine/events.py`, `backend/app/engine/scheduler.py`, `backend/app/engine/runner.py`, `backend/app/nodes/base.py` (`RunContext`), `backend/app/nodes/builtin/__init__.py`, `backend/app/operator/wake.py`, `backend/app/store/runs.py`, `backend/app/main.py`, `backend/tests/engine/test_scheduler_control.py`, `backend/tests/operator/test_wake.py`, `backend/tests/api/test_runs_api.py`

**Interfaces:**
- `EventType` += `"guard_tripped" | "notified" | "acknowledged"`.
- `Scheduler.stop(reason: str | None = None)`: the first reason wins; `run_finished` payload is `{"status": "stopped", "reason": reason}` when one was given. `RunManager.stop(run_id, reason: str | None = None)`.
- `NodeContext` (and the `RunContext` protocol): `def stop_run(self, reason: str) -> None` (idempotent), `def run_state(self) -> dict` (one dict per node per run, gone when the run ends), `async def event(self, type_: EventType, payload: dict) -> None` (returns after the event is stored and its hook has run).
- `RunManager.on_guard_tripped: Hook | None`, called from `_emit` like the 2a hooks. `RunManager.record_event(run_id: str, type_: EventType, payload: dict) -> None`: emits through the live run when there is one, otherwise appends to the store (Tasks 4 and 5 use it).
- `wake.py`: `GUARD = "guard"`, `TELEGRAM = "telegram"`, `WAITING_INPUT = "waiting_input"`, `INFO_PORTS = frozenset({RUN_END, GUARD, TELEGRAM, WAITING_INPUT})`. `mark_delivered` closes any `INFO_PORTS` wake. `close_run(run_id, "run_finished")` leaves `INFO_PORTS` wakes open, through `RunStore.wakes_close(run_id, by, iteration=None, keep_ports: tuple[str, ...] = ())`. `WakeService.on_guard_tripped(live, event)` enqueues a `GUARD` wake whose value is the event payload. Guard wake text: `"Guard tripped: workflow {slug}, run {run_id}: {message}. Mode: {mode}. The run is stopped and the owner is being paged. {more} more queued.\nValue: {value_json}\nInformational: there is nothing to emit or mark done for it."`
- `main.py`: `manager.on_guard_tripped` calls `wake.on_guard_tripped` (Task 4 adds the escalation to the same hook).
- Guard node: family `control`, name `guard`, title `Guard`, colour `#e5534b`. `GuardRule(expression: str, message: str, window_s: float | None = None, count: int | None = None)` validates that `expression` compiles in `eval` mode, that `window_s` and `count` are both set or both unset, `count >= 1`, `window_s > 0`. `GuardConfig(inputs: list[str] = ["value"], rules: list[GuardRule] = [])`. Ports: every input optional, type `any`; no outputs. Module attribute `clock = time.monotonic` (tests patch it).
- Guard `run()`, in order: if `run_state()["tripped"]`, return `{}`. For each rule by index, evaluate `eval_expr(rule.expression, {**inputs, "goal": ctx.goal})`; a `NodeError` counts as false and logs `rule {n} not evaluated: {error}` at level `warning`, once per rule per run. A rule without a window trips when true. A windowed rule keeps `run_state()["hits"][index]` timestamps: drop those older than `clock() - window_s`, append `clock()` when true, trip when the list holds `count` entries. On the first trip: set `tripped`, `await ctx.event("guard_tripped", {"rule": index, "message", "expression", "values", "count", "window_s"})` with string values longer than 500 characters cut to 500 plus `…`, then `ctx.stop_run(f"guard:{rule.message}")`. Return `{}`.

- [x] **Step 1: Failing tests.** `test_guard.py` with a fake context (`run_state` dict, recorded `events`, `stopped` reason, `logs`):

```python
async def test_rule_without_window_trips_and_stops(ctx):
    cfg = GuardConfig(inputs=["pnl"], rules=[GuardRule(expression="pnl <= -200", message="stop-loss")])
    assert await Guard().run(ctx, {"pnl": -250}, cfg) == {}
    [(kind, payload)] = ctx.events
    assert kind == "guard_tripped" and payload["rule"] == 0 and payload["message"] == "stop-loss"
    assert ctx.stopped == "guard:stop-loss"

async def test_three_hits_within_the_window_trip(ctx, monkeypatch):
    cfg = GuardConfig(inputs=["trade_result"], rules=[GuardRule(
        expression="trade_result < 0", message="3 losses in an hour", count=3, window_s=3600)])
    for t in (0, 100, 200):
        monkeypatch.setattr(guard, "clock", lambda t=t: t)
        await Guard().run(ctx, {"trade_result": -5}, cfg)
    assert [e[0] for e in ctx.events] == ["guard_tripped"]

async def test_hits_outside_the_window_are_forgotten(ctx, monkeypatch): ...  # t = 0, 4000, 4100 → no trip
async def test_missing_input_neither_trips_nor_raises(ctx): ...  # rule on pnl, inputs {"trade_result": -1} → no event, one warning log
async def test_none_compared_with_a_number_does_not_trip(ctx): ...  # pnl None
async def test_trips_once_per_run(ctx): ...  # a second run() after a trip records nothing
def test_bad_expression_is_a_config_error(): ...  # GuardConfig(rules=[{"expression": "pnl <=", "message": "x"}]) raises ValidationError
def test_window_needs_count(): ...
```

  In `test_scheduler_control.py`: `test_stop_reason_reaches_run_finished` (`s.stop("guard:x")` → payload `{"status": "stopped", "reason": "guard:x"}`). In `test_wake.py`: `test_info_wakes_survive_run_end_and_close_on_delivery`. In `test_runs_api.py`: `test_guard_stops_the_run_and_leaves_a_guard_wake` (Text `"trip"` → Guard rule `value == 'trip'` message `tripped`; status `stopped`; `run_finished` reason `guard:tripped`; one open wake with port `guard` after the run ended).
- [x] **Step 2: Run** them → fail.
- [x] **Step 3: Implement**; append `Guard` to `BUILTIN_NODES`.
- [x] **Step 4: Run** `scripts/test.sh -q` → all pass.
- [x] **Step 5: Commit**: `git commit -m "feat(nodes): guard node stops the run on owner-set rules and wakes the operator"`

### Task 3: The harness bot: pairing, polling, the message store

**Files:**
- Create: `backend/app/operator/telegram.py`, `backend/app/api/telegram.py`, `backend/tests/operator/test_telegram.py`, `backend/tests/api/test_telegram_api.py`
- Modify: `backend/app/store/runs.py`, `backend/app/config.py`, `backend/app/main.py`

**Interfaces:**
- `TelegramError(Exception)`, `NotPaired(Exception)`.
- `TelegramApi(token: str, *, base: str, transport: httpx.AsyncBaseTransport | None = None)`: `async get_me() -> dict`, `async get_updates(offset: int | None, timeout_s: int) -> list[dict]`, `async send_message(chat_id: int, text: str, *, reply_markup: dict | None = None) -> int` (Telegram's message id), `async answer_callback(callback_id: str, text: str) -> None`. Any HTTP failure or `"ok": false` raises `TelegramError(description)`.
- New tables:

```sql
CREATE TABLE IF NOT EXISTS telegram_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, direction TEXT NOT NULL, text TEXT NOT NULL,
    tg_message_id INTEGER, chat_id INTEGER, reply_to_tg INTEGER,
    workflow_slug TEXT, escalation_id INTEGER, run_id TEXT, created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS telegram_state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
```

  `RunStore`: `tg_add(direction, text, *, tg_message_id=None, chat_id=None, reply_to_tg=None, slug=None, escalation_id=None, run_id=None) -> int`, `tg_get(id) -> dict | None`, `tg_out_by_tg_id(tg_message_id) -> dict | None`, `tg_route(id, slug, escalation_id, run_id) -> None`, `tg_state_get(key) -> str | None`, `tg_state_set(key, value: str | None) -> None` (None deletes). State keys: `chat_id`, `chat_label`, `bot`, `pairing_code`, `offset`, `last_selected`.
- `TelegramService(settings, run_store, *, api_factory=TelegramApi, backoff_s=5.0)`:
  - `status() -> dict`: `{"configured", "paired", "bot", "chat", "pairing_code", "error"}`.
  - `async configure(bot_token: str) -> dict`: `get_me` (a `TelegramError` becomes `ValueError`), writes `<tokens_dir>/telegram_bot_token` mode 600, clears the pairing, stores a fresh six-digit `pairing_code` (`secrets.randbelow`), (re)starts the poller.
  - `async forget() -> None`: stops the poller, deletes the token file, clears every state key but `offset`.
  - `async send(text, *, slug=None, escalation_id=None, run_id=None, buttons: list[tuple[str, str]] | None = None) -> int`: raises `NotPaired`; sends to the paired chat with `buttons` as one inline-keyboard row of `{"text", "callback_data"}`; stores an `out` row; returns its harness id.
  - `on_message: Callable[[dict], Awaitable[None]] | None` receives each stored `in` row (Task 5). `on_callback: Callable[[str], Awaitable[None]] | None` receives callback data (Task 4).
  - `async run_poller()`: `get_updates(offset, 25)`; for each update handle it, then store `offset = update_id + 1`; on `TelegramError` or `httpx.HTTPError` set `error`, sleep `backoff_s`, continue; clear `error` after a successful poll. Handling: unpaired, a message whose text is exactly `/pair <pairing_code>` pairs that chat (store `chat_id`, `chat_label` from username or first name, delete `pairing_code`, reply `Paired with Harness. Messages here reach your workflows' operators.`). Paired, a text message from the paired chat is stored as an `in` row with `reply_to_tg` and handed to `on_message`; a callback query from it is answered `Acknowledged` and its data handed to `on_callback`. Everything else is ignored without a reply.
- Routes, all `require_owner`: `GET /api/telegram` → status; `PUT /api/telegram {"bot_token": str}` → status, or `400 {"detail": {"error": "telegram_rejected", "message": str}}`; `DELETE /api/telegram` → `204`.
- `main.py`: `app.state.telegram`; when a token file exists at boot, start the poller task; cancel it at shutdown.

- [x] **Step 1: Failing tests.** `test_telegram.py` drives a `FakeTelegram` behind `httpx.MockTransport` that records calls and serves queued updates:

```python
async def test_pairing_with_the_right_code(svc, fake):
    await svc.configure("123:abc")
    code = svc.status()["pairing_code"]
    fake.push_message(chat_id=42, text=f"/pair {code}", username="owner")
    await fake.drain(svc)
    assert svc.status()["paired"] and svc.status()["chat"] == "owner"
    assert fake.sent[-1] == (42, "Paired with Harness. Messages here reach your workflows' operators.")

async def test_strangers_and_wrong_codes_are_ignored(svc, fake): ...  # "/pair 000000" unpaired, no send; once paired, chat 99's message stores no row, no on_message, no send
async def test_configure_rejects_a_bad_token(svc, fake): ...   # ok false → ValueError, no token file
async def test_token_file_is_mode_600(svc, settings): ...
async def test_paired_message_is_stored_and_handed_on(svc, fake): ...  # in row with reply_to_tg; on_message called once
async def test_offset_survives_a_restart(svc, fake, run_store): ...  # after update 7, a new service polls with offset 8
async def test_send_needs_pairing(svc): ...  # NotPaired
async def test_send_stores_an_out_row(svc, fake): ...  # slug, escalation_id, inline button row
async def test_poller_survives_api_errors(svc, fake): ...  # one 502 → status error set, then cleared; loop still running
async def test_callback_is_answered_and_handed_on(svc, fake): ...
```

  `test_telegram_api.py`: operator token gets `403` on all three routes; no response body contains the bot token.
- [x] **Step 2: Run** them → fail.
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** `scripts/test.sh -q` → all pass.
- [x] **Step 5: Commit**: `git commit -m "feat(telegram): harness bot pairing, polling and message store"`

### Task 4: Escalations, notify and acknowledge

**Files:**
- Create: `backend/app/operator/escalation.py`, `backend/tests/operator/test_escalation.py`
- Modify: `backend/app/store/runs.py`, `backend/app/api/operator.py`, `backend/app/operator/mcp_server.py`, `backend/app/nodes/builtin/operator.py`, `backend/app/main.py`, `backend/tests/api/test_operator_api.py`, `backend/tests/operator/test_mcp_server.py`

**Interfaces:**
- Consumes: `TelegramService.send`, `NotPaired`, `TelegramError` (Task 3); `RunManager.record_event`, `on_guard_tripped` (Task 2).
- Table `escalations(id INTEGER PRIMARY KEY AUTOINCREMENT, workflow_slug TEXT NOT NULL, run_id TEXT, text TEXT NOT NULL, created REAL NOT NULL, next_send REAL NOT NULL, interval_s REAL NOT NULL, cap_s REAL NOT NULL, sends INTEGER NOT NULL DEFAULT 0, acked_at REAL, acked_via TEXT, last_error TEXT)`. `RunStore`: `esc_add(slug, run_id, text, interval_s, cap_s, now) -> int`, `esc_get(id)`, `esc_open(slug: str | None = None) -> list[dict]` (newest first), `esc_due(now) -> list[dict]`, `esc_sent(id, *, next_send, interval_s, sends, error: str | None)`, `esc_ack(id, at, via) -> bool`.
- `OperatorConfig` += `escalation_interval_s: int = 300`, `escalation_cap_s: int = 1800`.
- `escalation_text(slug: str, text: str, run_id: str | None, n: int) -> str`, exact copy: `"[{slug}] {text}"`, then a line `"Run {run_id}."` when there is a run, then `"I will keep messaging until you reply or tap Acknowledge."` when `n == 1`, else `"Reminder {n}: I will keep messaging until you acknowledge."`.
- `EscalationService(run_store, telegram, workflow_store, record_event, *, clock=time.time, tick_s=5.0)`:
  - `async open(slug, text, run_id=None) -> int`: interval and cap from the saved workflow's operator node config (defaults when missing); inserts with `next_send = now`; sends at once; records `notified {"escalation_id", "text", "escalate": true}` on the run when there is one.
  - Sending: `telegram.send(escalation_text(...), slug=, escalation_id=, run_id=, buttons=[("Acknowledge", f"ack:{id}")])`. After every attempt, failed or not: `next_send = now + interval_s`, then `interval_s = min(interval_s * 2, cap_s)`, `sends += 1` only on success, `last_error` set or cleared.
  - `async tick()` sends every due open row. `async run_loop()` ticks every `tick_s`; an exception is logged and the loop continues.
  - `async ack(id, via) -> bool`, `async ack_workflow(slug, via) -> int`; each ack records `acknowledged {"escalation_id", "via"}` on its run.
  - `async on_guard_tripped(live, event)`: `open(live.slug, f"Guard tripped: {event.payload['message']}", live.run_id)`. `async on_callback(data)`: `ack:<id>` acks with via `telegram`; anything else is ignored.
- Routes: `POST /api/workflows/{slug}/notify {"text": str, "escalate": bool = false, "run_id": str | None}` behind `require_same_slug` (allowed in monitor) → `202 {"message_id": n}` or `202 {"escalation_id": n}`; `409 {"detail": {"error": "telegram_not_paired"}}` when unpaired (nothing is opened); `404` when `run_id` is not a run of `slug`. A plain notify with a run records `notified {"message_id", "text", "escalate": false}`. `POST /api/workflows/{slug}/escalations/ack` behind `require_owner` → `200 {"acked": n}` with via `remote` or `canvas` from `Principal.via`. `GET .../operator` += `open_escalations: int`.
- MCP tool `notify(text, escalate=False, run_id=None)`, not a write tool.
- `main.py`: `on_guard_tripped` runs the wake then the escalation; `telegram.on_callback = escalations.on_callback`; start `run_loop` with the app and cancel it at shutdown.

- [x] **Step 1: Failing tests.** `test_escalation.py` with a fake telegram and a settable clock:

```python
async def test_sends_at_once_then_backs_off(esc, tg, clock):
    await esc.open("flow", "losses piling up", "r1")
    for t, expected in [(299, 1), (300, 2), (899, 2), (900, 3), (2100, 4), (3900, 5), (5700, 6)]:
        clock.t = t
        await esc.tick()
        assert len(tg.sent) == expected, t

async def test_restart_resumes_the_stored_schedule(run_store, tg, clock, wf_store):
    first = EscalationService(run_store, tg, wf_store, noop_event, clock=clock)
    await first.open("flow", "x")          # send 1 at t=0, next at 300, gap then 600
    clock.t = 10_000                        # overdue when the backend comes back
    second = EscalationService(run_store, tg, wf_store, noop_event, clock=clock)
    await second.tick()
    assert len(tg.sent) == 2
    row = await run_store.esc_get(1)
    assert row["next_send"] == 10_600       # the back-off continued, it did not restart at 300

async def test_ack_stops_the_resends(esc, tg, clock): ...
async def test_a_failed_send_keeps_the_schedule_and_records_the_error(esc, tg, clock): ...  # TelegramError → last_error, next_send advanced, still open
async def test_interval_and_cap_come_from_the_operator_node(esc, tg, clock, wf_store): ...
async def test_callback_acks(esc): ...  # "ack:1" acks via telegram; "ack:x" ignored
async def test_guard_trip_opens_an_escalation(esc, tg): ...  # text starts "[flow] Guard tripped: stop-loss"
```

  `test_operator_api.py`: notify allowed for the operator in monitor; `409` unpaired; ack is owner-only (operator `403`); `open_escalations` in status; `notified` and `acknowledged` appear on the run. `test_mcp_server.py`: `notify` is listed in monitor and posts to `/notify`.
- [x] **Step 2: Run** them → fail.
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** `scripts/test.sh -q` → all pass.
- [x] **Step 5: Commit**: `git commit -m "feat(operator): backend-owned escalations over the harness bot; notify and acknowledge"`

### Task 5: The owner's replies: routing, Telegram wakes, relay, who answered

**Files:**
- Create: `backend/app/operator/routing.py`, `backend/tests/operator/test_routing.py`
- Modify: `backend/app/engine/scheduler.py`, `backend/app/engine/runner.py`, `backend/app/api/runs.py`, `backend/app/api/workflows.py`, `backend/app/operator/wake.py`, `backend/app/operator/mcp_server.py`, `backend/app/nodes/builtin/operator.py`, `backend/app/main.py`, `backend/tests/api/test_runs_api.py`, `backend/tests/api/test_operator_api.py`

**Interfaces:**
- Consumes: `TelegramService` and the message store (Task 3), `EscalationService.ack` and `esc_open` (Task 4), `TELEGRAM`, `WAITING_INPUT` (Task 2).
- `Router(run_store, telegram, escalations, wake, workflow_store)`, `async route(row: dict) -> str | None`, rules in order: (1) `reply_to_tg` names an `out` row → its slug and escalation; (2) else the newest open escalation; (3) else `telegram_state.last_selected` if that workflow exists; (4) else reply `No workflow to route this to: reply to one of my messages, or open a workflow on the phone first.` and return `None`. On a route: `tg_route` the row (run id from the escalation), ack an open escalation with via `telegram`, reply `Routed to {slug}.`, enqueue a `TELEGRAM` wake with value `{"message_id", "text", "escalation_id"}` and the escalation's run id, or `""` when there is none.
- `GET /api/workflows/{slug}` by a `via="remote"` principal sets `last_selected` to `slug`.
- `RunManager.provide_input(run_id, node_id, value, *, by: str = "owner", message_id: int | None = None)`; `node_input_received` payload `{"value", "by"}` plus `"message_id"` when given. `POST /runs/{id}/input` passes `by="operator"` for operator principals.
- `POST /api/runs/{run_id}/relay {"node_id": str, "message_id": int}` behind `require_same_slug_for_run` (allowed in monitor): `404 {"detail": "no such owner message for this workflow"}` unless the row is `in` and routed to the run's workflow; else `provide_input(..., text, by="telegram", message_id=...)` → `202 {}`; nothing waiting answers as `/input` does. MCP tool `relay(run_id, node_id, message_id)`, not a write tool.
- `OperatorConfig` += `wake_on_waiting_input: bool = True`. `RunManager.on_waiting_input` on `node_waiting_input`; `WakeService.on_waiting_input` enqueues `WAITING_INPUT` with `{"node_id", "prompt"}` when the run snapshot's operator config allows it.
- Wake texts, exact: telegram `"Owner message {message_id} via Telegram, workflow {slug}[, escalation {id}][, run {run_id}]. Mode: {mode}. {more} more queued.\nText: {text}\nTo answer a waiting Human input with it verbatim: relay(run_id, node_id, {message_id}). To reply: notify(text). Informational: there is nothing to emit or mark done for it."`; waiting input `"Human input waiting: workflow {slug}, run {run_id}, node {node_id}. Mode: {mode}. {more} more queued.\nPrompt: {prompt}\nDo not answer it on your own initiative. If the owner is away (monitor), page them with notify(text, escalate=true). Informational: there is nothing to emit or mark done for it."` Meta gains `message_id` or `node_id` as strings.

- [x] **Step 1: Failing tests.** `test_routing.py`:

```python
async def test_a_reply_routes_to_the_replied_messages_workflow_and_acks(router, store, tg, esc): ...
async def test_a_bare_message_goes_to_the_newest_open_escalation(router, store, esc): ...
async def test_without_escalations_it_goes_to_the_last_selected_workflow(router, store): ...
async def test_an_unroutable_message_gets_the_no_route_reply_and_no_wake(router, tg, wake): ...
async def test_a_routed_message_wakes_the_operator_with_its_id(router, tg, wake):
    slug = await router.route(row)
    assert slug == "flow" and tg.sent[-1].endswith("Routed to flow.")
    [w] = await wake.run_store.wakes_open("flow")
    assert w["port"] == "telegram" and json.loads(w["value_json"])["message_id"] == row["id"]
```

  `test_runs_api.py`:

```python
def test_relay_answers_with_the_owner_text_and_provenance(client, operator):
    human_workflow(client, "flow")
    client.put("/api/workflows/flow/operator/mode", json={"mode": "monitor"})
    run = start(client, "flow"); wait_status(client, run["id"], "waiting")
    mid = owner_message(client, "flow", "approved")   # stores an in row routed to flow
    assert operator.post(f"/api/runs/{run['id']}/relay", json={"node_id": "ask", "message_id": mid}).status_code == 202
    events = wait_status(client, run["id"], "completed")["events"]
    got = next(e for e in events if e["type"] == "node_input_received")
    assert got["payload"] == {"value": "approved", "by": "telegram", "message_id": mid}

def test_relay_refuses_out_unknown_and_foreign_messages(client, operator): ...  # each 404, input still waiting
def test_input_records_who_answered(client, operator): ...  # owner → "owner"; operator in edit → "operator"
def test_waiting_input_wakes_the_operator(client): ...  # waiting_input wake with node_id; closes on delivery; none when wake_on_waiting_input is false
def test_a_remote_read_records_the_last_selected_workflow(client): ...  # remote GET sets it; a local owner GET does not
```

- [x] **Step 2: Run** them → fail.
- [x] **Step 3: Implement**; `main.py` sets `telegram.on_message = router.route`.
- [x] **Step 4: Run** `scripts/test.sh -q` → all pass.
- [x] **Step 5: Commit**: `git commit -m "feat(operator): route the owner's Telegram replies, relay them into waiting inputs, record who answered"`

### Task 6: The operator reports its own session state

**Files:**
- Modify: `backend/app/operator/mcp_server.py`, `backend/app/api/operator.py`, `backend/app/operator/service.py`, `backend/app/store/runs.py`, `backend/tests/operator/test_mcp_server.py`, `backend/tests/api/test_operator_api.py`, `backend/tests/store/test_runs_operator.py`

**Interfaces:**
- `mcp_server.find_session_file(claude_dir: Path, start_pid: int, *, parent_of: Callable[[int], int | None] = proc_parent, depth: int = 6) -> Path | None`: the first `claude_dir/"sessions"/f"{pid}.json"` that exists among `start_pid` and its ancestors. `proc_parent(pid)` reads field 4 of `/proc/<pid>/stat`.
- `mcp_server.session_report(claude_dir: Path, start_pid: int) -> dict | None`: `{"type": "session", "pid", "session_id", "status", "resumable"}`, where `resumable` is whether `claude_dir.glob(f"projects/*/{session_id}.jsonl")` finds anything.
- `HarnessMcp` sends the report on its channel WebSocket when the connection opens and whenever the report changes, checking every `report_s = 2.0`; `claude_dir` is `Path(os.environ.get("HARNESS_CLAUDE_DIR", Path.home() / ".claude"))`, `start_pid` is `os.getppid()`.
- Channel frame `{"type": "session", ...}` → `OperatorService.report(slug, frame)`, which keeps the latest report for the live session and, when it has a `session_id`, records it and `resumable` on the session row.
- `OperatorService.status()` takes `state` and `session_id` from the report when there is one, else reads the session file as in 2a. `_resumable(session_id)`: the 2a transcript check **or** the session row's `resumable`.
- `RunStore._migrate()` runs after the schema script: it adds `operator_sessions.resumable INTEGER NOT NULL DEFAULT 0` and `operator_sessions.os_user TEXT` when `PRAGMA table_info` lacks them. `operator_session_set_resumable(id, flag)`.

- [x] **Step 1: Failing tests:**

```python
def test_find_session_file_walks_up_the_ancestors(tmp_path):
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "10.json").write_text("{}")
    chain = {30: 20, 20: 10, 10: 1}
    assert find_session_file(tmp_path, 30, parent_of=chain.get) == tmp_path / "sessions" / "10.json"

def test_report_is_resumable_only_with_a_transcript(tmp_path): ...
async def test_a_session_frame_drives_status_and_resume(client, settings): ...  # frame {"session_id": "s9", "status": "idle", "resumable": true} → status idle, s9; stop; start → argv has "--resume s9" with no transcript file anywhere
async def test_a_session_frame_for_another_slug_is_ignored(client): ...
async def test_migration_adds_the_columns_to_an_old_database(tmp_path): ...
```

- [x] **Step 2: Run** them → fail.
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** `scripts/test.sh -q` → all pass.
- [x] **Step 5: Commit**: `git commit -m "feat(operator): the operator's MCP server reports its session state over the channel"`

### Task 7: Run the operator as `harness-operator`

**Files:**
- Create: `scripts/setup-operator-user.sh`, `backend/tests/operator/fake_sudo.py`
- Modify: `backend/app/config.py`, `backend/app/operator/files.py`, `backend/app/operator/launcher.py`, `backend/app/operator/service.py`, `backend/app/api/operator.py`, `backend/tests/operator/test_files.py`, `backend/tests/api/test_operator_api.py`, `README.md`

**Interfaces:**
- Consumes: the session report and `os_user` column (Task 6).
- Settings: `operator_os_user: str | None = None`, `operator_sudo: list[str] = ["sudo", "-n", "-H"]`, `operator_claude: Path | None = None` (default `<that user's home>/.local/bin/claude`), `operator_python: Path | None = None` (default `sys.executable`), `operator_kill: str = "/usr/bin/kill"`.
- `files.command(settings) -> list[str]`: `settings.claude_command` without an OS user, else `[*operator_sudo, "-u", user, "--", str(claude)]`; `argv()` starts with it. Operator files are written 0640 with an OS user (the setup script's setgid directory gives them the group), 0600 without. `write_mcp_config` runs `operator_python`.
- `PtyProcess.terminate(grace_s=5.0, kill: Callable[[], Awaitable[None]] | None = None)`: with `kill`, close the master first (the session hangs up), wait `grace_s`, then `await kill()` and wait for the exit. With an OS user, `OperatorService` passes a `kill` that runs `[*operator_sudo, "-u", user, "--", operator_kill, "-KILL", str(pid)]` for the pid of the latest session report, and the 2a path when there is none.
- The session row records `os_user`; status gains `os_user: str | None`.
- `scripts/setup-operator-user.sh [--owner USER] [--repo PATH]`, run with sudo, idempotent, in order: refuse unless root (owner defaults to `$SUDO_USER`, repo to its own checkout); create the system user `harness-operator` with home `/var/lib/harness-operator` (mode 750) if missing; copy the owner's current Claude Code binary (`readlink -f ~OWNER/.local/bin/claude`) to `~harness-operator/.local/share/claude/versions/<name>` and link `~harness-operator/.local/bin/claude`; create `/var/lib/harness-operator/mcp-venv` with `/usr/bin/python3 -m venv` as that user and `pip install httpx==0.28.1`; `install -d -o OWNER -g harness-operator -m 2750 /var/lib/harness/operator`; `chmod o-rwx` the repo's `workflows` and `data`, `chmod o-rw` its `.env`; check `sudo -u harness-operator test -r <repo>/backend/app/operator/mcp_server.py` succeeds and `test -r <repo>/workflows` fails; write `/etc/sudoers.d/harness-operator` (mode 440) with `OWNER ALL=(harness-operator) NOPASSWD: /var/lib/harness-operator/.local/bin/claude, /usr/bin/kill`, checked by `visudo -cf` before it is moved into place; print the `.env` lines `HARNESS_OPERATOR_OS_USER=harness-operator`, `HARNESS_OPERATOR_DIR=/var/lib/harness/operator`, `HARNESS_OPERATOR_PYTHON=/var/lib/harness-operator/mcp-venv/bin/python` and the login step `sudo -iu harness-operator /var/lib/harness-operator/.local/bin/claude` then `/login`.

- [x] **Step 1: Failing tests.** `fake_sudo.py` checks it was given `-u harness-operator --`, drops those arguments and `-n -H`, and execs the rest.

```python
def test_argv_runs_claude_through_sudo_as_the_os_user(tmp_path):
    s = Settings(tokens_dir=tmp_path, operator_os_user="harness-operator", operator_claude=Path("/x/claude"))
    assert files.argv(s, Path("m.json"), Path("s.json"), "p", None)[:7] == \
        ["sudo", "-n", "-H", "-u", "harness-operator", "--", "/x/claude"]

def test_operator_files_are_group_readable_only_with_an_os_user(tmp_path): ...  # 0o640 vs 0o600
def test_mcp_config_runs_the_operator_python(tmp_path): ...
async def test_an_os_user_session_runs_through_sudo_and_records_the_user(client): ...  # operator_sudo=[sys.executable, fake_sudo.py]; status os_user, row os_user
async def test_stop_hangs_up_then_kills_the_reported_pid(client): ...  # fake claude ignores SIGHUP; a session frame reports its pid; stop ends it within grace + 2 s
```

- [x] **Step 2: Run** them → fail.
- [x] **Step 3: Implement**, plus `bash -n scripts/setup-operator-user.sh` and a README section "Operator as its own OS user" with the script, the login step and the `.env` lines.
- [x] **Step 4: Run** `scripts/test.sh -q` → all pass.
- [x] **Step 5: Manual, local only.** The owner runs `sudo scripts/setup-operator-user.sh`, logs in as shown, adds the `.env` lines and restarts the backend. Start the operator: the pane shows Claude Code's folder trust prompt once (accept it there), then `idle`; status shows `os_user`. In edit mode ask the operator to run `cat ~OWNER/.config/harness/owner_token` and `ls <repo>/workflows` with Bash: both fail with the operating system's `Permission denied`. Stop ends the session. Record the transcript in the commit body.
- [x] **Step 6: Commit**: `git commit -m "feat(operator): run the operator as the harness-operator OS user"`

### Task 8: Canvas: pair the harness bot

**Files:**
- Create: `frontend/src/components/TelegramDialog.tsx`, `frontend/src/test/TelegramDialog.test.tsx`
- Modify: `frontend/src/api/client.ts`, `frontend/src/types.ts`, `frontend/src/components/TopBar.tsx`

**Interfaces:**
- Consumes: the Task 3 routes.
- `TelegramStatus` mirrors `GET /api/telegram`. `api.telegram()`, `api.configureTelegram(botToken: string)`, `api.forgetTelegram()`.
- TopBar button `Telegram` opens the dialog. Unconfigured: a password-type field `Bot token` and `Save`. Configured and unpaired: `Send /pair <code> to <bot> in Telegram.`, status re-fetched every 3 s while open. Paired: `Paired with <chat>.` and `Forget`. `status.error` shows on its own line in every state.

- [x] **Step 1: Failing tests:** `shows the pairing instruction with the code`, `save sends the token and clears the field`, `paired shows the chat and Forget calls forgetTelegram`, `shows the poller error`.
- [x] **Step 2: Run** `scripts/test-web.sh src/test/TelegramDialog.test.tsx` → fail.
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** `scripts/test-web.sh`, `npx tsc -b --noEmit`, `npx oxlint src` → clean.
- [x] **Step 5: Commit**: `git commit -m "feat(web): pair the harness bot from the canvas"`, then file eyeball task: "Telegram dialog walks from bot token to paired" (path `/?workflow=example-loop`).

### Task 9: Canvas: acknowledge, guard trips and answers in the timeline, the OS-user sentence

**Files:**
- Modify: `frontend/src/components/nodes/OperatorBody.tsx`, `frontend/src/components/TerminalPane.tsx`, `frontend/src/store/operator.ts`, `frontend/src/store/run.ts`, `frontend/src/types.ts`, `frontend/src/api/client.ts`, `frontend/src/test/OperatorBody.test.tsx`, `frontend/src/test/runStore.test.ts`, `frontend/src/test/operatorStore.test.ts`

**Interfaces:**
- Consumes: `open_escalations`, `os_user` (Tasks 4, 7), the ack route (Task 4), the event payloads (Tasks 2, 4, 5).
- `OperatorStatus` += `open_escalations: number`, `os_user: string | null`. `api.acknowledge(slug)`; `useOperator.acknowledge(slug)` posts it and reloads.
- `modeLimit(status: OperatorStatus | null): string`: with `os_user`, `Runs as ${os_user}: it cannot read your token files or the workflows directory.`; otherwise `MODE_LIMIT_2A`. Both the node and the pane show it.
- Operator node: with `open_escalations > 0`, a line `Owner being paged (${n})` and a button `Acknowledge`.
- Timeline rows: `guard_tripped` → `Guard tripped: <message>`; `notified` → `Owner paged` when `escalate`, else `Owner notified`; `acknowledged` → `Owner acknowledged via <via>`; `node_input_received` gains ` · answered by operator` or ` · answered by owner via Telegram`; a `run_finished` with a `reason` shows it after the status.

- [x] **Step 1: Failing tests** for each row text, the Acknowledge button calling `api.acknowledge`, and both `modeLimit` sentences.
- [x] **Step 2: Run** → fail.
- [x] **Step 3: Implement.**
- [x] **Step 4: Run** `scripts/test-web.sh`, `npx tsc -b --noEmit`, `npx oxlint src`, `npm run build` → clean.
- [x] **Step 5: Commit**: `git commit -m "feat(web): acknowledge escalations, show guard trips and who answered"`, then file eyeball tasks, one claim each: the Acknowledge button clears after a click; a guard trip shows its row and the stop reason; a relayed answer shows `answered by owner via Telegram`.

### Task 10: The operator skill for away mode

**Files:**
- Modify: `.claude/skills/operator/SKILL.md`

**Interfaces:**
- Consumes: every tool and wake text from Tasks 2, 4 and 5.

- [x] **Step 1: Add sections**, in the skill's existing voice: the tools `notify` and `relay`; each wake kind (wired value, `run_end`, `guard`, `telegram`, `waiting_input`), which ones need `emit`/`done` (only wired values) and which are informational; the escalation protocol (what tripped or is piling up, the run id, what you would do in `edit`, that the owner keeps being messaged until they answer); a Guard trip has already paged the owner, so add context with `notify(text)` instead of a second escalation; the relay protocol (an owner answer arrives as a `telegram` wake, you pass its message id to `relay`, you never type the owner's answer yourself, and in `monitor` relay is your only way to answer); never answer a Human input on your own initiative.
- [x] **Step 2: Check** `grep -c` finds `notify(`, `relay(`, `run_end`, `guard`, `telegram`, `waiting_input` in the skill.
- [x] **Step 3: Commit**: `git commit -m "docs(operator): skill covers notify, relay, escalation and the new wakes"`

### Task 11: The away-mode acceptance pass (local)

**Files:**
- Modify: `README.md` (only if a command changed), this plan (tick boxes)

- [x] **Step 1: Full suites**: `scripts/test.sh -q` and `scripts/test-web.sh` pass; `npx tsc -b --noEmit`, `npx oxlint src`, `npm run build` clean.
- [x] **Step 2: Walk-through of spec §17 item 2**, recorded as a numbered transcript in the commit body, with the operator running as `harness-operator` and the bot paired:
  1. A workflow `away-check`: Text `-250` into a Guard with input `pnl` and rule `float(pnl) <= -200`, message `stop-loss`; operator node `escalation_interval_s: 60`.
  2. Switch to `monitor`, start the operator, Run. The run ends `stopped` with reason `guard:stop-loss`; the phone receives the escalation with an Acknowledge button and a reminder a minute later; tapping Acknowledge stops the reminders; the timeline shows the trip, the page and the acknowledgement.
  3. On `example-loop` in `monitor`, Run. The operator receives the `waiting_input` wake for `Approve?` and pages the owner. Reply `approved` in Telegram: the bot answers `Routed to example-loop.`, the operator relays the message, the run completes, and the timeline shows `answered by owner via Telegram`.
  4. From the phone, through `tailscale serve` and the remote login URL: the canvas loads, the popped-out pane works, and Acknowledge works.
- [x] **Step 3: File the acceptance eyeball task** (feature `operator-2b`): "Away mode: a guard trip pages the phone until acknowledged, and a Telegram reply answers a Human input", with steps 2 and 3 above and the final timeline rows in bold.
- [x] **Step 4: Commit**: `git commit -m "docs: stage 2b walk-through"`

---

## Decisions made in this plan (for the owner to check)

- **The operator still ends with the backend.** Spec §7.1 wanted it to survive a restart; boot already marks every live run `interrupted`, so a surviving operator would have nothing live to watch. Escalations, the wake queue and Telegram state persist and resume instead. `claude --bg` and a supervisor are dropped.
- **No PTY fallback for wakes.** The channel reconnects every 2 s and replays open wakes, which already meets "nothing is dropped".
- **The operator reports its own session state.** Claude Code writes `sessions/` and `projects/` as 700 and transcripts as 600, so the backend cannot read another user's files; the operator's MCP server reads them and reports over the channel it already holds.
- **Stopping across users** hangs up the PTY, then runs `kill -KILL` as `harness-operator` through the same sudo rule.
- **`.env` becomes unreadable to the operator user**, beside the spec's `workflows/`, `data/` and token files, because it holds the provider keys.
- **The remote token is an owner principal tagged `remote`**; the phone reaches the backend through `tailscale serve`, so the backend stays on loopback; same-origin pages may use the cookie.
- **A waiting Human input wakes the operator** (informational, on by default, `wake_on_waiting_input`). Without it the operator cannot learn that an input is waiting while the owner is away, and the acceptance flow could not page anyone. The skill forbids answering such an input on the operator's own initiative.
- **Who answered is recorded on `node_input_received`** (`by`, `message_id`) rather than in a separate `operator_answered` event.
- **A Guard trips at most once per run**; a rule that cannot be evaluated counts as false and logs a warning once.
- **Telegram details**: pairing by `/pair <six digits>` shown on the canvas; strangers get no reply; an inline Acknowledge button counts as an acknowledgement; `relay` cites the harness's own message id, never Telegram's; the canvas Acknowledge clears every open escalation of the workflow, a Telegram reply clears the one it was routed through; `notify` refuses with `409` while unpaired, while a Guard escalation opens anyway and starts sending once paired.
- **"The workflow last selected on the phone"** is the last workflow a remote principal opened.

## Self-review notes

- Spec coverage for §17 item 2: OS user and sudo rule (Task 7, with Task 6 for the state it cannot read), Guard (Task 2), harness bot (Task 3), routing (Task 5), backend-owned escalation (Task 4), relay (Task 5), remote token and phone access (Task 1, verified in Task 11). §7.3 `notify` and `relay` tools (Tasks 4, 5); §8 Acknowledge and escalation config (Tasks 4, 9); §14 tables `escalations`, `telegram_messages`, `operator_sessions.os_user` (Tasks 4, 3, 6) and events (Task 2); §7.4 skill (Task 10). §13 workforce is 2c.
- Review Focus items map to Tasks 4, 2, 3, 5 and 3/4, each with a named test.
- Names used across tasks: `Principal.via`, `TokenStore.remote_token`, `from_this_machine`, `Scheduler.stop(reason)`, `NodeContext.stop_run`, `run_state`, `event`, `RunManager.record_event`, `on_guard_tripped`, `on_waiting_input`, `INFO_PORTS`, `GUARD`, `TELEGRAM`, `WAITING_INPUT`, `TelegramApi`, `TelegramService`, `NotPaired`, `TelegramError`, `EscalationService`, `escalation_text`, `Router`, `session_report`, `find_session_file`, `OperatorService.report`, `files.command`, `modeLimit`.
