# Security

TeamAI is a ComfyUI-style canvas for agentic workflows, built for one owner running on their own machine. This page states the trust model.

## Code nodes are sandboxed

The Python node, library nodes and package installs run inside a sandbox: one transient systemd user service in a shared slice (`systemd-run --user`) with limits, wrapping one bubblewrap with a private view. There is no unsandboxed fallback and no setting for one; if the sandbox cannot start, the node fails with `sandbox unavailable: <reason>` (see Setup and run).

- **Limits.** Each node gets 1 GB of memory (no swap), one CPU, 64 processes and threads, 512 MB of scratch space (`/tmp`, which also counts toward memory) and its own timeout (300 s by default). A node can raise them to at most 8 GB, 4 CPUs, 256 processes and 4 GB of scratch, and the limits are part of what you approve. A node that ends, times out or goes over a limit has its whole service stopped, with every process it started. All sandboxes together share one slice capped at 12 GB of memory and 512 processes (`HARNESS_SANDBOX_MEMORY_MAX`, `HARNESS_SANDBOX_TASKS_MAX`).
- **The view.** The code sees the system folders and the Python install it needs, read-only, and a private empty `/tmp`. It does not see your home folder, `~/.config/harness` (the owner token), the repo, `data/` or other processes. Its environment is empty: nothing from the backend, no provider keys, no `GH_TOKEN`. A library node's declared secrets still reach its code, and only those.
- **Files.** The only disk a node can reach besides scratch is a Storage node wired to it. A managed Storage node needs no path approval; an existing folder, and read-write access to it, are approved like code, but your save never approves the place where a link leads. Some paths are always refused, such as your home folder, `/` and the system folders, the token folder, the repo and `data/`. A path that goes through a link is used only if you approved that link together with the folder it leads to, except for links that only root can change. The folder is opened before the run starts, and a link put in its place later, or on the way to it, is not followed.
- **The network.** By default a node has none: only its own loopback. A node with `network` on reaches the internet through a user-mode helper (`pasta`) and nothing else: not this machine's localhost (the backend, dev servers) or its desktop sockets. It does not reach the home network (private and link-local ranges, Tailscale included) unless it also asks for `lan`, and the machine's own addresses stay blocked even then. Package installs always have the internet, never the home network.
- **Still open.** The sandbox shares the kernel with the backend, so a kernel bug could be a way out. A node with network can still send out whatever data it was given, so wire only what it should see. LAN devices with global IPv6 addresses, and the router's public address (hairpin NAT), can stay reachable with `lan` off; multicast and broadcast destinations are not dropped.

## Expressions

Condition, Loop and Guard expressions are not run with `eval`. A small parser evaluates only literals (including lists, tuples and dicts), the node's own variables, unary `+`/`-`, subscripts and slices without a step, `.get(...)` on dicts, comparisons, `in`, `and`/`or`/`not`, `+ - * / // %` and `abs`, `min`, `max`, `len`, `round`, `str`, `int`, `float`, `bool`, `any`, `all`. There is no `**`, strings and lists are capped at 100,000 characters or items, integers over 10**100 are an error and the source is capped at 2,000 characters. Anything else is refused when the workflow is validated. An approved, pathological expression on a huge nested input can still freeze the backend for a while; memory stays bounded.

## Authentication

Nothing is served to a browser or a script without a token, on localhost too. The owner token lives at `~/.config/harness/owner_token` (mode 600, outside the repo). A phone uses a separate remote token that is the owner but never accepts Operator tokens.

## Device approval

A good token is not enough from another machine: each browser or phone must also be allowed by the owner. The first time a remote device shows a good owner or phone token, TeamAI gives it a device cookie and lists it in Settings → Devices as pending. Until you press `Allow`, its API calls and sockets are refused (403) and the page reads "Waiting for the owner". `Deny` keeps it out. `Forget` removes a device and closes its open sockets, and it must be allowed again to return. `Rotate phone token` makes a new phone token, shows it once, and forgets every remote device except the one that rotated.

