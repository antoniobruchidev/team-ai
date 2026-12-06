# Mobile app, part 2: the app Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An app for Android and iPhone in `mobile/` that shows a workflow's Operator, takes voice, shows and steers the super-operator, and handles proposals, tickets, handed files and handed shell commands.

**Architecture:** Expo Router app, one main screen plus four pushed screens. All logic that can be tested without a phone lives in plain TypeScript modules under `mobile/src/` with Jest tests; screens are thin. Sockets are opened by the app, never by a web view: the terminal web view only draws bytes it is handed, so no token enters it.

**Tech Stack:** Expo SDK 57, React Native 0.86, Expo Router, TypeScript, zustand, `react-native-webview` + `@xterm/xterm`, `expo-audio`, `expo-camera`, `expo-secure-store`, `expo-speech-recognition`, Jest (`jest-expo`).

**Spec:** `docs/superpowers/specs/2026-12-06-mobile-app-design.md`. Requires part 1, `docs/superpowers/plans/2026-12-06-mobile-app-backend.md`, merged first.

## Global Constraints

- Tests run only through `scripts/test-mobile.sh` (Task 1 creates it: 3 GB cap, 4 workers, temp files under `/media/storage/team-ai-tests/mobile`, never `/tmp`). Never bare `jest`. One run at a time.
- Pin the same versions as the owner's other Expo app, read from `/media/dev/eyeball_tracker/mobile/package.json` (read only; never edit that project). A package that app does not use is added with `npx expo install <name>` so the SDK picks the version; before using a library's API, read its current documentation, do not write it from memory.
- No store release, no push notifications, no keyboard input into any session.
- One code base for Android and iPhone. Every permission, plugin and native setting is declared for both in `app.json` (iPhone: `NSMicrophoneUsageDescription`, `NSSpeechRecognitionUsageDescription`, `NSCameraUsageDescription`, each a plain sentence). Code that branches on `Platform.OS` has a test for each branch. Nothing may rely on plain `http`: the iPhone refuses it, and the sign-in screen says "The address must start with https" for an `http` link on iPhone.
- Every eyeball task for a screen is filed twice, once per platform, with the platform named in its title.
- The app never sends keystrokes on a terminal socket except the `Run` (Enter) of a handed shell command and the keys that shell needs.
- The token, the device id and the shell unlock are never logged, never put in a URL shown on screen, never passed into a web view. Token and device id live in `expo-secure-store`; the shell unlock lives in memory only.
- HTML from a handed file is shown with JavaScript off and no file or network access; ticket and proposal text is shown as text or markdown, never as HTML.
- The About screen carries the author attribution required by `LICENSE-ADDITIONAL-TERMS.md` (read it for the exact wording).
- Nobody can see the phone but the owner: after each task that changes a screen, file eyeball tasks (one claim each, role-free, `feature: "mobile app"`), and never state that a screen works. A task says how to reach the state on the phone build.
- Never launch a real `claude`; never restart the owner's servers; never run `eas build` or anything that uploads the project (the owner builds).
- Never read, edit, add or commit `config/models.yaml`, `team-ai-ticket-server-local-services.md`, `frontend/public/assets/gestures/pose_landmarker_full.task`. `git add` by path only. The repository is private and stays private; never push.
- In code, tests and docs use only the addresses `127.0.0.1`, `100.64.0.1`, `192.168.1.10`, `203.0.113.5`, and no real host or person names.
- The app names itself with the `User-Agent` `TeamAI-App/<version> (<Android|iOS>)` on every request and socket, so Settings → Devices shows which device is the app. It is a label only: anything can send that header, so no rule on either side may depend on it.
- User-visible changes add a line under `## [Unreleased]` in `CHANGELOG.md`; new files get their `FILETREE.md` line (at most 25 words) in the same commit. `mobile/node_modules`, `mobile/android`, `mobile/ios`, `mobile/dist`, `mobile/.expo` are git-ignored and never indexed.
- Commit message trailer: `Co-Authored-By: Claude Fable 5.2 <noreply@anthropic.com>`.

## Shared interfaces (every task may use these once their task has landed)

