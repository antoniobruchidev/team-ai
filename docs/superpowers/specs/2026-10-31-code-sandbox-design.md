# Code sandbox and the Storage node

## Intent

Code that runs in a workflow (Python nodes, library nodes, the install step of a library node's
packages) runs today as a plain child process of the backend, as the owner's OS user
(`backend/app/nodes/subprocess_runner.py`, `backend/app/library/envs.py`). Once approved, it can
do anything the owner can:

- **Take the machine down.** There is no memory, CPU, process or disk limit, only a timeout
  (300 s by default), and the timeout kills only the direct child, not what it started. One node
  can push the machine out of memory, fork-bomb it or fill the disk.
- **Become the owner.** It can read `~/.config/harness/owner_token`, the secrets store
  (`~/.config/harness/secrets.json`), the GitHub token, the repo's `.env` and `data/`, and it
  inherits the backend's environment. Running the Operator as its own OS user protects only the
  Operator's own Claude Code session, not code the Operator writes and the owner approves.

Condition, Loop and Guard expressions are worse: they run inside the backend process itself
(`backend/app/nodes/expressions.py`, `eval` behind a builtin whitelist). `9**9**9**9` freezes the
backend with no timeout, `"x"*10**11` takes its memory, and the whitelist can be escaped.

The owner's first worry is the machine: approved code must not be able to crash it or take it out
of memory. The tokens and secrets must also be out of reach (the owner assumed they already were;
they are not).

The fix: every piece of workflow code runs in a sandbox with hard limits, no network unless the
node asks for it, and no view of the owner's files. Files reach code only through a new
**Storage** node placed on the canvas, so every file a step touches is a visible part of the
graph. That fits why TeamAI exists: every intermediate step can be seen and checked.

## Goals

- Python nodes, library nodes and package installs run sandboxed. A node that goes over a limit
  or its timeout is killed with everything it started; the run shows why; the backend and the
  machine carry on.
- Expressions no longer run Python in the backend.
- Sandboxed code sees no file of the owner's: not the home folder, `~/.config/harness`, the repo's
  `.env`, the secrets store or `data/`. It does not inherit the backend's environment.
- No network unless the node asks for it, and asking is part of what the owner approves.
- A Storage node: a folder of files (text, audio, video, images, code) that code nodes reach by
  being wired to it.
- If the sandbox cannot start, code does not run.

## Non-goals

- Sandboxing the Operator's own Claude Code session (it already runs as its own OS user), the
  voice transcriber, Codespaces commands (they run in the Codespace) or LLM nodes (no code).
- Per-host network rules. Network is on or off per node.
- Containers or Docker images.
- A different OS user for the sandbox. The sandbox runs as the backend's user; namespaces and
  limits do the separating.

## Anti-goals (a failure even if it works)

- **An unsandboxed fallback.** Decided by the owner: if the sandbox cannot start (a cloud session,
  a machine without bubblewrap, user namespaces turned off), code nodes refuse to run, and the run
  says why. No setting turns the fallback on.
- **Old file access quietly kept.** A node that read files from disk before and now has no
  Storage wired fails with a clear error. It does not keep reading the disk.
- **A Storage path that reaches TeamAI's own secrets,** even one the owner approved.
- **A network setting, a Storage path or a limit the Operator can change without approval.**
- **A limit that kills the backend,** or a sandbox left running after its node ended.

## Decided by the owner

- The main risk is the machine crashing or running out of memory. Tokens and secrets must also be
  safe; checked, they are not today, so they are in scope.
- Network only when a node asks for it.
- Files go through a separate Storage node, for all kinds of files.
- Files come from three places: uploads, existing folders on disk, and nodes that create them.
- The Operator may point a Storage node at an existing folder, but only with the owner's approval.
- No unsandboxed fallback: refuse to run.
- The home network (LAN) is off by default for a node with network, and open only when the node
  asks for it (2026-10-31).

## The sandbox

Both tools are already installed and work on the owner's machine (Ubuntu 26.04, checked
2026-10-31):

- **bubblewrap (`bwrap` 0.11.1)** gives the process its own view. The default AppArmor profile
  allows it although `kernel.apparmor_restrict_unprivileged_userns = 1`; a run with
  `--unshare-net --unshare-pid` worked.
- **`systemd-run --user --scope`** gives a cgroup with limits (the user manager has the `cpu`,
  `memory` and `pids` controllers). `scripts/test.sh` already uses it.

Each sandboxed run is one `systemd-run --user --scope` with the limits, wrapping one `bwrap` with
the view. Docker is not used (my call: heavier to start per node, and the docker group is
effectively root).

