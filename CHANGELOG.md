# Changelog

Notable changes to TeamAI, in plain language. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- The one-command install works from its short address: `curl -fsSL https://antoniobruchi.dev/install/teamai.sh | bash`.

## [0.5.1] - 2027-01-01

Update soon: this version fixes what a security review of TeamAI found.

### Changed

- Every browser has to sign in again once after this update: run `teamai open`, or `scripts/login.sh` in a copy of the repository. A phone app connected with `Connect phone` stays signed in. Scripts that kept a copy of the owner token must read `~/.config/harness/owner_token` again.
- On another device, the page that says you are not signed in shows the command that makes a sign-in link for that device.

### Added

- `Sign out all browsers` in Settings → Devices, and `python -m app.tokens rotate-owner`: both replace the owner token and sign out every browser.

### Security

- A browser no longer keeps your owner token in its cookie. A browser sends a cookie to every port of the same computer, so any program there that you opened in it could have received the token. TeamAI replaces the owner token once at the first start of this version. If you use TeamAI in the browser of a phone, also press `Rotate phone token` in Settings → Devices.
- An approval of code covers that code only, and approvals from an older version that could mean two things are forgotten at the first start. Before, a workflow could be written so that approved code ran as part of other code that nobody had seen, or ran in another node with other folders.
- A phone, or another device, needs your shell password before it can save or import a workflow that gives access to a folder that this workflow did not have. With the shell off, new folders can be added only from the computer TeamAI runs on. The same holds for approving a proposal that gives one, and the Approve button in Telegram no longer does that.
- A Storage or an App can no longer be given `/tmp`, or a folder that holds a socket or a named pipe: through one, code could reach programs of yours outside the sandbox, even with no network. If one of your workflows uses a folder in `/tmp`, move that folder.
- The list of devices no longer shows the secret each device signs in with.
- The environment values of Python nodes, Apps and Docker containers are no longer on the command line, where other users of the computer could read them.
- A secret is hidden in logs and answers also when it is written in another form, for example inside JSON or in a web address.
- The files that hold tokens, and the database of runs, can be read by your user only.
- A signed webhook message that was already taken is refused also after TeamAI restarts.
- An answer from Telegram to an older question no longer counts for a newer one, and an Operator can put off a question to you for an hour at most.
- A message from an Operator to the super-operator can no longer look like a message of TeamAI.
- The phone's token alone can no longer sign out the browsers of your computer, and you hear of a new device as soon as it signs in.
- The pages that describe TeamAI's API are gone: they opened without signing in.
- The install command refuses a download that is not exactly the release it was made for.
- The guides no longer say that an HTML page in a Display or from the Operator has no network. It loads nothing, but a hostile page could still send out what it shows.

### Fixed

- When two answers to the same question arrive at the same moment, the second is refused. Before, it was accepted and then lost.

## [0.5.0] - 2027-01-01

### Security

- TeamAI no longer keeps a Claude token. One saved in `Settings` > `Codespaces` is deleted at the first start, and a notice tells you so. A backup from an upgrade may still hold it: if you use that token nowhere else, revoke it in your Claude account.

### Removed

- `Start build` no longer runs in a GitHub Codespace. It uses the claude.ai/code Routine or GitHub Actions. A Codespace build that is still running is followed and cleaned up as before.

## [0.4.0] - 2026-12-30

### Security

- An upgrade and an uninstall close `.env`, which holds your keys, to other users of the computer before they copy it, so the copy is closed from its first moment too.

### Added

- On a Mac with macOS 15 or later, `scripts/setup-operator-user-macos.sh` sets up the Operator's own user, and removes it again with `--uninstall`. The Operator's programs start in a session of their own there, away from your desktop, clipboard and screen. They can show no macOS alert on your screen, reach no Bluetooth or printer, make no background jobs, and cannot use `cron` or `at` or sign in over SSH. Start is refused, and names the setting to remove, when a setting would go around that. Service nodes that run a container say that they do not work on a Mac. There the Operator takes only a Codex version that was checked on Macs.
- The same install command works on a Mac with macOS 15 or newer. So far it is tested only on GitHub's machines (macOS 15 with an Apple and an Intel chip, 26 and 27 with an Apple chip), not on anyone's own Mac; the README says what is not tested. It brings its own Python, and TeamAI starts when you log in.
- Workflow code runs in a sandbox on a Mac too (macOS 15, 26 and 27). Some limits are weaker than on Linux; "The sandbox on a Mac" in the Security guide lists them.

