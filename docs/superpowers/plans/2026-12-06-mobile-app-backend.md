# Mobile app, part 1: backend Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give the backend the routes the phone app needs: sign-in for an app, clip-to-text, text-to-session, and the super-operator from a paired, unlocked device.

**Architecture:** Small additions beside the code they extend: a JSON pairing route next to `/login`, two voice routes that split today's one, a client for the owner's transcribe service behind the existing `Transcriber` interface, and one gate helper in `api/superop.py` that replaces "this machine only" with "this machine, or a remote device with a live shell unlock".

**Tech Stack:** Python, FastAPI, httpx, pytest (through `scripts/test.sh` only).

**Spec:** `docs/superpowers/specs/2026-12-06-mobile-app-design.md` (sections 7, 8, 9, 11.2). Part 2, the app itself, is `docs/superpowers/plans/2026-12-06-mobile-app.md` and depends on this part.

## Global Constraints

- Run tests only with `scripts/test.sh <paths>`; never bare `pytest`. One run at a time. Save a full run's output to `/media/storage/team-ai-tests/last-run.txt` and read the file; never re-run to read output. Nothing in `/tmp`.
- Never launch a real `claude`. Tests use the fakes already in `backend/tests/`.
- Never read, edit, add or commit `config/models.yaml`, `team-ai-ticket-server-local-services.md`, `frontend/public/assets/gestures/pose_landmarker_full.task`. `git add` by path only; never `git add -A`, `git commit -a`, `git stash`.
- The repository is private and stays private. Never change its visibility. Never push; the controller does.
- In code, tests and docs use only the addresses `127.0.0.1`, `100.64.0.1`, `192.168.1.10`, `203.0.113.5`, and no real host or person names.
- Do not edit `/media/dev/transcribe`. Read it for its API only.
- Do not restart the owner's servers (ports 7440, 7441).
- Every user-visible change adds one plain-language line under `## [Unreleased]` in `CHANGELOG.md` in the same commit. New, removed or repurposed files update `FILETREE.md` in the same commit (one line, at most 25 words, what the file is for).
- Refusal bodies reuse the existing shapes: `{"error": "shell_locked"}` with 403, WebSocket close code `WS_LOCKED` (4423) from `backend/app/api/shell.py`.
- Commit message trailer: `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`.

## Review Focus

1. A remote device whose unlock lapses while it watches the super-operator's terminal: the socket must close with 4423, as `/ws/shell/{id}` does, and not keep streaming. (Task 5)
2. Bytes sent by a remote device on `/ws/super/terminal`: dropped, never written to the session. (Task 5)
3. Text with escape or control characters sent to `operator/text` or `super/text`: stripped by `paste_bytes`, so nothing acts as a keystroke or ends the paste. (Tasks 3, 5)
4. A pairing code used twice, or with a wrong token: the second use leaves the device pending; a bad token gets 403 and consumes nothing. (Task 4)
5. The transcribe service down, slow or answering non-JSON: 502 or 504 with a plain message, the clip's temporary file deleted, the busy slot freed. (Tasks 1, 2)

---

### Task 1: Client for the transcribe service

**Files:**
- Create: `backend/app/voice/service_client.py`
- Modify: `backend/app/config.py` (two settings), `backend/app/main.py` (pick the transcriber, around line 243), `.env.example`
- Test: `backend/tests/voice/test_service_client.py`

**Interfaces:**
- Produces: `class ServiceTranscriber` with `__init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None)`, `async def transcribe(self, path: Path) -> str`, `async def aclose(self) -> None`. It raises `TranscribeError` / `TranscribeTimeout` from `app.voice.transcriber`, so callers do not change.
- Produces settings: `voice_service_url: str = ""` (env `HARNESS_VOICE_SERVICE_URL`, for example `http://127.0.0.1:7390`), `voice_service_token: str = ""` (env `HARNESS_VOICE_SERVICE_TOKEN`).
- `app.state.transcriber` is a `ServiceTranscriber` when `voice_service_url` is set, else today's `Transcriber`.

- [ ] **Step 1: Write the failing tests** with `httpx.MockTransport`:

```python
async def test_posts_the_clip_and_returns_the_text():
    # request: POST {url}/v1/audio/transcriptions, header Authorization: Bearer <token>,
    # multipart field "file" holding the clip's bytes, field response_format == "json",
    # no "language" field (the service applies its own expect/fallback rule)
    # response 200 {"text": " ciao  "} -> "ciao"
async def test_no_token_sends_no_authorization_header(): ...
async def test_a_non_200_answer_is_a_transcribe_error():      # 401, 500 -> TranscribeError, message has the status, not the body
async def test_a_body_that_is_not_json_is_a_transcribe_error(): ...
async def test_a_timeout_is_a_transcribe_timeout():           # httpx.ReadTimeout -> TranscribeTimeout
async def test_a_refused_connection_is_a_transcribe_error():  # httpx.ConnectError
def test_the_url_must_be_http():                              # "ftp://x" or "127.0.0.1:7390" -> ValueError at construction
```

- [ ] **Step 2: Run** `scripts/test.sh tests/voice/test_service_client.py`. Expected: FAIL, module missing.
- [ ] **Step 3: Implement.** One `httpx.AsyncClient`, timeout `settings.voice_timeout_s`. The token is never logged or put in an error message.
- [ ] **Step 4: Wire `main.py`** and add a test in the same file that an app built with `voice_service_url` set has a `ServiceTranscriber` on `app.state.transcriber`, and without it the old one.
- [ ] **Step 5: Run** the file, then `scripts/test.sh tests/voice tests/api/test_voice_api.py`. Expected: PASS.
- [ ] **Step 6: Commit** `feat: transcription can use the owner's transcribe service` with a CHANGELOG line under Added ("Voice clips can be transcribed by a separate transcribe service set in `.env`, instead of TeamAI's own copy of the model.") and the FILETREE lines.

### Task 2: `POST /api/voice/transcribe`

**Files:**
- Modify: `backend/app/api/voice.py`
- Test: `backend/tests/api/test_voice_api.py`

**Interfaces:**
- Produces: `POST /api/voice/transcribe`, owner only, multipart field `audio`, answer `{"text": str}`. Nothing is sent to any session and no Operator needs to run.
- Produces, inside `voice.py`: `async def _clip_text(request: Request, key: str) -> str`, which holds everything `send_voice` does up to and including transcription (busy slot under `key`, capped body, type check, private temporary file, `transcribe`, cleanup in `finally`). `send_voice` calls it with `slug`; the new route calls it with the key `"transcribe"`.

- [ ] **Step 1: Write the failing tests** (pattern: the existing tests in this file, which use the fake transcriber):

```python
def test_transcribe_returns_the_text_and_sends_nothing():   # 200 {"text": "..."}; the fake Operator process received no bytes
def test_transcribe_works_with_no_operator_running(): ...
def test_transcribe_is_owner_only():                         # an Operator token -> 403
def test_transcribe_refuses_a_second_clip_while_one_runs():  # 409
def test_transcribe_keeps_the_limits():                      # 11 MB -> 413; text/plain -> 415; no audio field -> 422
def test_transcribe_deletes_the_clip_file_on_failure():      # fake raises TranscribeError -> 502, voice dir empty, next call not 409
```

- [ ] **Step 2: Run** `scripts/test.sh tests/api/test_voice_api.py`. Expected: the new tests FAIL with 404.
- [ ] **Step 3: Refactor `send_voice` into `_clip_text`** and add the route. The gesture-command early release of the slot in `send_voice` must keep working: `_clip_text` returns after freeing the slot, and `send_voice` no longer holds it during delivery.
- [ ] **Step 4: Run** the file. Expected: PASS, the old tests included.
- [ ] **Step 5: Commit** `feat: a route that turns a clip into text without sending it`.

### Task 3: `POST /api/workflows/{slug}/operator/text`

**Files:**
- Modify: `backend/app/api/voice.py`
- Test: `backend/tests/api/test_voice_api.py`

**Interfaces:**
- Produces: `POST /api/workflows/{slug}/operator/text`, owner only, body `{"text": str}`; answer `{"text": str}` or `{"text": str, "gesture": {"action": ..., "status": ...}}`, exactly what `send_voice` answers after transcription.
- Produces: `TEXT_MAX = 20_000` (characters) in `voice.py`.
- Produces, inside `voice.py`: `async def _deliver(request: Request, slug: str, text: str) -> dict`, the part of `send_voice` after transcription (gesture check, 409 when not running, `_Guarded`, `send_text`, `note_cause(slug, "owner")`). `send_voice` calls it.

- [ ] **Step 1: Write the failing tests:**