A phone that signs in with the `Connect phone` link (QR code) is allowed at once: the code in the link works once and expires after 10 minutes. Nothing else is allowed without you.

What it does not cover:

- This machine is never asked. A tunnel or reverse proxy that connects from localhost makes every visitor count as this machine, so it bypasses both the token and device approval. Use a tunnel that connects from its own address (Tailscale, WireGuard).
- Signed webhook posts, deployed packages' health posts and Operator tokens are not owner sign-in, so they are not asked either.
- The device cookie is a secret, like a token: someone who copies it from an already allowed device is that device.
- Signing in lasts 30 days, through browser restarts. A lost phone that is still unlocked stays signed in until you `Forget` it in Settings → Devices.
- It protects against a stolen link or token on its own, not against a stolen, already allowed device. Forget it.

## The Operator

The Operator (a resident Claude Code or OpenCode session) always runs as its own OS user. That keeps its own session away from your token, workflows and secrets, but code it adds and you approve runs in the sandbox, with the limits and view above. Use `monitor` mode while away: every write is refused. See the Operator page.

## The shell lock

When shell handoffs are on (`HARNESS_SHELL_HANDOFF=1`), the Operator can hand you a command that runs as you once you press Enter (see the Operator page). The shell lock is a second password, set with `scripts/shell-password.sh`, that a remote device needs on top of the sign-in and the device Allow. This machine's browser never asks.

On a remote device these need the unlock: seeing a waiting command, running or cancelling it, closing its window, and attaching to its terminal. While the shell is on, so do `Allow` on a pending device, `Connect phone` and `Rotate phone token`: otherwise a locked-out device could approve a new device to get more tries.

- The page keeps the unlock in memory only; the server drops it after 10 minutes idle, on Lock, on Forget or Deny, or on a password change. It also ends when the page is reloaded or closed (the page tells the server as it goes), when the page is hidden for 30 seconds, when Rotate forgets every other device, when the password is cleared, and on a restart. Each tab unlocks on its own: `Lock` in one tab leaves the device's other tabs unlocked, and Forget or Deny ends them all.
- Five wrong passwords lock a device out. Clear it with `Clear lockout` in Settings → Devices, from this machine or another unlocked device; a device cannot clear its own. More than 20 wrong passwords in an hour across the whole machine refuse every remote unlock.
- With no password set, remote devices are refused, not let in.

What it protects against: a lost or stolen allowed device, and a stolen sign-in cookie or token. Either alone no longer runs a command.

What it does not:

- It does not cover this machine, and a tunnel or reverse proxy that connects from localhost makes every visitor count as this machine. Use one that connects from its own address (Tailscale, WireGuard).
- It does not lock the rest of TeamAI on a remote device, only the shell and the device actions above.
- It does not judge the command. The Operator writes it, and Enter runs it as you: read all of it, in the window's text panel, before you press Enter.
- It does not stop someone at an unlocked device during its unlock.

## The super-operator from another device

The super-operator is a Claude Code session that runs as you. Text sent to it from an allowed device is input to that session, so it can do whatever you can do. It is guarded by three things together: the sign-in, the device being allowed, and the shell password. An allowed device with no unlock can only look: it sees whether the super-operator is running, can stop it and bring the dogs in, and can list and read the files it hands you and see that a command was handed, but the command's text and its terminal need the unlock. Starting it, letting the dogs out, watching its terminal and sending it text need the unlock. TeamAI accepts these from the phone app and from a browser on another device. A browser that has unlocked the shell can also type in its terminal, as if it were this machine; every keystroke is checked against the unlock, and the terminal closes when it ends. The phone app's terminal is output only: keys and resize requests it sends are dropped, so only text sent through the text route and menu choices reach the session.

With shell handoffs off, with no shell password set, or with device approval off, starting it, the dogs and typing to it stay on this machine.

## Related pages

Approvals describes what must be approved before code or writes run; Secrets describes credential storage and masking.
