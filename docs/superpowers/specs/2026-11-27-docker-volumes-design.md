# Docker service volumes: a service keeps its data

Status: draft for the owner's review. Answers TeamAI ticket #41 (filed by the Operator of
`ai-chat-memory`, 2026-11-24). Branch `spec/docker-volumes`, from `main`.

## Intent

A Docker service node runs a container for as long as its run serves, then removes it. Whatever the
container wrote is gone. `ai-chat-memory` runs Qdrant in one, so every collection has to be ingested
again after each restart. That rules out any stateful service: vector stores, Postgres, Redis with
AOF.

The owner's need, in their words: "i need the collections to stay ingested across restart, which
would be the minimum if i ever deploy it". They do not need to look inside the data from outside:
"i can add inspecting nodes inside the workflow, limit at the capability".

## Goals

1. **A Docker service node can mount Storage.** The owner (or the Operator) wires a Storage node into
   a Docker service node and gives the path inside the container (for example `/qdrant/storage`).
   The container sees that Storage there, read-only or read-write as the Storage node's `access`
   says. A node can have several mounts.
2. **The data outlives everything but an explicit delete.** It stays when the service stops, when a
   run ends and a new one starts, when TeamAI or the machine restarts, when the image is updated to
   a new digest, when TeamAI is upgraded, when the workflow is renamed, and when the Storage box is
   removed from the canvas (Undo brings the box back to the same data). It goes only when the owner
   deletes it on purpose (see Deleting).
3. **Approval.** A mount is part of what the owner approves for the Docker service node, like its
   image and ports: which Storage, the path inside the container, and the access. Changing any of
   them asks for approval again.
4. **Cap: warn and keep running** *(owner)*. The Storage node's existing `cap_gb` (default 10, edited
   in the settings panel *(owner)*) is the line. While the service runs, TeamAI measures the data.
   Past the cap it warns and the service keeps running: a warning on the Storage box and on the
   Docker service box naming the size and the cap, and one Telegram message per crossing (not per
   measurement). Dropping back under the cap clears the warning; crossing again warns again.
5. **Dev data and prod data** *(owner)*. A mount is optional. When Docker service nodes become
   packageable (a follow-up design, below), packaging asks per mount whether to bring the current
   data along. If not, the package gets a new, empty Storage in its place: the deployed service
   starts clean and keeps its own data on the server from then on. This design only has to make
   that possible; it does not build packaging.

## Non-goals

- Packaging or deploying Docker service nodes. That is its own design. (The packaging design used to
  say the owner refused them; that was Claude's call and is corrected there, 2026-11-27.)
- Seeing or editing the data from the canvas. The Storage box does not list a container's files.
- Mounting the owner's own folders (`kind: folder` Storage) into a container. Managed Storage only.
- Two runs of one workflow serving at once (they cannot today), so one data set is never mounted
  twice at the same time.
- Backups, snapshots or exports of the data, beyond what packaging will need later.

## Anti-goals (a failure even if it works)

- **Losing data the owner did not delete** *(owner: "both, and losing data the worst")*. A restart,
  an image update, a TeamAI upgrade, a workflow rename, a re-run of `setup-operator-user.sh`, or any
  cleanup TeamAI does that quietly gives the service an empty store. Nothing in TeamAI ever prunes
  Podman volumes, and a mount whose data cannot be found fails the service loudly instead of
  starting it on an empty one.
- **A container reaching files outside its own data** *(owner)*: the owner's files, another
  workflow's data, TeamAI's data folder, or the host.
- Two Storage boxes silently sharing one data set because one was duplicated or a workflow was
  copied. A copy starts empty.

## Constraints

- Containers run today under the `harness-operator` user's rootless Podman, through the
  `/usr/local/libexec/teamai-podman` wrapper (`backend/app/serving/podman.py`). This design moves them
  to their own user (see "Settled with the owner").
- Managed Storage today is a folder in the owner's data folder (`data/storage/<slug>/<node id>`,
  `backend/app/sandbox/paths.py`), which `setup-operator-user.sh` closes to other users. Neither
  the operator user nor the containers' user can read it.
- The image stays pinned by digest; `--security-opt=no-new-privileges`, the memory and CPU limits and
  loopback-only publishing stay as they are (`run_args` in `podman.py`).
- The repo rules: tests through `scripts/test.sh` and `scripts/test-web.sh`, a CHANGELOG line for
  what the owner notices, the build after frontend changes.

## Settled with the owner