```ts
// src/session.ts (Task 2)
type Session = { base: string; token: string; device: string | null }
loadSession(): Promise<Session | null>; saveSession(s: Session): Promise<void>; clearSession(): Promise<void>

// src/api.ts (Task 2)
class ApiError extends Error { status: number; code: string | null }   // code: detail.error when present
api<T>(path: string, init?: { method?: string; json?: unknown; body?: FormData; unlock?: boolean }): Promise<T>
socketUrl(path: string, opts?: { unlock?: boolean }): { url: string; headers: Record<string, string> }
// every request: User-Agent: TeamAI-App/<version> (<Android|iOS>); Authorization: Bearer <token>;
// Cookie: harness_device=<device> when set;
// X-Shell-Unlock (HTTP) or ?unlock= (socket) when opts.unlock and an unlock is held

// src/unlock.ts (Task 7)
useUnlock(): { held: boolean; ensure(): Promise<boolean>; lock(): Promise<void>; lapsed(): void }
// ensure() resolves true at once when held, else opens the password sheet and resolves on unlock or cancel
```

Server shapes are not retyped in this plan: copy each type from the web app's module named in the task (find it through `FILETREE.md`), and keep the field names.

## Review Focus

1. The phone sleeps or changes network mid-session: sockets reconnect with backoff, the terminal redraws from the server's backlog, no doubled output. (Tasks 4, 5)
2. A clip is being transcribed when the owner switches workflow or opens the super pane: the text is sent to the target that was current when recording started, or dropped with a message; never to another session. (Task 6)
3. The shell unlock lapses (10 minutes idle) while the super pane or a shell command is open: the app asks for the password again and resumes; it does not loop or show a dead pane. (Tasks 7, 8, 11)
4. The device is denied or forgotten while the app runs: every screen falls back to the waiting or sign-in screen, nothing crashes on 401/403. (Task 2)
5. The phone has no speech recognition service, or the user refuses the microphone: the mode says so and offers `On my machine`; the record button never stays stuck in "recording". (Task 6)

---

### Task 1: The project

**Files:**
- Create: `mobile/package.json`, `mobile/app.json`, `mobile/tsconfig.json`, `mobile/jest.config.js`, `mobile/eas.json`, `mobile/app/_layout.tsx`, `mobile/app/index.tsx`, `mobile/src/theme.ts`, `mobile/src/theme.test.ts`, `scripts/test-mobile.sh`
- Modify: `.gitignore`, `CLAUDE.md` (the test rule names the third script), `FILETREE.md`

