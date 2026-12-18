# Cast the canvas to a TV — design

Date: 2026-12-11. Status: draft for the owner's approval.


## Intent

The owner sits on the sofa with the phone app open, talking to super or a
workflow's Operator by voice. Today the only place to *see* what that does is the
desktop canvas. This feature puts the canvas on the TV: pick a workflow on the
phone, tap Cast, and the TV shows that workflow full screen, live, as the
Operator runs it and as the Operator or super changes it. The phone stays the
microphone; the TV is a screen, never an input.

It is for the owner's own setup first. Nobody else uses the app yet (no
buyers; the paid app is not on sale), but anyone who clones the public repo
and builds the app for their own use must be able to cast to their own TV
with no domain, no certificate and no account on anyone's server.

## Goals

- A **Cast** control in the phone app (Android and iPhone) that starts and
  stops casting to a Chromecast or Google TV on the same network.
- The TV shows the workflow **picked on the phone**; picking another one on the
  phone switches the TV.
- **Only the canvas**: nodes, wires and boxes exactly as the desktop canvas draws
  them on localhost, full screen, no sidebars, toolbars, run panel, menus or
  conversation text.
- **Live**: node states follow the workflow's live run (the same run a
  desktop tab attaches to on load, and the newer one when it starts); edits
  saved by the Operator, super or any tab redraw immediately (the existing
  `workflow_changed` broadcast). A node that an edit adds or changes glows
  briefly.
- **Framing**: the whole workflow fits the screen, and refits when the graph
  changes size. The camera is one piece of state the TV page owns, so later
  tools can drive it (see Non-goals).
- **Run windows appear on the TV too**, as they do on the desktop canvas:
  Display windows (markdown, HTML, images, clips), Picker choices and Human
  input dialogs. On the TV they are view-only: no buttons work, no field takes
  text. They open and close as they do on localhost.
- Works for every buyer through the **phone relay** (below), and for anyone
  with their own HTTPS address (the owner's case) through **direct mode**.

## Rollout

1. **This version: the owner's TV.** The receiver is registered in the owner's
   Google Cast console, unpublished, with the owner's TV registered as a test
   device.
2. **Once it works on the owner's TV, the owner publishes the receiver.** A
   published receiver loads on any Chromecast or Google TV for any app that
   knows its ID, so a clone of the repo casts with no setup.
3. The receiver app ID comes from the mobile app's build config, defaulting to
   the owner's ID (not a secret, safe in the public repo). Anyone can override
   it with their own receiver (their own Cast console account, the TV page on
   any static HTTPS host, their own test devices). The mobile README gets a
   short "cast with your own receiver" section.
4. The app carries only the app ID, never the page's address: that lives in
   the Google Cast console. Moving the page off the file-sharing host later
   means changing the console and nginx, no build.

## Non-goals (this version)

- Camera control: zoom, focus, follow-the-active-node. A later version gives the
  Operator tools the owner triggers by voice to move the TV's camera.
- Interacting with Display, Picker or Human input windows from the TV or by
  gesture. The owner has ideas for this; later.
- Gesture control of the TV (the unmerged gestures branches); later.
- Apple TV / AirPlay. Not built now, but **nothing may be shaped against it**:
  the TV view is a plain web page fed by a message source, with no Cast-SDK
  assumptions in its rendering code, so an AirPlay external-display scene in
  the iPhone app could host the same view later.
- A hosted relay server that carries users' data through the owner's site.
  Could become a paid add-on later if buyers ask.
- Showing the conversation transcript on the TV.
- *(Built, owner's go 2026-12-11: a receiver page hosted on another origin
  than the user's TeamAI may call `/api/tv/` cross-origin when that origin is
  listed in `HARNESS_TV_ORIGINS`; CORS covers `/api/tv/` only, no
  credentials. Since 2026-12-18 the default list holds the published TV
  page's origin, so casting needs no `.env` change on any install (owner's
  call); the setting replaces it, and an empty one allows no other origin.)*

## Anti-goals (failure even if it works)

