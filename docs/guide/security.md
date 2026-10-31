# Security

TeamAI is a ComfyUI-style canvas for agentic workflows, built for one owner running on their own machine. This page states the trust model.

## Code nodes are sandboxed

The Python node, library nodes and package installs run inside a sandbox: one transient systemd user service in a shared slice (`systemd-run --user`) with limits, wrapping one bubblewrap with a private view. There is no unsandboxed fallback and no setting for one; if the sandbox cannot start, the node fails with `sandbox unavailable: <reason>` (see Setup and run).

- **Limits.** Each node gets 1 GB of memory (no swap), one CPU, 64 processes and threads, 512 MB of scratch space (`/tmp`, which also counts toward memory) and its own timeout (300 s by default). A node can raise them to at most 8 GB, 4 CPUs, 256 processes and 4 GB of scratch, and the limits are part of what you approve. A node that ends, times out or goes over a limit has its whole service stopped, with every process it started. All sandboxes together share one slice capped at 12 GB of memory and 512 processes (`HARNESS_SANDBOX_MEMORY_MAX`, `HARNESS_SANDBOX_TASKS_MAX`).
- **The view.** The code sees the system folders and the Python install it needs, read-only, and a private empty `/tmp`. It does not see your home folder, `~/.config/harness` (the owner token), the repo, `data/` or other processes. Its environment is empty: nothing from the backend, no provider keys, no `GH_TOKEN`. A library node's declared secrets still reach its code, and only those.
- **Files.** The only disk a node can reach besides scratch is a Storage node wired to it. A managed Storage node needs no path approval; an existing folder, and read-write access to it, are approved like code. Some paths are always refused, such as your home folder, `/` and the system folders, the token folder, the repo and `data/`.
- **The network.** By default a node has none: only its own loopback. A node with `network` on reaches the internet through a user-mode helper (`pasta`) and nothing else: not this machine's localhost (the backend, dev servers) or its desktop sockets. It does not reach the home network (private and link-local ranges, Tailscale included) unless it also asks for `lan`, and the machine's own addresses stay blocked even then. Package installs always have the internet, never the home network.
- **Still open.** The sandbox shares the kernel with the backend, so a kernel bug could be a way out. A node with network can still send out whatever data it was given, so wire only what it should see. LAN devices with global IPv6 addresses, and the router's public address (hairpin NAT), can stay reachable with `lan` off; multicast and broadcast destinations are not dropped.

## Expressions

Condition, Loop and Guard expressions are not run with `eval`. A small parser evaluates only literals (including lists, tuples and dicts), the node's own variables, unary `+`/`-`, subscripts and slices without a step, `.get(...)` on dicts, comparisons, `in`, `and`/`or`/`not`, `+ - * / // %` and `abs`, `min`, `max`, `len`, `round`, `str`, `int`, `float`, `bool`, `any`, `all`. There is no `**`, strings and lists are capped at 100,000 characters or items, integers over 10**100 are an error and the source is capped at 2,000 characters. Anything else is refused when the workflow is validated. An approved, pathological expression on a huge nested input can still freeze the backend for a while; memory stays bounded.

## Authentication

Nothing is served to a browser or a script without a token, on localhost too. The owner token lives at `~/.config/harness/owner_token` (mode 600, outside the repo). A phone uses a separate remote token that is the owner but never accepts Operator tokens.

## The Operator

By default the Operator (a resident Claude Code session) runs as your OS user. Running it as its own OS user keeps its own session away from your token, workflows and secrets, but code it adds and you approve runs in the sandbox, with the limits and view above. Use `monitor` mode while away: every write is refused. See the Operator page.

## Related pages

Approvals describes what must be approved before code or writes run; Secrets describes credential storage and masking.
