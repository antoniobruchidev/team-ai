# Phone Voice to the Operator Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** On the phone, the owner talks to a workflow's operator by voice, answers its menus with buttons, and reads or hears its replies, with a Telegram buzz for the replies that matter.

**Architecture:**
- **Transcription:** a faster-whisper worker subprocess, run by a configurable Python, transcribes uploaded clips. An owner route pastes the text into the operator's PTY.
- **Reply capture:** a Stop hook in the operator's generated settings posts each finished reply to the backend. The backend keeps the last 20, tags each with what started the turn, publishes the notable ones on the workflow bus, and buzzes Telegram.
- **The phone page:** a phone-only React view that combines the workflow picker, a read-only terminal, a recorder footer, menu buttons parsed from the xterm buffer, and `speechSynthesis` playback.

**Tech Stack:** FastAPI, asyncio subprocess, faster-whisper (external Python), React, zustand, xterm.js, MediaRecorder, Web Speech API, vitest, pytest.

**Spec:** `docs/superpowers/specs/2026-10-28-harness-canvas-phone-voice-design.md`

## Global Constraints

- Run tests only via `scripts/test.sh` (backend, from the repo root, paths relative to `backend/`) and `scripts/test-web.sh`. Never bare pytest or vitest.
- Ports: backend 7440, Vite 7441.
- Commit after every task with the message the task gives. Branch `feat/phone-voice`. `main` is protected, so integrate through a PR that the owner merges.
- UI claims are verified by the owner through eyeball tasks, filed after the commit (Task 9).
- Owner-only: the voice, key and reply-list routes use `require_owner`, which accepts the owner cookie and the phone's remote sign-in. The operator token gets 403.
- The reply-capture route accepts only the workflow's own operator token (`require_same_slug()`, kind `operator`).
- Limits:
  - clip ≤ 10 MB;
  - recording stops at 5 minutes;
  - transcription timeout 60 s;
  - one clip in flight per workflow (a second gets 409);
  - the last 20 replies are kept in memory per workflow.
- Audio goes to a 0600 temp file only for the length of the request, and is deleted after it, success or failure. Transcripts are not stored by the backend.
- The text goes in as a bracketed paste: `\x1b[200~` + text + `\x1b[201~` + `\r`. Before wrapping, strip control characters except `\n` and `\t`, and strip any `\x1b`.
- Keys a choice tap may send: `"1"`–`"9"` and `"esc"` (`\x1b`). Nothing else.
- The Telegram line is exactly `Reply from <slug>` and never contains reply text.
- Notable reply causes: `owner` (voice, key, or a `telegram` wake), `guard`, `waiting_input`, and a `ticket` wake whose value has `event == "live"`. All other causes are silent.
- Transcriber defaults:
  - `voice_python = ~/.local/share/eyeball-voice/bin/python`
  - `voice_model = "Systran/faster-whisper-large-v3"`
  - `voice_device = "cuda"`
  - `voice_compute_type = "float16"`
  - `voice_expect_language = "it"`
  - `voice_fallback_language = "en"`
  - the model loads from the HF cache only (`HF_HUB_OFFLINE=1`).
- Phone width: `(max-width: 640px)`.

## Review Focus

