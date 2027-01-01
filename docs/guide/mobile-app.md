# The phone app

TeamAI has a phone app for Android and iPhone, in `mobile/` in the repository. It is a companion to the canvas on your machine, not a replacement: you talk to the Operators, decide the simple proposals and tickets, and look at what an agent handed you. This page says what it does, how to sign in and what asks for the shell password.

The app is new, and it has been used on one iPhone and one Android phone so far. The Android app is attached to a [release](https://github.com/antoniobruchidev/team-ai/releases/tag/v0.5.0); building and installing it yourself is described in `mobile/README.md`.

## Signing in

Open `Connect phone` in Settings → Devices on your machine. It shows a QR code and a link. In the app, scan the code or paste the link. Before it connects, the app asks "Connect to <address>?" with the address the link points at: check it is your machine, then press `Connect`; `Cancel` sends nothing. The link works once and expires after 10 minutes. The link must start with `https`: the app refuses plain `http` on both platforms, and empties the field when it does. Reach TeamAI through your Tailscale address (see the phone access page).

If device approval is on, a phone that is not yet allowed shows "Waiting for the owner" and checks again every few seconds. Press `Allow` for it in Settings → Devices. A denied phone says so and stops checking: `Check again` looks once more, and `Sign out` lets you try another link. While TeamAI cannot be reached, the waiting screen stays as it is.

The token and the device id are kept in the phone's secure storage. The app never displays them, except that a link you paste stays visible in the sign-in field until it is used. On Android, the secure storage is left out of the phone's cloud backup and device transfer.

A link from outside the app (a `teamai:` link on a web page, for example) cannot open any screen: if it launches the app, the app opens on its home screen; if the app is already open, the link is ignored.

## The screen

The top bar holds the workflow picker and five buttons: the super-operator (the robot icon), proposals, tickets, files and settings. Proposals and tickets show a count, and files shows a dot when something new was handed to you. Under the bar is the pane for the chosen workflow's Operator, and a message box with a record button at the bottom.

## Answer waiting nodes on the phone

When a node in the chosen workflow is waiting for you (a Human input for text, JSON or yes/no, a Picker, or a Display with buttons), a card covers the Operator and Super panes on the main screen, below the top bar. The top bar stays usable.

- **Human input**: type or record the answer in the message box under the card (see below); yes/no has two buttons. A JSON answer is checked before it is sent.
- **Picker**: one tap on a choice sends it.
- **Display**: images, audio and video from Storage show above the markdown, then the node's HTML page, which is sealed off: it cannot reach TeamAI or load anything from the internet, and its links and forms are blocked. The buttons are at the bottom.

If several nodes wait, the oldest comes first. `Aside` hides the card. An amber strip above the message box, "<Kind> waiting: <name>", brings it back. On the other screens (Settings, Proposals, Files, Tickets and so on) nothing is covered: the strip shows at the bottom, and a tap goes back to the main screen with the card.

If the node was answered somewhere else, or the run stopped, the card closes by itself. An answer that arrives too late says "Already answered". In the workflow list, a workflow with a waiting node has an amber "waiting for you" pill.

While the card of a Human input for text or JSON is up, the message box at the bottom answers that node. A text you had already started for the Operator still goes there, as the line above the box says. If the node stops waiting before you send, nothing is sent and your text stays. With the card put aside, the message box goes to the pane as before.

### Notifications

Each row of the workflow list has a bell, shown only in builds with push set up. It is off by default. The first time you switch one on, the phone asks permission. A notification carries only the workflow's name and "<Kind> is waiting for you" (Human input, Picker or Display), never the prompt or choices. It goes through Expo and Google. Tapping it opens that workflow's card. Nothing is shown while the app is open on that workflow. Signing out in the app asks TeamAI to stop notifications for that phone; if TeamAI cannot be reached at that moment, it cannot.

The one-time setup is in `mobile/README.md`, "Push notifications (the owner sets these up once)". Your TeamAI needs outbound internet to reach `exp.host`.

## When TeamAI cannot be reached

At launch the app shows "Connecting…" until TeamAI answers or a request gives up. A request gives up after 15 seconds (30 for the shell password and starting the super-operator, about 4 and a half minutes for a voice clip sent to the machine). While TeamAI cannot be reached, the top bar says "Cannot reach TeamAI, retrying", the menu buttons are hidden, and once it answers again the conversations and terminals reopen and the workflow list is read again. The app never sends anything a second time by itself: a voice message that got no answer says "No answer from TeamAI: it may have arrived. Check the session before sending again.", and an approve, reject, dismiss or return that got no answer says it may have been applied and to pull to refresh before trying again.

## The Operator pane

The pane opens on the conversation, as text that wraps to your phone whatever size the session has in other windows. If the Operator is stopped, a `Start operator` button takes its place.

- Your own messages are bubbles on the right. Run results and other TeamAI messages to the Operator are small grey lines. The agent's private thinking isn't shown.
- Tool calls in a row share one line, with how many failed or were refused in red. Tap the line to list them, then tap one to see its input and output (long ones are cut; the terminal has the rest, and in a very long session the oldest are no longer kept). A tool call on its own opens at once.
- Scroll up for earlier messages. While you are scrolled up the text stays put, also when you leave the app for a moment, and a round arrow button jumps to the latest. If more than 100 entries (messages and tool calls) came while the app was away, the list starts again from the latest. In a very long session the oldest messages go, and the top says "Earlier messages are no longer shown".
- Under the last message, a line says "Working…" while the agent is busy and "Waiting for you" when it asks something. "May be waiting for you" means it is busy but its screen has not changed for 10 seconds: press `Terminal` beside it to look.

`Terminal`, at the top right, shows the live terminal, read-only, and `Conversation` goes back. The app remembers the choice until it closes or you sign out, separately for the Operator and Super. When the conversation can't be shown, because your TeamAI is older or the agent's records can't be read, the pane shows the terminal and says why. It also shows the terminal if the agent has started but there is still no conversation after a few seconds, as a start-up question may be waiting there.

When the session shows a numbered menu, such as a permission prompt, the pane shows one button per choice plus `Esc`, with the question above them. A long question scrolls, and so does a long list of choices, with `Esc` last. An arrow means there is more below. If the app can't read the question it says "Open the terminal to see the question". The buttons become pressable a moment after the menu appears, and a tap sends that key once. When the connection to the terminal drops, or you come back to the app, the buttons go until the terminal's screen has been read again.

Codex asks differently: it writes the question as a message and doesn't wait for the answer. When such a message holds one question with choices, the conversation shows a button per choice too. A tap sends that choice as your message; `Not now` puts the buttons away. They also go as soon as you write something else.

The app sends no other keys to the Operator. You talk to it through the message box below.

## Messages and voice

The box at the bottom takes your message to the Operator of the chosen workflow, to the super-operator while its pane is open and it is running, or to the waiting Human input whose card is up. Type in it, or tap the record button inside it to record and tap again to stop; what was heard fills the box, where you can correct it. While the box holds text, two buttons take the record button's place: discard (the bin) and send. A line above the box says where the text goes. Nothing is sent as a message until you tap send, and if sending fails the text stays in the box with the reason above it; tap the reason to dismiss it. Dragging the conversation closes the keyboard.

A recording stops by itself at 5 minutes, and with `On this phone` also when the phone's recognition ends by itself (the iPhone stops it after about a minute): the box then holds the text heard so far. Settings → Transcription decides where the audio is turned into text.

- **On my machine** (the default). Your recording goes to your TeamAI and is turned into text there.
- **On this phone**. Your phone's own speech service turns your voice into text. Apple or Google may process the audio on their servers. Nothing goes to TeamAI until you press Send. A language picker (Italian or English) appears for this choice.

If the phone has no speech recognition, Settings says so and `On this phone` is disabled. The microphone, and for `On this phone` speech recognition, each ask for permission the first time. The app does not offer an "on-device only" recognition switch.

## The super-operator and the shell password

The robot icon in the top bar opens the super-operator's pane, over the Operator's; a white ring around the icon means the pane is open, and its colour tells the super-operator's own state (red: stopped, green: running, amber: running with the dogs out). The X in its header, or the robot icon again, closes it and leaves the super-operator running; `Stop` ends the super-operator and closes the pane. The super-operator runs as you, so several things need the shell password, which you type once and which the phone keeps in memory only. The password sheet names the server it is for and what it is about to do (for example "Type it to start the super-operator."), and it closes by itself, doing nothing, if the app goes to the background. The server asks for it again after 10 idle minutes, and `Lock now` in Settings → Shell ends it at once. Watching a terminal or a conversation does not count as activity, so during a long watch the super-operator's pane (and the handed-command screen) can drop back to `Unlock to watch` (`Unlock to continue` on a command): unlock again and it carries on. Signing out first ends the unlock on the server, as `Lock now` does, then forgets it on the phone; if the server cannot be reached then, its copy lapses after 10 idle minutes.

Its pane works as the Operator's does: the conversation first, `Terminal` and `Conversation` to switch, and one button per choice plus `Esc` when the session shows a numbered menu, such as a warning at start or a permission prompt.

Need the shell password:

- starting the super-operator;
- letting the dogs out;
- reading its conversation or watching its terminal;
- speaking to it (a voice message sent to it);
- answering a menu on its screen (the buttons below).
- the text of a handed shell command, and running it.
- approving a proposal that gives a workflow access to a new folder of the computer. An app older than this asks for no password and shows why it was refused: approve it in the browser then.

Do not need it:

- reading whether it is running;
- stopping it;
- bringing the dogs in;
- reading the list of files and of handed commands (a command's text shows only after you unlock).

For the super-operator to be usable from the phone, the machine needs shell handoffs on (`HARNESS_SHELL_HANDOFF=1`), a shell password set (`scripts/shell-password.sh`) and device approval on, because the unlock belongs to an approved device. Otherwise starting it, the dogs and typing to it stay on your machine (see Security and Phone access).

## Proposals

The Proposals screen lists what waits for you, newest first, and shows the facts of each one. Approving is offered only for these kinds: code, node, limits, registry, sites, group, stop service, box agent and profile. Approving a node or code proposal lets that code run in the workflow. For a node or code proposal that replaces an existing version, the phone shows the whole new code but not the difference from the old one: it says "The full diff is on the desktop".

Only `Reject` is offered, with the line "Decide this one on the desktop", for:

- deploy, update, settings push, remove and master-node proposals, and any kind the app does not know;
- a node or code proposal that adds new providers, or uses a service whose keys the phone cannot see (any service from a provider other than RunPod, or a conflict that names a provider);
- a proposal of any kind with text too long for the phone to show in full (text is cut at 20 000 characters).

Only `Reject` is offered, with a line saying to pull to try again, when:

- a node proposal's test result could not be read;
- a limits proposal's current limits could not be read (while they are being read, the line says "Reading the current limits…").

Neither button is offered while the reviewer holds a proposal, or when the phone could not read the reviewer's list ("Could not check the reviewer: pull to try again").

## Tickets

The Tickets screen lists open tickets and shows one as text. You can dismiss a ticket (the phone sends the fixed reason "Dismissed on the phone") or return it to the Operator with a note you type. Editing a ticket, and sending it to Claude, stay on the desktop.

## Files and handed commands

The Files screen lists what the Operator and the super-operator handed you: files and shell commands. A file opens on the phone: markdown and text as text, an image as an image, and HTML in a view that says "Shown without scripts or network": the app blocks scripts, loading from the network, links and frames. A file too large for the phone says so.

A handed command opens on its own screen with its reason, where it would run and the command itself. Seeing it needs the shell password. It runs only when you press `Run`: opening the screen never runs it, and Run is offered once. Read all of it first: it runs as you, on your machine.

After `Run`, a row of keys (Enter, Ctrl-C, Tab and the four arrows) and a text field with `Send` appear, greyed until the command is running; once it has ended they go. What you type goes to the command, which runs as you on your machine. If the command has not started a moment after `Run`, the screen says "It has not started: press Enter below" and offers the same keys. `Close` (asks first) closes the command. If the unlock lapses, the screen offers `Unlock to continue`.

## Cast to your TV

You can show a workflow's canvas on a Chromecast or Google TV. Pick a workflow with the picker in the top bar and tap `Cast` next to it (the button appears only when the app was built with a receiver app ID), then choose a Chromecast or Google TV on the same network.

The TV shows only that workflow's canvas, full screen and fitted to the screen, and keeps it live: run states and edits made by the Operator, the super-operator or any open tab appear as they happen, and changed nodes glow briefly. Display, Picker and Human input windows and the files the Operator hands over appear too, view-only. The TV never takes input. Shell handoffs, approvals, settings, Operator replies and the super-operator's files never appear on it.

Picking another workflow on the phone switches the TV to it. Stopping the cast ends the TV's access.

### Steer the TV through the Operator

While you cast a workflow, that workflow's own Operator (not the super-operator) can move the TV's view when you ask it. Say it the way you would to a person:

- "show me the hazard finder": the TV zooms to that node and shows its last run on the right, with its inputs and outputs.
- "zoom out": the TV shows all of what is on screen: the whole workflow, or the whole inside of the open box (the box stays open; "go back" leaves it).
- "open Prep": the TV opens the box called Prep.
- "go back": closes the run panel if one is open, otherwise leaves the box. Say it again to go up one more level.
- "go back to that node and run from it again": the Operator runs the workflow again starting at that node, using the inputs it got last time.

Use the names you read on the canvas. If a name fits several nodes, the Operator asks which one you mean instead of guessing. The TV stays where it was put: it no longer moves by itself, apart from refitting the whole view when the workflow's size changes.

The TV still takes no input, and the Operator never answers a Human input or a Picker for you, whatever the TV shows.

With Claude Code, the Operator gets these tools as casting starts and loses them when it stops. OpenCode receives the same notice (`notifications/tools/list_changed`), but it is not confirmed that it refreshes the tool list mid-session. Codex is not known to act on that notice yet (an open request asks for it). With a runtime that ignores it, the tools appear the next time that Operator starts while you are casting.

Two ways to feed the TV:

- **Relay** (the default): the phone passes the live feed to the TV. It needs no domain or certificate, but the app must stay open: while it relays, the app keeps the phone's screen on. If the phone stops, the TV dims after about 25 seconds. In this mode images show as small previews and clips as a still frame.
- **Direct**: in Settings, set `TV address` to an https address the TV can reach TeamAI at. It must serve only the TV page and the TV routes. The TV then keeps updating while the phone is locked or the app is closed, with full images and playable clips. Stop casting ends it; a TV left casting stops 12 hours after the phone last renewed it (the app renews while it is open). How to set up the server side is in "Cast to a TV" and "Cast with your own receiver" in `mobile/README.md`.

To use your own receiver instead, see "Cast with your own receiver" in `mobile/README.md`. Apple TV and AirPlay are not supported yet.

## What stays on the desktop

The canvas and building workflows, deploys, Settings (providers, models, devices, secrets), approving device requests, editing tickets and sending them to Claude, and the proposals listed above as desktop-only. The app has no "Say it" for menus and does not read replies aloud: both are on the phone web page.

## Settings

Settings in the app has five parts: Server (its address, whether the phone is registered as a device, `Sign out`), Transcription, TV address, Shell and About. Signing out asks first, ends the shell unlock on the server, forgets the session and the unlock on the phone, and returns to the sign-in screen. The transcription choice stays on the phone after signing out.
