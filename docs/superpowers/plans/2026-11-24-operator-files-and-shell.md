# Operator files, shell handoff and device approval: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give the Operator two handoffs to the owner, a file shown in TeamAI and a command run in a terminal window as the owner. Let the Display node render HTML. Make every remote device need the owner's approval.

**Architecture:**

- **Handed files.** The Operator's stdio MCP server already runs as `harness-operator`. It reads the file itself and posts the bytes to a new per-workflow file store in `data/`. The canvas lists the files and opens them in floating windows.
- **Devices.** A `DeviceStore` in the token folder gates owner sign-in from any request that isn't from this machine. The check sits in `app/api/identity.py`, so every route and WebSocket inherits it.
- **Shell handoffs.** A `HandoffService` holds handed commands in memory. Each one gets a PTY only after a bare Enter arrives over its WebSocket. A shell lock (password, unlocks, failure counters) gates remote devices, as in eyeball.

**Tech Stack:** FastAPI, asyncio, `pty` (via the existing `app.operator.launcher.Launcher`), `hashlib.scrypt`; React 19, zustand, xterm 5. There's one new npm dependency, `qrcode-generator@1.4.4`.

**Spec:** `docs/superpowers/specs/2026-11-24-operator-files-and-shell-design.md`. Prior art for the shell and the devices is eyeball: `/media/dev/eyeball_tracker/docs/terminal.md`, `docs/interactive-commands.md`, `docs/remote-access.md` ("Approving devices") and `docs/security.md`. Where this plan and the spec are silent, copy eyeball's behaviour.

## Global Constraints

- **Tests.** Run tests only through `scripts/test.sh <path relative to backend/>` and `scripts/test-web.sh <path relative to frontend/>`. Never run bare pytest or vitest. Full backend runs use `WORKERS=1`.
- **Ports and the owner's backend.** The backend is on 7440 and Vite on 7441. Never restart the owner's backend on 7440, and never use sudo.
- **CHANGELOG.** Every user-visible change adds one plain-language line to `CHANGELOG.md` under `## [Unreleased]`, in the same commit.
- **The repo is public.** No real hosts, IPs or secrets go in tests or docs. Use `192.0.2.x`, `example.ts.net` and `owner@example.com`.
- **Frontend changes.** Run `cd frontend && npm run build` after them. The owner uses the built `frontend/dist`.
- **Commits** end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `config/models.yaml`.
- **Caps from the spec:**
  - file 2 MB (`2 * 1024 * 1024` bytes);
  - 50 files per workflow;
  - `html` value 2 MB;
  - `command` 4096 characters, `reason` 300;
  - a waiting handoff expires after 1 hour;
  - 10 handoff sessions;
  - 40 output lines kept;
  - an unlock ends after 10 minutes idle or 30 s with the page hidden;
  - 5 wrong passwords per device, 20 per rolling hour per host;
  - pair code works once and lasts 10 minutes;
  - password at least 8 characters;
  - a device returning after 10 minutes of silence is marked.
- **Accepted file kinds**, by extension, case-insensitive:
  - `md`: `.md`;
  - `html`: `.html`, `.htm`;
  - `image`: `.png`, `.jpg`, `.jpeg`, `.webp`, `.gif`;
  - `text`: any other file whose bytes decode as UTF-8.
- **"From this machine"** is `app.api.identity.from_this_machine(conn)` and nothing else.
- **No phone-web UI** for Files, the shell, or Devices. Phone web is basic on purpose; the paid app comes later. The only phone behaviours are the ones a task names.

## Review Focus

1. **A pending or unknown device.** Any request through `tailscale serve` (so carrying `X-Forwarded-For`) with a good owner cookie, from a device that isn't allowed, reaches no `/api` route and no `/ws` socket. That includes the Operator terminal socket and the run socket, not only the new routes. *Pinned in Task 5.*
2. **Keystrokes at the Enter prompt.**
   - A pasted `ls\r` arrives as one frame.
   - A client sends `\r\n` or `\n`.
   - Keystrokes arrive before the prompt was drawn.
   
   None of these may run the command. Only a frame sequence that reaches the prompt with an empty line and then a lone Enter (`\r` or `\n`) runs it. *Pinned in Task 8.*
3. **A `cwd` that escapes the home through a symlink,** or a `cwd` that doesn't exist, is refused at handoff time, not when Enter is pressed. *Pinned in Task 8.*
4. **A handed path that isn't a regular file.** A FIFO, `/dev/zero`, a directory or a 3 GB file must not hang or exhaust the MCP server. Check `stat` first and read at most cap + 1 bytes. *Pinned in Task 3.*
5. **HTML that tries to leave its frame.** A page with `<meta http-equiv="refresh">`, `window.top.location=`, a `<form target="_top">` or `fetch()` stays inside its frame and reaches nothing. The iframe's `sandbox` is exactly `allow-scripts`, and the CSP meta is the first element of `<head>`. *Pinned in Task 1.*

---

### Task 1: The Display node renders HTML

**Files:**
- Modify: `backend/app/nodes/builtin/display.py`
- Create: `frontend/src/components/HtmlFrame.tsx`
- Modify: `frontend/src/components/DisplayWindow.tsx`, `CHANGELOG.md`, `docs/guide/node-library.md`
- Test: `backend/tests/nodes/test_display.py` (create if absent, else extend), `frontend/src/test/HtmlFrame.test.tsx`, `frontend/src/test/DisplayWindow.test.tsx` (extend)

**Interfaces:**
- Produces:
  - `HTML_MAX = 2 * 1024 * 1024` in `display.py`;
  - `export default function HtmlFrame({ html, title }: { html: string; title: string })`, which Task 4 reuses;
  - `export function withCsp(html: string): string` in `HtmlFrame.tsx`.

