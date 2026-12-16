# Answer Waiting Nodes on the Phone: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When a Human input, Picker or Display-with-buttons node waits for the owner, the phone app shows a full-screen card for it, marks the workflow in its list, and, if that workflow's switch is on, sends a push notification through Expo.

**Architecture:**
- The backend exposes a workflow's open owner waits, read from the live runs' schedulers.
- The backend keeps Expo push tokens and a per-workflow `notify_phone` switch in the run store's SQLite database.
- On `node_waiting_input`, a `PhoneNotifier` sends one Expo push per wait, without blocking the run.
- The phone polls the picked workflow's waits every 2 s.
- The phone draws the card over the main screen's panes, and a strip elsewhere.
- Answers go through the existing `POST /api/runs/{run_id}/input`.

**Tech Stack:** FastAPI, asyncio, aiosqlite, httpx (backend); Expo SDK 57, React Native, zustand, expo-notifications, expo-video, expo-audio, react-native-webview (phone).

**Spec:** docs/superpowers/specs/2026-12-16-phone-answers-design.md

## Global Constraints

- Tests run **only** through `scripts/test.sh` (backend; paths relative to `backend/`, e.g. `tests/api/test_waits_api.py`), `scripts/test-web.sh` and `scripts/test-mobile.sh` (paths relative to `mobile/`, e.g. `src/waits.test.ts`). Never run bare `pytest`, `vitest` or `jest`.
- Commit after every task with the message the task gives, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- A change the owner would notice adds one plain-language line under `## [Unreleased]` in `CHANGELOG.md`, in the same commit. A file added or changing purpose updates `FILETREE.md` in the same commit (`/filetree:update`).
- The public repo holds no real hosts or IPs, no Expo project ID and no `google-services.json`. Use `example.com` in tests and docs.
- `mobile/` is PolyForm Noncommercial 1.0.0. New files there need no header (the folder's LICENSE.md covers them).
- **Notification text** carries only the workflow's name (title) and `"<Kind> is waiting for you"`, where Kind is `Human input`, `Picker` or `Display`. Data carries `slug`, `run_id`, `node_id`. Never the prompt, choices, markdown or values.
- Expo push endpoint: `https://exp.host/--/api/v2/push/send`. The Android channel id is `waits`.
- Picker values never leave the engine. The phone sends a choice's `id`, as the desktop does.
- Owner-only: the waits, token and notify routes need `require_owner` (any owner sign-in). Operator, box and TV tokens are refused.
- The phone's poll period for waits is 2000 ms, while the app is in the foreground and signed in.
- Do not stage the owner's uncommitted files: `config/models.yaml`, `frontend/public/assets/gestures/pose_landmarker_full.task`, `team-ai-ticket-server-local-services.md`.

## Review Focus

1. **The wait was answered on the desktop just before the phone's tap.** The route answers 409, and the card closes with "Already answered" and never retries. Task 4 tests `answerOutcome(409)`.
2. **The same node waits again on the next loop iteration.** It is a new wait and must show a fresh card, not stay hidden as "already answered". Waits are keyed by `run_id:node_id:iteration`. Task 1 and Task 4 test this.
3. **Switching workflow while a poll is in flight.** The old workflow's answer must not paint its card over the new one. Task 4 tests the generation guard.
4. **Expo is unreachable, slow, or answers 500.** The run goes on, `node_waiting_input` still reaches the wake hook, and nothing raises. Task 3 tests a send that hangs and one that fails.
5. **A double tap on a Picker choice or Send.** Exactly one answer is posted. Task 4 tests that `answer()` refuses while a send is in flight.

---

### Task 1: Open owner waits on the backend

**Files:**
- Modify: `backend/app/engine/scheduler.py` (wait_input keeps prompt, iteration and start time; new `open_waits`)
- Modify: `backend/app/engine/runner.py` (`RunManager.owner_waits`, `RunManager.slugs_waiting_for_owner`)
- Create: `backend/app/api/waits.py` (router), registered in `backend/app/main.py` like the other `/api` routers
- Modify: `backend/app/api/workflows.py:108-115` (`waiting_for_you` on each row)
- Test: `backend/tests/engine/test_owner_waits.py`, `backend/tests/api/test_waits_api.py`

**Interfaces:**
- Produces: `Scheduler.open_waits() -> list[dict]`. Each item is `{"node_id": str, "prompt": str, "schema": dict | None, "iteration": int | None, "since": float}`, oldest first. Only `wait_input` waits count; agent waits, approvals and Operator wakes do not.
- Produces: `RunManager.owner_waits(slug: str) -> list[dict]`. It lists every live run of `slug`, oldest `since` first. Each item has these keys:
  - `run_id`, `node_id`, `iteration`, `since`, `prompt` and `schema`, as above;
  - `name`: the node's title in `live.workflow`, else its type's title;
  - `type`: the node's type name, e.g. `human_input`, `picker` or `display`;
  - `display`: `{"clip": <raw input or None>, "html": <raw input or None>}` read from `live.io[(node_id, iteration)]["inputs"]` for a `display` node, else `None`. Values may be `{"$blob": id}` references; the phone resolves them through `GET /api/runs/{run_id}/blobs/{blob_id}`.
- Produces: `RunManager.slugs_waiting_for_owner() -> set[str]`.
- Produces: `GET /api/workflows/{slug}/waits` → `{"waits": [<owner_waits item>, ...]}`. It needs `require_owner`. An unknown slug gives `{"waits": []}`, not 404, so a deleted workflow's card just closes.
- Produces: each row of `GET /api/workflows` gains `"waiting_for_you": bool`.

- [ ] **Step 1: Write the failing engine tests** in `tests/engine/test_owner_waits.py`, using the scheduler test helpers in `tests/engine/test_agent_wait.py`:
  - `test_open_waits_lists_a_human_input_with_prompt_and_iteration`: while a Human input waits, `open_waits()` returns one item with its rendered `prompt`, `schema == {"type": "string"}` and `iteration`.
  - `test_open_waits_drops_a_wait_once_answered`: after `provide_input`, `open_waits() == []`.
  - `test_agent_wait_is_not_an_owner_wait`: an open agent wait leaves `open_waits() == []`.
  - `test_owner_waits_oldest_first_across_runs`: two live runs of one slug with one wait each come back ordered by `since`. Each item's `name` is the node title, and the run with an untitled node gives the type's title.
  - `test_owner_waits_display_carries_clip_and_html`: a waiting Display whose `clip` input was `{"storage": "s1", "path": "a.png"}` gives `display == {"clip": {"storage": "s1", "path": "a.png"}, "html": None}`.
  - `test_same_node_waiting_again_has_next_iteration`: in a loop, the second wait of one node has a higher `iteration` than the first.
- [ ] **Step 2: Run them to see them fail.** Run `scripts/test.sh tests/engine/test_owner_waits.py`. Expected: FAIL with `AttributeError: ... open_waits`.
- [ ] **Step 3: Implement `open_waits`, `owner_waits` and `slugs_waiting_for_owner`.** `wait_input` stores `(prompt, iteration, time.time())` beside `_schemas`, under the same key, and deletes it in the same `finally`.
- [ ] **Step 4: Run the engine tests to see them pass.** Run `scripts/test.sh tests/engine/test_owner_waits.py`. Expected: PASS.
- [ ] **Step 5: Write the failing API tests** in `tests/api/test_waits_api.py`, following `tests/api/test_runs_api.py` for a run that waits on a Human input:
  - `test_waits_lists_the_waiting_human_input`: `GET /api/workflows/{slug}/waits` gives one wait with `type == "human_input"` and the node's `name`.
  - `test_waits_empty_for_unknown_workflow`: `{"waits": []}`, status 200.
  - `test_waits_refuses_operator_token`: 403. `test_waits_refuses_tv_token`: 401.
  - `test_workflow_list_flags_waiting_for_you`: `waiting_for_you` is `True` for the waiting workflow and `False` for another. A workflow whose only wait is a write approval (`run == "waiting"`) has `waiting_for_you == False`.
  - `test_answer_after_answered_is_409`: answering the same wait twice through `POST /api/runs/{id}/input` gives 202, then 409. This pins the behaviour the phone relies on.
- [ ] **Step 6: Run them to see them fail.** Run `scripts/test.sh tests/api/test_waits_api.py`. Expected: FAIL (404 on the route, `KeyError: waiting_for_you`).
- [ ] **Step 7: Implement the router in `backend/app/api/waits.py` and the list flag.** The route is `async def`.
- [ ] **Step 8: Run the tests to see them pass.** Run `scripts/test.sh tests/engine/test_owner_waits.py tests/api/test_waits_api.py tests/api/test_runs_api.py`. Expected: PASS.
- [ ] **Step 9: Commit.** Include the FILETREE update.
  ```bash
  git add backend/app/engine/scheduler.py backend/app/engine/runner.py backend/app/api/waits.py backend/app/api/workflows.py backend/app/main.py backend/tests/engine/test_owner_waits.py backend/tests/api/test_waits_api.py FILETREE.md
  git commit -m "feat(phone): the backend lists a workflow's nodes waiting for the owner"
  ```

### Task 2: Push tokens and the per-workflow switch

**Files:**
- Modify: `backend/app/store/runs.py` (new `push_tokens` table; `notify_phone` column on `workflow_settings`; methods below)
- Create: `backend/app/api/push.py` (router), registered in `backend/app/main.py`
- Modify: `backend/app/api/workflows.py` (the delete route turns the switch off, after `state.tv_tokens.revoke_slug(slug)`, so a later workflow under the same slug starts with it off, as the spec says)
- Test: `backend/tests/store/test_push_store.py`, `backend/tests/api/test_push_api.py`

**Interfaces:**
- Produces the `RunStore` methods:
  - `push_token_add(token: str, device: str | None) -> None`: upsert, keeping the newest device.
  - `push_token_remove(token: str) -> None`.
  - `push_tokens() -> list[dict]`: each row is `{"token", "device", "created_at"}`.
  - `push_tokens_remove(tokens: list[str]) -> None`.
  - `set_notify_phone(slug: str, on: bool, by: str) -> None`.
  - `notify_phone_slugs() -> list[str]`.
  - `get_workflow_settings(slug)` also returns `"notify_phone": bool`, `False` by default.
- Table: `CREATE TABLE IF NOT EXISTS push_tokens (token TEXT PRIMARY KEY, device TEXT, created_at REAL NOT NULL)`.
- Column: `notify_phone INTEGER NOT NULL DEFAULT 0`, added to the CREATE statement and to the existing `ALTER TABLE workflow_settings` migration list. `workflow_settings` is already in `_SLUG_TABLES`, so a rename moves the switch.
- Produces the routes, all `require_owner`:
  - `POST /api/push/tokens` with `{"token": str}`: 204. It stores the token with `p.device`. A token that doesn't match `^Expo(nent)?PushToken\[[A-Za-z0-9_-]{1,190}\]$` gets 422.
  - `POST /api/push/tokens/remove` with `{"token": str}`: 204. An unknown token is fine.
  - `GET /api/push/notify`: `{"on": [slug, ...]}`.
  - `PUT /api/workflows/{slug}/notify` with `{"on": bool}`: `{"on": bool}`. 404 when the workflow store has no such slug.

- [ ] **Step 1: Write the failing store tests** in `tests/store/test_push_store.py`:
  - `test_token_add_is_idempotent_and_keeps_newest_device`.
  - `test_tokens_remove_drops_only_named`.
  - `test_notify_phone_defaults_off_and_round_trips`: `get_workflow_settings("wf")["notify_phone"] is False`, then `True` after `set_notify_phone("wf", True, "owner")`, and `notify_phone_slugs() == ["wf"]`.
  - `test_rename_moves_notify_phone`: after `rename_workflow("wf", "wf2")`, `notify_phone_slugs() == ["wf2"]`.
  - `test_migration_adds_notify_phone_to_old_db`: a database created with the old `workflow_settings` columns opens, and `get_workflow_settings` works.
- [ ] **Step 2: Run them to see them fail.** Run `scripts/test.sh tests/store/test_push_store.py`. Expected: FAIL.
- [ ] **Step 3: Implement the store methods.**
- [ ] **Step 4: Run them to see them pass.** Run `scripts/test.sh tests/store/test_push_store.py tests/store/test_operator_settings.py`. Expected: PASS.
- [ ] **Step 5: Write the failing API tests** in `tests/api/test_push_api.py`:
  - `test_register_token_stores_device`: a phone sign-in with device id `d1` registers `ExponentPushToken[abc]`. Then `push_tokens()[0]["device"] == "d1"`.
  - `test_register_rejects_non_expo_token`: `{"token": "https://example.com/x"}` gives 422.
  - `test_remove_token`.
  - `test_notify_put_and_get`: PUT `{"on": true}` gives `{"on": true}`, and GET gives `{"on": ["<slug>"]}`.
  - `test_notify_unknown_workflow_404`.
  - `test_deleting_a_workflow_turns_its_switch_off`: switch on, `DELETE /api/workflows/{slug}`, and then `notify_phone_slugs() == []`.
  - `test_push_routes_refuse_operator_token`: 403 on all four routes.
- [ ] **Step 6: Run them to see them fail.** Run `scripts/test.sh tests/api/test_push_api.py`. Expected: FAIL (404).
- [ ] **Step 7: Implement `backend/app/api/push.py`** with `async def` routes.
- [ ] **Step 8: Run them to see them pass.** Run `scripts/test.sh tests/api/test_push_api.py tests/store/test_push_store.py`. Expected: PASS.
- [ ] **Step 9: Commit.** Include the FILETREE update.
  ```bash
  git commit -m "feat(phone): push tokens and a per-workflow notify switch"
  ```

### Task 3: Send a push when a node waits

**Files:**
- Create: `backend/app/push/__init__.py`, `backend/app/push/expo.py`, `backend/app/push/notifier.py`
- Modify: `backend/app/main.py:195` (run the wake hook and the notifier on `node_waiting_input`, each guarded)
- Test: `backend/tests/push/test_expo.py`, `backend/tests/push/test_notifier.py`

**Interfaces:**
- Consumes: Task 2's `RunStore.push_tokens`, `push_tokens_remove`, `notify_phone_slugs`; `DeviceStore.get(device_id)` (`backend/app/devices.py`); `request.app.state.workflow_store`'s list for the workflow name.
- Produces: `EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"`.
- Produces: `class ExpoPush(client: httpx.AsyncClient | None = None, timeout: float = 10.0)` with `async send(messages: list[dict]) -> list[dict]`.
  - It posts the messages in chunks of 100.
  - It returns Expo's tickets (`data` array) in the order of the messages.
  - A non-2xx answer or a transport error raises `PushError`.
- Produces: `class PhoneNotifier(run_store, devices, workflow_name: Callable[[str], str], sender: ExpoPush)` with `async on_waiting_input(live, event) -> None`.
  - It returns at once, and the send runs in a task kept in `self._tasks` (discarded when done).
  - It does nothing when `live.slug` is not in `notify_phone_slugs()`.
  - It skips the node unless its type is `human_input`, `picker` or `display`.
  - It skips a token whose `device` is set and whose `devices.get(device)` is None or has a status other than allowed. Such tokens are removed.
  - The message is:
    ```
    {"to": token, "title": <workflow name>, "body": f"{kind} is waiting for you", "sound": "default", "channelId": "waits", "priority": "high", "data": {"slug": ..., "run_id": ..., "node_id": ...}}
    ```
    `kind` is one of `Human input`, `Picker`, `Display`.
  - It removes tokens whose ticket is `{"status": "error", "details": {"error": "DeviceNotRegistered"}}`.
  - It logs failures at warning level without the token or the payload.
  - `async aclose()` cancels pending sends, for app shutdown.

- [ ] **Step 1: Write the failing sender tests** in `tests/push/test_expo.py`, with `httpx.MockTransport`:
  - `test_send_posts_to_expo_and_returns_tickets`: the request URL equals `EXPO_PUSH_URL`, the body is the list of messages, and the result is the `data` list.
  - `test_send_chunks_by_100`: 150 messages make 2 requests, and the 150 tickets come back in order.
  - `test_send_raises_push_error_on_500`.
- [ ] **Step 2: Write the failing notifier tests** in `tests/push/test_notifier.py`, with a fake sender, a real `RunStore` on a temp db under the test's tmp dir, and a fake devices object:
  - `test_no_push_when_switch_off`.
  - `test_push_for_picker_carries_only_name_and_kind`: one message is sent with `title == "Hazard scan"`, `body == "Picker is waiting for you"`, `channelId == "waits"`, `data == {"slug", "run_id", "node_id"}`, and no other keys holding run data. Assert that the prompt text appears nowhere in the JSON of the message.
  - `test_device_not_registered_drops_token`.
  - `test_token_of_denied_or_forgotten_device_is_dropped_unsent`.
  - `test_token_without_device_is_sent`.
  - `test_hook_returns_before_a_hanging_send`: a sender that awaits an Event that is never set still lets `on_waiting_input` return within 0.5 s.
  - `test_failing_send_is_logged_without_token`: a sender that raises `PushError` leaves no exception, and `caplog` has no `ExponentPushToken`.
- [ ] **Step 3: Run them to see them fail.** Run `scripts/test.sh tests/push`. Expected: FAIL (import error).
- [ ] **Step 4: Implement `expo.py` and `notifier.py`.**
- [ ] **Step 5: Wire it up in `main.py`.** Create the notifier beside the wake service, and set `manager.on_waiting_input` to a function that awaits `wake.on_waiting_input` and then `notifier.on_waiting_input`, each in its own `try/except Exception` with `log.exception`, so one failing doesn't skip the other. Close the notifier on shutdown, where the app closes its other services.
- [ ] **Step 6: Add the wiring test.** Add `test_waiting_input_reaches_wake_and_notifier` to `tests/push/test_notifier.py`. With the app's hook replaced by fakes through the same composition function, one `node_waiting_input` reaches both. A wake that raises still lets the notifier run.
- [ ] **Step 7: Run the tests to see them pass.** Run `scripts/test.sh tests/push tests/operator/test_wake.py tests/api/test_runs_api.py`. Expected: PASS. If `test_wake.py` lives elsewhere, use the test file that covers `wake.on_waiting_input`, found with `grep -rln on_waiting_input backend/tests`.
- [ ] **Step 8: Commit.** Add a CHANGELOG line under Added: "TeamAI can send your phone a notification when a node in a workflow is waiting for you (a per-workflow switch in the app)." Include the FILETREE update.
  ```bash
  git commit -m "feat(phone): a push through Expo when a node waits for the owner"
  ```

### Task 4: The card, the strip and the list mark on the phone

**Files:**
- Create: `mobile/src/waits.ts` (types and pure helpers), `mobile/src/waits.test.ts`
- Create: `mobile/src/stores/waits.ts` (zustand store and poll), `mobile/src/stores/waits.test.ts`
- Create: `mobile/src/WaitCard.tsx`, `mobile/src/WaitStrip.tsx`
- Modify: `mobile/app/index.tsx` (card over both panes, strip above the record button when aside), `mobile/app/_layout.tsx` (strip at the bottom of every other signed-in screen), `mobile/src/TopBar.tsx` (the "waiting for you" mark in the list), `mobile/src/stores/workflows.ts` (`waiting_for_you` on `WorkflowListItem`), `mobile/src/stores/reset.ts` (reset the waits store on sign-out, like the others)

**Interfaces:**
- Consumes: Task 1's `GET /api/workflows/{slug}/waits` and `waiting_for_you`; the existing `POST /api/runs/{run_id}/input` with `{"node_id", "value"}`.
- Produces, in `mobile/src/waits.ts`:
  - `interface Wait { run_id: string; node_id: string; iteration: number | null; since: number; name: string; type: string; prompt: string; schema: Record<string, unknown> | null; display: { clip: unknown; html: unknown } | null }`
  - `waitKey(w: Wait): string`, which returns `${run_id}:${node_id}:${iteration ?? ''}`.
  - `type CardKind = 'text' | 'json' | 'boolean' | 'picker' | 'display'`.
  - `cardKind(w: Wait): CardKind | null`:
    - `picker` when the schema has `x-choices`;
    - `display` when the type is `display` and the schema has an `enum`;
    - `boolean` when `schema.type === 'boolean'`;
    - `json` when `schema.type === 'object'`;
    - `text` when `schema.type === 'string'` with no enum;
    - `null` otherwise. The card skips a null-kind wait, and the strip doesn't count it.
  - `kindLabel(w: Wait): 'Human input' | 'Picker' | 'Display'`.
  - `choicesOf(w: Wait): { id: string; label: string; details: unknown }[]`.
  - `parseJsonAnswer(text: string): { ok: true; value: unknown } | { ok: false; message: string }`. The message is `"That isn't valid JSON."`.
  - `stripText(w: Wait): string`, which returns `` `${kindLabel(w)} waiting: ${w.name}` ``.
  - `answerOutcome(status: number): 'sent' | 'gone' | 'error'`. 202 gives `sent`, 409 and 404 give `gone`, and anything else gives `error`.
  - `detailsText(details: unknown): string | null`. A string stays as is, an object or array becomes compact JSON on one line, and null gives null.
- Produces, in `mobile/src/stores/waits.ts`, `useWaits` (zustand):
  - State: `slug: string | null`, `waits: Wait[]`, `aside: boolean`, `sending: boolean`, `notice: string | null`, `draft: string`.
  - Actions:
    - `poll(): Promise<void>`. It uses a generation guard as in `stores/generation.ts`, so an answer for a slug that is no longer picked is dropped.
    - `answer(value: unknown): Promise<void>`. It answers the current wait. When `sending` is true it returns without posting. On `gone`, it drops that wait and sets `notice = 'Already answered'`.
    - `setAside(aside: boolean)`.
    - `reveal()`, which sets `aside` to false.
    - `setDraft(text: string)`.
    - `appendDraft(text: string)`, for Task 6.
    - `reset()`.
  - `current(state): Wait | null` gives the oldest wait with a non-null kind.
  - A new wait key that wasn't in the previous poll sets `aside = false`, so a new wait brings the card back up. `draft` resets when the current wait's key changes.
- Produces: `useWaitsPoll()`, a hook mounted once in `_layout.tsx`. It polls every 2000 ms while `AppState` is active and a session exists, and follows `useWorkflows`' `slug`.

- [ ] **Step 1: Write the failing pure tests** in `src/waits.test.ts`:
  - `cardKind` for each of the five kinds and for an unknown schema (null).
  - `waitKey` differs across iterations of one node.
  - `parseJsonAnswer('{"a":1}')` is `{ok: true, value: {a: 1}}`; `parseJsonAnswer('{a:1}')` is `{ok: false, message: "That isn't valid JSON."}`.
  - `stripText` gives `"Picker waiting: Pick a scene"`.
  - `answerOutcome(202) === 'sent'`, `answerOutcome(409) === 'gone'`, `answerOutcome(500) === 'error'`.
  - `detailsText({a: 1}) === '{"a":1}'`.
- [ ] **Step 2: Write the failing store tests** in `src/stores/waits.test.ts`, mocking `@/api` as the other store tests do:
  - `test poll orders oldest first and skips null kinds`.
  - `test a new wait clears aside`. `test the same wait does not clear aside`.
  - `test answer posts node_id and value to the run's input route`.
  - `test answer while sending posts once` (two calls without awaiting give one `api` call).
  - `test 409 drops the wait and sets Already answered`.
  - `test a poll answer for the previous slug is dropped` (generation guard).
  - `test the same node at the next iteration shows again after it was answered`.
- [ ] **Step 3: Run them to see them fail.** Run `scripts/test-mobile.sh src/waits.test.ts src/stores/waits.test.ts`. Expected: FAIL (module not found).
- [ ] **Step 4: Implement `waits.ts` and `stores/waits.ts`.**
- [ ] **Step 5: Run them to see them pass.** Same command. Expected: PASS.
- [ ] **Step 6: Build the UI.**
  - **`WaitCard.tsx`:**
    - It covers the area of both panes in `index.tsx`: an absolutely filled `View` over the `flex: 85` area, drawn after the panes.
    - The header shows the kind label, the name, and an "Aside" button that calls `setAside(true)`.
    - `text`: a multi-line `TextInput` bound to `draft`, and a Send button.
    - `json`: the same, and on Send it runs `parseJsonAnswer` and shows its message inline when the JSON doesn't parse.
    - `boolean`: two big buttons, Yes and No, that send `true` and `false`.
    - `picker`: one `Pressable` row per choice, with its label and `detailsText`. One tap sends the choice id.
    - `display`: the markdown `prompt` through the existing `Markdown` component, and one button per `schema.enum` label, which sends that label. Media and HTML come in Task 5.
    - Every control is disabled while `sending`. A non-`gone` error shows inline and keeps the card.
  - **`WaitStrip.tsx`:** an amber (`colors.superAmber`) bar with `stripText(current)` and "Open ↑". On the main screen, a tap calls `reveal()`. Elsewhere it calls `reveal()`, then `router.navigate('/')`.
  - **`index.tsx`:** the card shows when there is a `current` wait and `!aside`. The strip shows above the record button when there is a `current` wait and `aside` is true.
  - **`_layout.tsx`:** the strip shows at the bottom of every screen except `index`, `sign-in` and `waiting`, using `usePathname`. On those screens, the card never covers anything.
  - **The `notice`** ("Already answered") shows for 3 s in the strip's place, then clears.
  - **`TopBar.tsx`:** each list row with `waiting_for_you` shows an amber "waiting for you" pill.
- [ ] **Step 7: Run the mobile suite and typecheck.** Run `scripts/test-mobile.sh`, then `cd mobile && npx tsc --noEmit`. Expected: all pass, no type errors.
- [ ] **Step 8: Commit.** Add a CHANGELOG line under Added: "The phone app shows a full-screen card when a node in the picked workflow waits for you (Human input, Picker, Display with buttons), and marks waiting workflows in its list." Include the FILETREE update.
  ```bash
  git commit -m "feat(mobile): answer a waiting node on a full-screen card"
  ```

### Task 5: Display media and HTML on the card

**Files:**
- Create: `mobile/src/waitMedia.ts`, `mobile/src/waitMedia.test.ts`, `mobile/src/WaitMedia.tsx`
- Modify: `mobile/src/WaitCard.tsx` (the display kind shows media above the markdown, then the HTML page)
- Modify: `mobile/src/api.ts` (export `authHeaders(): Record<string, string>`, the headers `api()` sends, for players and images)
- Modify: `mobile/package.json` (add `expo-video` with `npx expo install expo-video`), `mobile/app.json` (its plugin, if `expo install` asks for one)

**Interfaces:**
- Consumes: `Wait.display` from Task 4; `GET /api/runs/{run_id}/blobs/{blob_id}` → `{"value": ...}`; storage files at `/api/workflows/{slug}/storage/{storage}/files/{path}`, with each path segment URI-encoded.
- Produces, in `waitMedia.ts`:
  - `type Media = { kind: 'image' | 'audio' | 'video'; url: string }`.
  - `mediaList(base: string, slug: string, clip: unknown): Media[]`. It is a port of the desktop's `mediaOf`/`mediaList` (`frontend/src/components/DisplayWindow.tsx:30-48`), with the same extension table and the same refusals: a storage id outside `[A-Za-z0-9_-]`, an absolute path, a backslash or NUL, a URL scheme, and `..`, `.` or empty segments.
  - `isBlobRef(v: unknown): v is { $blob: string }`.
- Produces, in `WaitMedia.tsx`:
  - Images use RN `Image` with `source={{ uri, headers: authHeaders() }}`.
  - Video uses `expo-video` with `{ uri, headers }`, and audio uses `expo-audio` with `{ uri, headers }`.
  - The HTML page uses `react-native-webview` with these props:
    - `originWhitelist={['about:blank']}`;
    - `source={{ html }}`;
    - `javaScriptEnabled`;
    - `onShouldStartLoadWithRequest` returning false for anything but the first load;
    - `incognito`;
    - `setSupportMultipleWindows={false}`;
    - a CSP meta tag `default-src 'none'; img-src data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; media-src data:` injected at the top of the document.
    
    No cookies or headers are sent: the page never reaches TeamAI or the network.
  - A blob reference is resolved once per wait key, before it is shown.

- [ ] **Step 1: Write the failing tests** in `src/waitMedia.test.ts`:
  - `mediaList` accepts `{storage: 's1', path: 'shots/a.png'}`, giving one image whose URL ends in `/api/workflows/wf/storage/s1/files/shots/a.png`.
  - It encodes a space as `%20`.
  - It refuses each of: `../a.png`, `/a.png`, `a\\b.png`, `https://example.com/a.png`, `a.exe`, storage `s/1`.
  - A list of two clips keeps their order.
  - `isBlobRef({$blob: 'x'}) === true`.
- [ ] **Step 2: Run them to see them fail.** Run `scripts/test-mobile.sh src/waitMedia.test.ts`. Expected: FAIL.
- [ ] **Step 3: Implement `waitMedia.ts`, `authHeaders`, `WaitMedia.tsx`, and the card's display section.**
- [ ] **Step 4: Run the tests and typecheck.** Run `scripts/test-mobile.sh`, then `cd mobile && npx tsc --noEmit`. Expected: PASS.
- [ ] **Step 5: Commit.**
  ```bash
  git commit -m "feat(mobile): a waiting Display shows its media and page on the card"
  ```

### Task 6: Dictate into the card

**Files:**
- Modify: `mobile/src/voice/flow.ts` (a new target kind; `deliver` for it), `mobile/src/superPane.ts` (`voiceTarget`), `mobile/app/index.tsx`, `mobile/src/voice/ReviewSheet.tsx` (target name)
- Test: `mobile/src/voice/flow.test.ts`, `mobile/src/superPane.test.ts`

**Interfaces:**
- Consumes: Task 4's `useWaits.appendDraft`, `current`, `aside`, and `cardKind`.
- Produces:
  - `Target` gains `{ kind: 'answer' }`.
  - `voiceTarget(a: { superOpen: boolean; running: boolean; slug: string | null; answering: boolean })` returns `{ kind: 'answer' }` when `answering` is true. `answering` is true when the card is up (`current` exists, not `aside`) and its kind is `text` or `json`. Otherwise the result is as today.
  - `deliver` for `answer` calls an injected `toCard(text)`, which defaults to `useWaits.getState().appendDraft`, and returns `'sent'`. Nothing is posted to the server; the owner sends from the card.
  - `appendDraft` adds the text after a single space when the draft isn't empty.
  - ReviewSheet names the target "the card".

- [ ] **Step 1: Write the failing tests:**
  - In `superPane.test.ts`: `voiceTarget({superOpen: true, running: true, slug: 'wf', answering: true})` deep-equals `{kind: 'answer'}`. With `answering: false`, the results are as today; update the existing calls to pass `answering: false`.
  - In `flow.test.ts`: sending a review with target `answer` calls `toCard` with the text and makes no `api` call.
- [ ] **Step 2: Run them to see them fail.** Run `scripts/test-mobile.sh src/superPane.test.ts src/voice/flow.test.ts`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests and typecheck.** Run `scripts/test-mobile.sh`, then `cd mobile && npx tsc --noEmit`. Expected: PASS.
- [ ] **Step 5: Commit.**
  ```bash
  git commit -m "feat(mobile): the record button types into a waiting Human input"
  ```

### Task 7: Notifications on the phone

**Files:**
- Modify: `mobile/package.json` (add `expo-notifications` with `npx expo install expo-notifications`)
- Modify: `mobile/app.config.js`:
  - add the `expo-notifications` plugin;
  - set `android.googleServicesFile` from `process.env.GOOGLE_SERVICES_JSON`, else `./google-services.json` when that file exists, else leave it out;
  - set `extra.eas.projectId` from `process.env.EAS_PROJECT_ID` when that is set.
- Modify: `.gitignore`, adding `mobile/google-services.json`.
- Create: `mobile/src/push.ts`, `mobile/src/push.test.ts`, `mobile/src/usePush.ts`
- Modify: `mobile/app/_layout.tsx` (mount `usePush`), `mobile/src/TopBar.tsx` (a bell switch on each list row), `mobile/src/settings.ts` (sign-out removes the token first), `mobile/app/settings.tsx` (passes the remove step)

**Interfaces:**
- Consumes: Task 2's routes; Task 4's `useWaits.reveal` and `useWorkflows.pick`.
- Produces, in `push.ts` (pure, testable):
  - `projectId(extra: unknown): string | null`, read from `extra.eas.projectId`.
  - `pushAvailable(extra: unknown, platform: string): boolean`, true when there is a project ID and the platform is `android` or `ios`.
  - `tapTarget(data: unknown): { slug: string; runId: string; nodeId: string } | null`. It needs string `slug`, `run_id` and `node_id`.
  - `shouldShow(data: unknown, appActive: boolean, pickedSlug: string | null): boolean`. It is false only when the app is active and `data.slug === pickedSlug`.
  - `signOut(deps: { removeToken: () => Promise<void>; lock: () => Promise<void>; clear: () => Promise<void> })`, in `settings.ts`. It removes the token first, ignoring a failure, then does what it does today.
- Produces, in `usePush.ts`, mounted once after sign-in:
  - It sets the notification handler from `shouldShow`, and creates the Android channel `waits` (name "Waiting for you", importance HIGH).
  - When permission is already granted, it gets the Expo push token (`getExpoPushTokenAsync({ projectId })`) and posts it to `/api/push/tokens`.
  - A tap (`addNotificationResponseReceivedListener` and `getLastNotificationResponseAsync` at launch) goes through `tapTarget`, then `useWorkflows.pick(slug)`, `useWaits.reveal()` and `router.navigate('/')`.
  - It exports `enableNotify(slug, on)`. When turning a switch on, it first asks for permission if not yet granted. If refused, the switch stays off with the notice "Notifications are off for TeamAI in the phone's settings." Otherwise it registers the token, then calls `PUT /api/workflows/{slug}/notify`.
- In the list, each row gets a bell `Pressable` (accessibility label `"Notify me for <name>"`, state checked) reflecting `GET /api/push/notify`. It is hidden when `pushAvailable` is false.

- [ ] **Step 1: Write the failing tests** in `src/push.test.ts`:
  - `projectId({eas: {projectId: 'p'}}) === 'p'`, and `projectId({}) === null`.
  - `pushAvailable` is false on `web` and false without an ID.
  - `tapTarget({slug: 'wf', run_id: 'r', node_id: 'n'})` deep-equals `{slug: 'wf', runId: 'r', nodeId: 'n'}`, and `tapTarget({slug: 1})` is null.
  - `shouldShow({slug: 'wf'}, true, 'wf') === false`, `shouldShow({slug: 'wf'}, false, 'wf') === true`, and `shouldShow({slug: 'other'}, true, 'wf') === true`.
  
  In `src/settings.test.ts`: `signOut` calls `removeToken` before `lock`, and still clears when `removeToken` rejects.
- [ ] **Step 2: Run them to see them fail.** Run `scripts/test-mobile.sh src/push.test.ts src/settings.test.ts`. Expected: FAIL.
- [ ] **Step 3: Install and implement.** Run `cd mobile && npx expo install expo-notifications`. Then implement `push.ts`, `usePush.ts`, the config, the bell and sign-out. Run `npx expo config --type public` with `EAS_PROJECT_ID=test-id` and check that `extra.eas.projectId` is `test-id` and that the `expo-notifications` plugin is listed. Without the variable, there is no `eas` key.
- [ ] **Step 4: Run the tests and typecheck.** Run `scripts/test-mobile.sh`, then `cd mobile && npx tsc --noEmit`. Expected: PASS.
- [ ] **Step 5: Commit.** Include the FILETREE update.
  ```bash
  git commit -m "feat(mobile): notifications for a workflow's waiting nodes, switched per workflow"
  ```

### Task 8: Owner docs and setup steps

**Files:**
- Modify: `docs/guide/mobile-app.md` (new section "Answer waiting nodes on the phone", with the card, aside and strip, the list mark, dictation, and notifications and their switch)
- Modify: `mobile/README.md`. The "Building and installing" section changes in two ways:
  - The Expo project ID now comes from `EAS_PROJECT_ID` (an environment variable, or EAS's own environment), not `app.json`.
  - A new "Push notifications (the owner sets these up once)" list holds the seven steps below.

**The owner's steps, verbatim in substance (from the spec, with the build details this plan fixed):**
1. In `mobile/`, run `eas init` to create the EAS project under your Expo account. It prints the project ID; keep it out of `app.json` and set `EAS_PROJECT_ID=<id>` where you build. For EAS cloud builds, add it as an EAS environment variable too.
2. In the Firebase console, create a project and add an Android app with package `dev.teamai.app`. Download `google-services.json`.
3. For a local build, put the file at `mobile/google-services.json`; git ignores it. For an EAS build, upload it as a file environment variable named `GOOGLE_SERVICES_JSON`.
4. In Firebase, go to Project settings → Service accounts and generate a new private key. In `mobile/`, run `eas credentials` → Android → production → Google Service Account → "Manage your Google Service Account Key for Push Notifications (FCM V1)" and upload it.
5. Build a new preview APK and install it.
6. In the app, open the workflow list, tap a workflow's bell, allow notifications, and run a workflow with a Human input with the app closed.
7. Later, for iPhone: an Apple push key uploaded through `eas credentials` for iOS, and a TestFlight build.

Users who install your APK need none of this. Their TeamAI only needs outbound internet to reach `exp.host`.

- [ ] **Step 1: Write both doc changes.** Use plain language, matching the guide's existing sections.
- [ ] **Step 2: Commit.** Include the FILETREE update.
  ```bash
  git commit -m "docs: answering waiting nodes on the phone, and the push setup"
  ```
