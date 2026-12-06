# TeamAI mobile app: design

Date: 2026-12-06. Status: draft for the owner's review.

Lines marked **(owner)** are what the owner said. Lines marked **(my call)** were decided by the
writer and are open to change. Section 11 lists the decisions only the owner can make.

## 1. Intent

The owner runs TeamAI on one machine and wants to steer it from a phone: watch a workflow's Operator,
talk to it by voice, see what the super-operator is doing, and deal with what waits for them
(proposals, tickets, handed files, handed shell commands). The app is the paid product planned on
2026-11-24; the phone web page stays as limited as it is today.

This first version is "enough to start with" **(owner)**: one phone, the owner's own machine, reached
over Tailscale.

## 2. Goals

- A native app with no canvas **(owner)**.
- One screen that is the Operator of the chosen workflow, with voice as the main input **(owner)**.
- The super-operator's state always visible, and its pane one tap away **(owner)**.
- Proposals, tickets, files and settings reachable from the top bar **(owner)**.
- The owner sees what was heard before anything is sent **(owner)**.
- Files and shell commands handed by any Operator or by the super-operator can be opened on the
  phone **(owner)**.

## 3. Non-goals for this version

- The canvas, node editing, run history, Display and Storage windows, hand gestures.
- Store release, payments, accounts. This version is installed on the owner's phone from a build
  **(my call)**.
- Push notifications. Telegram keeps buzzing the phone as today **(my call)**.
- iOS. Android first, because the owner's other phone app (Eyeball) ships for Android; nothing
  in the design should prevent iOS later **(my call)**.
- Typing with the keyboard into the Operator. Voice only, as on the phone web page **(my call)**.
- Any change to the phone web page.

## 4. Anti-goals

- The app must never weaken a rule the backend enforces today without the owner deciding it (see
  section 11, the super-operator from the phone).
- No audio or text leaves the tailnet, except when the owner picks the phone's built-in
  recognition, which may use the phone maker's service.
- No secret in the app's code or in the repository: the token is typed or scanned at sign-in and kept
  in the phone's secure storage.

## 5. How it gets made

- **Expo (React Native) with Expo Router, TypeScript** **(my call)**: the same stack as Eyeball's
  phone app (Expo 57), which the owner already builds and installs.
- The app lives in `mobile/` in this repository **(my call, see 11.3)**.
- It talks only to the TeamAI backend the owner already runs (port 7440 behind `tailscale serve`).
  It never calls another service itself **(my call, see section 8)**.
- Tests: Jest for logic and stores, as in Eyeball's app. What is seen on the phone is checked by the
  owner through eyeball tasks.

## 6. Screens

### 6.1 Top bar

Left: the workflow dropdown, the same list as the web picker **(owner)**.

Right: five icon chips **(owner)**:

