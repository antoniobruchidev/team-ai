# Security

TeamAI is a ComfyUI-style canvas for agentic workflows, built for one owner running on their own machine. This page states the trust model.

## Code nodes are sandboxed

The Python node, library nodes and package installs run inside a sandbox: one transient systemd user service in a shared slice (`systemd-run --user`) with limits, wrapping one bubblewrap with a private view. There is no unsandboxed fallback and no setting for one; if the sandbox cannot start, the node fails with `sandbox unavailable: <reason>` (see Setup and run).

- **Limits.** Each node gets 1 GB of memory (no swap), one CPU, 64 processes and threads, 512 MB of scratch space (`/tmp`, which also counts toward memory) and its own timeout (300 s by default). A node can raise them to at most 8 GB, 4 CPUs, 256 processes and 4 GB of scratch, and the limits are part of what you approve. A node that ends, times out or goes over a limit has its whole service stopped, with every process it started. All sandboxes together share one slice capped at 12 GB of memory and 512 processes (`HARNESS_SANDBOX_MEMORY_MAX`, `HARNESS_SANDBOX_TASKS_MAX`).
- **The view.** The code sees the system folders and the Python install it needs, read-only, and a private empty `/tmp`. It does not see your home folder, `~/.config/harness` (the owner token), the repo, `data/` or other processes. Its environment is empty: nothing from the backend, no provider keys, no `GH_TOKEN`. A library node's declared secrets still reach its code, and only those.
- **Files.** The only disk a node can reach besides scratch is a Storage node wired to it. A managed Storage node needs no path approval; an existing folder, and read-write access to it, are approved like code, but your save never approves the place where a link leads. Some paths are always refused, such as your home folder, `/` and the system folders, `/tmp`, the token folder, the repo and `data/`. So is a folder that holds a socket or a named pipe when the run starts: through one, code could reach the program behind it, even with read-only access and no network. TeamAI looks at the first 20,000 files, and does not see one that a program of yours makes there later, so do not give a folder that programs of yours use for that. A path that goes through a link is used only if you approved that link together with the folder it leads to, except for links that only root can change. The folder is opened before the run starts, and a link put in its place later, or on the way to it, is not followed.
- **The network.** By default a node has none: only its own loopback. A node with `network` on reaches the internet through a user-mode helper (`pasta`) and nothing else: not this machine's localhost (the backend, dev servers) or its desktop sockets. It does not reach the home network (private and link-local ranges, Tailscale included) unless it also asks for `lan`, and the machine's own addresses stay blocked even then. Package installs always have the internet, never the home network.
- **Still open.** The sandbox shares the kernel with the backend, so a kernel bug could be a way out. A node with network can still send out whatever data it was given, so wire only what it should see. LAN devices with global IPv6 addresses, and the router's public address (hairpin NAT), can stay reachable with `lan` off; multicast and broadcast destinations are not dropped.

## The sandbox on a Mac

macOS has no bubblewrap, no control groups and no private networks. There each run gets a Seatbelt profile (`sandbox-exec`) that closes everything not named, and TeamAI watches its limits itself. Without the profile, the watcher or the guard described below nothing runs. The limits, their messages and the file rules are the ones above. These points are weaker than on Linux, or different:

- **Limits are looked at, not built in.** TeamAI looks at every run about 20 times a second and kills one that is over its limit. For that moment a run can use more memory, processes or scratch space than it may. On Linux a process too many is refused and the code goes on for a while; here the run is killed at once. A second ceiling keeps a run from filling the whole process table.
- **CPU** is held to the limit on average, by pausing the run. It is not exact: in tests a busy run got up to about half more than its share.
- **Memory** adds up what each process uses, so memory shared between a run's processes can count more than once. Scratch space is on the disk and does not count toward memory.
- **If the backend dies**, a small guard process ends its runs at once. If the guard is killed too, they go on without limits, still inside their profile, until TeamAI starts again.
- **Files are seen at their real paths.** The code learns the names of the folders above those it was given, your user name among them. It can read the computer's host name, and what kind of Mac and macOS it runs on. It can also ask whether any path on the Mac exists, though not read, list or measure what is there, and see the list of mounted disks with their names and sizes. Homebrew's folders (`/opt/homebrew`, `/usr/local`) stay closed.
- **A folder is given by its path.** On Linux a run holds the very folder that TeamAI checked. macOS judges paths, so another run that may write in a folder above can put a different folder of its own at that path. TeamAI checks at the start that the right folder is there, and a link never leads a run outside. Afterwards it looks four times a second whether each writable Storage folder is still the one it opened, and ends the run if not. A folder that is swapped and put back between two looks may not be noticed at all. While another folder is there, the run works in the other run's folder, and what it writes there does not count for its own size limit. A folder that a run may only read, and a folder of an App's `mounts`, are not looked at again.
- **The network goes through a proxy** of the backend, given in `HTTP_PROXY`, `HTTPS_PROXY` and `ALL_PROXY`, which looks up each name and judges each address. Programs that ignore these variables, or that need something other than TCP through an HTTP proxy, do not work: ssh, mail and database clients in most cases, ping, anything over UDP (HTTP/3, DNS). A name lookup in the code itself fails too. Each run's proxy has a password of its own, part of the address in those variables, so other users of the Mac and other runs cannot use it. Programs you start yourself could still read it from the run's environment while it runs, and a program that prints these variables, or every line it sends (`curl -v`), prints it too; it ends with the run. In return, neighbours with a global IPv6 address on your network stay closed here.
- **The run shares this Mac's loopback.** It can open no port of its own, not even for itself, except an App's port. Another program on the Mac could already have that port (the App then fails and says so), and any program on the Mac can connect to it directly. A port opened with `host_ports`, and the App's own, counts for all addresses of this Mac.
- **An App must listen on `127.0.0.1`**, not `0.0.0.0`. Seatbelt cannot tell the two apart, so TeamAI holds the port on the Mac's other addresses. An address that appears later is not held: a program that opens its port there is killed when the watcher next looks.
- **Services of macOS are closed**: keychain, clipboard, the user list, shared memory between processes, the GPU. So `getpwuid` and Python's `shared_memory` fail.
- Apple calls `sandbox-exec` deprecated, though macOS 27 still has it. If a later macOS changes it, TeamAI's check at the start finds that a run is not closed in and refuses to run code.