### Fixed

- An upgrade that does not work goes back to the old version also when no Operator ever wrote a ticket. Before, it stopped half way.

## [0.3.4] - 2026-12-30

Update if you use an App whose settings someone else wrote, for example from an imported workflow or proposed by the Operator. After the update, look through the arguments and environment values of such Apps.

### Security

- An App with hostile settings could get more than you approved: it could read some values of your login session and get around parts of its sandbox. You are affected only if you use an App whose settings someone else wrote. All versions since 0.1.0 are affected. The settings of an App now reach it exactly as they are written. Packages cannot hold an App, so they need nothing for this.

### Changed

- `$NAME` or `${NAME}` in a folder, an argument or an environment value of an App is no longer replaced with a value. If an App of yours relied on that, write the value itself.

### Fixed

- Code with network access reaches IPv4 addresses and finds names again on a computer that has lost the route to its own network, as can happen when it is connected by cable and by Wi-Fi at once. What is closed to that code stays closed. Build and deploy a package again if it needs this too.
- If TeamAI found no network for such code when it started, it now looks again when a run needs it or the page is loaded, at most once a minute. A restart is no longer needed. The notice in the canvas can stay until you load the page once more.
- An App that has network access answers again on systems with a newer network helper (`passt`). Before, it could seem never to start on a computer in a home network.

## [0.3.3] - 2026-12-24

Update if you run workflows with code that you did not write yourself. After the update:

- Install your system's updates, also on servers that run your packages. Nodes with a folder, and package installs, now need a current bubblewrap. Debian 12 and 13 and Ubuntu 24.04 and 26.04 have it in their updates. Without it such a node stops and says why.
- On Debian 12, also install the newer kernel from Debian's backports. With the standard kernel, code in a workflow can make the disk read-only. This is a fault of that kernel, not of TeamAI, and this update does not change it.
- Build and deploy your packages again. A package holds its own copy of the sandbox, so one made with an earlier version stays affected.
- If you installed TeamAI by hand, run `chmod 600 .env` in its folder.
- If the path of a Storage node or of an App's folder goes through a link, also one that you made, that node waits after the update, and the nodes that use its folder do not run meanwhile. TeamAI cannot tell your link from one that hostile code made. Its warning says where the link leads. If that is the folder you mean, write it as the path and save. Ordinary paths without a link need nothing.
- If you have a box with an input that is not wired yet, its code waits once you wire it, also when you wrote it yourself: TeamAI did not note who wrote it. Let the Operator propose it.

### Security

- Hostile code in a workflow could get at folders that you did not give it. You are affected if a workflow has code that you did not write, may write in a folder, and uses more than one folder. The code could read other folders of your account, and in some cases change them. This includes folders that TeamAI never allows, such as `~/.ssh`. All versions since 0.1.0 are affected. A run and an App now get only the folder that TeamAI checked. An App can no longer mount a folder that lies inside another one it mounts, unless both show the same files.
- Saving a workflow could approve a folder that you did not choose. This needed hostile code in a workflow that may write in a folder. The workflow could then use that other folder, but never one that TeamAI does not allow, such as `~/.ssh`. All versions since 0.1.0 are affected. Your save no longer approves the place where a link leads: the node waits, and its warning says where the link leads. Links of the system itself, which only the administrator can change, do not count.
- Hostile code could also lead a node to a folder that you approved for another workflow, and files there could be read, changed or deleted. All versions since 0.1.0 are affected. An approval of a folder now holds for a path with a link only if it was given for that link.
- A folder that the Operator chose keeps waiting when you change the access of its node. Before, that change approved the folder. In the same way, a Storage that the Operator wired to a node keeps waiting when you change the node's code or the access. All versions since 0.1.0 are affected.
- The path of a Storage folder can no longer have line breaks or other control characters in it, so an approval always names exactly one path. A node with such a path does not run until you choose another.
- A proposal of the Operator now always approves the very folder that it shows you.
- Code that the Operator put in a box whose input was not wired yet could be approved by your save when you wired the box. It now waits for your approval like its other code. All versions since 0.1.0 are affected.
- Hostile code in a workflow could also make TeamAI itself use files outside a Storage folder. The Storage page could list, show or delete such files. The image and video nodes could read an image or write one there, and could put such an image in the public folder or send it to the provider. All versions since 0.1.0 are affected. Links that stay inside the Storage folder still work.
- An image or a video that a workflow wrote is opened only as one of the usual formats. Before, hostile code could have a file opened outside the sandbox by another program on your computer. Previews are made as before for PNG, JPEG, GIF, WebP, BMP, TIFF, AVIF and ICO images, and for MP4, MOV, M4V, MKV, WebM, AVI and MPEG videos. Any other content gets the plain icon.
- The size limit of a Storage folder is now always measured on the folder that the code gets. Before, hostile code could avoid it.
- Setting up the Operator's user makes an empty `.env`, readable only by you, when there is none yet. Before, a `.env` that you made after the setup could be readable by the Operator, with the provider keys in it. If you made yours after the setup, run `chmod 600 .env`, or run the setup again. You can still copy `.env.example` over the empty one with `cp .env.example .env`.
- Setting up the Operator's user again no longer runs anything that the Operator could have changed in the folder you start it in. Before, this could show the Operator files that are open to other users, also inside a closed home folder.
- At its end, setting up the Operator's user checks that the Operator cannot read your workflows, keys and sign-in. A check that could not run no longer counts as passed: the setup stops and says so.