| Chip | Icon | Shows |
|---|---|---|
| Super | robot | green = running, amber = running with dogs out, red = stopped. The icon turns white while the super pane is open. |
| Proposals | (builder's choice) | count of pending proposals |
| Tickets | (builder's choice) | count of open tickets |
| Files | (builder's choice) | dot when a file or shell command arrived since last opened |
| Settings | gear | nothing |

Counts and the dot are **(my call)**. The state comes from `GET /api/super` (`running`, `dogs`),
polled as the web's shared status store does.

### 6.2 Main screen: the Operator

- Top 85% of the height below the bar: the Operator's pane. Bottom 15%: one round red record
  button **(owner)**.
- Operator running: the pane shows the Operator's session (see 11.1 for what "transcript" means):
  a terminal drawn by xterm inside a web view, fed by `/ws/operator/{slug}/terminal`. The app
  never sends keystrokes on that socket. Size and scaling follow what the phone web page does today
  (`frontend/src/components/phone/PhoneView.tsx`, `TerminalPane.tsx`).
- Operator stopped: a `Start operator` button takes the pane's place, as on the phone web page
  **(my call)**.
- When the session shows a numbered menu, the choices appear as buttons over the bottom of the pane,
  plus `Esc`, as the phone web page does **(my call)**. They use the existing
  `POST /api/workflows/{slug}/operator/key`. The menu is found by reading the screen text, a port of
  `frontend/src/components/phone/menu.ts`; the web view posts the terminal's visible text to the app
  for it. Operators without menus (Codex, OpenCode) get no buttons.

### 6.3 Recording and sending

1. Tap the red button to record, tap again to stop. Limit 5:00 and 10 MB, as today.
2. The clip is turned into text (section 8).
3. The text is shown over the lower part of the pane with `Send` and `Cancel` **(owner)**. The text
   is read-only in this version **(my call)**: fixing it by keyboard can come later.
4. `Send` pastes the text into the session and presses Enter **(owner)**. `Cancel` drops it; nothing
   reached the Operator.

An empty result shows "Nothing was heard" and returns to the button.

A spoken gesture command ("start gestures") keeps working: it is recognised at `Send`, by the
backend, as today.

### 6.4 The super pane

- Tapping the robot opens the super-operator's pane **on top of** the Operator's pane; the Operator
  stays underneath and tapping the robot again closes it **(owner)**.
- The pane's header says `Dogs out` or `Dogs in` **(owner)**.
- While the pane is open the record button talks to the super-operator, not the Operator
  **(my call; depends on 11.2)**.
- Stopped: the pane says so. Whether it can be started from the phone is 11.2.

### 6.5 Proposals

A list of pending proposals for all workflows (`GET /api/proposals`), each opening to its text with
`Approve` and `Reject` (`POST /api/proposals/{id}/approve|reject`). A proposal held by the reviewer
is shown as held, with no buttons, until it is decided or left to the owner **(my call)**.

### 6.6 Tickets

A list of tickets (`GET /api/tickets`), each opening to its text, with `Dismiss` and `Return`.
Sending to Claude, approving, building and previewing stay on the desktop in this version
**(my call)**. A ticket's text is shown as plain text, never rendered as HTML and never run.

### 6.7 Files

One list for the chosen workflow and for the super-operator, newest first, of two kinds
**(owner: both Operators and Super can hand them)**:

- **Handed files** (`GET /api/workflows/{slug}/files`, slug `super` for the super-operator):
  markdown and text rendered in the app, images shown, HTML shown in a web view with scripts off.
- **Shell commands** (`GET /api/workflows/{slug}/shell`): opens a terminal for that command over
  `/ws/shell/{id}`. The command runs only after the owner presses the `Run` button (the bare Enter
  of the web window). A remote device must first unlock with the shell password
  (`/api/shell/unlock`, `/api/shell/lock`, `/api/shell/state`, existing). The unlock is a token
  that lapses: the app keeps it in memory only, never on disk, asks for the password again when it
  has lapsed or a socket closes with code 4423, and can lock from Settings **(my call)**.
- The super-operator's files and commands are read under the slug `super`. The builder confirms by
  test that an allowed phone can list and open both, and adds what is missing.

### 6.8 Settings

- **Server**: the address and the sign-in state; `Sign out` forgets the token.
- **Transcription**: a switch between `On this phone` and `On my machine` **(owner)**. For
  `On this phone`, the language (Italian or English) **(my call)**: the phone's recogniser takes one
  language at a time.
- **Shell**: locked or unlocked, with `Lock now`.
- **About**: the version and the author attribution the licence's additional term requires.

## 7. Sign-in

- First run asks for the pairing link: scan the QR code that `Connect phone` shows in Settings →
  Devices on the desktop, or paste the link. It is today's link unchanged
  (`<address>/login?token=<remote token>&pair=<one-use code>`): the app reads the address, the
  token and the code from it.
- The app does not follow the browser route, which redirects and sets cookies. It calls a new
  `POST /api/login/pair` with the token as Bearer and `{"pair": code}`, and gets
  `{"device": id | null, "state": "allowed" | "pending"}` **(my call)**. The route does what
  `/login` does for a device: same code check, same one use, same limits.
- The token is sent as `Authorization: Bearer`, which the backend already accepts, including on
  WebSockets (`token` query parameter). The device id the backend gives as the `harness_device`
  cookie is stored and sent back on every request, so the phone stays one device in Settings →
  Devices.
- A device not yet allowed sees "Waiting for the owner", as the web does.
- Token and device id live in the phone's secure storage.

With device approval switched off on the backend there is no device id. The app still signs in,
but shell commands cannot be unlocked from it (the backend answers `shell_no_device`); the Files
screen says so instead of asking for the password.

## 8. Transcription

Two modes, chosen in Settings **(owner)**:

- **On this phone**: the phone's built-in speech recognition produces the text. No audio is uploaded.
- **On my machine**: the clip is uploaded to the TeamAI backend, which returns the text.

For `On my machine`, the backend asks the owner's local transcribe service (the separate project in
`/media/dev/transcribe`, OpenAI-style `POST /v1/audio/transcriptions`; the owner names port 7391
on the tailnet, the service's own default is `127.0.0.1:7390`, and the backend runs on the same
machine, so the address is a setting and either works)
**(owner: use that service)**. The app does not call the service itself **(my call)**: one
address and one sign-in on the phone, the service's token stays on the machine, and TeamAI stops
loading its own second copy of Whisper, which was already planned. The service's address and token
are backend settings (`.env`), with today's built-in worker kept as the fallback when none is set.

In both modes the app ends with text and sends it the same way.

## 9. Backend changes

New, all owner-only:

- `POST /api/voice/transcribe`: a clip in, `{"text": ...}` out. Nothing is sent to any session.
  Same limits as today's voice route.
- `POST /api/workflows/{slug}/operator/text`: `{"text": ...}` in; does what today's voice route does
  after transcription (gesture command check, paste and Enter into the same session, reply cause
  noted). Same escaping of control characters. Length limit: the builder picks one and states it.
- A transcribe-service client used by both the new route and the existing voice route.
- For the super-operator, if 11.2 is accepted as recommended, and nothing beyond it:
  `/ws/super/terminal` also accepts an allowed remote device that has unlocked the shell, output
  only (anything it sends is dropped); and a new `POST /api/super/text` pastes `{"text": ...}` into
  the super-operator's session with Enter, owner-only, remote devices only when unlocked. Starting
  it and letting the dogs out stay this-machine-only.

The existing `POST /api/workflows/{slug}/operator/voice` stays for the phone web page.

Every user-visible change gets its `CHANGELOG.md` line, new files their `FILETREE.md` line, and the
guides (`docs/guide/phone-voice.md`, a new page for the app) are updated in the same work.

## 10. Left to the builder

- Icons, colours, spacing, the exact chip design; dark theme matching the web app.
- How the terminal is drawn (Eyeball's app uses xterm in a web view; reuse the idea).
- Polling against sockets for counts and state.
- The on-phone speech recognition library, and what the app says when the phone has none.
- File and folder layout inside `mobile/`.
- Reconnecting after the phone sleeps or changes network.

## 11. Decisions for the owner

### 11.1 What the Operator's pane shows

The owner said "transcript". The backend has no transcript: it has the live terminal (what the phone
web page shows today) and the last 20 final replies, kept in memory only.

- **A. The live terminal, read-only (recommended).** Already works, shows progress and menus, costs
  nothing new on the backend.
- **B. A message list** (what you said, what the Operator answered). Easier to read on a phone, but
  needs the backend to start keeping the conversation, and menus and progress need their own
  display.

The document assumes A.

### 11.2 The super-operator from the phone

Today, by the design of 2026-12-03, three things work from this machine only: the super-operator's
terminal, starting it, and letting the dogs out. The reason given in the code: its terminal is a
shell as the owner's own user. Its state, stopping it and bringing the dogs in already work from any
device.

The owner's picture has the super pane on the phone. That needs a ruling on each:

- **See its terminal, read-only**: recommended yes, for a device that has unlocked the shell with
  the password.
- **Talk to it by voice** (text pasted into its session): recommended yes, same condition. This is
  the real change: words from the phone become input to a session running as the owner.
- **Start it**: recommended no; it stays at the desk.
- **Let the dogs out**: recommended no; bringing them in stays allowed.

The document assumes these four recommendations.

### 11.3 Where the app's code lives

`mobile/` in this public AGPL repository (assumed), or a private repository because the app is the
paid product. In this repository the app's source is public and under the same licence; selling
builds in the stores is still allowed.

## 12. Done when

On the owner's Android phone, over Tailscale: sign in by QR; pick a workflow; see its Operator;
record, read the text, send, and see the Operator act on it, in both transcription modes; see the
robot's three colours follow the super-operator; open its pane; approve a proposal; dismiss a ticket;
open a handed file; unlock and run a handed shell command.
