# Services and folders on a deploy server: design

Date: 2026-12-01. Source: the owner's ticket "let a package use services that run on its deploy
server", checked against the code and corrected with the owner in conversation.

## Why

A library node may name *local services* (Settings → Services → local: an id, an address, an optional
key). On the canvas its code finds each one as `local[<id>]["host"]`, `["port"]`, `["key"]`. The packager
refuses any workflow with such a node ("reaches the owner's machine or pods"), because a package runs on
another machine where those addresses mean nothing.

The owner's `multiple-person-ai-chat` workflow has three such nodes and must run as a package on a
server. The services it needs exist there: two run on the server itself, one runs on the owner's
machine and is reachable from the server over the tailnet. What is missing is a way to tell TeamAI,
per server, where each service is.

## Goals

1. Per deploy server, the owner lists the services that server can reach: id, address, takes a key
   or not. An id can instead be marked "not on this server".
2. The packager accepts a library node that names local services and records the ids in the manifest.
3. A deploy is refused before approval when the server neither lists nor marks a named service; the
   refusal names each one.
4. The approval asks for each listed service's key, sends it to the server once, keeps no copy.
5. In the package, node code sees `local[<id>]` exactly as on the canvas, and can reach only the listed
   services.
6. The packager leaves out a Display node that feeds nothing, instead of refusing the workflow.
7. A Storage node can point at a named folder on a deploy server, read-only. The canvas runs against
   a snapshot of the server's folder, so a workflow is built against the server's real layout from the
   start; the package mounts the folder itself.

## Non-goals