**Interfaces:**
- Produces: `scripts/test-mobile.sh [jest args]`, modelled line for line on `scripts/test-web.sh` (`cd mobile && npx jest --maxWorkers=4 "$@"`, `TMPDIR=$HARNESS_TEST_TMP/mobile`).
- Produces: `src/theme.ts` exporting `colors` (dark, taken from the web app's CSS variables in `frontend/src/`) including `superGreen`, `superAmber`, `superRed`.
- App name `TeamAI`, Android package and iPhone bundle identifier `dev.teamai.app`, path alias `@/` → `src/`, `eas.json` with one `preview` profile: an APK for Android, an internal-distribution build for iPhone.

- [ ] **Step 1:** Create the project files with the pinned versions; `npm install` inside `mobile/` (with `TMPDIR` on `/media/storage`).
- [ ] **Step 2:** Write `theme.test.ts` (`colors.superGreen`, `superAmber`, `superRed` are three different strings) and the script; run `scripts/test-mobile.sh`. Expected: 1 passed.
- [ ] **Step 3:** `cd mobile && npx tsc --noEmit`. Expected: no errors.
- [ ] **Step 4: Commit** `feat: the mobile app's project` (the lock file included).

### Task 2: Sign-in and the API client

**Files:**
- Create: `mobile/src/connectLink.ts`, `session.ts`, `api.ts`, `gate.ts` with their `.test.ts`; `mobile/app/sign-in.tsx`, `mobile/app/waiting.tsx`
- Modify: `mobile/app/_layout.tsx`, `mobile/app.json` (camera permission)

**Interfaces:**
- Produces `parseConnectLink(text: string): { base: string; token: string; pair: string } | null`: accepts only `http(s)://host[:port]/login?token=…&pair=…` (pair may be absent → `""`); `base` has no trailing slash and no path.
- Produces `pair(link): Promise<Session | "pending" | "denied">`: `POST {base}/api/login/pair` with Bearer and `{"pair"}`; saves the session when `state` is `allowed`; for `pending` it still saves the session (token + device) so the waiting screen can poll.
- Produces `session.ts`, `api.ts` as in Shared interfaces, and `gate.ts`: `gateOf(e: unknown): "signed-out" | "pending" | "denied" | null` (401 → signed-out; 403 with code `device_pending` / `device_denied`).
- `_layout.tsx` routes: no session → `/sign-in`; gate pending or denied → `/waiting` (polls `GET /api/workflows` every 3 s); else the app.

- [ ] **Step 1: Write the failing tests:**

```ts
// connectLink.test.ts
it("reads base, token and pair", ...)            // https://100.64.0.1:7443/login?token=t&pair=p
it("accepts a link with no pair", ...)
it("refuses other paths, other schemes and missing tokens", ...)   // /api/x, ftp://, javascript:, ""
it("drops a trailing slash and any path from the base", ...)
// api.test.ts (fetch mocked)
it("sends the bearer token and the device cookie", ...)
it("sends the app's User-Agent, TeamAI-App/<version from app.json> (Android or iOS, from Platform.OS)", ...)
it("sends no cookie when there is no device", ...)
it("adds X-Shell-Unlock only when asked and held", ...)
it("turns a 403 {detail:{error}} into ApiError with that code", ...)
it("builds a wss URL with token, and unlock only when asked", ...)   // https base -> wss
// gate.test.ts: the four mappings and null for a 500
// session.test.ts (secure store mocked): save, load, clear round trip
```

- [ ] **Step 2: Run** `scripts/test-mobile.sh src/connectLink.test.ts src/api.test.ts src/gate.test.ts src/session.test.ts`. Expected: FAIL.
- [ ] **Step 3: Implement the modules.** React Native keeps a native cookie jar on both platforms: make sure the explicit `Cookie` header is the one sent (see how `/media/dev/eyeball_tracker/mobile/src/api.ts` handles credentials) and say in the report what you found.
- [ ] **Step 4: Screens.** `sign-in`: a QR scanner (`expo-camera`) and a `Paste link` field; a wrong link says "This is not a TeamAI connect link". `waiting`: "Waiting for the owner" with the device's state.
- [ ] **Step 5: Run** the tests and `npx tsc --noEmit`. Expected: PASS.
- [ ] **Step 6: Commit** `feat: the app signs in with the Connect phone link`. File eyeball tasks: scanning the QR signs in; a pending device shows the waiting screen and enters by itself after Allow.

### Task 3: Stores and the top bar

**Files:**
- Create: `mobile/src/polling.ts`, `stores/workflows.ts`, `stores/operator.ts`, `stores/superStatus.ts`, `stores/counts.ts` (+ tests), `mobile/src/TopBar.tsx`, `mobile/src/superColor.ts` (+ test)
- Modify: `mobile/app/index.tsx`, `mobile/app/_layout.tsx`

**Interfaces:**
- Consumes: `api` (Task 2).
- Produces `useWorkflows`: `{ list, slug, pick(slug) }`; the chosen slug is remembered across launches (secure store or async storage). Types from the web's workflow picker store.
- Produces `useOperator(slug)`: `{ running, agent, hasMenus, start(), stop() }` from `GET /api/workflows/{slug}/operator` and its start/stop routes; types from the web's operator store.
- Produces `useSuperStatus`: `{ running, dogs, dogsBlocked, start(), stop(), setDogs(on) }`, one poller for the whole app, a port of `frontend/src/store/superStatus.ts` (one timer, stale answers dropped). `start` and `setDogs(true)` go through `useUnlock().ensure()` once Task 7 lands; until then they call the API directly.
- Produces `superColor(s: { running: boolean; dogs: boolean }, paneOpen: boolean): { chip: string; icon: string }`: chip red when stopped, amber when running with dogs, green when running; icon white when `paneOpen`, else the chip colour's contrast.
- Produces `useCounts`: `{ proposals: number; tickets: number; filesNew: boolean }` from `GET /api/proposals` (pending), `GET /api/tickets` (open), and the newest file or command id per workflow compared with the last one seen.
- `TopBar`: workflow dropdown on the left; chips Super (robot icon), Proposals, Tickets, Files, Settings on the right, each a 40 pt touch target with an accessibility label. Super toggles `superOpen` (a zustand flag); the others push their screens.

- [ ] **Step 1: Write the failing tests:** `superColor` (six cases); `superStatus` (one timer for two subscribers; a slow old answer does not overwrite a newer one; stop clears the timer); `counts` (pending only; a new id sets `filesNew`, `markFilesSeen()` clears it); `polling` (stops when the app goes to the background, resumes on return).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** stores, then the bar.
- [ ] **Step 4: Run** tests and `tsc`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: the app's top bar with the workflow picker and chips`. Eyeball tasks: the robot is red, green, amber in the three states; the dropdown lists the same workflows as the desktop; counts match the desktop.

### Task 4: The terminal view

**Files:**
- Create: `mobile/terminal-web/terminal.ts`, `mobile/scripts/build-terminal-html.mjs`, `mobile/src/terminalHtml.ts` (generated, committed), `mobile/src/TerminalView.tsx`, `mobile/src/terminalFeed.ts` (+ test), `mobile/src/base64.ts` (+ test)
- Modify: `mobile/package.json` (`build:terminal` script)

**Interfaces:**
- Produces `<TerminalView path="/ws/operator/{slug}/terminal" unlock?={boolean} input?={boolean} onScreen?={(lines: string[]) => void} onClosed?={(code: number) => void} />`. `input` defaults to false: nothing typed or sent. With `input`, it exposes `send(bytes: Uint8Array)` through a ref.
- Produces `terminalFeed.ts`: `connect(target, handlers): { close(), send(bytes) }`, which owns the WebSocket (opened with `socketUrl`), understands the first `{"size":[cols,rows]}` text frame and binary output frames, and reconnects with backoff 1, 2, 5, 10 s after an unclean close. It does not reconnect after codes 4403, 4404, 4423; those go to `onClosed`.
- The web view page: xterm sized to the server's `cols`×`rows` and scaled to fit the width (read how `frontend/src/components/TerminalPane.tsx` does `readOnly` + `fill`, and how Eyeball's `mobile/terminal-web` does it; pick one and say which). It receives `{type:"size"|"data"|"reset"}` messages (data as base64) and posts `{type:"screen", lines}` (the visible rows as text) at most 4 times a second. JavaScript in the page gets no token and makes no network request.