### Added

- Install TeamAI with one command, which also connects Claude or Codex, phone access, voice and the terminal password. `teamai setup`, `teamai status` and `teamai uninstall` manage it afterwards. The public address of that command, `antoniobruchi.dev/install/teamai.sh`, is not live yet, so for now install by hand as the README describes.
- The Operator can be set up with Codex alone, without Claude Code.
- A new setting, `HARNESS_DEFAULT_OPERATOR_AGENT` in `.env`, chooses the agent of a new workflow's Operator, for example Codex.

### Fixed

- Preparing a deploy server on Ubuntu 26.04 no longer adds a second sandbox rule beside the one Ubuntu ships.
- TeamAI runs on Python 3.11 again, so also on Debian 12.
- Code nodes with network work on Debian 12, and TeamAI notices when names cannot be looked up in the sandbox.
- When the sandbox cannot start because your account has no D-Bus, as on Debian's cloud images, TeamAI says what to install.
- After a system upgrade that brings a new Python, running the setup of the Operator's user again repairs the Operator's tools. Before, it stopped with an error.
- Deleting a file on the Storage page says so when the folder's permissions forbid it, instead of failing with a server error.

## [0.3.2] - 2026-12-23

### Security

- Setting up the Operator's user again can no longer be led elsewhere by a link that the Operator put in its own home, or puts there while the setup runs. Before, such a link could make the setup, which runs as root, change the owner or the permissions of a file or folder elsewhere, put files in a folder elsewhere, or delete a folder named `codex` elsewhere. Only running `scripts/setup-operator-user.sh` again was affected, so update before you run it again.
- Setting up the Operator's user, which runs as root, no longer runs Python code from the folder that you start it in. This also concerned the first setup.

## [0.3.1] - 2026-12-22

### Security

- Code in a workflow's sandbox now runs with no Linux capabilities. Before, on some systems (seen on Debian 13 and Ubuntu 24.04), code in a node with internet access could switch off the limits that keep it off your home network. Update if you run workflows with code you did not write yourself. A package holds its own copy of the sandbox, so also build and deploy again the packages you made with an earlier version.

## [0.3.0] - 2026-12-20

### Added

