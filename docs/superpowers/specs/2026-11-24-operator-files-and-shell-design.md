# Operator files, shell handoff and device approval: design

Date: 2026-11-24. Branch: `spec/operator-file-and-shell`.

## Why

The Operator runs as its own OS user, `harness-operator`. Its home, `/var/lib/harness-operator`, is mode 700, which is right, but it means the owner can't read what it writes. Today the owner reads a design the Operator wrote by running `sudo cp` and `sudo chown` with a long path. That's tedious at the desk and not realistic on a phone.

The Operator also has no sudo, and it can't run interactive programs for the owner. When it needs one (a `sudo` command, or an `eas build` that asks questions), it prints the command, and the owner copies it into a terminal.

The owner uses two eyeball tools in Claude Code for exactly these jobs. They want the Operator to have the same two:

1. **Hand a file to the owner.** The file shows up in TeamAI.
2. **Hand a command to the owner.** A shell opens with the command already printed, and nothing runs until the owner presses Enter.

The Display node also gains an HTML input. With it, a workflow can show a rendered page, and so can the Operator, as a preview.

## Goals

- The Operator hands a file in one tool call. The owner reads it in TeamAI without `sudo`.
- The Operator's instructions say: when it refers to a file it wrote, it hands the file over. It doesn't print a path for the owner to copy.
- A `Files` button sits next to `Settings` in the top bar. It lists the files handed to the owner, and each opens in a window.
- The Display node renders HTML as well as markdown.
- The Operator hands over a command, with a reason and a working directory. A floating terminal window opens with it. Only a bare Enter runs it. The Operator learns how it ended.
- The shell is safe to have on a server reachable over Tailscale. It is off unless the owner turns it on outside the web. A remote device has to unlock it with a second password.
- Every remote device must be approved by the owner before it reaches anything in TeamAI, as in eyeball. A stolen sign-in link or token alone gets nothing. The owner chose this for the whole app, not only the shell.

## Non-goals

- **No general "open a terminal" button.** Only commands the Operator hands over open a shell.
- **No editing a handed-over command.** It runs as shown, or it is cancelled.
- **The Operator never gets sudo.** It never runs anything as the owner itself.
- **No live view of a file.** A handed-over file is a copy taken at the moment of handoff.
- **No phone-web UI for either feature.**
  - Phone web stays basic on purpose: the owner plans a paid mobile app with full support, and TeamAI's AGPL licence is chosen with that in mind.
  - The phone browser gets no Files button. A shell handoff opened there says to open it on the desktop.
  - The API is built so the app can use both later.
- **No Telegram notice for a waiting command in this pass.**

## Anti-goals (a failure even if it technically works)

- A handed-over command runs without the owner's bare Enter.
- The command that runs differs from the one shown.
- A device reaching TeamAI over the network gets a shell as the owner without the second password.
- A remote device the owner never allowed reaches any owner page or API.
- A remote device approves itself, or approves another device, without the shell unlock (when the shell is on).
- Anything reachable over HTTP can switch the shell on, or set, read or clear its password.
- A handed-over file lets the web read anything the Operator's user couldn't read already, or lets the owner's browser run the file's scripts with TeamAI's privileges.

## Prior art: eyeball

The shell part follows eyeball's terminal and interactive commands, and device approval follows eyeball's (`/media/dev/eyeball_tracker/docs/remote-access.md`, "Approving devices", and `docs/security.md`). Its docs are in `/media/dev/eyeball_tracker/docs/terminal.md` (the "remote lock" section) and `/media/dev/eyeball_tracker/docs/interactive-commands.md`. The specs are under that repo's `docs/superpowers/specs/` (`2026-10-21-interactive-commands-design.md`, `2026-11-14-terminal-lock-design.md`). Where this document is silent on the shell, copy eyeball's behaviour.

## Part 1: handing over a file

### The tool

The Operator's MCP server (`backend/app/operator/mcp_server.py`) gets a new tool. It runs as the Operator's OS user, because Claude Code (or OpenCode or Codex) starts it. *Builder's call:* the name, e.g. `show_file`.

- **Arguments:** `path`, plus an optional `title`. The title defaults to the file name.
- **How it reads the file.** The tool reads the file itself, as `harness-operator`, and sends the bytes to the backend over the API it already uses. So the Operator can hand over only what it can read. No new sudo rule is needed, and the home stays closed.
- **What it accepts** (*my call*):
  - markdown (`.md`);
  - plain text and code (any other text file, shown as preformatted text);
  - HTML (`.html`, `.htm`);
  - images (`.png`, `.jpg`, `.jpeg`, `.webp`, `.gif`).
  
  Anything else is refused with a message naming the kinds it takes.