## Expressions

Condition, Loop and Guard expressions are not run with `eval`. A small parser evaluates only literals (including lists, tuples and dicts), the node's own variables, unary `+`/`-`, subscripts and slices without a step, `.get(...)` on dicts, comparisons, `in`, `and`/`or`/`not`, `+ - * / // %` and `abs`, `min`, `max`, `len`, `round`, `str`, `int`, `float`, `bool`, `any`, `all`. There is no `**`, strings and lists are capped at 100,000 characters or items, integers over 10**100 are an error and the source is capped at 2,000 characters. Anything else is refused when the workflow is validated. An approved, pathological expression on a huge nested input can still freeze the backend for a while; memory stays bounded.

## Authentication

Nothing is served to a browser or a script without a token, on localhost too. The owner token lives at `~/.config/harness/owner_token` (mode 600, outside the repo). A phone uses a separate remote token that is the owner but never accepts Operator tokens.

A browser never keeps a token. The sign-in link gives it two values of its own, and TeamAI needs both: a cookie, and a key that only TeamAI's page can read. A browser sends a cookie to every port of the same computer, so another program there that you open in the browser gets the cookie too; without the key it is worth nothing. Pictures, videos and downloads carry a third value in their address, which opens only files, and only in that browser.

`Sign out all browsers` in Settings → Devices ends every browser's sign-in and replaces the owner token. `python -m app.tokens rotate-owner` (from `backend/`, with the venv active) does the same. The phone app stays signed in: `Rotate phone token` is for that one.

It does not help against a program that already runs as you, a browser extension that can read the page, or a program that takes TeamAI's own port while TeamAI is stopped.

## Device approval

A good token is not enough from another machine: each browser or phone must also be allowed by the owner. The first time a remote device shows a good owner or phone token, TeamAI gives it a device cookie and lists it in Settings → Devices as pending. Until you press `Allow`, its API calls and sockets are refused (403) and the page reads "Waiting for the owner". `Deny` keeps it out. `Forget` removes a device and closes its open sockets, and it must sign in and be allowed again to return. `Deny` ends its sign-in too. `Rotate phone token` makes a new phone token, shows it once, and forgets every remote device except the one that rotated.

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

On a remote device these need the unlock: seeing a waiting command, running or cancelling it, closing its window, and attaching to its terminal. While the shell is on, so do `Allow` on a pending device, `Connect phone`, `Rotate phone token` and `Sign out all browsers`: otherwise a locked-out device could approve a new device to get more tries. So does saving or importing a workflow that gives access to a folder it did not have, and approving an Operator's proposal that does, because a folder of your disk is as good as a command. With the shell off, or with no password set, a new folder can be added only on this machine. Telegram's Approve never gives a new folder; its Reject works.

- The page keeps the unlock in memory only; the server drops it after 10 minutes idle, on Lock, on Forget or Deny, or on a password change. It also ends when the page is reloaded or closed (the page tells the server as it goes), when the page is hidden for 30 seconds, when Rotate forgets every other device, when the password is cleared, and on a restart. Each tab unlocks on its own: `Lock` in one tab leaves the device's other tabs unlocked, and Forget or Deny ends them all.
- Five wrong passwords lock a device out. Clear it with `Clear lockout` in Settings → Devices, from this machine or another unlocked device; a device cannot clear its own. More than 20 wrong passwords in an hour across the whole machine refuse every remote unlock.
- With no password set, remote devices are refused, not let in.

What it protects against: a lost or stolen allowed device, and a stolen sign-in cookie or token. Either alone no longer runs a command.

What it does not:

- It does not cover this machine, and a tunnel or reverse proxy that connects from localhost makes every visitor count as this machine. Use one that connects from its own address (Tailscale, WireGuard).
- It does not lock the rest of TeamAI on a remote device, only what is listed above. An allowed device can still change code that uses a folder you already approved, and with read-write access change files in it.
- It does not judge the command. The Operator writes it, and Enter runs it as you: read all of it, in the window's text panel, before you press Enter.
- It does not stop someone at an unlocked device during its unlock.

## The super-operator from another device

The super-operator is a Claude Code session that runs as you. Text sent to it from an allowed device is input to that session, so it can do whatever you can do. It is guarded by three things together: the sign-in, the device being allowed, and the shell password. An allowed device with no unlock can only look: it sees whether the super-operator is running, can stop it and bring the dogs in, and can list and read the files it hands you and see that a command was handed, but the command's text and its terminal need the unlock. Starting it, letting the dogs out, watching its terminal and sending it text need the unlock. TeamAI accepts these from the phone app and from a browser on another device. A browser that has unlocked the shell can also type in its terminal, as if it were this machine; every keystroke is checked against the unlock, and the terminal closes when it ends. The phone app's terminal is output only: keys and resize requests it sends are dropped, so only text sent through the text route and menu choices reach the session.

With shell handoffs off, with no shell password set, or with device approval off, starting it, the dogs and typing to it stay on this machine.

## Related pages

Approvals describes what must be approved before code or writes run; Secrets describes credential storage and masking.