- The phone app shows a full-screen card when a node in the picked workflow waits for you (Human input, Picker, Display with buttons), and marks waiting workflows in its list.
- A waiting Display's images, audio, video and HTML page show on the phone app's card.
- TeamAI can send your phone a notification when a node in a workflow is waiting for you (a per-workflow switch in the app).
- While you cast a workflow, its Operator can move the TV's view: show a node and its last run, zoom out, open a box and go back.
- The Operator can run a workflow again from a node, with that node's inputs from the last run.
- A phone app for Android and iPhone (in `mobile/`): the Operator by voice, the super-operator, proposals, tickets, handed files and shell commands.
- Voice clips can be transcribed by a separate transcribe service set in `.env`, instead of TeamAI's own copy of the model.
- The Super window has the dogs-out switch and lists every decision the reviewer made, with its reasons. The top bar says when the dogs are out.
- Dogs out: with the switch on, approval requests from edit workflows are decided by a reviewer that reads the request itself. What it does not approve or reject comes to you with its notes.
- Settings → Models: a hosted model can be marked Free. Its price is 0 and cannot be edited, and a workflow with a budget can use it.
- A view-only TV page that shows a workflow's live canvas full screen, for casting from the phone app.
- The phone app can cast the picked workflow's live canvas to a Chromecast or Google TV; while the phone passes the canvas on, it keeps its screen on. A new TV address setting lets the TV read TeamAI itself, so it keeps updating while the phone is locked or the app is closed. Stop casting ends it; a TV left casting stops 12 hours after the phone last renewed it (the app renews while it is open).
- The published TV page can read the TV routes of any TeamAI install, with nothing to set up. If you host your own copy of the page, put its origin in `HARNESS_TV_ORIGINS` in `.env`; it replaces the published one.
- The phone's Super pane has an X to close it, and it closes by itself when you stop the super-operator. While it is open, the robot icon has a white ring.
- The phone's Super pane shows a button per choice when the super-operator's session asks something, as the Operator pane does.
- The phone app shows the Operator's and Super's conversation as text that fits the phone, with tool calls on one line. A button switches to the live terminal. Questions with choices get a button per choice, also when Codex asks them in a message.
- The phone app has its own icon.
- The phone app has one message box for the Operator, Super and a waiting Human input's answer: type a message, or record it and correct the text before you send. If sending fails, the text stays in the box.

### Changed

- The phone app in `mobile/` has its own licence, PolyForm Noncommercial 1.0.0: read, build and change it for noncommercial use. The rest of TeamAI stays under the AGPL.
- A workflow's Operator asks you what the workflow is for when its goal is empty, before it builds or proposes anything.
- The Super window opens larger, with Incidents and Files as menus in its header, the workflows list folded away until you open it, and Hide in place of Close.
- A workflow with a budget no longer starts while a paid service or model it uses has no price; the refusal names them.
- Applying a workflow change to a live run with a budget is refused while something it adds has no price.
- A paired device that has unlocked the shell with the shell password, in the phone app or a browser, can start the super-operator, let the dogs out and open its terminal. A browser can also type in it. Before, only this machine could.

### Fixed

- The Operator's, Super's and a handed command's terminal no longer garbles its text on the phone or in a second window after another window changes its size.
- On Android, the phone app's terminals no longer squeeze and cut off their letters when the terminal is wide.
- The Operator and Super no longer stop at Claude Code's "Loading development channels" warning after Claude Code 2.1.352 changed its wording.
- On an iPhone, a waiting node accepts JSON typed with the keyboard's curly quotes, and commands typed in a shell keep straight quotes and double dashes.

### Security

- A TV page opened from a link reads the server's address and its TV token from the part after `#`, which the browser never sends to the site hosting the page. The old `?base=…&tv=…` form no longer works.
- The super-operator's terminal is output-only in the phone app. From a browser on another device it takes keys only while the shell is unlocked.
- The super-operator and the reviewer always run under your Claude subscription: an API key, auth token or cloud-provider switch in the backend's environment no longer reaches them.

## [0.2.0] - 2026-12-06

### Added

- The Super window lists each failing workflow with what was tried, and a Clear button for the ones handed to you.
- A failed run wakes the super-operator. After three failed attempts on a workflow it stops, and you get a Telegram ping. It also hands the workflow to you at once, with no attempt, when the cause cannot be fixed by changing the workflow or its Operator is in monitor mode.
- Each workflow's Operator keeps its own notes in a memory folder inside its work folder, which you and the super-operator can read.
- A super-operator: the **Super** button in the top bar opens a Claude Code session that runs as your own user, lists every workflow's Operator with its state (and which need starting), can start one or stop an idle one, and exchanges messages with them. It can also read any workflow's goal, graph, runs and each node's history, and start a run of any workflow, even one whose Operator is in monitor mode. An Operator's message reaches it marked as a report, never as an instruction.
- The super-operator can show you a file and hand you a command to run, and the Super window lists the files and opens the commands, live. A workflow can no longer be named "super"; an existing one so named must be renamed before its Operator can start.
- `scripts/setup-operator-user.sh --owner-reads-home` lets your user read the Operators' home folder, with their transcripts. Their Claude login stays closed.
- A Docker service node can keep its data: wire a Storage node into it and the data stays across restarts until you delete it, with Delete data on the Storage box or by deleting the workflow, which deletes its container data too.
- Say "start gestures" on the phone to work the desktop canvas with your hands
  in front of the webcam: pinch to select, pinch twice to open, pinch and move
  to drag, pinch with both hands to zoom. "Stop gestures", or Stop on the
  computer, turns the camera off.