- **Containers get their own user** *(owner, 2026-11-27)*. The Operator runs as `harness-operator`
  and, outside monitor mode, can have a shell as that user, so it could run Podman directly: delete
  a volume, or mount another workflow's data. A new system user, `harness-containers`, owns every
  container and volume instead, and the Operator's user cannot reach its Podman.
  - `setup-operator-user.sh --podman` creates `harness-containers` (its own subuid and subgid range,
    never shared, as the operator's is today), enables lingering for it, and installs the wrapper
    and the sudo rule for that user: the owner may run the Podman wrapper as `harness-containers`.
    `harness-operator` gets no rule for it.
  - `podman.py`'s user becomes `harness-containers`; every Docker service node and every Podman call
    in TeamAI goes through it. The setup hint names the re-run.
  - Existing installs: after the re-run, containers start under the new user; images are pulled
    again by the new user. No volume exists yet, so nothing has to move.
    *Corrected 2026-11-27:* this said containers already running under `harness-operator` are stopped
    by TeamAI's usual sweep. The sweep now runs as `harness-containers` and cannot see them. The
    `--podman` re-run prints a hint: the owner removes them with
    `sudo -u harness-operator podman rm -f --filter label=teamai.install`.
  - Until the re-run, Docker service nodes report the setup hint as today.

## Claude's calls (the owner may override)

- **Where the data lives: a Podman named volume, not the managed folder.** A Storage node wired into
  a Docker service node keeps its data in a named volume of the `harness-containers` user's Podman,
  made the first time it is mounted. Reasons:
  - The containers' user cannot read the owner's data folder, and opening it would undo the
    separation these users exist for.
  - Files a rootless container writes in a bind-mounted folder belong to that user's subuid
    range. The owner's process could then neither read nor delete them, so removing that Storage
    would fail.
  - A named volume cannot point anywhere else on the host, which answers the second anti-goal by
    construction.
  - `--rm` removes only a container's anonymous volumes, never a named one.
- **A volume's name never depends on the slug or the run.** Each volume gets a random id when it is
  made. TeamAI's own record (in its data folder) is the only source of truth for which volume
  belongs to which (workflow slug, Storage node id). A rename updates the record, not the volume
  (Podman cannot rename one). The volume's labels name the TeamAI install, the Storage node and the
  slug it was made under, for a person matching volumes by hand; TeamAI never re-attaches a volume
  from its labels on its own, since a later workflow may reuse an old slug.
- **A Storage node is used by containers or by code, not both.** A Storage node wired into a Docker
  service node and also into code (`python_code`, a library node) is refused with a plain problem on
  the canvas. Mixing them would need the containers' user and the owner to share files, which is the
  problem above.
- **Where a Storage node's data lives is fixed once it holds data.** A Storage node with a volume
  stays a container Storage: wiring it into code instead is a problem on the canvas ("this Storage
  holds a container's data; delete its data first"), so code never opens an empty folder in its
  place. The same holds the other way: a managed Storage whose folder holds files cannot be wired
  into a Docker service node until those files are deleted. Neither switch is ever silent, and
  nothing is migrated.
- **One container at a time per Storage.** A Storage node wired into two Docker service nodes is a
  problem on the canvas. A later iteration of the same Docker node does not start its container
  until the previous one holding that volume is removed, so two containers never write one volume
  at once.
- **Wiring shape.** The Docker service node's config gets `volumes: [{port, path}]`. Each entry adds
  an input port of type `storage` with that name. `path` is the absolute path inside the container.
  The access comes from the wired Storage node. A `volumes` entry with nothing wired is a problem on
  the canvas, not a silent empty mount.
- **What the Storage box shows when a container uses it.** Its size and cap, "Used by <Docker box
  title>", and no file list.
- **Deleting.**
  - Removing the Storage box keeps its volume, so Undo finds the data again.
  - Deleting the workflow deletes its volumes. The delete confirmation names each one with its size.
    If a volume cannot be removed (Podman not set up, the call fails), the delete is refused with
    the reason and nothing is deleted: a kept workflow is better than orphaned data a later
    workflow of the same name could be confused with.
  - Creating, renaming to, or importing under a slug checks TeamAI's volume record as well as the
    leftover managed folder, as `create_workflow`, `rename_workflow` and `import_workflow` do today.
  - The Storage box gets a "Delete data" action with a confirmation that states the size. It is
    refused while the service runs.
  - Only the owner can delete data. The Operator cannot, in any mode: no TeamAI tool or API offers
    it, and its OS user cannot reach the containers' Podman.
  - A volume whose Storage box is gone, in a workflow that still exists, stays until one of those
    deletes. A plan may add a list of such volumes; this design does not require one.
- **Measuring the size.** Every 60 s while the service runs, and once when it starts, through Podman
  (for example `podman system df -v` or a `du` inside the operator's namespace). *Corrected
  2026-11-27:* Podman 5.7 refuses `system df -v --format json`; the size is `podman unshare du -sb` of
  the mountpoint `podman volume inspect` gives, as `harness-containers`. A failed measurement
  is logged and retried. It never stops the service.
- **Duplicate and copy.** A duplicated Storage box, a workflow opened from a file, and an exported
  and re-imported workflow all start with no volume. Only the original (workflow, Storage node) pair
  owns its data.

## Left to the builder

- The exact Podman calls (volume create, inspect, size, remove) and the shape of TeamAI's volume
  record.
- How a mount appears in the approval page's summary.
- The warning's wording and where it sits on each box.
- How the size check is scheduled alongside the ServiceManager.
- Test structure. Podman cannot run in the test suite: the Podman calls go behind the same kind of
  seam `docker_service.py` already uses.