- [ ] **Step 1: Write the failing tests** for `terminalFeed` with a fake WebSocket: size frame then bytes reach the handlers in order; an unclean close reconnects and emits `reset` first; 4423 calls `onClosed(4423)` and does not reconnect; `close()` stops reconnecting; `send` is ignored when `input` is false. And `base64` round trips for arbitrary bytes.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** the feed, the page and its build script (esbuild, as Eyeball's `scripts/build-terminal-html.mjs`), generate `terminalHtml.ts`, then the component.
- [ ] **Step 4: Run** tests and `tsc`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: a terminal view for the app`.

### Task 5: The Operator screen

**Files:**
- Create: `mobile/src/menu.ts` (+ test), `mobile/src/Choices.tsx`, `mobile/src/OperatorPane.tsx`
- Modify: `mobile/app/index.tsx`

**Interfaces:**
- Consumes: `TerminalView`, `useOperator`, `useWorkflows`.
- Produces `parseMenu(lines: string[]): { key: string; label: string }[] | null`, a straight port of `frontend/src/components/phone/menu.ts`, with its tests ported from the web test of the same name.
- Layout: below the bar, the pane takes 85% of the height and the record area 15% (a placeholder red round button until Task 6).
- Operator stopped → `Start operator` button in the pane, with the error text under it when start fails. No workflow → "Pick a workflow".
- `Choices`: when `parseMenu` finds a menu and `hasMenus`, one button per choice plus `Esc`, over the bottom of the pane; a tap posts `{"key"}` to `/api/workflows/{slug}/operator/key`. No buttons when `hasMenus` is false.

- [ ] **Step 1:** Port the tests, run, expect FAIL.
- [ ] **Step 2:** Implement `parseMenu`; run, expect PASS.
- [ ] **Step 3:** Build the pane and the choices; `tsc` clean.
- [ ] **Step 4: Commit** `feat: the app shows the Operator's session`. Eyeball tasks: the running Operator's terminal is readable at phone width and follows new output; `Start operator` appears when stopped and starts it; a permission menu shows one button per choice and tapping one answers it; switching workflow switches the terminal.

### Task 6: Recording, the text, Send and Cancel

**Files:**
- Create: `mobile/src/voice/recorder.ts`, `voice/transcribe.ts`, `voice/flow.ts` (+ tests), `mobile/src/voice/RecordButton.tsx`, `voice/ReviewSheet.tsx`, `mobile/src/stores/prefs.ts` (+ test)
- Modify: `mobile/src/OperatorPane.tsx`, `mobile/app.json` (microphone and speech permissions, the speech recognition plugin)

**Interfaces:**
- Produces `usePrefs`: `{ transcribeOn: "phone" | "machine"; phoneLanguage: "it-IT" | "en-US"; set(...) }`, persisted; default `machine`.
- Produces `transcribe.ts`: `onMachine(uri: string): Promise<string>` (multipart field `audio` to `POST /api/voice/transcribe`) and `onPhone(language): { start(): Promise<void>; stop(): Promise<string>; available(): Promise<boolean> }` over `expo-speech-recognition` (read its docs first).
- Produces `flow.ts`, a pure state machine: `idle → recording → transcribing → review(text) → sending → idle`, with `error(message)`; it captures the **target** (`{kind:"operator", slug}` or `{kind:"super"}`) when recording starts. `send()` posts `{"text"}` to `/api/workflows/{slug}/operator/text` or, for super, `/api/super/text` with the unlock. Limits: recording stops itself at 5:00; a clip over 10 MB is refused before upload.
- `ReviewSheet`: the text, read-only, with `Send` and `Cancel`, over the lower part of the pane. Empty text → "Nothing was heard", back to idle. A gesture answer (`gesture` in the reply) shows its status line.
- Error messages map from status: 409 "The Operator is not running", 413, 415, 502/504 "Could not transcribe", `shell_locked` → ask for the password and retry once.

- [ ] **Step 1: Write the failing tests** for `flow.ts` with fakes: the happy path in both modes; cancel sends nothing; empty text; the target is the one captured at start even if the current workflow changed before `send`; a second tap while transcribing is ignored; stop at 5:00; each error returns to idle with its message; super target sends with the unlock. And `prefs` round trip.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** `flow`, `recorder` (`expo-audio`, m4a), `transcribe`, then the button and the sheet. The button is red and round, shows a stop square and the elapsed time while recording, a spinner while transcribing.
- [ ] **Step 4: Run** tests and `tsc`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: the app records, shows the text and sends it`. Eyeball tasks: record → text appears with Send and Cancel; Send types it into the Operator with Enter; Cancel sends nothing; both transcription modes; refusing the microphone shows a message and the button returns to idle.

### Task 7: The shell unlock

**Files:**
- Create: `mobile/src/unlock.ts` (+ test), `mobile/src/UnlockSheet.tsx`
- Modify: `mobile/app/_layout.tsx`, `mobile/src/api.ts` (reads the held unlock), `mobile/src/stores/superStatus.ts`

**Interfaces:**
- Produces `useUnlock` as in Shared interfaces, over `POST /api/shell/unlock`, `POST /api/shell/lock`, `GET /api/shell/state`. Copy the request and answer shapes, and the mapping of each refusal to a plain sentence, from `frontend/src/components/shell/ShellUnlock.tsx` and `frontend/src/store/shell.ts` (wrong password with tries left, device locked out, host locked out, no password set, no device).
- `lapsed()` is called by anything that gets `shell_locked` or socket code 4423; it drops the held unlock so the next `ensure()` asks again.
- The unlock is never written to storage.

- [ ] **Step 1: Write the failing tests:** `ensure` resolves at once when held; opens the sheet once for two concurrent callers; a wrong password keeps the sheet open with the server's count; cancel resolves false; `lapsed` forces a new prompt; `lock` calls the route and clears; each refusal code maps to its sentence.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement,** mount the sheet once in the layout, route `superStatus.start` and `setDogs(true)` through `ensure`.
- [ ] **Step 4: Run** tests and `tsc`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: the app unlocks the shell with its password`.

### Task 8: The super pane

**Files:**
- Create: `mobile/src/SuperPane.tsx`
- Modify: `mobile/app/index.tsx`, `mobile/src/voice/RecordButton.tsx`

**Interfaces:**
- Consumes: `useSuperStatus`, `useUnlock`, `TerminalView` (`path="/ws/super/terminal"`, `unlock`), `flow` with target `{kind:"super"}`.
- The pane covers the Operator's pane (the Operator's `TerminalView` stays mounted underneath); the bar and the record area stay. Header: title `Super`, the text `Dogs out` or `Dogs in`, a switch for the dogs, and `Start` or `Stop`. The switch off, and `Stop`, need no unlock; the switch on, `Start`, the terminal and voice call `ensure()` first.
- When the dogs cannot be let out the switch is disabled and shows the server's reason (`dogs_blocked`).
- While the pane is open the record button's target is the super-operator, and its label says so ("To Super").
- `onClosed(4423)` → `lapsed()`, then a `Unlock to watch` button in place of the terminal.