- [ ] **Step 1: Backend tests** in `tests/nodes/test_display.py`:
  - `test_html_is_a_port_like_markdown`. The input ports are `markdown`, `html` and `clip`. `markdown` and `html` are both required, and `clip` is not.
  - `test_html_over_the_cap_fails_the_node`. With `buttons=[]` and an `html` of `HTML_MAX + 1` characters, `run` raises an error whose message contains `2 MB`.
  - `test_html_only_display_fires`. Use the scheduler test helpers already used for display or picker tests. A Display whose only wired input is `html` fires when a value reaches `html`.
  - `test_markdown_only_display_still_fires`. The same check for `markdown`, so existing workflows don't change.
- [ ] **Step 2:** Run `scripts/test.sh tests/nodes/test_display.py`. They should FAIL.
- [ ] **Step 3: Implement.**
  - Add `Port("html", "text")` after `markdown`, and add the cap check at the start of `run`, whether or not `buttons` is set.
  - Extend `description` with one sentence: "Wire an HTML page into `html` to show it rendered, closed off from TeamAI and with no network; inline everything it needs."
- [ ] **Step 4: Web tests** in `HtmlFrame.test.tsx`:
  - the rendered `iframe` has `sandbox` equal to `"allow-scripts"` exactly, and a `srcdoc`;
  - `withCsp('<html><head><title>x</title></head><body>hi</body></html>')` puts `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data: blob:; font-src data:">` as the first child of `<head>`;
  - `withCsp('<p>bare</p>')` with no `<head>` still starts with that meta;
  - in `DisplayWindow.test.tsx`, a last run whose inputs hold both `markdown` and `html` shows the markdown first, then the frame.
- [ ] **Step 5: Implement `HtmlFrame` and `withCsp`.** `withCsp` inserts the meta right after `<head ...>` when there is one. Otherwise it prepends `<head>` plus the meta. In `DisplayWindow`, read `last.inputs.html` through the same blob path as `markdown`, and render `<HtmlFrame>` under the markdown. The Picker wait path keeps the markdown prompt, and the frame shows below it.
- [ ] **Step 6:** Run `scripts/test-web.sh src/test/HtmlFrame.test.tsx src/test/DisplayWindow.test.tsx` and the backend test. Both should PASS. Then `npm run build`.
- [ ] **Step 7: Docs and CHANGELOG.**
  - In `node-library.md`'s Display entry, add the `html` input, the 2 MB cap, and "no network, inline everything".
  - CHANGELOG, Added: "The Display node shows an HTML page wired into its new `html` input, closed off from TeamAI and with no network."
  - CHANGELOG, Changed: "A Display node's HTML is capped at 2 MB."
- [ ] **Step 8: Commit** `feat(display): an html input renders a sandboxed page`.

### Task 2: The handed-files store and API

**Files:**
- Create: `backend/app/operator/handed.py`, `backend/app/api/handed.py`
- Modify: `backend/app/main.py` (state and router)
- Test: `backend/tests/api/test_handed_api.py`, `backend/tests/operator/test_handed.py`