- Exposing TeamAI's API to the internet. In direct mode only the read-only
  feeds a TV needs are reachable, with a token that can do nothing else; the
  Operator, shell handoffs, settings, approvals and every write stay
  tailnet-only exactly as today. Accepted risk: since the TV renews its own
  token, a leaked TV token gives up to 12 hours of read access to one
  workflow; if the phone app no longer holds the token (so Stop casting cannot
  revoke it), only renaming or deleting the workflow (or restarting TeamAI,
  which keeps TV tokens in memory) ends it early.
- Users' workflow data passing through the owner's server in relay mode. The
  owner's site serves a static page and nothing else.
- The TV ever saving a workflow or answering a run. It is a watcher; it can
  never cause a save conflict.
- Real hostnames, IPs or the owner's domain in the public repo (the repo is
  public; the receiver URL lives in the Google Cast console and the owner's
  nginx repo, not in team-ai).

## Constraints and facts found

- **Live feeds exist.** `/ws/workflows/{slug}` broadcasts `workflow_changed`
  with the full workflow and its revision on every save
  (`backend/app/api/workflows.py:245`); `/ws/runs/{run_id}?after=N` replays a
  run's events, then streams new ones (`backend/app/api/ws.py`). The desktop
  canvas builds its whole live view from these plus the initial workflow and
  run list (`frontend/src/App.tsx` `restoreRuns`, `frontend/src/store/run.ts`,
  `frontend/src/store/workflow.ts`).
- **Many devices on one workflow is already safe.** Saves carry a revision; a
  stale save gets 409 and the saving tab merges three-way
  (`frontend/src/store/merge.ts`). The TV never saves, so it adds nothing here.
- **Several workflows can be live at once** (one live run per workflow);
  switching the TV changes what it shows, not what runs.
- **Scoped tokens exist.** Operator tokens are already limited to one workflow
  on both sockets (`principal_ws` + slug check). A TV token follows that
  pattern.
- **Google Cast**: a receiver is a web page at one HTTPS URL registered under a
  receiver app ID in the Google Cast developer console (owner's account,
  one-time fee). Sender and receiver exchange messages on a custom namespace;
  one message is at most 64 KB, so large payloads are chunked. In React
  Native the sender is `react-native-google-cast`, which needs a dev build
  (the app already ships through EAS dev/production builds, not Expo Go).
- **Browsers on the TV cannot reach a user's private TeamAI directly**: a page
  loaded over HTTPS cannot open `ws://` (mixed content), and Chrome blocks
  public pages from reaching private addresses. Hence the phone relay.
- **The phone already holds live sockets** to the backend with its own token
  (`mobile/src/api.ts` `socketUrl`) and already bundles a web page into the app
  (`mobile/terminal-web`, `mobile/scripts/build-terminal-html.mjs`).
- **The owner's nginx** (`/media/dev/nginx_docker`, separate repo) serves the
  file-sharing hostname with a real certificate and already has a snippet
  included in both its up and off states (`conf/snippets/teamai-frames.conf`),
  so a route there works even while file sharing is switched off.
- The phone app is open whenever the owner talks to super or the Operator, so
  the relay's need for the app to be running costs nothing.

## How it works (decided)

### Parts

1. **TV page** (the Cast receiver). A new build entry of the existing frontend
   (`frontend/`), reusing the canvas components and the workflow and run
   stores, rendered with every chrome element off and interaction disabled. It
   does not open sockets itself in relay mode; it is fed by a **message
   source** with two implementations:
   - *relay*: messages from the phone over the Cast custom namespace;
   - *direct*: the TV opens the backend's read-only feeds itself with a TV
     token.
   Both deliver the same messages, so the canvas code does not know which is in
   use.
2. **Hosting the TV page**: one static build, served at a path on the owner's
   file-sharing hostname over :443 through a new nginx snippet included in both
   share states (like `/f/`). This one URL is the registered receiver for the
   owner *and* every buyer; it serves files only, never data.