```python
def test_text_is_pasted_with_enter():                   # the fake process got paste_bytes("ciao") then b"\r"
def test_text_strips_escapes_and_control_characters():   # "a\x1b[201~b\x03" -> nothing but the bracketed paste of the cleaned text
def test_text_empty_or_blank_is_422(): ...
def test_text_over_20000_characters_is_413(): ...
def test_text_with_no_operator_is_409(): ...
def test_text_is_owner_only(): ...
def test_text_that_is_a_gesture_command_reaches_the_canvas_not_the_operator(): ...
def test_text_notes_the_owner_as_the_cause(): ...
```

- [ ] **Step 2: Run.** Expected: FAIL with 404.
- [ ] **Step 3: Extract `_deliver`** and add the route. The session is read when the request arrives and re-checked by `_Guarded`, as today.
- [ ] **Step 4: Run** the file. Expected: PASS.
- [ ] **Step 5: Commit** `feat: a route that sends reviewed text to the Operator`.

### Task 4: `POST /api/login/pair`

**Files:**
- Modify: `backend/app/api/login.py`
- Test: `backend/tests/api/test_devices.py` (or a new `test_login_pair.py` beside it if that file is over 400 lines)

**Interfaces:**
- Produces: `POST /api/login/pair`, body `{"pair": str}` (may be empty), credential `Authorization: Bearer <token>` only (no cookie, no query). Answer `{"device": str | None, "state": "allowed" | "pending" | "denied"}`.
- The route resolves the token itself, as `/login` does; it must not depend on `principal`, which refuses a new device before the body runs.
- The device is the one in the request's `harness_device` cookie when present, else a new one (`see_device(request, quiet=True)`).

Rules: bad or non-owner token → 403 `bad token`, and the code is not consumed. Not `device_gated` (approval off, or this machine) → `{"device": None, "state": "allowed"}`. Code redeems → device allowed under `PAIRED_NAME`, `state: "allowed"`. Code missing, used or expired → the device's own state (`pending` for a new one).

- [ ] **Step 1: Write the failing tests** (remote requests are made the way `test_devices.py` already makes them):

```python
def test_pair_with_a_good_code_allows_the_device_and_returns_its_id(): ...
def test_the_returned_id_as_cookie_passes_the_device_gate():   # GET /api/workflows with Bearer + Cookie harness_device=<id> -> 200
def test_a_used_code_leaves_a_new_device_pending(): ...
def test_no_code_reports_the_state_of_the_cookie_device():     # allowed device, {"pair": ""} -> its id, "allowed"
def test_a_bad_token_is_403_and_keeps_the_code_usable(): ...
def test_an_operator_token_is_403(): ...
def test_with_device_approval_off_there_is_no_device(): ...
def test_the_owner_cookie_alone_is_not_accepted():             # no Bearer -> 403
```

- [ ] **Step 2: Run.** Expected: FAIL with 404 or 405.
- [ ] **Step 3: Implement.** Mount it so the path is exactly `/api/login/pair` (the `/login` route itself has no `/api` prefix; check how `main.py` includes `login.router`).
- [ ] **Step 4: Run** `scripts/test.sh tests/api/test_devices.py tests/api/test_identity.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: an app can pair with the Connect phone link`.

### Task 5: The super-operator from a paired, unlocked device

**Files:**
- Modify: `backend/app/api/superop.py`, `backend/app/superop/service.py`
- Test: `backend/tests/api/test_super_remote.py` (new)

**Interfaces:**
- Produces, in `api/superop.py`: `def _desk_or_unlocked(conn: Request | WebSocket, p: Principal) -> bool`: true from this machine; true for a remote owner when `settings.shell_handoff` is on and `shell_allowed(conn, p, app.state.shell_lock)`; false otherwise.
- Changes: `POST /api/super/start` and `POST /api/super/dogs` with `on: true` use it. Refusal for a remote device: 403 `{"error": "shell_locked"}` when the shell is on, the existing this-machine messages when it is off.
- Changes: `/ws/super/terminal` accepts a remote owner who passes it, **output only**: the pump that writes client frames to the PTY is not started; client frames are read and dropped. A refused remote socket closes with `WS_LOCKED`. While open, the unlock is re-checked every `CHECK_S` with `refresh=False` and the socket closes with `WS_LOCKED` when it has lapsed, as `/ws/shell/{id}` does.
- Produces: `POST /api/super/text`, owner only, same gate, body `{"text": str}`, same `TEXT_MAX` and blank rule as Task 3; 409 `the super-operator is not running`; answer 204.
- Produces, in `superop/service.py`: `async def say(self, text: str) -> None`: `paste_bytes(text)`, wait 0.15 s, `b"\r"`, into the live session; raises `RuntimeError` when none is live.
- Unchanged: `GET /api/super`, `POST /api/super/stop`, dogs `on: false` need no unlock.