- [ ] **Step 1:** Build the pane; `tsc` clean; run the whole mobile suite. Expected: PASS.
- [ ] **Step 2: Commit** `feat: the super-operator's pane in the app`. Eyeball tasks: tapping the robot opens the pane over the Operator and turns the icon white, tapping again closes it; the header says `Dogs out` / `Dogs in` and follows the desktop; `Start` asks for the shell password, then starts it; the switch lets the dogs out and brings them in; a voice message with the pane open reaches the super-operator, not the Operator; after 10 idle minutes the pane asks for the password again.

### Task 9: Proposals

**Files:**
- Create: `mobile/app/proposals.tsx`, `mobile/src/proposals.ts` (+ test), `mobile/src/Markdown.tsx`

**Interfaces:**
- Consumes: `GET /api/proposals`, `GET /api/proposals/{id}`, `POST …/approve`, `POST …/reject`; `GET /api/super/reviews` to know which are held. Types and the wording of each proposal kind from `frontend/src/components/Proposals.tsx` and its store.
- Produces `rows(proposals, reviews): Row[]` with `state: "yours" | "held"`; held rows have no buttons and say "With the reviewer".
- Produces `<Markdown text />` (markdown-it to native text; no HTML, no images loaded from the network), reused by Tasks 10 and 11.
- Approve and Reject ask "Approve this?" / "Reject this?" once before calling; a refusal's message from the server is shown as is.

