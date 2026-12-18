# Answer waiting nodes on the phone: design

Date: 2026-12-16. Status: for the owner's approval.

## Why

The owner drives TeamAI from the phone app: they talk to the Operator and cast the canvas to the TV. A run still stops whenever a node needs the owner (a Human input, a Picker, a Display with buttons), and today that answer has to be given on the desktop canvas. The owner wants to answer it on the phone, as soon as it comes up, without going to the desk.

## What the owner decided

- **Which waits.** Only a node that is waiting for the owner. Those are the three node types that call `ctx.wait_input`:
  - Human input: text, JSON or yes/no.
  - Picker: one of a list of choices, each with a label and optional details.
  - Display with `buttons`: markdown, any media wired into `clip`, an HTML page, and the buttons.
  
  Approvals (paid spend, write approvals, code, proposals) are left out; the phone already shows those on its Proposals screen.
- **Which workflow.** Only the workflow picked in the phone app shows its card. In the workflow list, where the owner picks a workflow, every workflow with a node waiting for the owner carries a mark.
- **The card.** It covers the main screen's panes, the Operator pane and the Super pane alike, and leaves the top bar visible. It shows what the node needs, and the owner answers there.
- **Other screens.** On Settings, Proposals and the app's other screens, the card waits until the owner comes back to the main screen, so an approval in progress is never interrupted. The strip there is left to me (see "Other screens" below).
- **Push it aside.** The owner can push the card aside to talk to the Operator ("what does choice 2 do?"). While a wait is open, a strip above the record button brings the card back.
- **Picker.** A single tap on a choice sends it. No confirm step.
- **Push notifications.** Through Expo's push service, set per workflow. The owner does the one-time Expo and Firebase setup, and wants each step listed and reminded (see "Owner setup").
- The owner accepted the rest of the mockup (Eyeball #552):
  - the Human input box (text and JSON), with two big buttons for yes/no;
  - the Display card with media above the markdown and the buttons at the bottom;
  - the "waiting for you" mark;
  - the amber strip.

## Goals

1. When a node in the picked workflow starts waiting for the owner, the card covers the Operator pane within about 2 seconds while the app is open.
2. The owner answers on the card, and the run continues just as if they had answered on the desktop.
3. The card goes away once the wait is answered, by the phone, the desktop, the Operator (relay) or anyone else, or when the run stops.
4. The workflow list marks every workflow with a node waiting for the owner.
5. With a workflow's notifications on, a phone that is closed or locked gets a notification when a node in that workflow starts waiting. Tapping it opens the app on that workflow with the card up.

## Non-goals

- Approvals of any kind on the card.
- Answering waits of workflows other than the picked one from the card. The owner picks that workflow first.
- Agent waits (`_agent_waits`) and the Operator's own wakes. They are not waits for the owner.
- Notifications for anything other than a node waiting for the owner.
- The iPhone push path working before the owner has an Apple push key and a TestFlight or App Store build. The code supports iPhone, but the preview APK is Android only.
- Changing how the desktop canvas answers.

## Anti-goals (a failure even if it works)

- A notification that carries the prompt, choices, markdown or any run data. It carries only the workflow's name and the node kind, for example "hazard-scan: a Picker is waiting for you". Notification text passes through Expo and Google.
- A card that still offers an answer after the wait is gone, so a tap sends a stale answer. A stale answer must be refused, and the card must close.
- The card hiding the top bar, so the owner can't switch workflow or reach Proposals.
- Real hosts, IPs, Expo project IDs or Firebase files committed to this public repo.

## How it works

### The backend

- **What is waiting.** The owner's phone needs, for a workflow, its live waits for the owner, each with:
  - run id and node id;
  - the node's name (title, else its type's title);
  - the node type: `human_input`, `picker` or `display`;
  - the prompt and the schema, exactly as passed to `wait_input`. A Picker's `x-choices` lists ids, labels and details; the values never leave the engine, as today.
  - For a Display: what the desktop's Display window shows for it while it waits, meaning its media (`clip`) and `html`, read through the same routes and rules.
  - when the wait began, so the waits can be ordered.
  
  The scheduler already holds `_waiting` and `waiting_schema`; this exposes them per workflow. A node waiting inside a box counts, named by its own title.
- **The workflow list** gains a `waiting_for_you` flag per workflow: true while any live run of it has a wait for the owner. It is separate from `run: 'waiting'`, which also covers approvals and Operator wakes.
- **Answering** uses the existing `POST /api/runs/{run_id}/input` with `{node_id, value}`. It already refuses a Picker answer that wasn't shown, and answers 409 when the node is no longer waiting. The phone signs in as the owner, so provenance is `owner`.
- **Notifications:**
  - The phone registers its Expo push token with TeamAI after sign-in. *My call:* the token itself is the key, and the phone's device id is kept beside it when there is one. Revoking that device drops its tokens. The app's sign-out first tells TeamAI to drop its token, which is a new call because sign-out today is phone-only. With device approval off, the phone has no device id, so its token stays until sign-out or until Expo reports it gone.
  - Each workflow has a "notify me on the phone" switch, off by default. It applies to every registered phone. *My call:* it is stored in the database beside the workflow's Operator settings, not in the workflow JSON. Flipping it then doesn't bump the workflow's revision (and cause a save conflict on an open canvas), doesn't show up in committed example workflows, and doesn't travel into packages. A renamed workflow keeps its switch, and a deleted one drops it.
  - When a node of a workflow with the switch on starts waiting for the owner, TeamAI sends one notification per wait to every registered token, through Expo's push API (`https://exp.host/--/api/v2/push/send`).
    - Title: the workflow's name. Body: "<Node kind> is waiting for you". Data: the slug, run id and node id, for the tap.
    - Sending must not block or fail the run. A failed send is logged without the token.
    - A token that Expo reports as `DeviceNotRegistered` is dropped.
  - TeamAI needs no Expo credentials to send; Expo's "push security" option stays off.