3. **Phone sender**: the Cast button, device picker (the Cast SDK's), session
   start/stop, and the relay: when casting it opens the workflow feed and the
   live run's feed for the picked workflow, fetches the initial workflow and
   run list, and forwards everything to the TV in the shared message format,
   chunked under 64 KB. Picking another workflow tears those down and starts
   over for the new one.
4. **Direct mode** (owner, and any buyer with an HTTPS address): the phone asks
   the backend for a **TV token** for the picked workflow and sends the TV the
   backend's public address and that token instead of relaying. The TV opens
   the feeds itself and keeps going when the phone sleeps.
   *(Owner's decision, 2026-12-11: the TV renews its own token, so it keeps going
   while the phone is locked; each token chain ends 12 hours after the phone's
   last issue, and Stop casting revokes the whole chain.)*
5. **Backend**: a new principal kind for the TV token: one workflow, read-only,
   short-lived, minted by the owner's or phone's token, revocable. Accepted on
   the workflow feed, that workflow's run feeds, and the read-only GETs the TV
   needs (workflow, run list, the media a Display window shows), plus one POST,
   `/api/tv/token/renew`, which mints only a token for the same workflow in the
   same chain, capped at 12 hours from the phone's last issue. Refused
   everywhere else.
6. **Owner's nginx** (separate repo): the snippet serves the TV page and
   proxies only the routes in point 5 to TeamAI; nothing else on that hostname
   reaches it.

### Which mode

Direct when the phone app's new **TV address** setting holds an HTTPS address
the TV can reach the backend at; otherwise relay. The app has no such setting
today (it only knows the tailnet address it signed in with, which a Chromecast
cannot reach), so this version adds one, user-entered, empty by default. For the
owner it is the file-sharing hostname, kept in the app's settings, never in the
repo. *(My call: try direct first, fall back to relay if the TV reports it
cannot connect within a few seconds.)*

### Which workflow

The TV follows the workflow picked in the phone's Operator pane
(`mobile/src/OperatorPane.tsx`), the app's only workflow pick. Talking to super
does not change it. *(My call: files super hands over belong to no workflow and
do not appear on the TV.)*

### Security rules the build must keep

- Requests nginx proxies from the internet arrive from loopback. They must
  never count as "this machine": the snippet always sends `X-Forwarded-For`
  and `X-Forwarded-Proto`, which `from_this_machine`
  (`backend/app/api/identity.py`) already treats as remote, and a test pins it.
- The workflow feed also carries `shell_handoff`, `file_handed` and
  `operator_reply` messages. A TV token's feed carries only what the TV shows:
  `workflow_changed` and, per the calls below, handed files; never handoffs
  or replies.
- The TV token is refused on every route outside its read-only list, and on
  any workflow but its own.

### Versions

*(My call:)* every relay and direct message carries a protocol version. The one
hosted TV page supports the current version and the one before; an older
TeamAI gets a plain "update TeamAI to cast" frame on the TV instead of a broken
canvas.

## Calls I made (owner to check)

- Run windows on the TV: Display, Picker, Human input, as the owner asked, and
  **handed files** (the Operator showing the owner a file) because they open in
  the same kind of window on localhost. **Not** on the TV: shell handoffs,
  write approvals, device or paid-spend approvals, settings. Those carry
  commands or secrets, or need the owner's decision, and stay on owned screens.
- In relay mode, media in Display windows goes through the phone: images as the
  existing small previews (`backend/app/api/thumbs.py`), clips as their poster
  frame with no playback. Full images and playable clips need direct mode.
- When the phone stops relaying (app closed, connection lost), the TV keeps the
  last frame, dimmed, until the phone comes back or the Cast session ends.
- The glow for an added or changed node lasts about two seconds.

## Left to the builder

- Names: the principal kind, the namespace string, the build entry, routes.
- The exact relay message format and chunking, as long as both modes share it.
- TV token lifetime and how it is renewed during a long cast.
- How the TV page reports "cannot connect" back to the phone for the fallback.
- Where the receiver app ID lives in the mobile config.
- The nginx snippet in the owner's nginx repo is part of the plan (it is local
  and small). Registering the receiver in the Google Cast console (owner's
  account, fee) and deploying the TV build to the server are owner steps the
  plan lists, not automates.
- Test approach; the TV page's look follows the desktop canvas (`theme.css`).