- The Operator can hand you a command it can't run itself (sudo, an interactive
  build): it opens in a terminal window and runs as you only when you press
  Enter. Off unless HARNESS_SHELL_HANDOFF=1.
- Every device that reaches TeamAI over the network must be allowed once in
  Settings → Devices; this machine never asks.
- The Operator can show you a file it wrote: it opens from the new Files button,
  with no sudo or copying.
- The Display node shows an HTML page wired into its new `html` input, closed
  off from TeamAI and with no network.
- DeepSeek V4 Pro (through DeepInfra) is in the model list with its prices.
- A Webhook input node gives a run the body posted to its webhook; started any
  other way, it gives its sample.
- A webhook can start a workflow: a signed post to it starts a run with the
  posted body.
- Settings has a Webhooks section: make a webhook for a workflow, see its
  recent posts, rotate or delete its secret.
- The Operator can list its workflow's webhooks and their recent posts (never
  their secrets).
- A webhook post may carry an `X-TeamAI-Post-Id`: a retried post with the same
  id starts nothing new and gets the first run's id.
- A Webhook post node sends its input, signed, to a destination set in
  Settings → Webhooks.
- A workflow can be packaged: TeamAI checks its nodes, freezes the saved
  version and builds a versioned archive that runs without TeamAI.
- A running package reports failures and heartbeats to TeamAI; a failure or
  silence wakes the workflow's Operator and sends you a Telegram message.
- A package runs its agent steps and box agents itself, through the model API
  set in the package's settings.
- The Operator can package its workflow and see its packages.
- Settings has a Packages section (build, download, instances and their health)
  and Webhooks has Destinations for Webhook post.
- The Operator can see your servers (by name and state) and its workflow's
  deployments and their recent runs, and ask to deploy, update, push settings
  to or remove its package; each waits for your approval, where you paste the
  keys.
- Settings has a Deployed section: add a server in four steps (where it is,
  run the setup script once as root, compare its host key, connected), test
  or forget it, set up this machine, and turn on a listener for servers
  outside your tailnet.
- Settings → Deployed deploys a built package to a server or this machine and
  lists it there with its health: update it (a version that does not start is
  rolled back on its own), stop, start, push settings, read its runs or remove
  it. A package that failed shows the step it failed at, and one on a server
  gone for good can be forgotten without contacting it. The keys you paste are never stored, and after you rotate a webhook's
  secret a package posting to it keeps the old one until a push sends the new;
  the rotate and the package's row name the destination to paste the new
  secret into before that push.
- Settings → Devices can pair a phone with a QR code and rotate the phone token
  from the web.
- scripts/login.sh --remote prints a link that pairs the phone at once.
- HARNESS_PUBLIC_URL sets the address Connect phone's link uses; opened at
  localhost without it, Connect phone asks for the address instead of drawing a
  QR code the phone can't open.
- Settings → Deployed: each server lists the services it can reach. A workflow whose library nodes use local services can now be packaged; the deploy checks the server's list and asks for each service's key, and a settings push asks for the key of a service that has come to take one since.
- A Storage node can point at a folder on a deploy server, read-only: the canvas runs against a copy of the server's files (a run warns when links, special or unreadable files were left out of it, and key folders such as .ssh are never copied) and a package mounts the folder itself. Servers set up before this need their setup step run once more; until then the Operator cannot read the runs of packages deployed on them.

### Changed

- A box no longer prints the raw value of its last run inside itself. Select a box that has run and a card under it shows each output by name: text as readable text, data as indented, coloured JSON, an error in red, and the text of a running node as it streams.
- Every dialog shares one look. Dialogs that can hold a lot (Settings, Node library, Proposals, Save to library, Deploy, Write approval, Send to Claude) are 80% of the window wide, start at a 16:9 shape and lay their content out side by side; short prompts stay small. Fields and buttons look the same in all of them.
- The node palette shows library nodes as a tree: a family such as Abuse Report opens to its variants, a variant to its versions, and hovering a version shows its description. Library nodes appear only while you search; Output, Agent and IO nodes sit above the library, which comes last.
- Signing in now lasts 30 days instead of ending when the browser closes; every
  remote device still needs your approval.