**Interfaces:**
- Produces:
  - `class HandedFiles(root: Path)`, where `root` is `settings.data_dir / "handed"`, with these methods:
    - `put(slug, path: str, title: str, data: bytes) -> dict`;
    - `list(slug) -> list[dict]`, newest first;
    - `content(slug, id) -> tuple[dict, bytes]`;
    - `remove(slug, id) -> bool`.
  - Each entry dict is `{"id", "title", "path", "kind", "size", "handed_at"}`. `kind` is one of `md|text|html|image`. `handed_at` is epoch seconds.
  - `kind_of(path: str, data: bytes) -> str | None`.
  - `FILE_MAX = 2 * 1024 * 1024` and `KEEP = 50`.
  - Routes, all under the existing `/api` prefix:
    - `POST /api/workflows/{slug}/files` with body `{"path", "title"?, "content_b64"}`. Allowed for the owner, or for the operator bound to `slug`, in any mode. It returns the entry with 201. It publishes `{"type": "file_handed", "file": entry}` on `app.state.workflow_bus` under `slug`.
    - `GET /api/workflows/{slug}/files`: same-slug read.
    - `GET /api/workflows/{slug}/files/{id}`: the raw bytes, with `Content-Type` from the kind (`text/markdown; charset=utf-8`, `text/plain; charset=utf-8`, `text/html; charset=utf-8`, or the image type) and `Content-Disposition: attachment` for `html` (*ruling: an HTML file is never served as a page on TeamAI's origin; the window reads it and renders it through `HtmlFrame`*).
    - `DELETE /api/workflows/{slug}/files/{id}`: owner only.
    - `X-Content-Type-Options: nosniff` on every response.

- [ ] **Step 1: Store tests**, in `tests/operator/test_handed.py`:
  - `test_put_then_list_newest_first`.
  - `test_same_path_replaces_and_moves_to_top`. After that there is one entry, its `handed_at` is newer, and the content is new.
  - `test_keep_drops_the_oldest_past_50`.
  - `test_kind_of`:
    - `a.md` → `md`, `A.HTM` → `html`, `x.webp` → `image`;
    - `notes.log` with UTF-8 bytes → `text`;
    - `blob.bin` with bytes `b"\xff\xfe\x00"` → `None`.
  - `test_survives_a_new_instance`. The index and blobs persist under `root/<slug>/`.
  - `test_files_are_0600_and_dirs_0700`.
- [ ] **Step 2: API tests**, in `tests/api/test_handed_api.py`:
  - `test_operator_hands_a_file_in_monitor_mode`: 201.
  - `test_operator_of_another_workflow_is_refused`: 403.
  - `test_over_2_mb_is_413`, with a message naming the cap.
  - `test_unknown_kind_is_415`, with a message listing `md, text, html, png, jpg, jpeg, webp, gif`.
  - `test_html_is_served_as_attachment_with_nosniff`.
  - `test_operator_cannot_delete`: 403.
  - `test_handing_publishes_file_handed`. Subscribe to `workflow_bus` and read the message.
- [ ] **Step 3:** Run both files. They should FAIL.
- [ ] **Step 4: Implement.**
  - Storage layout: `root/<slug>/index.json` plus `root/<slug>/<id>`. The id is `secrets.token_hex(8)`.
  - Writes are atomic: write a temp file, then `os.replace`.
  - Slugs are checked with the existing workflow-slug validator used by the other `/api/workflows/{slug}` routes.
- [ ] **Step 5:** Run them again. They should PASS.
- [ ] **Step 6: Commit** `feat(operator): a per-workflow store of files handed to the owner`. There's no CHANGELOG line yet, because nothing is visible until Task 4.

### Task 3: The `show_file` MCP tool and the behaviour rule

**Files:**
- Modify: `backend/app/operator/mcp_server.py` (`TOOLS`, `tool_show_file`), `backend/app/operator/files.py` (`_ALLOW`), `.claude/skills/operator/SKILL.md`
- Test: `backend/tests/operator/test_mcp_show_file.py`

**Interfaces:**
- Consumes: `POST /api/workflows/{slug}/files` (Task 2) and `FILE_MAX`.
- Produces: the tool `show_file(path: str, title: str | None = None)`, which returns the entry. Its `TOOLS` row has `is a write tool = False`, so it is listed in monitor mode. `"mcp__harness__show_file"` is added to `_ALLOW`.

- [ ] **Step 1: Tests.** Drive `HarnessMcp` with an `httpx.MockTransport`, as the existing MCP tests do.
  - `test_reads_and_posts_base64`.
  - `test_relative_path_is_refused`. The message says to give an absolute path.
  - `test_fifo_is_refused_without_blocking`. Make one with `os.mkfifo`. The tool returns an error within 1 s naming "not a regular file".
  - `test_dev_zero_is_refused`.
  - `test_directory_is_refused`.
  - `test_over_cap_is_refused_before_reading`. Use a sparse file of `FILE_MAX + 1` bytes made with `truncate`. Assert that no POST was made.
  - `test_listed_in_monitor_mode`.
  - `test_title_defaults_to_the_file_name`.
- [ ] **Step 2:** Run the tests. They should FAIL.
- [ ] **Step 3: Implement.**
  - Call `os.stat(path)` and require `stat.S_ISREG`. Check the size against `FILE_MAX`.
  - Open with `O_NONBLOCK` and read at most `FILE_MAX + 1` bytes. If more came, refuse.
  - The tool description says: "Show the owner a file you wrote: it opens in TeamAI's Files, where they can read it without sudo. Use it whenever you refer to a file for the owner to read, instead of printing its path. Markdown, text, HTML (rendered with no network) or an image, up to 2 MB."
- [ ] **Step 4: The behaviour rule.** Add a short section to `.claude/skills/operator/SKILL.md`, "Showing the owner a file": "When you refer to a file you wrote or want the owner to read, call `show_file` with its absolute path. Never print a path or a `sudo cp` for the owner to copy. Your home is closed to them."
  - Check whether OpenCode and Codex Operators load this skill. Find where each one's instructions come from (`backend/app/operator/agents/`). If one doesn't, add the same sentence to that instruction text.
  - *Ruling: the rule lives in the skill for every kind that loads it.*
- [ ] **Step 5:** Run the tests. They should PASS.
- [ ] **Step 6: Commit** `feat(operator): show_file hands the owner a file it wrote`.

### Task 4: The Files button and file windows

**Files:**
- Create: `frontend/src/components/files/FilesButton.tsx`, `FilesModal.tsx`, `FileWindow.tsx`, `frontend/src/store/handed.ts`
- Modify: `frontend/src/components/TopBar.tsx` (left of Settings), `frontend/src/api/client.ts`, `frontend/src/api/ws.ts` (a `connectHanded` mirroring `connectReplies`), `CHANGELOG.md`, `docs/guide/operator.md`
- Test: `frontend/src/test/Files.test.tsx`

**Interfaces:**
- Consumes: Task 2's routes and the `file_handed` message; `HtmlFrame` from Task 1; `Markdown`; `FloatingWindow`.
- Produces: `useHanded` (zustand), with these members:
  - `files: HandedFile[]` and `open: string[]`;
  - `load(slug)`;
  - `openFile(id)`;
  - `hide(id)`, which removes the id from `open`;
  - `remove(slug, id)`, which DELETEs the file and removes it from both lists;
  - `received(file)`.

- [ ] **Step 1: Tests**, matching the approved preview (eyeball #245):
  - `Files` renders immediately before `Settings`, with a count badge when there are files and none when there are none.
  - Clicking opens a list showing title, path and kind, newest first. `Nothing handed to you yet.` shows when the list is empty.
  - Clicking an item closes the list and opens a `FloatingWindow` titled with the file's title, its subtitle the path.
  - The window has buttons `_` (title `Back to Files`) and `×` (title `Remove from Files`).
  - `_` closes the window and the file stays listed. `×` calls DELETE, and the file is gone from the list.
  - A `file_handed` message adds the file at the top and opens its window.
  - Each kind renders correctly:
    - `md` through `Markdown`;
    - `text` in a `<pre>`;
    - `image` as an `<img>` whose `src` is the file route;
    - `html` through `HtmlFrame`, with the bytes fetched as text.
  - In the phone view (`usePhone` returning true), no `Files` button renders.
- [ ] **Step 2:** Run `scripts/test-web.sh src/test/Files.test.tsx`. It should FAIL.
- [ ] **Step 3: Implement.**
  - `FileWindow` uses `FloatingWindow`. Its `onClose` is `hide`, and the `×` is an extra header button. Add an optional `actions?: ReactNode` prop to `FloatingWindow` for the extra header buttons, and give its close button the label `_` when `closeLabel="_"` is passed.
  - *Ruling: extend `FloatingWindow` with `actions` and `closeLabel`, rather than forking it.*
- [ ] **Step 4:** Run the test. It should PASS. Then run the existing `FloatingWindow` and `DisplayWindow` tests, then `npm run build`.
- [ ] **Step 5: Docs.**
  - Add a section to `operator.md`, "Files the Operator shows you", covering:
    - the tool;
    - the Files button;
    - `_` and `×`;
    - kept per workflow, 50, 2 MB;
    - a copy, not live;
    - not on the phone browser.
  - CHANGELOG, Added: "The Operator can show you a file it wrote: it opens from the new Files button, with no sudo or copying."
- [ ] **Step 6: Commit** `feat(web): Files button and windows for files the Operator shows`. Then file eyeball tasks with `feature="operator-files"` on `/?workflow=example-loop`:
  - the button and count;
  - `_` keeps the file;
  - `×` removes it;
  - an HTML file renders as a page;
  - a Display node's `html` renders (from Task 1);
  - the phone's Display window renders the `html` too.

### Task 5: Device approval, backend

**Files:**
- Create: `backend/app/devices.py`, `backend/app/api/devices.py`
- Modify:
  - `backend/app/api/identity.py`: `_resolve`, `principal`, `principal_ws`;
  - `backend/app/api/login.py`: `pair=`;
  - `backend/app/config.py`: `device_approval: bool = True`;
  - `backend/app/main.py`;
  - `backend/app/tokens.py`: the `url --remote` pair code;
  - `backend/app/codespaces/preview.py`: `_ENV`.
- Test: `backend/tests/api/test_devices.py`, `backend/tests/test_devices_store.py`, extend `backend/tests/api/test_identity.py`

**Interfaces:**
- Produces:
  - `class DeviceStore(path: Path, clock=time.time)`, where `path` is `settings.tokens_dir / "devices.json"`, mode 0600, rewritten atomically. Its methods:
    - `seen(device_id: str | None, user_agent: str, tailscale_login: str | None) -> tuple[str, str]`, which returns `(device_id, status)` and creates a pending record for an unknown or None id;
    - `allow(id, name)`, `deny(id)`, `forget(id)`, `rename(id, name)`;
    - `list() -> list[dict]`;
    - `forget_others(keep_id)`;
    - `watch(id) -> asyncio.Event`, set when the device is denied or forgotten.
  - Status is `pending|allowed|denied`. Each record holds `id, name, status, first_seen, last_seen, user_agent, tailscale_login, returned_after_silence`.
  - `class PairCodes(clock=time.monotonic)`: `mint() -> str`, valid for 600 s, and `redeem(code) -> bool`, which works once. They're kept in memory.
  - Cookie `harness_device`: `httponly`, `samesite=lax`, `path=/`, `max_age` 400 days, holding `secrets.token_urlsafe(24)`.
  - `Principal` gains `device: str | None`, set for remote owners.
  - Refusals:
    - HTTP 403 with `detail={"error": "device_pending"}` or `{"error": "device_denied"}`;
    - WebSocket close code `4409` (pending or denied) and `4410` (forgotten while open).
  - Routes, owner only:
    - `GET /api/devices`;
    - `POST /api/devices/{id}/allow` with `{"name"}`;
    - `POST /api/devices/{id}/deny`;
    - `POST /api/devices/{id}/rename` with `{"name"}`;
    - `DELETE /api/devices/{id}` (Forget);
    - `POST /api/devices/rotate`, which returns `{"remote_token"}` once and forgets every remote device but the caller's;
    - `POST /api/devices/pair-code`, which returns `{"code", "url"}`. `url` is `<base>/login?token=<remote token>&pair=<code>`. `base` comes from the request's forwarded host, if there is one, or from `{"base"}` in the body.
  - `GET /login?token=…&pair=…` with a valid code marks the device allowed, named `"Paired phone"`.

**Rulings:**

- **Pages aren't gated.** The SPA's static files hold no secrets. The gate is on `/api` and `/ws`, and the SPA shows the waiting page when it sees `device_pending` (Task 6). *Cost if wrong:* none; static assets are public in the repo.
- **What the gate covers.** It applies only when `principal.kind == "owner"` and `not from_this_machine(conn)` and `settings.device_approval`. Operator and box tokens never pass `from_this_machine` remotely today. `/hooks/*` and `/package-health/*` don't use `principal`. Before writing code, list every router mounted without `principal` and every `Principal.kind`, and put the list in the commit body.
- **Codespaces.** Codespace previews get `HARNESS_DEVICE_APPROVAL=false` in `_ENV`. Their link is a one-off token on a private GitHub-forwarded port, and nobody sits at that TeamAI to press Allow. *Cost if wrong:* a leaked preview link works without approval, as it does today.
- **`scripts/login.sh --remote`.** `app.tokens url --remote` asks the running backend for a pair code over loopback (`POST http://127.0.0.1:<settings.port>/api/devices/pair-code` with the owner token). If the backend doesn't answer, it prints the link without a code and the line "The backend is not running: this link will need Allow in Settings → Devices."
- **Lifting the gate later.** The shell-unlock gate on `allow`, `pair-code` and `rotate` is added in Task 7. In this task those routes are owner-only.

- [ ] **Step 1: Store tests**, in `tests/test_devices_store.py`:
  - `seen(None, …)` makes a pending record, and calling it again with that id returns the same one.
  - `allow`, `deny` and `forget` change the status.
  - A forget sets `watch(id)`.
  - A `last_seen` older than 600 s sets `returned_after_silence` on the next `seen`.
  - The file is mode 0600.
  - Pair codes work once and expire after 600 s, tested with an injected clock.
- [ ] **Step 2: API tests**, in `tests/api/test_devices.py`. A remote request is made with header `X-Forwarded-For: 192.0.2.10` plus the remote token cookie.
  - `test_remote_first_visit_is_pending_with_device_cookie`. `GET /api/workflows` gives 403 `device_pending` and a `harness_device` cookie is set.
  - `test_pending_device_is_refused_on_every_socket`: `/ws/workflows/<slug>`, `/ws/runs/x` and `/ws/operator/<slug>/terminal` all close with 4409. *(Review Focus 1.)*
  - `test_allowed_device_gets_through`.
  - `test_denied_device_stays_out`.
  - `test_forget_closes_an_open_socket_with_4410`.
  - `test_this_machine_never_asks`, with no forwarded headers.
  - `test_pair_code_login_allows_the_device_once`. The second use of the same code leaves the device pending.
  - `test_pair_code_from_a_remote_device_is_403_without_unlock_in_task_7`. Skip this until Task 7.
  - `test_rotate_forgets_other_remote_devices_and_keeps_the_caller`. The old remote token is then 401.
  - `test_device_approval_false_skips_the_gate`.
  - `test_hooks_and_package_health_are_not_gated`. A signed hook post with forwarded headers still gives 202.
  - `test_telegram_line_once_per_pending_device`. Use `tests/fake_telegram.py`. The text is `"A new device is waiting for approval in Settings → Devices: <user agent, cut to 80>"`, sent through `app.state.escalations.say` with the slug `"TeamAI"`.
  - *Ruling:* reuse `say`'s `[slug]` prefix with `TeamAI`.
- [ ] **Step 3:** Run them. They should FAIL. Then implement, and run them until they PASS.
- [ ] **Step 4:** Run `scripts/test.sh tests/api/test_identity.py tests/codespaces`. Existing tests that use forwarded headers with the remote token now need an allowed device. Give those tests a fixture `allowed_remote(client)` in `tests/conftest.py`, rather than turning approval off.
- [ ] **Step 5: Commit** `feat(devices): remote devices need the owner's approval`. Add these CHANGELOG lines:
  - Added: "Every device that reaches TeamAI over the network must be allowed once in Settings → Devices; this machine never asks."
  - Security: "A stolen sign-in link or token alone no longer reaches TeamAI from another device."

### Task 6: Device approval, web

**Files:**
- Create: `frontend/src/components/settings/DevicesTab.tsx`, `frontend/src/components/DeviceWaiting.tsx`, `frontend/src/components/settings/ConnectPhone.tsx`
- Modify: `frontend/src/components/settings/SettingsWindow.tsx` (tab `devices`, label `Devices`, after `Deployed`), `frontend/src/App.tsx` (a 403 `device_pending` or `device_denied` → `<DeviceWaiting>`), `frontend/src/api/client.ts`, `frontend/package.json` (`qrcode-generator` `1.4.4`, exact), `CHANGELOG.md` (no new line: Task 5's covers it), `docs/guide/settings.md`, `docs/guide/phone-access.md`, `docs/guide/security.md`
- Test: `frontend/src/test/Devices.test.tsx`

**Interfaces:**
- Consumes: Task 5's routes and error codes.

- [ ] **Step 1: Tests.**
  - The waiting page reads `Waiting for the owner` and `Allow this device in Settings → Devices on a device that is already allowed.` It polls `GET /api/workflows` every 5 s and reloads once that call succeeds. For `device_denied` it reads `This device was denied.` and doesn't poll.
  - The Devices tab lists pending devices first, each with a name field and `Allow` and `Deny` buttons. Allowed devices follow with their name, last seen, `returned after silence` when marked, and `Forget`.
  - `Rotate phone token` asks for confirmation, then shows the new token once with a copy button.
  - `Connect phone` shows a QR code (an `<svg>` or `<img>` made by `qrcode-generator`), the link text, and `Works once, for 10 minutes.`
  - A 403 from `allow`, `pair-code` or `rotate` whose detail is `shell_locked` (Task 7) shows the unlock prompt from Task 10. Here it can be a stub that shows `Unlock needed`.
- [ ] **Step 2:** Run the tests. They should FAIL. Implement, run them until they PASS, then run `npm run build`.
- [ ] **Step 3: Docs.**
  - `settings.md`: the Devices tab.
  - `phone-access.md`: first sign-in waits for Allow; `scripts/login.sh --remote` now prints a link that pairs at once while the backend runs; Rotate.
  - `security.md`: a section on device approval and what it does not cover, using the same points as eyeball's.
- [ ] **Step 4: Commit** `feat(web): Devices tab, waiting page and Connect phone`. Then file eyeball tasks with `feature="devices"`:
  - the waiting page on a second device;
  - Allow lets it in without a manual reload;
  - Forget cuts it off;
  - Connect phone's QR code pairs the phone.

### Task 7: The shell lock

**Files:**
- Create: `backend/app/shell/__init__.py`, `backend/app/shell/lock.py`, `backend/app/shell/password.py` (`python -m app.shell.password`), `scripts/shell-password.sh`, `backend/app/api/shell_lock.py`
- Modify: `backend/app/config.py` (`shell_handoff: bool = False`), `backend/app/main.py` (startup warning), `backend/app/api/devices.py` (gate), `backend/app/api/identity.py`
- Test: `backend/tests/shell/test_lock.py`, `backend/tests/api/test_shell_lock_api.py`

**Interfaces:**
- Produces:
  - `class ShellLock(tokens_dir: Path, clock=time.time, mono=time.monotonic)`, with these methods:
    - `has_password() -> bool`;
    - `set_password(pw: str)`, which refuses anything under 8 characters and ends every unlock;
    - `clear_password()`;
    - `unlock(device_id: str, pw: str) -> str`, which returns an unlock token. It raises `Locked` (bad password), `LockedOut` (device at 5), `HostLimit` (more than 20 in the last hour) or `NoPassword`;
    - `check(device_id, unlock_token) -> bool`, which also refreshes the 10-minute idle timer;
    - `touch(device_id, unlock_token)`;
    - `end(device_id)`;
    - `clear_lockout(device_id)`.
  - Storage:
    - the hash is scrypt (`n=2**14, r=8, p=1`, a 16-byte salt) in `tokens_dir/shell_password`, mode 0600;
    - the failure counters are in `tokens_dir/shell_unlock_failures.json`, mode 0600, holding per-device counts and a list of host-wide failure times;
    - a corrupt counters file refuses every remote unlock until it is deleted, as in eyeball.
  - `def shell_allowed(conn, principal, lock) -> bool`. It is true when the request is from this machine, or when the remote device is allowed and `check()` passes for the `X-Shell-Unlock` header (HTTP) or the `unlock=` query (WS).
  - Routes:
    - `POST /api/shell/unlock` with `{"password"}` returns `{"unlock"}`. Errors are 403 `shell_wrong`, 423 `shell_locked_out`, 429 `shell_host_limit`, 409 `shell_no_password` and 409 `shell_off`.
    - `POST /api/shell/lock` ends the caller's unlock.
    - `GET /api/shell/state` returns `{"on", "local", "unlocked", "has_password"}`.
    - `POST /api/devices/{id}/clear-lockout` is allowed when `shell_allowed` passes and the target is not the caller's own device.

**Rulings:**

- **Where an unlock lives.** The unlock token stays in page memory only, never in `localStorage`. So a reload ends it, which is the spec's "a page reload". The page calls `/api/shell/lock` after it has been hidden 30 s (Task 10).
- **Forget ends the unlock.** `DeviceStore.forget` ends that device's unlock, by a callback wired in `main.py`.
- **When the gate applies.** With `shell_handoff` on, `allow`, `pair-code` and `rotate` from a remote device return 403 `{"error": "shell_locked"}` unless `shell_allowed`. With `shell_handoff` off, they stay as in Task 5.
- **The startup warning.** With `shell_handoff` on, startup logs one warning: `"Shell handoffs are on: the Operator can hand you commands that run as you. Remote devices need the shell password (scripts/shell-password.sh)."` A second line follows when there is no password.

- [ ] **Step 1: Tests**, all with injected clocks:
  - a wrong password counts;
  - the fifth wrong one locks the device out (423) even with the right password next;
  - 21 wrong passwords across 21 devices in an hour refuse a correct password from a 22nd (429), and it works again once they age past the hour *(the spec: "must hold even when every try comes with a fresh id")*;
  - the counters survive a new `ShellLock`;
  - 10 minutes without `touch` ends an unlock;
  - `set_password` ends every unlock;
  - no password means a remote unlock is refused (409);
  - this machine is `shell_allowed` without unlocking;
  - a corrupt counters file refuses unlocks;
  - `clear-lockout` of one's own device is refused;
  - the `allow`, `pair-code` and `rotate` gates (un-skip Task 5's pair-code test);
  - `python -m app.shell.password` refuses a 7-character password and `--clear` removes the file. Drive it with `getpass` patched.
- [ ] **Step 2:** Run the tests. They should FAIL. Implement, and run them until they PASS.
- [ ] **Step 3: Commit** `feat(shell): the shell lock: password, unlocks and failure limits`. There's no CHANGELOG line, because nothing is usable until Task 10.

### Task 8: Shell handoffs, backend

**Files:**
- Create: `backend/app/shell/handoffs.py`, `backend/app/api/shell.py`
- Modify: `backend/app/main.py`, `backend/app/nodes/builtin/operator.py` (`SHELL = "shell"` in `INFO_PORTS`), `backend/app/operator/wake.py` (message and meta for `SHELL`)
- Test: `backend/tests/shell/test_handoffs.py`, `backend/tests/api/test_shell_api.py`

**Interfaces:**
- Consumes: `Launcher`, `SpawnSpec`, `PtyProcess` from `app.operator.launcher`; `ShellLock` and `shell_allowed` from Task 7; `WakeService.enqueue`.
- Produces:
  - `class HandoffService(launcher, wake, workflow_bus, home: Path, clock=time.monotonic)`, with these methods:
    - `create(slug, command, reason, cwd) -> dict`, which raises `HandoffRefused(message)`;
    - `get(id) -> dict`;
    - `list(slug) -> list[dict]`;
    - `attach(id) -> (backlog: bytes, queue)` and `detach(id, queue)`;
    - `keys(id, data: bytes)`;
    - `resize(id, cols, rows)`;
    - `close(id)`;
    - `expire_pass()`.
  - The handoff dict is `{"id", "slug", "command", "reason", "cwd", "state", "exit", "created_at", "ended_at", "tail"}`. `state` is one of `waiting|running|exited|cancelled|closed|expired`. `tail` is the last 40 visible lines, ANSI stripped, once the handoff has ended.
  - Routes:
    - `POST /api/workflows/{slug}/shell` with `{"command", "reason", "cwd"}`. Allowed for the operator of `slug` or the owner, in any mode. It returns 201 with the dict, or 409 `{"error": "shell_off", "message": "Shell handoffs are off: set HARNESS_SHELL_HANDOFF=1 in .env and restart TeamAI."}`, or 422 with the refusal message.
    - `GET /api/workflows/{slug}/shell/{id}`, for the operator or the owner.
    - `GET /api/workflows/{slug}/shell`. For the owner, every handoff of `slug`. Without `shell_allowed`, the `command` and `reason` are replaced by `null` and `"locked": true`.
    - `DELETE /api/workflows/{slug}/shell/{id}`: owner, plus `shell_allowed`.
    - `WS /ws/shell/{id}?unlock=…`: owner, plus `shell_allowed`, otherwise close 4423. Binary frames are keystrokes, and text frames are `{"resize": [cols, rows]}`, as on the Operator terminal socket.
  - Bus messages on `workflow_bus` under `slug`: `{"type": "shell_handoff", "handoff": <dict, with command and reason nulled>}` on create and on every state change.
    - *Ruling:* the bus is visible to locked devices, so it never carries the command. An unlocked window fetches the full dict.

**Behaviour the tests pin:**

- **Refused at `create`:**
  - shell off;
  - `cwd` that doesn't exist, isn't a directory, or isn't inside `home` after `Path.resolve()` (a symlink out of the home is refused) *(Review Focus 3)*;
  - `command` or `reason` empty;
  - any character in `command` or `reason` whose `unicodedata.category` is `Cc`, `Cf`, `Zl` or `Zp`;
  - `command` over 4096 characters or `reason` over 300;
  - 10 live handoffs (waiting or running) with no finished one to drop. A finished one is dropped first.
- **What `attach` draws while waiting:** the reason, the command and `Enter to run, Ctrl-C to cancel`, as plain lines in the backlog. No process exists yet.
- **`keys` while waiting:**
  - A lone `\r`, `\n` or `\r\n` frame on an empty line buffer spawns the command.
  - `\x03` sets `cancelled`.
  - Any other byte goes into the line buffer. When Enter arrives with a non-empty buffer, the buffer is cleared and `Only Enter on its own runs the command.` is drawn.
  - A frame of several bytes containing both text and Enter, such as a pasted `ls\r`, counts as text then Enter, and is refused *(Review Focus 2)*.
  - Keys sent before the first `attach` are dropped.
- **Two attached viewers:** both see the same output. The first lone Enter spawns the command once. Every later keystroke from either viewer goes to the running process.
- **The spawned process:**
  - `argv = [shell, "-lc", command]`, where `shell` is `os.environ.get("SHELL") or "/bin/bash"`.
  - `cwd` is the handoff's `cwd`.
  - `env` holds `HOME`, `USER`, `LOGNAME`, `SHELL` and `PATH` from the backend, `LANG` if set, `TERM=xterm-256color`, and any of `DISPLAY`, `WAYLAND_DISPLAY`, `XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS` and `SSH_AUTH_SOCK` that are set, so a login that opens a browser works. Nothing else goes in: no `HARNESS_*` and no provider keys.
- **When it ends:** the state becomes `exited` with `exit`. `tail` is computed from the scrollback. One wake is enqueued (port `SHELL`, value `{"handoff_id", "state", "exit"}`), and the bus message goes out.
- **`close`:**
  - while running, it terminates the process group (`PtyProcess.terminate`, 5 s grace) and the state becomes `closed`;
  - while waiting, the state becomes `closed` with no process;
  - each case gives one wake.
- **Expiry:** a waiting handoff older than 3600 s becomes `expired` with one wake. Run `expire_pass` every 60 s from a task in `main.py` and directly in tests.
- **The wake message:** `"Your command for the owner ended: <state>[, exit <n>] (handoff <id>). Read its last lines with get_shell_command. Mode: <mode>. <more> more queued.\nInformational: there is nothing to emit or mark done for it."` Its meta carries `handoff_id`.
- **The restart rule:** after a restart, handoffs and their results are gone. `get` of an unknown id is 404 `{"error": "unknown_handoff", "message": "No such handoff: TeamAI restarted or it was dropped."}`.

**Rulings:**

- **No full session log.** Only the 40 lines and the exit status are kept. *Cost if wrong:* the owner can't read the full output later. It's easy to add.
- **The PTY plumbing.** Build on `Launcher`/`PtyProcess` with a small per-handoff session (scrollback, a `Bus` of chunks), modelled on `OperatorService`'s drain loop. Don't share `OperatorService`.

- [ ] **Step 1: Tests.** Write the tests in `tests/shell/test_handoffs.py` for each bullet above. Use a real PTY with `/bin/sh` as `SHELL` and commands like `printf 'a\nb\n'; exit 3`. Write the route and socket tests in `tests/api/test_shell_api.py`, covering:
  - remote locked: list nulls the command, socket closes 4423, DELETE gives 403;
  - remote unlocked: works;
  - an operator from another slug: 403;
  - monitor mode: allowed.
- [ ] **Step 2:** Run the tests. They should FAIL. Implement, and run them until they PASS.
- [ ] **Step 3: Commit** `feat(shell): commands handed to the owner run after a bare Enter`.

### Task 9: The shell MCP tools

**Files:**
- Modify: `backend/app/operator/mcp_server.py`, `backend/app/operator/files.py` (`_ALLOW` gets both tools), `.claude/skills/operator/SKILL.md`
- Test: `backend/tests/operator/test_mcp_shell.py`

**Interfaces:**
- Consumes: Task 8's routes.
- Produces: the tools `open_shell_command(command: str, reason: str, cwd: str)` and `get_shell_command(id: str)`. Both have `is a write tool = False`, so they are listed in monitor mode.

- [ ] **Step 1: Tests:**
  - the arguments are posted;
  - a 409 `shell_off` comes back as the tool error carrying the message;
  - a 422 message comes back verbatim;
  - `get_shell_command` returns the state, exit and tail;
  - both tools are listed in monitor mode.
- [ ] **Step 2:** Run the tests. They should FAIL. Implement them.
  - `open_shell_command`'s description: "Hand the owner a command you cannot run yourself (sudo, an interactive program such as eas build). It opens in a terminal window in TeamAI with your reason; nothing runs until they press Enter, and it runs as them in cwd (inside their home). You are woken when it ends: then read the last lines with get_shell_command. Never put secrets in the command."
- [ ] **Step 3: The skill.** Add a section to `SKILL.md`, "Commands only the owner can run". It says:
  - use the tool instead of printing a command to copy;
  - one command per handoff;
  - give the reason in one line;
  - the result arrives as a wake;
  - `cancelled` is not a failure.
- [ ] **Step 4:** Run the tests. They should PASS. Commit `feat(operator): open_shell_command and get_shell_command`.

### Task 10: The shell windows, web

**Files:**
- Create: `frontend/src/components/shell/ShellWindow.tsx`, `frontend/src/components/shell/ShellUnlock.tsx`, `frontend/src/store/shell.ts`, `frontend/src/components/XtermView.tsx`
- Modify:
  - `frontend/src/components/TerminalPane.tsx`: use `XtermView` for the terminal core only if that needs no behaviour change. *Ruling: if the extraction touches more than the terminal setup and fit logic, leave `TerminalPane` alone and give `XtermView` its own copy.*
  - `frontend/src/api/ws.ts` (`shellSocketUrl(id, unlock)`), `frontend/src/api/client.ts`, `frontend/src/components/Canvas.tsx` or `App.tsx` (where the windows mount);
  - Task 6's `Unlock needed` stub becomes `ShellUnlock`;
  - `CHANGELOG.md`, `docs/guide/operator.md`, `docs/guide/security.md`.
- Test: `frontend/src/test/ShellWindow.test.tsx`

**Interfaces:**
- Consumes: Task 8's routes, socket and bus message; Task 7's `/api/shell/*`.
- Produces: `useShell` (zustand), with these members:
  - `unlock: string | null`, held in memory only;
  - `handoffs`;
  - `setUnlock`;
  - `received(h)`.

- [ ] **Step 1: Tests:**
  - A `shell_handoff` bus message for the open workflow opens a `FloatingWindow` titled `Command from the Operator`.
  - An unlocked device, or this machine, fetches the full handoff and attaches the socket.
  - A locked remote device shows `Locked` and `ShellUnlock` (a password field and an `Unlock` button), never the command.
    - A wrong password shows `Wrong password.`
    - A 423 shows `Too many wrong passwords: clear it from this machine or another unlocked device.`
    - A 429 shows `Too many wrong passwords on this machine in the last hour.`
  - After the unlock, the socket opens with `unlock=`.
  - After the page has been hidden 30 s (fake timers plus `visibilitychange`), `unlock` is null and `POST /api/shell/lock` was called.
  - Once the handoff has ended, the window is read-only and shows the end marker: `exit 0`, `cancelled`, `closed` or `expired`.
  - Closing a running window asks `Stop the command?`, then sends DELETE.
  - In the phone view, no shell window opens. The workflow shows one line instead: `A command from the Operator is waiting: open TeamAI on a desktop.`
- [ ] **Step 2:** Run the tests. They should FAIL. Implement, run them until they PASS, then run `npm run build`.
- [ ] **Step 3: Docs.**
  - Add a section to `operator.md`, "Commands the Operator hands you", covering:
    - switching it on in `.env`;
    - `scripts/shell-password.sh`;
    - the Enter rule;
    - the home-only `cwd`;
    - what the Operator gets back;
    - the 1-hour expiry;
    - not on the phone browser.
  - Add a section to `security.md`, "The shell lock", covering what it protects against and what it doesn't, as in eyeball's `security.md`.
  - CHANGELOG, Added: "The Operator can hand you a command it can't run itself (sudo, an interactive build): it opens in a terminal window and runs as you only when you press Enter. Off unless HARNESS_SHELL_HANDOFF=1."
- [ ] **Step 4: Commit** `feat(web): shell windows for commands the Operator hands over`. Then file eyeball tasks with `feature="operator-shell"`:
  - the window opens with the reason and command;
  - typed text plus Enter is refused, a bare Enter runs it;
  - a `sudo` prompt works in the window;
  - a locked remote browser shows Locked, never the command;
  - unlock, then run from the laptop;
  - the end marker after `exit 3`.

### Task 11: The live check

This is no code: a list for the owner, in the final message after the branch review.

- Restart the backend on the branch with `HARNESS_SHELL_HANDOFF=1`, and set the password.
- The Operator hands over a design file, and an HTML preview through `show_file`.
- The Operator hands over `sudo -v`: run it, then cancel one.
- The phone signs in with `scripts/login.sh --remote` and is paired. A second browser waits until Allow.
- Over Tailscale: unlock and run a command; five wrong passwords lock the device out; clear the lockout from this machine.