### Limits

Defaults (my call):

| Limit | Default |
|-------|---------|
| Memory | 1 GB, no swap (`MemoryMax=1G`, `MemorySwapMax=0`) |
| CPU | one CPU's worth (`CPUQuota=100%`) |
| Processes and threads | 64 (`TasksMax=64`) |
| Scratch space | 512 MB (a size-capped tmpfs at `/tmp`, which also counts toward memory) |
| Time | the node's existing timeout (300 s by default) |

- A Python node can override them in its config. A library version can declare them in its spec.
  Either way they are part of what the owner approves: they go into the node's code texts
  (`code_texts`), so a change asks for approval again. There is an upper bound the override
  cannot pass (my call: 8 GB of memory, 4 CPUs, 256 processes, 4 GB of scratch).
- **Ending a node:** a node that ends, times out, is stopped or exceeds a limit has its whole
  scope stopped, and with it every process it started. `bwrap --die-with-parent --unshare-pid`
  also ends them if the backend dies.
- **Error messages:** the run's error names the limit, e.g. `out of memory (limit 1 GB)`,
  `too many processes (limit 64)`, `timed out after 300 s`, `scratch space full (limit 512 MB)`.
- **Backend restart:** at boot the backend stops any sandbox scope left over from a previous
  backend (by a name prefix), as it already clears what a crashed backend left behind.
- **One shared ceiling** (decided by the owner): every sandbox runs inside one systemd user slice
  (e.g. `teamai-sandbox.slice`) with an overall cap, so many nodes at once (four per run, several
  runs in parallel) cannot fill the machine. The defaults are 12 GB of memory with no swap, and
  512 processes (my call: the machine has 30 GB and 24 CPUs; the cap leaves the backend and the
  desktop their share). It can be changed with `HARNESS_SANDBOX_MEMORY_MAX` and
  `HARNESS_SANDBOX_TASKS_MAX`. When the slice is full, the node that pushes it over is killed with
  `out of memory (all sandboxes together, limit 12 GB)`. A node's own limit cannot be set above
  the slice's.

### What the code sees

- **Read-only:** the system folders the interpreter needs (`/usr`, `/lib*`, `/etc` minus anything
  secret-shaped, my call on the exact list), the Python install the environment uses, and the
  library environment folder for its packages. The backend's venv lives in the repo and points at
  a pyenv Python under the owner's home: those exact folders are mounted read-only, nothing else
  of the home or the repo.
- **Writable:** the scratch `/tmp`, wiped after each run, and Storage mounts marked read-write.
- **Not visible:** the home folder, `~/.config/harness`, the repo (except the venv), `data/`
  (except Storage folders), other processes.
- **Environment:** an empty one: `PATH`, `HOME=/tmp`, `LANG`, `PYTHONDONTWRITEBYTECODE`, nothing
  from the backend (`HARNESS_*`, provider keys, `GH_TOKEN`).
- **Secrets:** a library node's declared secrets still reach its code as today (the payload on
  stdin) and are still masked in logs and outputs. Only those.
- **Network:** a node without network gets `--unshare-net`, so only its own loopback and no route
  out. A node with network gets **internet only** (decided by the owner). It runs in its own
  network namespace connected through `pasta` (the `passt` package, a user-mode network helper),
  with host-loopback mapping and port forwarding turned off. It reaches the internet, but not
  this machine's localhost (the backend, dev servers) and not its local sockets (the desktop's
  display socket). It never shares the host network.
- **The home network** (decided by the owner): by default a node with network also cannot reach
  other machines on the LAN. The private and link-local ranges (`10.0.0.0/8`, `172.16.0.0/12`,
  `192.168.0.0/16`, `100.64.0.0/10` which includes Tailscale, `169.254.0.0/16`, `fc00::/7`,
  `fe80::/10`) are dropped inside the node's network namespace, except what pasta itself needs
  (its DNS forwarder). A node that needs the LAN asks for it with `lan: true`, which needs
  `network: true`. By default the machine's own addresses stay blocked (an implementing
  session's choice, not the owner's).
- **This machine's ports** (decided by the owner): a library node may list `host_ports` (TCP
  ports, needs `network: true`, shown on the proposal card and approved per node). Connections to
  the machine's own addresses on exactly those ports are allowed (nft accept, then drop of the
  host addresses, in place of the blackhole routes); every other port stays blocked. 7440 (backend)
  and 7441 (Vite) are refused at validation even if listed.

### Network

- **Python node:** a `network` config field (`false` by default) and a `lan` field (`false` by
  default; only with `network`), both included in its code texts (`network:on`, then `lan:on`).