- Installing or starting a service on the server. The owner runs it; TeamAI only learns its address.
- Per-service `settings` on a server entry. Code sees `settings` as `{}` in a package. (My call; none
  of the owner's services has settings today.)
- Folder storage (`kind: folder`, a path on the owner's machine) in a package. Still refused.
- Writing to a server folder, from the canvas or from a package. Read-only only.
- Copying the owner's files to a server at deploy time.
- Changing any library node or workflow. Those are the owner's and the Operator's.

## Anti-goals

- A package that can reach anything on the server's loopback or tailnet beyond the listed addresses.
- A service key stored by TeamAI, written to a log, or shown again after it is sent.
- A library node that asks for the LAN (`lan`), for host ports (`host_ports`) or names a RunPod
  service becoming packageable. All three stay refused with today's message.
- A real host name or IP address in the repo, in tests, fixtures or docs. Use `100.64.0.1`-style
  documentation values and `127.0.0.1`.

## What the owner decided

- The package's embeddings call goes to the owner's machine over the tailnet, with DeepInfra as the
  fallback the node already has. So a server entry's address may be a tailnet address.
- `teamai-qdrant` is not deployed; the workflow's node is set to `site-qdrant`.
- The three Display nodes only show things to the owner and feed nothing.
- The chat's Memory sources content is already on the server, in the website's checkout, and should
  be read from there. A Storage should be able to point at a server folder so that the workflow is
  built against it and the packager does the conversion.

## Behaviour

### 1. A server's services (Settings → Deployed)

Each server row gets a "Services" list. An entry is one of:

- **reachable**: `id`, `address` (`host:port`), `takes_key` (bool);
- **not here**: `id` only.

Rules:

- `id` has the shape of a local service id (the existing slug rule). The form offers the owner's
  local service ids to pick from. An id the owner's catalog does not know may be typed, but it has
  no effect until the owner's catalog has it too: only ids that are local services in the owner's
  catalog at build time reach a manifest (section 2).
- `address` is an IP and port: loopback, or a tailnet address (the range `deployer/inputs.py`
  already calls tailnet, `_on_tailnet`). Home-network and public addresses are refused. Names are
  refused, as for the owner's own local services (the relay does no name resolution).
- One entry per id per server.
- Stored with the server (new storage; `deploy_servers` has no such column today and
  `deploy_server_update` refuses unknown fields). Deleting the server deletes its entries.
- Editable while the server is in any state. Changing an entry does not touch a running deployment;
  it takes effect at the next deploy of each package. The UI says so in one line.
- "This machine" as a deploy target (`servers.LOCAL`) has no list: its services are the owner's own
  local services as they are at deploy time, at their own addresses (home-network ones included, since
  the package runs on this machine and the relay dials from outside the sandbox). An id the owner's
  catalog no longer has is a missing service; there is no "not here" mark. Their keys are not asked
  for: the deployer copies each from the owner's secret store into the package's home, and a key the
  store lacks is a problem line naming the service. (My call.)

### 2. Packager

`backend/app/packager/check.py`: a library node is refused with `OWNER_MACHINE` only when
`spec.lan`, or `spec.host_ports`, or one of its services is a RunPod service. Naming a local service
is no longer a reason.

A service id the owner's catalog does not know at build time: unchanged. Today it packages and the
node fails at run with "<id> is not a service in Settings → Services"; that stays.

A library node (any approved version) that declares a secret whose name starts with the reserved
prefix of section 4 is refused by the packager, and new proposals with such a name are refused too:
otherwise the node would be handed a service's key as its own secret.

Manifest: a new key `local_services`: the sorted ids, over all library nodes of the flattened workflow,
that are local services in the owner's catalog at build time. The manifest's `services` and `secrets`
keys keep their meaning (paid services only); a local service's own key name is **not** added to
`secrets`. `FORMAT` handling: an older TeamAI reading a newer manifest, and a manifest without the
key, must both keep working (absent means none).

Display: a `display` node with no outgoing edge is left out of the package and is not a problem.
The archive ships the original workflow (not the flattened one), so the packager removes the node and
its incoming edges from the copy it ships: at the top level, and inside a group's nested graph. A
Display inside a published master sits in a frozen approved version and is still refused, as is any
Display that feeds something ("needs a person"). The owner's saved workflow is not touched. The build
result tells the owner how many were left out. (My call; the owner may strike it.)

### 3. Deployer: refusal

In `deploy_inputs`, for each id in `manifest.local_services`:

- listed reachable on the server → fine; if `takes_key`, add `local:<id>` to the keys needed;
- marked not here → fine, no key;
- neither → a problem line: `service <id>: not in server <server>'s services (Settings → Deployed)`.

All missing ids are reported together, with the other problems, through the existing `DeployRefused`
path (422 `{"problems": [...]}`, the preview endpoint, the Operator's proposal check).

### 4. Keys

A new key namespace `local:<id>` beside `provider:<p>` and `secret:<NAME>`, through the same
machinery (`manifest_keys`/`running_keys`, `_split_keys`, the approval's key fields, "already on the
server" for a redeploy). The approval page shows these under their own heading, labelled with the
service id and the server address it belongs to.

The value is sent once in the existing `settings` verb, inside `secrets`, under a name with a
reserved prefix (`LOCAL_SERVICE_`, then the id in a form that fits the secret-name rule and its
64-character cap; a long id is shortened with a hash). The secret-name rule is the same one library
secrets use, so the prefix is reserved by refusal (section 2), not by shape. Same scrubbing from logs
and the same no-copy rule as provider keys.

TeamAI records, per deployment, which `local:<id>` keys it has sent (names only, never values), since
"already on the server" cannot be worked out from the running manifest alone: whether a service
takes a key is the server entry's to say and can change between deploys. A key is asked for when the
entry takes one and that record does not have it.

### 5. Package settings and runtime

The deployer writes the server's reachable entries for the manifest's ids into `settings.json`:

```json
"local_services": {
  "site-qdrant": {"address": "127.0.0.1:6343", "key": true},
  "embeddings-bge-large-en-v1-5": {"address": "100.64.0.1:5368", "key": false}
},
"local_services_absent": ["teamai-qdrant"]
```

(Exact field names are the builder's.) `PackageSettings` (`extra="forbid"`) gains the fields with
empty defaults, and validates addresses with the same loopback-or-tailnet rule. `settings.json` is
written whole by the existing helper, so **the server helper does not change and `HELPER_VERSION`
stays 2**.

Settings are a function of the server and the version being switched to. Today only a first deploy
sends them; with this work an update and a rollback send them too (the whole file: listen, TeamAI
link, agents, and the local fields), built for the manifest of the version that will run. A version
whose manifest has no `local_services` gets a file without the new fields, so an older engine, whose
settings model refuses unknown fields, still starts after a rollback.

At start the package builds its local catalog from these settings instead of the never-present
`local-services.yaml`, and the existing path (`LibraryNodeType._check_services`, `_local`,
`run_python(local=…)`, `LocalRelay`, `local_namespace`) is reused. One small change is needed for
absent ids: the catalog must answer "known" for them in `_check_services` and the spend check, while
`_local` leaves them out.

- a reachable service appears in `local` with the inside address the canvas uses
  (`127.0.0.1`, `LOCAL_PORT_BASE + index` over the ids present, sorted), `settings: {}`, and `key`
  the value from `secrets.json` (or `None`);
- an absent id passes `_check_services` but is **not** in `local`; code that reads it gets a
  `KeyError` on that id, which is the node's error message. (No relay socket for it.)
- a reachable service that takes a key but has none in `secrets.json`: the package refuses to start
  the run with a line naming the service, through the package's existing missing-setup report.

The ticket's "reaches `127.0.0.1:6343`" means: the relay on the server dials `127.0.0.1:6343`; the
code itself dials the inside port, as on the canvas.

### 6. Isolation

The ticket asks for an allowlist in "the package's sandbox proxy". A package has no such proxy for
this: a node's loopback is its own network namespace and `LocalRelay` forwards only the listed
services into it. Reusing that is the design. What must be proven by test, not assumed:

- inside the node, a connect to a loopback port that is not one of the inside ports fails;
- the server's real `127.0.0.1:<other port>` is not reachable from the node;
- a tailnet address is reachable only through a listed entry (the node's network grant does not
  include the tailnet by itself: reading `sandbox/command.py`, the sandbox drops the tailnet ranges
  and the host's own addresses unless `lan` or `host_ports` is granted, and both stay refused in a
  package. Read, not run: the test decides).

### 7. Server folders

**Per server (Settings → Deployed):** a "Folders" list beside Services. An entry is `name` (the slug
rule) and `path` (absolute, on the server). One entry per name per server. Stored and deleted with
the server, editable in any state, like services.

**Storage node:** `StorageConfig.kind` gains `server`, with two new fields, `server` (a deploy
server's name) and `folder` (a folder name on it). For this kind `access` is always `read`
(`read-write` is a config problem, not silently downgraded) and `path` is unused. `code_texts` for
the kind carries the server and folder names and the cap, so changing either goes through the code
gate like a folder path does today. `problems`: the server exists and lists the folder.

**On the canvas:** before a run mounts such a Storage, TeamAI makes sure it holds a current snapshot
of the folder and mounts the snapshot read-only.

- The helper gets one new read-only command that reports a cheap fingerprint of a folder (file count,
  total size, newest change time) and one that streams it as an archive. TeamAI fetches the archive
  only when the fingerprint differs from the snapshot it holds. `HELPER_VERSION` becomes 3; an
  already-set-up server shows the existing "setup is old" state until the owner runs the setup step
  again, and a Storage pointing at such a server says so instead of failing obscurely.
- The helper's arguments stay shape-checked as today; how the path reaches it (an argument with its
  own strict rule, or standard input) is the builder's choice. The helper refuses a path that is not
  absolute, not a directory, or (reusing the reasons of `sandbox/paths.refused_reason` where they
  apply on a server) a system or secrets location, including the packages' own homes. It does not
  follow symbolic links that leave the folder and skips anything that is not a regular file or
  directory. An unreadable file is skipped and counted, not fatal.
- Size: the Storage's `cap_gb` is the cap. A folder over the cap is refused with a line saying its
  size and the cap; nothing partial is mounted.
- Snapshots live under TeamAI's data folder, one per (server, folder), replaced atomically.
  Unpacking uses the same defences as the package archive unpack (no absolute or `..` members, no
  links, size counted while unpacking).
- Server unreachable: the last snapshot is used and the run warns, naming its age. With no snapshot
  the node fails with a line naming the server. (My call.)

**Packaging:** a `server` Storage is accepted. The manifest gains `folders`: the sorted folder
*names* the workflow's Storages use (not the server they were built against). `kind: folder` is
refused as today.

**Deploying:** for each name in `manifest.folders`, the target server must list a folder of that
name; otherwise a problem line `folder <name>: not in server <server>'s folders (Settings →
Deployed)`, reported with the others. The server need not be the one the Storage names: the name is
what travels. "This machine" as a target has no folder list, so a package with server folders is
refused there. (My call.)

**In the package:** the deployer writes `folders: {name: path}` into `settings.json` for the names
the manifest lists (same rule as services for updates, rollbacks and older engines). A `server`
Storage is mounted from that path, read-only and live (no snapshot). A path that does not exist or
cannot be read at run time fails the node with a line naming the folder. The package ignores the
Storage's `server` field.

The sandbox mount is the existing Storage mount; what must be tested is that it is read-only inside
the node and that a link inside the folder pointing outside it does not expose the target.

### 8. Frontend

- `settings/DeployedTab.tsx` (`ServerRow`): the Services list with add, edit, remove, and the
  "not on this server" choice. Uses the shared modal and field styles.
- `DeployDialog` / `DeployKeys` / `DeployApproval`: the missing-service problems show with the other
  problems; `local:<id>` key fields show with the others.
- The owner's local service ids are offered when adding an entry.
- `ServerRow` also gets the Folders list. The Storage node's settings get the `server` kind with a
  server picker and a folder picker filled from that server's list; access is shown as read-only.
- Deploy problems for missing folders show with the others.

### 9. Operator

The Operator's deploy proposal goes through the same `deploy_inputs`, so it gets the same refusal
lines. No new Operator tool in this work; the owner fills a server's services and folders by hand.
The Operator can set a Storage to the `server` kind like any other node config. (My call.)

## Tests

Backend, through `scripts/test.sh` only:

- packager: local-service node accepted and ids in `manifest.local_services`; `lan`, `host_ports`,
  RunPod still `OWNER_MACHINE`; dangling Display dropped, wired Display refused.
- server entries: store round trip, address rule (loopback ok, tailnet ok, LAN/public/name refused),
  duplicate id refused, deleted with the server.
- deployer: two missing ids → refused naming both; absent mark → accepted without key; `takes_key` →
  `local:<id>` needed; settings body carries the entries and the reserved secret; key scrubbed.
- package: `PackageSettings` parses the new fields and refuses a bad address; a node gets
  `local[id]` with host, port, key; absent id → `KeyError`; missing key → refused with the service
  named.
- sandbox (where the sandbox is available, like the existing `nodes/test_local_runs.py`): the node
  reaches a listener through its entry with the key, and a connect to another loopback port fails.

- server folders: entry store and path rule; Storage config rules for the `server` kind (read-only,
  problems, code texts); the helper's fingerprint and archive commands against a temp folder
  (refused paths, a link leaving the folder, a special file, over the cap); snapshot fetch, reuse
  when the fingerprint matches, last snapshot with a warning when the server is unreachable; packager
  accepts it and writes `manifest.folders`; deploy refused for a missing name; package mounts the
  settings path read-only and fails clearly when it is missing.

Frontend, through `scripts/test-web.sh`: the Services and Folders lists, the key fields, the Storage
node's server kind.

## Acceptance (the ticket's, corrected)

- `build_package` on `multiple-person-ai-chat` no longer lists the three "reaches the owner's
  machine or pods" problems, nor the three Display problems. It still lists the folder Storage
  until the workflow's Storage is switched to a server folder (the owner's and the Operator's change,
  with a `memory-search` version that finds the embargo file in the server's layout); after that
  switch it builds.
- A Storage set to a server folder runs on the canvas against the server's files, read-only, and a
  deploy to a server that does not list that folder name is refused naming it.
- A deploy to a server with an empty services list is refused before approval, naming every local
  service the manifest lists (for this workflow: `site-qdrant`, `site-engine`,
  `embeddings-bge-large-en-v1-5`, `teamai-qdrant`).
- On a server that lists them, a library node reaches the service through `local[<id>]` with its
  key, and a request from the same node to any other loopback port fails.
- A library node naming a RunPod service is still refused.

## Left to the builder

Storage shape for server entries; exact names of settings fields, API routes, helper commands and
the reserved secret prefix; how the package builds its local catalog (a small in-memory catalog or a
generated file in the home); the archive format and how it is streamed past the helper's JSON
answers; layout of the Services and Folders lists.

## Build order

Two parts that can ship one after the other: (A) services, keys, Display, settings on update and
rollback; (B) server folders, with the helper change. B depends on A's per-server storage and
settings plumbing. The plan should keep them as separate runs of tasks so A can be tried first.

## CHANGELOG

One Added line under `## [Unreleased]` for server services and packaging of nodes that use them; one
Added line for Storage pointing at a server folder (saying servers need their setup step again); one
Changed line for Display nodes left out of a package.