- A Display node's HTML is capped at 2 MB.
- A webhook can move to another workflow from its row in Settings → Webhooks;
  its address and secret stay the same.
- The Settings window uses most of the screen, and a destination's name,
  address and secret sit on their own labelled lines, with Show to check the
  secret you pasted.
- Docker containers run as their own user, harness-containers, which the Operator
  cannot reach. Re-run sudo scripts/setup-operator-user.sh --podman once.
- A Display node that feeds nothing is left out of a package instead of blocking it.

### Fixed

- A Claude Code Operator no longer stops at "Adding a new directory … trust?" for its own repos folder when it starts a new conversation. The folder is now part of its settings, so the question is never asked.
- After an upgrade that needs the setup step run again on a deploy server, Settings → Deployed marks that server "setup is out of date" as soon as TeamAI starts. Before, it kept saying "connected" until the server was tested.
- Installing a library node's packages through the allowed-sites proxy no longer fails with "Cannot connect to proxy".
- A serving Docker box lists each of its addresses once; its first port no longer shows twice.
- A Docker service that logs nothing after it starts (Qdrant, for one) is no
  longer stopped a few seconds in with "the container's logs ended while it
  still runs".

### Security

- A stolen sign-in link or token alone no longer reaches TeamAI from another
  device.
- Sandboxed code can no longer reach reserved, benchmarking or broadcast
  addresses, or private addresses hidden inside IPv6 (NAT64, 6to4, Teredo).
- Remote devices need a shell password before they can see or run a command the
  Operator hands over.
- A command the Operator hands you never runs in TeamAI's own folders, and is
  not run if its folder was swapped or replaced after you were shown it.

## [0.1.0] - 2026-11-22

The first release. What TeamAI does today:

- A canvas for agentic workflows: wire goal, text, LLM, Python, loop, Storage
  and human-input nodes into a graph, and watch each run execute live.
- An Operator, a Claude Code session of its own, looks after a workflow: it
  answers wakes, edits the graph, tests new nodes and proposes them. Nothing it
  writes runs until the owner approves it.
- A node library with families, variants and versions. Boxes group nodes, and a
  published box (a master node) can be reused in any workflow.
- Box agents watch one box each, with the actions their permission profile
  allows: rerun a step, run the box's tests, restart or stop a service.
- Service nodes run long-lived services. Paid services, RunPod pods and the
  owner's local services are budgeted and gated.
- Sandboxed node code that reaches only the sites its services name, through a
  proxy.
- A phone view with voice messages and Telegram notifications.

### Added

- TeamAI is licensed under AGPL-3.0-only, with one added term: the interface
  keeps a small "Built on TeamAI by Antonio Bruchi" line, on desktop and phone.
- An Agent step node hands its inputs to an agent of the Operator and outputs its answer.
- The canvas shows an Agent step waiting for its agent, and its Inspector picks the profile and the output (text or JSON with a schema).
- A permission profile can also list the Claude Code tools its agent may use: web
  search and fetch, and files (it reads what the Operator can read and writes
  without asking only in step scratch folders). These tools reach the whole
  Operator session: with web, the Operator itself searches and fetches without
  asking, in monitor mode too.
- Each agent step gets its own agent, which reaches only its own step and has
  only the tools its profile allows.
- A draft node's test can bring a service the catalog lacks. It waits for the
  owner's approval, its page lists the new sites, and once approved the draft
  reaches them.
- The Operator can give a new service's sites when it proposes a node.
- A box test gives each agent step inside it its answer, so tests never wake the
  Operator.

### Fixed

- A box whose inputs are not wired yet can be added to the canvas; a run still
  refuses it until it is wired.

[Unreleased]: https://github.com/antoniobruchidev/team-ai/compare/v0.5.1...HEAD
[0.5.1]: https://github.com/antoniobruchidev/team-ai/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/antoniobruchidev/team-ai/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/antoniobruchidev/team-ai/compare/v0.3.4...v0.4.0
[0.3.4]: https://github.com/antoniobruchidev/team-ai/compare/v0.3.3...v0.3.4
[0.3.3]: https://github.com/antoniobruchidev/team-ai/compare/v0.3.2...v0.3.3
[0.3.2]: https://github.com/antoniobruchidev/team-ai/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/antoniobruchidev/team-ai/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/antoniobruchidev/team-ai/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/antoniobruchidev/team-ai/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/antoniobruchidev/team-ai/releases/tag/v0.1.0