### The phone app

- **Learning about a wait.** While the app is in the foreground, it checks the picked workflow's waits every 2 seconds and the workflow list's flags on the existing counts poll. Builder's choice: poll or the existing socket, as long as a new wait shows within about 2 seconds and a closed one disappears just as fast.
- **The card:**
  - On the main screen, it covers both panes (Operator and Super), below the top bar.
  - **Other screens** (Settings, Proposals, Files, Tickets and the rest) are never covered. *My call:* they show the same amber strip at the bottom, and a tap on it goes back to the main screen with the card up. Coming back to the main screen any other way also brings the card up.
  - The header shows the node kind, the node's name, and an "aside" control.
  - **Human input, text:** a multi-line box and Send. The record button dictates into the box while the card is up, and the owner can edit before sending. With the card aside, it goes to the pane as today.
  - **Human input, JSON:** the same box. The JSON is checked before sending, with a plain message when it doesn't parse.
  - **Human input, yes/no:** two big buttons.
  - **Picker:** the prompt and one row per choice, with its label and details. One tap sends that choice's id.
  - **Display:** media in order above the markdown (images, audio and video play on the card). The HTML page shows in a sandboxed web view that cannot reach TeamAI or load anything from the internet, and its links and forms are blocked. Its scripts run, as on the desktop: the owner accepted (2026-12-18) that a script could still send a small signal out through browser features the page rules don't cover (WebRTC, connection hints), the same gap the desktop has. The buttons go at the bottom, and a tap sends that button's label.
- **More than one wait.** The card shows the oldest first. After it is answered, the next one shows.
- **Aside and back:** "aside" hides the card and shows the Operator pane. An amber strip above the record button reads "<Node kind> waiting: <node name>" and brings the card back on a tap. The strip stays until the wait is gone. A new wait brings the card up again by itself.
- **Gone elsewhere.** If the wait disappears, because it was answered elsewhere or the run stopped, the card or strip closes. An answer refused with 409 closes it with a short notice, "already answered".
- **The workflow list** shows an amber "waiting for you" mark on each flagged workflow.
- **Notification switch.** The phone shows each workflow's switch where the owner manages that workflow in the app; the builder picks the spot. On first use, the app asks for notification permission.
- **Tapping a notification** opens the app, picks that workflow and shows its card. *My call:* this holds even when the app was on another screen, because the tap is an explicit request. If the wait is already gone, the app just opens on that workflow.
- **Foreground.** While the app is open on that workflow, a notification for it is not shown, because the card already is.

### Owner setup (the owner does these; remind them of each step)

The plan lists these as owner steps. They go in docs/guide/mobile-app.md too, so other users of a build know what applies to them.

1. Create the app's EAS project under the owner's Expo account (`eas init` in `mobile/`). That gives the project ID that push tokens need.
2. Create a Firebase project and add an Android app with package `dev.teamai.app`. Download its `google-services.json`.
3. Give the build `google-services.json` without committing it. It is kept out of git and passed as an EAS file environment variable.
4. In Firebase, create a service account key for FCM V1 and upload it to EAS (`eas credentials` → Android → push notifications).
5. Build a new preview APK and install it.
6. In the app, allow notifications, turn on the switch for a workflow, and run a workflow with a Human input.
7. Later, for iPhone: an Apple push key uploaded to EAS, and a TestFlight build.

Users who install the owner's APK need none of this. Their own TeamAI sends through Expo with only their phone's token, and needs outbound internet only.

## Constraints

- Tests run through `scripts/test.sh`, `scripts/test-web.sh` and `scripts/test-mobile.sh` only.
- mobile/ is PolyForm Noncommercial 1.0.0; the rest is AGPL.
- The public repo holds no real hosts or IPs, no Expo project ID, and no `google-services.json`. The project ID reaches the build through config or an environment variable, not the source.
- CHANGELOG and FILETREE are updated in the same commit, as usual. UI claims are checked by the owner through Eyeball tasks.
- *My call:* reading waits and registering tokens need the owner, through any owner sign-in (the phone's token or this machine). The backend can't tell the store app from the phone's browser. Only the app gets the card and notifications, and the phone's web page stays as it is. TV tokens, Operator tokens and box tokens are refused.

## Left to the builder

- The route names and shapes for the waits and for token registration.
- Polling versus the socket, within the 2-second goal.
- Where the per-workflow switch sits in the app.
- How the phone loads Display media, reusing the desktop's routes and rules.
- The visual details beyond the mockup (Eyeball #552).