- **Size cap** (*my call*): 2 MB per file. A larger file is refused, not cut.
- **Allowed in every mode, `monitor` included** (*my call*). It changes nothing in the workflow.
- **Handing over a path again** replaces that entry (*my call*). The entry moves to the top of the list and reopens.

### Where it's kept

- **Per workflow** (*my call*). Each workflow has its own Operator, so each has its own list.
- **On disk** under the backend's `data/`. It survives restarts until the owner removes it.
- **Keep cap** (*my call*): 50 files per workflow. The oldest is dropped past that.
- **What each entry stores:** title, original path, kind, size and handoff time.

### What the owner sees

The owner approved this layout in eyeball preview #245.

- **The `Files` button** sits in the top bar, just left of `Settings`. It shows a count when there are files. Clicking it opens a list of the workflow's files, newest first: title, original path and kind.
- **Clicking a file** opens it in a floating window built like the Display node's window (`DisplayWindow`, `FloatingWindow`). At the top right are:
  - `_`, which closes the window and leaves the file in the list;
  - `×`, which removes the file from the list (and from disk).
- **How each kind renders:**
  - markdown, with the existing `Markdown` component;
  - text, as preformatted text;
  - images, as an image;
  - HTML, as for the Display node (below).
- **A new handoff** opens its window at once if that workflow's canvas is open in a desktop browser (*my call*). Otherwise it waits in the list.

### The behaviour rule

The Operator's instructions gain one rule: when it refers to a file it wrote or wants the owner to read, it hands the file over with the tool, rather than printing a path or a copy command. The instructions in question are its system prompt (`backend/app/operator/files.py` and friends) and the `operator` skill (`.claude/skills/operator/SKILL.md`). *Builder's call:* exactly where the rule goes, so that it reaches every Operator kind.

## Part 2: HTML in the Display node

- **A new `html` input on the Display node**, next to `markdown`. A string arriving there is rendered as a page. With both inputs set, both show: markdown first, then the page (*my call*).
- **How the page renders** (the same goes for a handed-over HTML file):
  - in an `<iframe sandbox="allow-scripts">` with `srcdoc`, and never `allow-same-origin`, so scripts run but can't reach TeamAI's cookies, storage, token or API;
  - with a content security policy added to the document that allows inline styles, inline scripts and `data:`/`blob:` images, and no network at all (*my call*);
  - so a preview must inline everything, as eyeball previews must.
- **How the ports fire** (*my call*). `html` is a port like `markdown`: both count as required. Today the scheduler waits only on required ports that are *wired*. So:
  - a Display with only `markdown` wired fires as it does now;
  - one with only `html` wired fires on the HTML;
  - one with both wired waits for both.
  
  Existing workflows don't change, including the pattern of wiring a video render's `summary` into `markdown` so the window waits for the render.
- **While a Display with `buttons` waits,** its window renders the HTML too. The button prompt stays the markdown text.
- **Size cap** (*my call*): 2 MB on the `html` value, matching the file cap. The Display node has no size limit today. A larger value fails the node with a message saying so. This needs its own CHANGELOG line.
- **The phone** (*my call*). The phone's Display button opens the same `DisplayWindow`, so the HTML shows there too, at no extra cost. There's no separate phone task, and no phone eyeball check beyond one task to confirm the HTML renders.

## Part 3: handing over a command

### The tools

The Operator's MCP server gets two tools. *Builder's call:* the names, e.g. `open_shell_command` and `get_shell_command`, mirroring eyeball's `open_interactive_command` and `get_interactive_command`.

- **Opening a handoff** takes three arguments:
  - `command`, one shell command line;
  - `reason`, one line;
  - `cwd`.
  
  It returns a handoff id at once. The Operator carries on with other work.
- **Reading a handoff** takes the id. It returns the state (`waiting`, `running`, an exit status, `cancelled`, `closed` or `expired`) and, once ended, the last lines of output.

### What is refused when the handoff is made

- **The shell is not switched on** (see the lock below). The message says how to switch it on.
- **`cwd` is outside the owner's home** after resolving symlinks. The owner's home is the home of the OS user the backend runs as. *The owner chose this:* anywhere in their home, not only project checkouts.
  - A command may still name paths outside the home, such as `/var/lib/harness-operator/...`, as arguments.