- [ ] **Step 1: Write the failing tests.** Make a remote, allowed device and unlock it the way `backend/tests/api/test_shell_api.py` and `test_shell_lock_api.py` do.

```python
def test_remote_locked_cannot_start():                 # 403 {"error": "shell_locked"}
def test_remote_unlocked_starts():                     # 200, running
def test_remote_locked_cannot_let_the_dogs_out(): ...
def test_remote_unlocked_lets_the_dogs_out(): ...
def test_remote_locked_still_stops_and_brings_the_dogs_in(): ...
def test_remote_with_shell_handoff_off_is_refused_with_the_machine_message(): ...
def test_remote_with_device_approval_off_is_refused(): ...     # no device -> no unlock
def test_local_start_and_dogs_work_as_before(): ...
def test_remote_locked_terminal_closes_4423(): ...
def test_remote_unlocked_terminal_streams_output(): ...
def test_remote_terminal_drops_what_the_client_sends():  # bytes and a resize frame sent -> the fake process got nothing, size unchanged
def test_remote_terminal_closes_when_the_unlock_lapses():  # advance the lock's clock past IDLE_S -> close code 4423
def test_local_terminal_still_types(): ...
def test_super_text_is_pasted_with_enter(): ...
def test_super_text_strips_escapes(): ...
def test_super_text_remote_locked_is_403(): ...
def test_super_text_when_stopped_is_409(): ...
def test_super_text_refuses_operator_and_super_tokens(): ...
```

- [ ] **Step 2: Run** `scripts/test.sh tests/api/test_super_remote.py`. Expected: FAIL.
- [ ] **Step 3: Implement the helper and the three gates,** then `say` and the text route.
- [ ] **Step 4: Run** `scripts/test.sh tests/api tests/operator`. Expected: PASS. Existing tests that assert "from this machine only" for a remote device with no unlock still pass; where one asserted the old message for a shell-on remote device, update it to `shell_locked` and say so in the commit body.
- [ ] **Step 5: Commit** `feat: a paired device that unlocked the shell can run the super-operator` with CHANGELOG lines under Changed ("A paired device that has unlocked the shell can start the super-operator, let the dogs out, watch its terminal and send it text. Before, only this machine could.") and under Security ("The super-operator's terminal is output-only from another device.").

### Task 6: The super-operator's files and commands from a phone, and the guides

**Files:**
- Test: `backend/tests/api/test_shell_api.py`, `backend/tests/api/test_handed_api.py` (use the files' real names; find them in `FILETREE.md`)
- Modify only if a test fails: `backend/app/api/handed.py`, `backend/app/api/shell.py`
- Modify: `docs/guide/phone-access.md`, `docs/guide/phone-voice.md`, `docs/guide/security.md`, `docs/guide/settings.md` or the page that documents `.env` voice settings

**Interfaces:**
- Confirms for the app: an allowed remote owner can `GET /api/workflows/super/files`, `GET /api/workflows/super/files/{id}`, `GET /api/workflows/super/shell`, `GET /api/workflows/super/shell/{id}`; `/ws/shell/{id}` of a super-operator command attaches when unlocked and closes 4423 when not.

- [ ] **Step 1: Write the tests** (one per line above, plus `test_a_pending_device_gets_none_of_them`).
- [ ] **Step 2: Run.** Any that fail are real gaps: fix them in the route with the smallest change, keeping "only the super-operator hands under its key".
- [ ] **Step 3: Update the guides:** the two transcription settings and the fallback; what a paired, unlocked device may now do with the super-operator and what still needs no unlock; in `security.md`, that text from such a device is input to a session running as the owner, guarded by sign-in, pairing and the shell password.
- [ ] **Step 4: Run the whole suite once:** `scripts/test.sh > /media/storage/team-ai-tests/last-run.txt 2>&1`, then read the file's last lines. Expected: all pass.
- [ ] **Step 5: Commit** `docs: guides for the transcribe service and the super-operator from a paired device`.