- **Library version:** `network` and `lan` fields in the spec (`false` by default), approved with
  the version like the rest of the spec. Existing versions read as `false`.
- **Package installs:** always have internet-only network (they download), and write only into
  that environment's folder.
- **Approval card:** the card, the Telegram page and the phone page show "network: on" on a node
  that asks for it, and "home network: on" when it also asks for the LAN.

### When the sandbox cannot start

- **At startup:** the backend checks once (bwrap present, a test `bwrap` and a test scope work,
  the slice can be made, and `pasta` works) and keeps the answer.
- **Without `pasta`:** if only `pasta` is missing, code nodes without network still run, and nodes
  with network, and package installs, fail with `sandbox unavailable: no network helper (install
  passt)`.
- **When a code node starts:** if the check failed, the node fails with `sandbox unavailable:
  <reason>`, and the run ends as failed. The canvas shows a notice when the sandbox is
  unavailable.
- **Everything else** in the backend works without the sandbox (the canvas, LLM nodes, the
  Operator).
- **Tests:** tests that need a real sandbox are skipped where it is unavailable, e.g. in cloud
  sessions, and say so. Everything else is tested against a fake runner.

## Expressions

Condition, Loop and Guard expressions move from `eval` to a small parser in the backend (my call:
a sandbox per Loop iteration would be slow). It parses the expression with `ast` and evaluates
only:

- **Values:** literals (numbers, strings, `True`/`False`/`None`, lists, tuples, dicts), and the
  variable names the node provides (Loop: `value`, `score`, `critique`, `iteration`, `goal`;
  Condition: `value`, `goal`; Guard: its variables).
- **Lookups:** subscripts and `.get(...)` on dicts. No other attribute access.
- **Operators:** comparisons, `in`, `not in`, `and`, `or`, `not`, and `+ - * / // %`.
- **Functions:** the functions allowed today: `abs`, `min`, `max`, `len`, `round`, `str`, `int`,
  `float`, `bool`, `any`, `all`.
- **Bounds:** no `**`, and no `*` that would build a string or list over a cap (my call: 100,000
  items or characters). Integers over a size cap (my call: 10^100) are an error, and the
  expression's source has a length cap.

Anything else is an error, reported when the workflow is validated, not only when the node runs.
The one shipped expression (`score >= 8` in `example-loop`) fits.

## The Storage node

A new built-in node type, `storage`, that stands for one folder of files.

### Kinds

- **Managed** (the default): a folder TeamAI creates at `data/storage/<workflow slug>/<node id>/`
  (my call on the layout). It needs no path approval. Uploads land here, and so do files nodes
  write to it.
- **Existing folder:** the node's `path` names a folder already on the owner's disk. The owner or
  the Operator can set it, and the path waits for the owner's approval like code: it is part of
  the node's code texts, so a change asks again.

### Access

- **The setting:** `read` or `read-write`, on the Storage node (my call: on the node, not the
  wire).
- **Existing folders:** `read-write` is a separate approval from `read`. The access is part of
  the code texts, so turning a read folder into read-write asks again.

### Paths that are always refused

The check runs on the real path, after following symlinks, when the path is saved and again when
the run starts. These are refused even if approved:

- the home folder itself, and any folder that contains it;
- `/` and the system folders (`/etc`, `/usr`, `/bin`, `/boot`, `/dev`, `/proc`, `/sys`, `/var`,
  `/root`, `/run`);
- TeamAI's token folder (`~/.config/harness`) and anything inside it or containing it;
- the repo itself, its `.env` and `data/`. The managed `data/storage/` is allowed only through
  managed nodes.
- the Operator's home and `/var/lib/harness`.

Inside the sandbox, a symlink inside the folder that points out of it leads nowhere, since the
target is not mounted.

### How code nodes use it

- **Wiring:** the Storage node has one output port, `files`. Wire it into a Python or library node
  input and that input's value is the path where the folder is mounted, `/storage/<input name>`.
  Code nodes take any number of Storage inputs.
- **Writing:** a read-write mount lets the code create, change and delete files there. Large files
  (video) are never copied through inputs or outputs.
- **Space:** a managed Storage node has a size cap (my call: 10 GB by default, settable,
  approved). An existing read-write folder may not grow by more than the same cap during a run.
  The backend watches during the run and kills the node with `storage full (limit 10 GB)` when it
  goes over. The run also refuses to start when the disk holding the folder has less than 2 GB
  free (my call).