1. **A transcript containing `\x1b[201~` or other escapes.** It must stay inside the paste and never end it early. Pinned in Task 2.
2. **A Stop hook that fails** (backend down, malformed transcript). It must exit 0 quickly and never block or break the operator's session. Pinned in Task 4.
3. **The worker process dying or hanging mid-clip.** The route answers 502 or 504, the next clip starts a fresh worker, and the temp file is gone. Pinned in Task 1.
4. **A reply posted with another workflow's operator token, or with the owner token.** It is refused. Pinned in Task 3.
5. **A menu parse on a screen that only mentions numbers** (for example "1. Install" in the operator's prose). Buttons appear only for a real Claude Code selection menu, one with a `❯` cursor line among consecutive numbered lines at the bottom of the screen. Pinned in Task 7.

---

### Task 1: The transcriber

**Files:**
- Create: `backend/app/voice/__init__.py`, `backend/app/voice/worker.py` (runs under the voice Python), `backend/app/voice/transcriber.py`
- Modify: `backend/app/config.py` (the six `voice_*` settings above, plus `voice_timeout_s: float = 60.0`)
- Test: `backend/tests/voice/test_transcriber.py`, using a fake worker script that speaks the same protocol

**Interfaces:**
- Produces:
  - `class TranscribeError(Exception)`
  - `class Transcriber(settings, *, argv: list[str] | None = None)`. `argv` overrides the worker command in tests.
    - `async transcribe(path: Path) -> str`: returns the stripped text, `""` for silence.
    - Raises `TranscribeError("transcriber timed out")` after `voice_timeout_s`, killing the worker so the next call starts fresh.
    - Raises `TranscribeError("transcriber failed: <first line of the worker's error>")` on a worker error or exit.
    - `async aclose()`.
  - Protocol: one JSON line per request on stdin, `{"path": "...", "expect": "it", "fallback": "en"}`, and one JSON line back, `{"text": "..."}` or `{"error": "..."}`.
  - The worker starts on the first call and stays loaded. Calls are serialised by an `asyncio.Lock`.
  - The worker command is `[voice_python, "-I", <abs path of worker.py>, --model, …, --device, …, --compute-type, …]`, with env `HF_HUB_OFFLINE=1`.
  - Language rule, in `worker.py`: if `expect` is set, transcribe once. If the detected language is not `expect` and `fallback` is set, transcribe again with `language=fallback`. Join the segments' text.

- [ ] **Step 1: Failing tests.** All run against a fake worker, a tiny Python script in `tests/voice/` that echoes `{"text": "ciao " + basename}` or misbehaves on demand:
  - `test_transcribe_returns_text`
  - `test_worker_started_once_for_two_calls`, which asserts the fake's pid is unchanged
  - `test_timeout_kills_worker_and_next_call_restarts`, with the fake sleeping and `voice_timeout_s=0.2`
  - `test_worker_error_raises_with_message`
  - `test_worker_exit_raises_and_restarts`
- [ ] **Step 2: Run** `scripts/test.sh tests/voice`. Expected: FAIL (ImportError).
- [ ] **Step 3: Implement** `transcriber.py` and `worker.py`. `worker.py` imports `faster_whisper` only inside `main()`, so the tests never need it.
- [ ] **Step 4: Run** `scripts/test.sh`. Expected: PASS.
- [ ] **Step 5: Commit**: `feat: local transcriber worker for voice clips`

### Task 2: Voice and key routes

**Files:**
- Create: `backend/app/api/voice.py`
- Modify: `backend/app/main.py` (`app.state.transcriber`, the router, `aclose` on shutdown)
- Test: `backend/tests/api/test_voice_api.py`

**Interfaces:**
- Consumes:
  - `Transcriber`
  - `app.state.operator.process(slug)`, which returns `PtyProcess | None` with `.write(bytes)`
- Produces:
  - `paste_bytes(text: str) -> bytes`, following the Global Constraints rule.
  - `POST /api/workflows/{slug}/operator/voice` (owner). Multipart field `audio`, where `.webm`, `.mp4`, `.m4a`, `.ogg` and `.wav` are accepted by content type or name. Behaviour:
    - 409 `"the operator is not running"` when no process;
    - 413 over 10 MB;
    - 409 `"a clip is already being transcribed"` while one is in flight for that slug;
    - 502 or 504 on a `TranscribeError`;
    - `{"text": ""}` and nothing written when the text is empty;
    - otherwise write `paste_bytes(text)` and return `{"text": text}`.
  - `POST /api/workflows/{slug}/operator/key` (owner), body `{"key": "1"…"9" | "esc"}`. It writes one byte and returns 204. Any other key gets 422, and no process gets 409.

- [ ] **Step 1: Failing tests:**
  - **Pasting:**
    - `test_paste_wraps_and_submits`, which asserts `paste_bytes("ciao") == b"\x1b[200~ciao\x1b[201~\r"`;
    - `test_paste_strips_escapes`, which asserts that input `"a\x1b[201~b\x07c\n"` gives `b"\x1b[200~a[201~bc\n\x1b[201~\r"`.
  - **The voice route:**
    - `test_voice_types_into_pty`, using a fake process that records writes and a fake transcriber;
    - `test_voice_empty_writes_nothing`;
    - `test_voice_too_big_413`;
    - `test_voice_concurrent_409`;
    - `test_voice_not_running_409`;
    - `test_voice_operator_token_403`;
    - `test_voice_temp_file_deleted_on_success_and_error`, which asserts the temp directory is empty.
  - **The key route:**
    - `test_key_digit_and_esc`;
    - `test_key_rejects_other_422`;
    - `test_key_operator_token_403`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Write temp files in a 0700 directory under `settings.tokens_dir / "voice"`, created at startup, with `os.open` mode 0600.
- [ ] **Step 4: Run** `scripts/test.sh`. Expected: PASS.
- [ ] **Step 5: Commit**: `feat: owner sends voice clips and menu keys to the operator`

### Task 3: Replies, their causes, and the buzz

**Files:**
- Create: `backend/app/operator/replies.py`
- Modify:
  - `backend/app/api/operator.py`: the reply routes, plus noting the wake cause in `_channel_acks` after a successful `delivered`;
  - `backend/app/main.py`: `app.state.replies`;
  - `backend/app/api/voice.py`: after a successful paste or key write, call `replies.note_cause(slug, "owner")`, with a test in `test_voice_api.py`.
- Test: `backend/tests/operator/test_replies.py`, `backend/tests/api/test_reply_api.py`

**Interfaces:**
- Produces:
  - `class ReplyService(bus, telegram, *, keep=20, clock=time.time)`.
    - `note_cause(slug, cause: str)`. The set of causes noted since the last reply accumulates.
    - `note_wake(slug, port: str, value: object)` maps a wake to a cause:
      - `telegram` → `owner`;
      - `guard` → `guard`;
      - `waiting_input` → `waiting_input`;
      - `ticket` with `value["event"] == "live"` → `ticket_live`;
      - anything else → `silent`.
    - `async add(slug, text) -> dict`. It returns `{"id": int, "at": float, "text": str, "notable": bool, "causes": [...]}`, where `notable` means any cause in `{owner, guard, waiting_input, ticket_live}`. It then clears the causes and keeps the newest 20.
      - When `notable`, it publishes `{"type": "operator_reply", "reply": row}` on `bus` keyed by `slug`, and calls `await telegram.send(f"Reply from {slug}", slug=slug)`, catching `NotPaired` and any `TelegramError` with a log line.
    - `list(slug) -> list[dict]`, newest last.
  - `POST /api/workflows/{slug}/operator/reply`: operator token of that slug only. Body `{"text": str}`, at most 100,000 characters. Returns 204.
  - `GET /api/workflows/{slug}/operator/replies` (owner) returns `list[dict]`.
  - In `_channel_acks`, after `mark_delivered` returns `True`, fetch `run_store.wake_get(id)` and call `replies.note_wake(slug, row["port"], json.loads(row["value_json"] or "null"))`.

- [ ] **Step 1: Failing tests:**
  - `test_owner_cause_is_notable_and_buzzes`, with a fake telegram that records `send`;
  - `test_run_end_wake_is_silent_no_buzz_no_publish`;
  - `test_ticket_live_notable_returned_silent`;
  - `test_causes_cleared_after_reply`;
  - `test_keeps_last_20`;
  - `test_buzz_text_never_contains_reply`;
  - `test_not_paired_is_ignored`;
  - `test_reply_route_operator_same_slug_only`, where another slug's token gets 403 and the owner token gets 403;
  - `test_replies_list_owner_only`;
  - `test_delivered_ack_notes_wake_cause`, which drives `_channel_acks` with a delivered frame for a `guard` wake, as the existing channel tests do.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test.sh`. Expected: PASS.
- [ ] **Step 5: Commit**: `feat: operator replies with causes, Telegram buzz for the ones that need the owner`

### Task 4: The Stop hook and the language rule

**Files:**
- Create: `backend/app/operator/reply_hook.py`
- Modify:
  - `backend/app/operator/files.py`: `write_settings` gains `hooks.Stop`;
  - `backend/app/operator/service.py`: pass the mcp.json path to `write_settings`;
  - `.claude/skills/operator/SKILL.md`.
- Test: `backend/tests/operator/test_reply_hook.py`, `backend/tests/operator/test_files.py`

**Interfaces:**
- Consumes: Task 3's `POST …/operator/reply`.
- Produces:
  - **`write_settings(dir, mode, tokens_dir, tickets_dir, perm, *, mcp_config: Path, python: Path)`** adds
    `"hooks": {"Stop": [{"hooks": [{"type": "command", "command": <cmd>, "timeout": 10}]}]}`.
    `<cmd>` is `PYTHONPATH=<BACKEND> <python> -m app.operator.reply_hook <mcp_config>`, every path `shlex.quote`d.
  - **`reply_hook.main(argv, stdin, post)`**:
    - It reads the Stop hook JSON from stdin.
    - The text is `last_assistant_message` if present. Otherwise it reads `transcript_path` (JSONL): the text blocks of the assistant entries after the last real user entry, joined with blank lines. Tool-result user entries don't count as user entries.
    - It reads `HARNESS_API`, `HARNESS_OPERATOR_TOKEN` and `HARNESS_SLUG` from the mcp.json `env`.
    - It posts with a 5-second timeout.
    - It always exits 0. Every exception is swallowed after one stderr line.
    - It posts nothing for an empty text, or when `stop_hook_active` is true.
  - **`SKILL.md`** gets two lines under "## Wake kinds" (or a new "## Talking with the owner"): the owner may speak to you by voice in Italian, English or both, and the text arrives typed into your session; always answer in English.

- [ ] **Step 1: Failing tests:**
  - `test_hook_posts_last_assistant_message`;
  - `test_hook_reads_transcript_when_field_missing`, with a fixture JSONL of a user turn, an assistant tool_use, a user tool_result and a final assistant text, which expects only the assistant text after the last real user message;
  - `test_hook_exits_zero_when_backend_down`, where the fake post raises;
  - `test_hook_skips_when_stop_hook_active`;
  - `test_settings_have_stop_hook_with_quoted_paths`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Use `httpx` for the post; it is installed in the operator's MCP venv.
- [ ] **Step 4: Run** `scripts/test.sh`. Expected: PASS.
- [ ] **Step 5: Commit**: `feat: the operator's Stop hook reports each reply`

### Task 5: The phone layout

**Files:**
- Create: `frontend/src/components/phone/PhoneView.tsx`, `frontend/src/components/phone/usePhone.ts`
- Modify:
  - `frontend/src/App.tsx`: at phone width, render `PhoneView` unless the owner chose the canvas;
  - `frontend/src/components/TerminalPane.tsx`: a read-only mode and the screen callback;
  - `frontend/src/theme.css`.
- Test: `frontend/src/test/PhoneView.test.tsx`

**Interfaces:**
- Produces:
  - **`usePhone(): { phone: boolean, view: "phone" | "canvas", setView(v) }`**:
    - `phone` comes from `matchMedia("(max-width: 640px)")`;
    - `view` is remembered in `localStorage` under `harness.phoneView`, inside try/catch, defaulting to `"phone"`.
  - **`TerminalPane`** gains three props: `readOnly?: boolean`, `fill?: boolean` and `onScreen?: (lines: string[]) => void`.
    - `readOnly` sends no `onData` input and hides the soft keyboard: `term.textarea.readOnly = true`, `inputmode="none"`.
    - `fill` fills its container instead of floating.
    - `onScreen` is called after writes, throttled to 150 ms, with the visible viewport rows.
  - **`PhoneView`** has:
    - the existing `WorkflowPicker` at the top, plus a "Canvas" switch;
    - the `TerminalPane` with `readOnly` and `fill`;
    - a footer slot for Tasks 6–8;
    - when the operator is not running, the existing Start control from the operator store.

- [ ] **Step 1: Failing tests:**
  - `test_phone_width_shows_phone_view`, with `matchMedia` mocked;
  - `test_canvas_switch_remembered`;
  - `test_readonly_pane_sends_no_input`;
  - `test_start_shown_when_not_running`.
- [ ] **Step 2: Run** `scripts/test-web.sh`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test-web.sh`. Lint and build must be clean. Expected: PASS.
- [ ] **Step 5: Commit**: `feat(ui): phone layout with the operator pane full screen`

### Task 6: The recorder footer

**Files:**
- Create: `frontend/src/components/phone/Recorder.tsx`, `frontend/src/components/phone/recorder.ts` (a state machine over `MediaRecorder`)
- Modify: `frontend/src/api/client.ts` (`sendVoice(slug, blob) -> {text}`, `sendKey(slug, key)`), `PhoneView.tsx`, `theme.css`
- Test: `frontend/src/test/Recorder.test.tsx`

**Interfaces:**
- Produces:
  - **States:** `idle → recording (timer) → review (Discard | Play | Send) → sending → idle`. Sending shows "sent: "…"" or "nothing heard". A failure goes back to `review` with the error, and the clip is kept.
  - **Limits:** recording auto-stops at 5:00 and goes to `review`.
  - **Disabled states:** the record button is disabled with "HTTPS is needed for the microphone" when `!window.isSecureContext`, and with "the operator is not running" when it isn't.
  - **Mime type:** the first supported of `audio/webm;codecs=opus`, `audio/mp4` and `audio/webm`.
  - **`Recorder` props:** `{ slug, running: boolean, before?: () => Promise<void> }`. Task 7 uses `before` to send Esc first.

- [ ] **Step 1: Failing tests,** with `MediaRecorder` and `getUserMedia` mocked:
  - `test_tap_records_and_shows_timer`;
  - `test_stop_goes_to_review_nothing_uploaded`, which asserts `sendVoice` is not called;
  - `test_send_shows_heard_text`;
  - `test_send_failure_keeps_clip`;
  - `test_discard_returns_idle`;
  - `test_insecure_context_disables`;
  - `test_auto_stop_at_five_minutes`, with fake timers.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.** Play uses an `<audio>` element on an object URL, which is revoked on discard or send.
- [ ] **Step 4: Run** `scripts/test-web.sh`, lint and build. Expected: PASS.
- [ ] **Step 5: Commit**: `feat(ui): record, review and send a voice clip`

### Task 7: Menu buttons

**Files:**
- Create: `frontend/src/components/phone/menu.ts`, `frontend/src/components/phone/Choices.tsx`
- Modify: `PhoneView.tsx` (when a menu is on screen, `Choices` replaces `Recorder`)
- Test: `frontend/src/test/menu.test.ts`, `frontend/src/test/Choices.test.tsx`

**Interfaces:**
- Consumes: `TerminalPane.onScreen`, `sendKey`, `Recorder`'s `before`.
- Produces:
  - **`parseMenu(lines: string[]): { key: string, label: string }[] | null`** parses the last block of at least 2 consecutive lines matching `^\s*(❯\s*)?(\d)\.\s+(.+?)\s*$`, where:
    - exactly one line carries `❯`;
    - the block's last line is within the bottom 8 non-empty rows;
    - keys run `1..n` in order.

    A line wrapped from the previous choice, indented and not numbered, is appended to that choice's label.
  - **`Choices`** shows one button per choice (`key`, `label`), plus **Esc** and **Say it**.
    - A tap calls `sendKey(slug, key)`.
    - Say it opens the `Recorder` with `before = () => sendKey(slug, "esc")`.

- [ ] **Step 1: Failing tests:**
  - **`parseMenu`:**
    - `test_parses_permission_menu`, using a fixture of the three-choice permission prompt from the mockup;
    - `test_ignores_numbered_prose_without_cursor`;
    - `test_ignores_menu_scrolled_far_up`;
    - `test_joins_wrapped_label`.
  - **`Choices`:**
    - `test_tap_sends_key`;
    - `test_say_it_sends_esc_before_voice`;
    - `test_menu_replaces_recorder`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test-web.sh`, lint and build. Expected: PASS.
- [ ] **Step 5: Commit**: `feat(ui): answer the operator's menus with buttons`

### Task 8: The reply banner and speech

**Files:**
- Create:
  - `frontend/src/components/phone/Replies.tsx`;
  - `frontend/src/components/phone/speech.ts`, which splits text into spoken parts and drives `speechSynthesis`.
- Modify:
  - `frontend/src/api/client.ts`: `replies(slug)`;
  - `frontend/src/api/ws.ts`: `connectReplies(slug, onReply, onReconnect)` on the workflow socket, filtering `type === "operator_reply"`;
  - `PhoneView.tsx` and `theme.css`.
- Test: `frontend/src/test/speech.test.ts`, `frontend/src/test/Replies.test.tsx`

**Interfaces:**
- Produces:
  - **`speakParts(markdown: string): ({ say: string } | { pause: "code" | "table", n: number })[]`:**
    - Fenced code blocks become `{pause: "code", n}`, spoken as "See code block N."
    - Markdown tables (consecutive `|` rows) become `{pause: "table", n}`, spoken as "See table N."
    - Inline markdown symbols are stripped from what is said.
  - **`Replies`:**
    - On mount it fetches `replies(slug)`.
    - A "New reply · ▶ Listen" banner shows for the newest notable reply not yet heard. Heard ids live in `localStorage` under `harness.heard.<slug>`, inside try/catch.
    - Listen speaks with `lang "en-US"`, starting only from the tap.
    - At each pause it stops and shows Continue.
    - Replay, Skip and Close are always available. Skip moves to the next part, Close cancels and marks the reply heard.
    - Live replies arrive via `connectReplies`. A reconnect refetches.

- [ ] **Step 1: Failing tests:**
  - **`speakParts`:**
    - `test_parts_code_block_pause`;
    - `test_parts_table_pause`;
    - `test_parts_strip_markdown`.
  - **`Replies`,** with `speechSynthesis` mocked:
    - `test_banner_for_unheard_notable_only`;
    - `test_listen_starts_only_on_tap`;
    - `test_continue_after_code_pause`;
    - `test_close_marks_heard`;
    - `test_live_reply_shows_banner`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test-web.sh`, lint and build. Expected: PASS.
- [ ] **Step 5: Commit**: `feat(ui): hear the operator's replies on the phone`

### Task 9: Docs, eyeballs, and the live check (local session only)

**Files:**
- Modify: `README.md` (a "Talking to the operator from the phone" section), `CLAUDE.md` ("Current work"), `docs/superpowers/followups.md`

- [ ] **Step 1: README.** Cover:
  - what the phone view does;
  - that it needs `tailscale serve --https=7443 7440` and a frontend build;
  - the `voice_*` settings and their defaults, pointing at Eyeball's GPU environment;
  - that the operator must be restarted once so it gets the Stop hook;
  - that the Telegram buzz is a fixed line;
  - that replies are kept in memory only.
- [ ] **Step 2: Run** `scripts/test.sh` and `scripts/test-web.sh`. Expected: PASS.
- [ ] **Step 3: Commit**: `docs: phone voice setup`
- [ ] **Step 4: Eyeballs** (controller, after the commit; feature `phone-voice`; one per claim):
  - the phone view layout;
  - recording, then review, then send, with the heard text;
  - the menu buttons answering a real permission prompt;
  - the reply banner and the Telegram buzz for a voice turn;
  - no buzz for a run_end wake;
  - Listen reading in English and pausing at a code block.
- [ ] **Step 5: Benchmark.** When the owner confirms the first spoken message answered in full on the phone, report the elapsed time from 2026-10-28T15:44:42Z (memory `voice-benchmark`).