- [ ] **Step 1: Write the failing tests** for `rows`: pending only; held when an open review names it; newest first; a decided review returns it to "yours" with the reviewer's note.
- [ ] **Step 2:** Run (FAIL), implement, run (PASS), `tsc`.
- [ ] **Step 3: Commit** `feat: proposals in the app`. Eyeball tasks: the list matches the desktop; Approve applies it and it leaves the list; a held one shows no buttons.

### Task 10: Tickets

**Files:**
- Create: `mobile/app/tickets.tsx`, `mobile/src/tickets.ts` (+ test)

**Interfaces:**
- Consumes: `GET /api/tickets`, `GET /api/tickets/{id}`, `POST /api/tickets/{id}/dismiss`, `POST /api/tickets/{id}/return` (body as the web sends it; types from the web's tickets module).
- Produces `openTickets(list)`: the states the desktop shows as open, newest first.
- The ticket's text is rendered with `<Markdown>`; links are shown as text, not opened. No Send, Approve, Build or Preview: a line says "More on the desktop".

- [ ] **Step 1:** Tests for `openTickets` (FAIL), implement, PASS, `tsc`.
- [ ] **Step 2: Commit** `feat: tickets in the app`. Eyeball tasks: the list matches the desktop's open tickets; Dismiss removes one; Return asks for the note and returns it.

### Task 11: Files and shell commands

**Files:**
- Create: `mobile/app/files.tsx`, `mobile/app/file/[slug]/[id].tsx`, `mobile/app/shell/[id].tsx`, `mobile/src/handed.ts` (+ test)

**Interfaces:**
- Consumes: `GET /api/workflows/{slug}/files`, `…/files/{id}`, `GET /api/workflows/{slug}/shell`, `/ws/shell/{id}` for the chosen workflow and for slug `super`; `useUnlock`; `TerminalView` with `input` and `unlock`. Shapes and the handoff's states from `frontend/src/store/shell.ts`, `frontend/src/components/shell/ShellWindow.tsx` and the web's handed-files module.
- Produces `merged(files, commands, superFiles, superCommands): Item[]`, newest first, each `{ kind: "file" | "command"; from: "operator" | "super"; id; title; at; state? }`.
- File viewer by kind: `md` → `<Markdown>`; `text` → monospace text; images → an image fetched with the auth headers; `html` → a web view with `javaScriptEnabled={false}`, `originWhitelist={[]}`, no file access, the document passed as a string.
- Shell screen: `ensure()` first; the command and its directory shown above the terminal; a `Run` button sends the bare Enter; after that a small key row (Enter, Ctrl-C, arrows, Tab) and a text field send input; `Close` deletes the handoff (`DELETE`). 4423 → `lapsed()` and ask again; 4404 → "This command is gone".
- Opening the screen calls `markFilesSeen()`.

- [ ] **Step 1: Write the failing tests** for `merged`: order across the four lists; `from` set; a closed command is listed with its state; empty lists.
- [ ] **Step 2:** Run (FAIL), implement, run (PASS), `tsc`.
- [ ] **Step 3: Commit** `feat: handed files and shell commands in the app`. Eyeball tasks: a markdown file handed by an Operator opens and reads well; an image opens; an HTML file shows with no script running; a file handed by the super-operator is listed and marked as from Super; a handed command asks for the password, shows the command, runs only after `Run`, and shows its output; the Files chip shows a dot when something new arrives and loses it after opening.

### Task 12: Settings, the guide and the hand-over

**Files:**
- Create: `mobile/app/settings.tsx`, `mobile/README.md`, `docs/guide/mobile-app.md`
- Modify: `docs/guide/phone-access.md` (a pointer), `CHANGELOG.md`, `CLAUDE.md` ("Current work"), `FILETREE.md`

**Interfaces:**
- Settings sections: **Server** (address, device state, `Sign out` → `clearSession()` and back to sign-in); **Transcription** (the switch `On this phone` / `On my machine`; the language picker only for `On this phone`; a line when the phone has no recogniser); **Shell** (`Locked` / `Unlocked`, `Lock now`); **About** (version from `app.json`, the attribution).
- `mobile/README.md`: how to run tests, build the terminal page, and the two commands the owner runs to build and install (`eas build -p android --profile preview` and `eas build -p ios --profile preview`, or a local `npx expo run:android`), marked as the owner's, with a note that the iPhone build needs an Apple developer account and the phone registered for internal distribution.
- `docs/guide/mobile-app.md`: what the app does, sign-in, the two transcription modes, what needs the shell password, what stays on the desktop.

- [ ] **Step 1:** Build the screen; write the docs.
- [ ] **Step 2:** Run the whole suite once: `scripts/test-mobile.sh > /media/storage/team-ai-tests/mobile-run.txt 2>&1`, read the file; `cd mobile && npx tsc --noEmit`. Expected: all pass, no type errors.
- [ ] **Step 3: Commit** `feat: the app's settings and its guide` with the CHANGELOG line under Added ("A phone app for Android and iPhone (in `mobile/`): the Operator by voice, the super-operator, proposals, tickets, handed files and shell commands."). Eyeball tasks: the transcription switch changes where a clip is transcribed; `Lock now` makes the next shell action ask again; `Sign out` returns to the sign-in screen.
- [ ] **Step 4:** Report to the controller that the build and install on the phone are the owner's, with the command from the README.