- **Unwired code nodes:** they see no storage, only scratch.
- **The wiring is approved too.** A code node's approved text includes, for each Storage input,
  the Storage node's kind, its path (for an existing folder) and its access. Rewiring a code node
  to a different Storage node, or to one whose path or access changed, asks for approval again,
  so the Operator cannot pair already-approved code with an approved read-write folder on its
  own. This means a node's code texts depend on its wired Storage nodes, not only on its config;
  the builder threads that through the code gate, the runner, proposals and the library API.
  (Found by the builder check; it follows from the owner's "only with my approval".)
- **Read-write and network are not per-run writes.** Neither makes a node a `write` node with an
  approval on every run (my call): approving the code, its wiring and its network setting covers
  them, as `effect` covers writes to the outside world today.

### On the canvas

- **Contents:** the node lists the folder: names, sizes, modified times, and the newest files
  first. Images and audio have a small preview, video a poster frame or a play link, text the
  first lines (my call: the same sanitising as the Display node). The listing refreshes when a run
  that wrote to it ends. This is how the owner checks a step's files before the next step uses
  them.
- **Uploads:** a button uploads files into a managed Storage node from the desktop canvas, and on
  the phone from the Display or file picker (my call: up to 2 GB per file, streamed to disk).
- **Downloads:** a file opens or downloads from the listing.
- **Deleting a file** from a managed Storage node is the owner's action, from the listing (my
  call). The Operator deletes files only through a code node that writes.

### When a Storage node goes away

Decided by the owner:

- **Removing keeps the files.** Removing a Storage node, or deleting its workflow, never deletes
  its managed folder, whoever does it.
- **Leftover folders:** a Storage list in the UI (my call: under the workflow picker's menu)
  shows managed folders that no node points to any more, with their size, and only the owner
  deletes them there.
- **Duplicates and imports:** duplicating a Storage node, or importing a workflow, gives the copy
  its own new, empty managed folder. Export does not include files.
- **Rename** moves the workflow's `data/storage/<slug>/` folder with everything else keyed on
  the slug (the rename's after-commit steps, with a warning if it fails).

### The Operator

- **Tools:** the Operator can add Storage nodes and set their `path`, `access` and cap through its
  existing tools, like any node. An existing path or read-write access then waits for approval.
- **Listing:** a new read tool lists a Storage node's files (names, sizes), so the Operator can
  check a step's output without running code. It reads only files inside the node's folder, and
  only the listing, not the contents (my call: file contents reach the Operator through a code
  node, like any data).
- **The skill:** `.claude/skills/operator/SKILL.md` explains Storage and network.

## What changes for existing work

- **The `save` node in `workflows/example-loop.json`** writes to `data/out` through
  `HARNESS_DATA_DIR`. It is rewritten to write into a wired managed Storage node, and the example
  gets that Storage node. The example is the owner's code, so it is approved at startup as now.
- **`lib:read-markdown`** (in the owner's library, `data/library/read-markdown/v1.json`) reads
  from a `root` config folder. Under the sandbox it sees nothing there and fails with "no such
  file". The Operator, or the owner, publishes a v2 that reads from a Storage input. The library
  is the owner's data, not the repo's, so no migration script is shipped (my call).
- **Other Python nodes that read or write the disk** fail with a clear error and need a Storage
  node. Nothing keeps the old access.
- **Copy:** the Python node's description changes from "no sandbox" to "sandboxed".

## Docs

- `docs/guide/security.md`: code nodes are sandboxed (the limits, the view, the network), and
  what is still open: the sandbox shares the kernel, and a node with network can still send
  whatever data it was given.
- `docs/guide/node-library.md`: Storage, network, limits, and the error messages.
- `docs/guide/operator.md`: what approved code can no longer do.
- `docs/guide/setup-and-run.md`: bubblewrap, `passt` and systemd user sessions are required, and
  how to check them.
- `docs/guide/approvals.md`: network, Storage paths, access and limits are approved like code.
- `docs/superpowers/followups.md`: remove "Sandbox, next stage" under Node library.
- `docs/guide/story.md`: the "Still open" lines that say code nodes are not sandboxed.

## Left to the builder

- **Code shape:** how `run_python` and `LibraryEnvs` call the sandbox. One sandbox module with a
  fake for tests is the expected shape.
- **Folder lists:** the exact read-only system folders, and the `/etc` entries left out.
- **Scope names and cleanup:** how scopes are named and found again at boot.
- **Measuring limits:** how a limit hit is detected and named (cgroup `memory.events`,
  `pids.events`, exit status).
- **The Storage node UI,** within the description above.
- **Eyeball tasks** for the Storage node on the canvas and the phone, uploads, the approval card's
  network and path lines, and the "sandbox unavailable" notice, filed after the commits.
