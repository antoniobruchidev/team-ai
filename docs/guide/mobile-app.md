# The phone app

TeamAI has a phone app for Android and iPhone, in `mobile/` in the repository. It is a companion to the canvas on your machine, not a replacement: you talk to the Operators, decide the simple proposals and tickets, and look at what an agent handed you. This page says what it does, how to sign in and what asks for the shell password.

The app is new. It has been written and its logic tested, but nobody has run it on a phone yet, so treat this page as what the code is meant to do. Building and installing it is described in `mobile/README.md`.

## Signing in

Open `Connect phone` in Settings → Devices on your machine. It shows a QR code and a link. In the app, scan the code or paste the link. The link must start with `https`: the app refuses plain `http` on both platforms. Reach TeamAI through your Tailscale address (see the phone access page).

If device approval is on, a phone that is not yet allowed shows "Waiting for the owner" and checks again every few seconds. Press `Allow` for it in Settings → Devices. A denied phone says so, and `Sign out` there lets you try another link.

The token and the device id are kept in the phone's secure storage and are never shown on screen.

## The screen

The top bar holds the workflow picker and five buttons: the super-operator, proposals, tickets, files and settings. Proposals and tickets show a count, and files shows a dot when something new was handed to you. Under the bar is the pane for the chosen workflow's Operator, and a record button at the bottom.

## The Operator pane

The pane shows the Operator's terminal, read-only. If the Operator is stopped, a `Start operator` button takes its place. When the session shows a numbered menu, such as a permission prompt, the pane shows one button per choice plus `Esc`. A tap sends that key.

The app sends no other keys to the Operator. You talk to it by voice.

## Voice

Tap the record button to record and tap again to stop. You see the text and can `Send` or `Cancel` it (the text is shown, not editable); nothing is sent to TeamAI as text until you press Send. The text goes to the Operator of the chosen workflow, or to the super-operator while its pane is open and it is running. Settings → Transcription decides where the audio is turned into text.

- **On my machine** (the default). Your recording goes to your TeamAI and is turned into text there.
- **On this phone**. Your phone's own speech service turns your voice into text. Apple or Google may process the audio on their servers. Nothing goes to TeamAI until you press Send. A language picker (Italian or English) appears for this choice.

If the phone has no speech recognition, Settings says so and `On this phone` is disabled. The microphone, and for `On this phone` speech recognition, each ask for permission the first time. The app does not offer an "on-device only" recognition switch.

## The super-operator and the shell password

The `Super` button in the top bar opens the super-operator's pane. The super-operator runs as you, so several things need the shell password, which you type once and which the phone keeps in memory only. The server asks for it again after 10 idle minutes, and `Lock now` in Settings → Shell ends it at once. Signing out forgets it too.

Need the shell password:

- starting the super-operator;
- letting the dogs out;
- watching its terminal;
- speaking to it (a voice message sent to it);
- the text of a handed shell command, and running it.

Do not need it:

- reading whether it is running;
- stopping it;
- bringing the dogs in;
- reading the list of files and of handed commands (a command's text shows only after you unlock).

This needs the machine to have shell handoffs on and a shell password set (see Security). Otherwise these stay on your machine.

## Proposals

The Proposals screen lists what waits for you, newest first, and shows the facts of each. The phone decides nothing it cannot show in full. These kinds can be approved or rejected: code, node, limits, registry, sites, group, stop service, box agent and profile. A node proposal needs its test result to be readable, and a limits proposal needs the current limits to be readable; if they are not, only Reject is offered and the screen says to pull to try again.

Other kinds (deploy, update, settings push, remove, master nodes), and any proposal that adds a provider, uses a provider whose key names live in Settings, or has text too long for the phone to show in full, offer Reject only and say "Decide this one on the desktop". Text is cut at 20 000 characters on the phone.

While the reviewer holds a proposal, or when the phone cannot read the reviewer's list, the phone offers neither button.

## Tickets

The Tickets screen lists open tickets and shows one as text. You can dismiss a ticket (the phone sends the fixed reason "Dismissed on the phone") or return it to the Operator with a note you type. Editing a ticket, and sending it to Claude, stay on the desktop.

## Files and handed commands

The Files screen lists what the Operator and the super-operator handed you: files and shell commands. A file opens on the phone: markdown and text as text, an image as an image, and HTML in a view with JavaScript off and no file or network access. A file too large for the phone says so.

A handed command opens on its own screen with its reason, where it would run and the command itself. It runs only when you press `Run`, and reading it needs the shell password. Read all of it first: it runs as you.

## What stays on the desktop

The canvas and building workflows, deploys, Settings (providers, models, devices, secrets), approving device requests, editing tickets and sending them to Claude, and the proposals listed above as desktop-only.

## Settings

Settings in the app has four parts: Server (its address, whether the phone is registered as a device, `Sign out`), Transcription, Shell and About. Signing out asks first, forgets the session and the shell unlock and returns to the sign-in screen. The transcription choice stays on the phone after signing out.