- **`command` or `reason` contains control characters,** such as escape sequences, carriage returns or newlines, **or invisible formatting characters.** This is so what is shown is what runs.
- **`command` is over 4096 characters, or `reason` over 300** (*my call*).

Handing over a command is allowed in `monitor` mode (*my call*). Nothing runs without the owner, and a remote device still needs the unlock.

### What the owner sees

- **A floating terminal window opens** on that workflow's canvas, in a desktop browser. It's built like the other floating windows and uses the existing terminal component (`TerminalPane`, xterm). If the canvas isn't open, the handoff waits and opens when it is.
- **A waiting handoff expires after 1 hour** (*my call*) and the Operator is told `expired`.
- **The window shows** the reason, the command, and the prompt `Enter to run, Ctrl-C to cancel`.
- **Only a bare Enter runs it:**
  - keystrokes from before the prompt appeared are discarded;
  - a line with any other text is refused with a reminder.
- **It runs on the machine TeamAI runs on, as the owner** (the backend's OS user). It runs in a shell of its own, in a real terminal, in `cwd`, through the owner's login shell (`$SHELL -c`; *my call*). So a `sudo` password prompt, an `eas build` asking questions, or `ssh` asking for a passphrase all work in the window.
- **When the command ends,** the window stays open, read-only, with a marker: the exit status, `cancelled` (Ctrl-C at the Enter prompt), or `closed` (the window closed before it finished). Closing the window kills a running command, with SIGHUP and then SIGKILL, as eyeball does.
- **Several browsers on the same canvas** (*my call*), for example this machine's and a laptop over Tailscale:
  - every open canvas of that workflow gets the window;
  - a locked remote one shows only Locked and the unlock prompt, not the command;
  - all unlocked viewers are mirrored, as in eyeball;
  - the first bare Enter from an attached viewer that is allowed runs the command, and later ones are ignored.
- **At most 10 handoff sessions exist at once** (*my call*, eyeball's number). When the cap is reached, the oldest finished one is dropped first.

### How the result reaches the Operator

- **What is kept:** the exit status and the last 40 lines of visible output, ANSI stripped (*my call*). They're kept in memory only.
- **How the Operator learns of it.** When a handoff ends, the Operator is woken through TeamAI's existing wake path with a short message saying it ended and how. The message never contains the output: the Operator reads the output with the read tool.
- **A full log** of the output is kept as in eyeball: one file per session in `data/`, mode 600, capped at 16 MB. *Builder's call:* whether that's worth it here.

### The lock

The same rules as eyeball. These are the parts that must hold:

- **Switching it on.** The shell is off unless TeamAI is started with it switched on in `.env`. *Builder's call:* the name, e.g. `HARNESS_SHELL_HANDOFF=1`. Today nothing on the web writes `.env`, and it must stay that way. The startup log prints a warning when it is on.
- **This machine's browser never asks.** A request counts as this machine's when `from_this_machine()` in `backend/app/api/identity.py` says so. That function already refuses anything that comes through `tailscale serve`.
- **Every other device starts locked.** It unlocks with the shell password, a second secret on top of the owner sign-in.
- **The password:**
  - is set only from the command line, by a script or `python -m` entry. *Builder's call:* which. It asks twice with hidden input. `--clear` removes it.
  - is stored as a scrypt hash in the token folder (`~/.config/harness`), mode 600;
  - must be at least 8 characters;
  - when unset, remote devices are refused, not let in.
- **What needs an unlock on a remote device:**
  - seeing a waiting handoff's window, running or cancelling it, closing its session, and attaching to its terminal;
  - when the shell is on: Allow on a pending device, Connect phone, and Rotate (Part 4). Otherwise a locked-out device could approve new devices to get more password tries.
- **An unlock ends after:**
  - 10 minutes without terminal activity;
  - a page reload;
  - the page being hidden for 30 seconds;
  - a password change or clear;
  - a backend restart.
  
  A session whose unlock ends keeps running. Its window shows Locked and the unlock prompt.
- **Wrong passwords:**
  - 5 wrong passwords lock that device out. A device is an approved device from Part 4, so a fresh id buys no more tries: a new device must first be allowed. The lockout is cleared from this machine, or from another device that is unlocked. A device can't clear its own.
  - More than 20 in a rolling hour across the host refuse every remote unlock.
  - The counters survive restarts.
- **Phone browser:** a handoff opened there says to open it on the desktop. The mobile app, later, uses the same API and the same unlock.

## Part 4: device approval

This is eyeball's device approval, applied to the whole app. *The owner chose the whole app.*

### Who it applies to

- **Owner sign-in from any request that isn't from this machine**, by `from_this_machine()`. That covers both the owner token and the phone's remote token (`~/.config/harness/remote_token`), whether it's a cookie or a `token=`.
- **Not to this machine.** This machine's browser and scripts are never asked.
- **Not to callers that don't use owner sign-in:**
  - signed webhook posts (`/hooks/...`);
  - deployed packages' signed health posts (`/package-health/...`);
  - Operator and box agent tokens, which already work only from this machine.
  
  The builder checks every route mounted without the owner check, and every token kind, and lists them in the plan.

### A new device

- **Recognising a device.** The first time a remote browser shows a good owner token, TeamAI gives it a device cookie: a random id, `httponly`, `samesite=lax`, long-lived. It records the device as **pending**, with:
  - first and last seen;
  - the user agent;
  - the Tailscale login when `tailscale serve` passes `Tailscale-User-Login`.
- **Waiting.** A pending device gets a "Waiting for the owner" page on any page load. Its API calls and WebSockets are refused (403) until it's allowed.
- **Telling the owner** (*my call*): one Telegram line when a device starts waiting, if Telegram is set up. It isn't repeated for the same device.
- **The Devices section.** A new section in Settings lists devices: pending first, then allowed ones with their name and last seen. The owner names a pending device and chooses **Allow** or **Deny**.
  - **Deny** keeps it out. It is never gated.
  - **Allow** from a remote device needs the shell unlock when the shell is on.
- **A device that returns after 10 minutes of silence** is marked in the list, as in eyeball.

### Forget and rotate

- **Forget** removes a device, closes its open WebSockets, and ends its shell unlock. It must be approved again to return. Forget is never gated.
- **Rotate** makes a new remote token, shows it once, and forgets every remote device except the one that rotated. TeamAI already has `rotate_remote`, and Rotate is the web's way to it. The old phone sign-in stops working.
  - The owner token isn't rotated from the web (*my call*): it's this machine's, and rotating it stays a command-line step.

### Connect phone

*My call*, since it fits and the app will need it:

- **The QR code.** The Devices section has **Connect phone**. It shows a QR code and a link carrying the remote token and a one-time pair code. The code works once and expires after 10 minutes, and it approves the device that uses it with no Allow step.
- **Minting a pair code** is allowed only from this machine, or from an unlocked remote device when the shell is on.
- **The sign-in script.** `scripts/login.sh --remote` gains the same pair code, so its link approves the phone too.

### Codespaces

The Codespaces "Open preview" link signs the phone into a branch's TeamAI running in a Codespace, where nobody is at that TeamAI's own screen to press Allow. Its link must carry a pair code from that TeamAI, or the Codespace runs with approval off. *Builder's call:* which, with a reason in the plan. Its eyeball tasks (#100, #101) must still pass.

### Where the records live

- **Devices:** a file in the token folder (`~/.config/harness`), mode 600, holding ids, names, status and times. A device id is a secret, like a token.
- **Pair codes:** in memory only.

## Constraints

- Tests run only through `scripts/test.sh` and `scripts/test-web.sh` (see `CLAUDE.md`). Ports: backend 7440, Vite 7441.
- Every user-visible change gets a `CHANGELOG.md` line.
- Each change gets a guide page or section in `docs/guide/`, as for every feature: `operator.md` and `security.md` at least, plus the Display node in `node-library.md`.
- The repo is public: no real hosts, IPs or secrets in tests or docs.
- The owner's backend on 7440 is theirs: never restart it.
- The UI claims are checked by the owner through eyeball tasks after the commits.

## Left to the builder

- Tool names, API routes, storage layout.
- How the terminal window reuses `TerminalPane` and the Operator pane's PTY plumbing (`backend/app/api/operator.py`).
- Where the behaviour rule lives for each Operator kind (Claude Code, OpenCode, Codex).
- The device cookie's name and lifetime, and the waiting page's look.
- Whether to keep the full session log.
- How the parts are split into plan tasks. Files and the Display node HTML are independent of the shell and can land first. Device approval comes before the shell's remote unlock, which counts against approved devices.
