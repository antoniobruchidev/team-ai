# Webhooks, packages and deploys

Status: design, 2026-11-22. Three parts, built in order: webhooks, the packager, the deployer.

## Why

The owner wants to run workflows away from their machine. The first one analyses attacks on the
owner's website. The site's ops already flags scanner probes (`/.env`, `/.git/config`, WordPress
paths). A workflow running on the site's server investigates each flagged address and sends a
report back to TeamAI. In TeamAI the Operator reviews the report and acts on it.

The owner builds that workflow with the Operator. This design is not about it. This design gives the
Operator the three general tools any such workflow needs:

1. **Webhooks.** A post from outside starts a run of a chosen workflow, with the posted body as
   its input.
2. **The packager.** It turns a TeamAI workflow into a standalone package that runs without
   TeamAI.
3. **The deployer.** It installs, updates and removes that package on a server the owner reaches
   over SSH.

The attack-analysis workflow, its lookups, its rules and its report format are the owner's and the
Operator's. They appear below only as the example that shaped the tools.

## Goals

- Any workflow can be started by a webhook post, and its run gets the posted body.
- Any workflow made only of packageable nodes (list below) can be packaged and run unattended on a
  Linux server, as a service of its own unprivileged user, with no TeamAI there.
- A package starts its runs the same way TeamAI does: through a webhook of its own, with the same
  shape and the same secret check. So "the site's ops posts a job to the package" and "the package
  posts its report to TeamAI" are the same mechanism at both ends.
- A package's agents (box agents and agent steps) run in the package by calling a model's API,
  with a key kept on the server. *(owner, 2026-11-22)*
- When a deployed package fails, or goes silent, TeamAI wakes the workflow's Operator and sends the
  owner a Telegram notification. *(owner, 2026-11-22: "a wake to the operator and a telegram
  notification")*
- Every deploy, update and removal waits for the owner's approval. *(owner, 2026-11-22)*

## Non-goals

- The attack-analysis workflow itself (lookups, rules, report, the Operator's review and its four
  outcomes). The owner builds it with the Operator.
- A canvas, an Operator or a run history UI on the server. The package is headless.
- Running Claude Code, OpenCode or Codex on the server. A package's agents are plain API agents.
- Local models on the server (the first server has 3.7 GB of RAM).
- Deploying to anything other than a Linux host reached by `ssh <user>@<host>`: no containers
  registry, no cloud APIs, no Kubernetes.
- Packaging nodes that need a person or the owner's machine (list below).

## Anti-goals (failure even if it works)

- The Operator, or anything it writes, gets the owner's SSH key, root on the server, or the
  ability to deploy without the owner's approval.
- A webhook anyone can post to. Every webhook checks a secret, and TeamAI's webhooks are reachable
  only over the owner's tailnet.
- A server's real host name, tailnet name or IP in the repo. The repo is public. Hosts live only in
  the owner's settings.
- A package that changes when the workflow in TeamAI changes. A deployed package is a frozen
  version until the owner approves deploying a new one.
- A dead package nobody hears about.

## Part 1: webhooks

### The Webhooks section

A new section in Settings, "Webhooks". Each webhook has:

- a name (lowercase, like profile names);
- the workflow it starts;
- a secret, shown once when it is made, and replaceable ("rotate");
- an on/off switch;
- the time and outcome of its last few posts.

*(my call)* One webhook starts one workflow. A workflow may have several webhooks (for example,
one per sender), each with its own secret.

### Posting to a webhook

`POST /hooks/<name>`. The body is JSON. The sender proves the secret with an HMAC-SHA256 signature
of the raw body in a header, plus a timestamp header that is part of the signed text. TeamAI refuses
a bad signature, a timestamp more than 5 minutes off, or a body over a size cap, with 401, 401 and
413. *(my call: HMAC rather than a bearer secret, so a captured request cannot be replayed later or
altered.)*

*Settled in the build:* the headers are `X-TeamAI-Timestamp: <unix seconds>` and
`X-TeamAI-Signature: sha256=<hex>` (HMAC-SHA256 over `"<timestamp>."` plus the raw body; hex in
either case). The skew window is 5 minutes and the body cap is 256 KB. Each signed post is accepted
once. Refused posts with the same status and outcome coalesce into one log row with a count, and the
log keeps 20 rows per webhook.

A good post starts a run of the webhook's workflow and answers 202 with the run id. A workflow that
fails validation answers 409 with the issues, and the post is logged as refused.

*(my call)* The route is served only on the interfaces TeamAI already serves the phone on (the
tailnet), never on a public one. The existing token-based identity does not apply to `/hooks/`:
the signature is the identity, and a post can do nothing except start that one workflow.

### How the run gets the body

Runs have no input today. A new built-in node, **Webhook input** (`webhook_input`), has no inputs
and one output, `body` (json). In a run started by a webhook it outputs the posted body. In a run
started any other way it outputs its configured `sample` (json, default `{}`), so the owner and the
Operator can run and test the workflow by hand. *(my call)*

A workflow started by a webhook must have exactly one Webhook input node. A webhook pointed at a
workflow without one is refused when it is saved.

### What the Operator can do

The Operator can list webhooks and see their recent posts. Making, rotating, switching and deleting
webhooks is the owner's, in Settings, because a webhook opens a way into TeamAI. *(my call; the
owner's approval list is "paying, system packages, user settings", and webhooks are user settings.)*

The Operator skill gains a short section on Webhook input and on testing with `sample`.

## Part 2: the packager

### What a package is

A package is one workflow, frozen at one saved version, plus a small engine that runs it. The engine
is TeamAI's own run engine (scheduler, nodes, sandbox) with no canvas, no Operator, no workflow
store and no web UI. It ships as one versioned archive with:

- the frozen workflow JSON;
- the code of every library node it uses, at the pinned versions, with their Python packages
  listed;
- the engine;
- a manifest: workflow slug, package version, TeamAI version, node list, the services and sites
  its code reaches, the secrets it needs (names only), and its webhooks;
- a service unit to run it.

No secret values are ever in the archive. *(my call)*

### What can go in a package

Allowed *(owner, 2026-11-22)*: `text`, `condition`, `guard`, library nodes, `python_code`,
`storage`, `llm_call`, `webhook_input`, agent steps, and boxes with box agents.

Refused, by name, when the owner or the Operator asks to package *(Claude's call, not the
owner's)*: `human_input`, `display`, `operator`, `codespace`, the video and image nodes,
`docker_service`, `app_service`, and any other node that needs a person or the owner's machine.
The refusal lists every offending node with its path.

*Corrected 2026-11-27:* the owner never ruled out packaging `docker_service`. Refusing it was
Claude's inference from the node needing the owner's machine set up (the operator user's rootless
Podman), filed under the owner's heading by mistake. There is no practical reason to refuse it
outright: a missing container runtime on the target, disk and memory, and what a container may run
and reach are checks for the deployer and the approval, not reasons to refuse. The owner wants
Docker services packageable, either deployed with the package or pointed at a service already
running on the target. That is a follow-up design; until it lands, the packager still refuses the
node.

Library code keeps its sandbox in the package. It reaches only the sites its services name, through
the same proxy, exactly as in TeamAI.

### How a package is started

The package serves its own webhook, the same shape as Part 1: `POST /hooks/<name>` with the same
HMAC signature and timestamp checks. A good post starts a run with the body on its Webhook input.
It listens on localhost and on the server's tailnet address only. *(my call: the site's ops runs on
the same server and posts on localhost.)*

### Where results go

A workflow sends results out with a new built-in node, **Webhook post** (`webhook_post`). Its input
is `body` (json). Its config names a destination by name: a URL plus a secret name, kept in the
package's settings, not in the workflow. In TeamAI the same node posts to the URL set in TeamAI's
settings. So the same workflow posts to TeamAI's webhook whether it runs in TeamAI or in a package.
*(my call)*

### Agents in a package *(owner, 2026-11-22)*

In TeamAI, the Operator hands agent work to Claude Code subagents. A package has no Operator, so
it runs its agents itself:

- **Agent steps.** The package runs an API agent loop with the step's instructions and inputs. It
  validates the answer against the step's output and schema the same way (`check_answer`), and
  feeds back the reason so the agent can retry.
- **Box agents.** When something happens inside a box with an agent (the same events that wake it
  in TeamAI), the package runs an API agent with the box agent's instructions. Its tools are the
  actions its profile allows that make sense on the server (rerun a step, run the box's tests).
- The tools of both are only what their profile allows. A profile's `web` gives web search and
  fetch through the package's proxy. `files` gives read and write in a scratch folder of the run.
- The model and provider are set in the package's settings (benchmark-picked by the owner). The API
  key is a secret on the server.

*(my call)* A package agent's actions are checked by the package engine against the profile when
called, as in TeamAI. A profile is frozen into the package with the workflow.

### Health

The package posts to TeamAI:

- every failed run, with the node, the error and the run id;
- a heartbeat every few minutes (the builder picks the interval).

TeamAI records each deployed package's last heartbeat. A failure, or no heartbeat for three
intervals, wakes the workflow's Operator (a new wake port, `package`, informational) and sends the
owner a Telegram notification, once per incident. A heartbeat after silence sends one "back" notice.
*(my call: the heartbeat, because a dead package cannot report itself.)*

### Runs on the server

The package keeps a small local record of its recent runs (start, end, status, error) and their logs.
Older ones are rotated out. The deployer can fetch them for the Operator. No run history is synced
to TeamAI beyond failures and what the workflow posts. *(my call)*

### Packaging from TeamAI

The packager is a TeamAI action: "package this workflow". It checks the node list, freezes the
current saved version, builds the archive and stores it with a version number. The Operator may ask
for a package. Building one changes nothing outside TeamAI, so it needs no approval.

*Settled in the build of Part 2:* the archive is a `tar.gz` under a `teamai-package/` folder, and
needs Python 3.12 or newer. The package's webhook listens on `127.0.0.1:7450` by default
(`listen` in `settings.json`). Its post answers `202 {"job_id"}`, and a repeated
`X-TeamAI-Post-Id` answers 200 with the first job and starts nothing. At most 2 runs go at once
(`max_runs`), 20 wait (`max_queued`; one more gets 429), and the newest 200 runs are kept. The
heartbeat is every 300 s, and an instance is silent after 3 missed intervals counted only while
TeamAI was up. The outbox retries from 5 s doubling to 600 s, keeps a row 7 days, and drops a row the
receiver refuses with 400, 413, 415 or 422. Health posts are at most 64 KB, to
`/package-health/<instance>`, signed with the instance's secret (shown once). Writes in a package are
approved by the package and listed in the manifest under `writes`. A box agent's only action is
`rerun_step` (at most 3 reruns, 30 minutes); an agent step is limited to 30 minutes; a turn runs at
most 20 tool calls; `web` gives `fetch_url` (public https only) and, on Anthropic, `web_search` (at
most 5 uses). `webhook_post` replies `{"queued": <post id>}` in a package. See `docs/guide/packages.md`.

## Part 3: the deployer

### Servers

Settings gains a "Servers" list. Each server has a name the owner chooses, an SSH target
(`<user>@<host>`, stored only in the owner's settings) and the key the backend uses (the owner's
existing key, by path). *(owner, 2026-11-22: the first server is reached with `ssh root@<host>` from
the owner's machine, over the tailnet.)*

The TeamAI backend runs as the owner and makes the SSH connection. The Operator's OS user never
gets the key.

### Deploy, update, remove

The Operator asks to deploy a package version to a server. That opens an approval for the owner
showing the server, the package version, the node list, the sites the code reaches, the secrets it
needs, and what changes from the version running there. *(owner, 2026-11-22: every deploy waits for
the owner's approval.)*

Once approved, the first deploy:

1. creates a dedicated unprivileged user for the package;
2. installs what the package needs, Python and its packages, in that user's own environment;
3. copies the archive across and unpacks it;
4. writes the package's settings and secrets (API key, webhook secrets) to a file only that user can
   read;
5. installs and starts the service, which runs as that user and restarts on failure and on boot;
6. waits for the first heartbeat.

An update replaces the package and restarts the service. It keeps the settings, and keeps the old
version until the new one's first heartbeat, then deletes it. If no heartbeat arrives, it rolls
back. A removal stops the service, deletes the package and its user, and forgets the heartbeat.
Updates and removals wait for approval like deploys.

Secrets the package needs come from TeamAI's secret store at deploy time. The owner sees their
names, never their values, on the approval page.

### What the Operator can do

The Operator can list servers by name, ask to deploy, update or remove (each waits for the owner),
see each deployed package's version, status and last heartbeat, and fetch its recent run log.

## Calls made after the builder check (mine; the owner can overrule)

- **System setup on the server.** The package's sandbox needs system pieces on the server: bwrap,
  passt, a systemd user manager for the package user (lingering), cgroup delegation, unprivileged user
  namespaces (an AppArmor profile on Ubuntu 24.04+), and the engine's Python version. The first
  deploy checks the distro and installs or enables what is missing as root. The approval page lists
  every system change it will make, one line each. This sits within the owner's rule that system
  packages need approval, because every deploy is approved. A distro the deployer does not know is
  refused with its name.
- **TeamAI may be off.** TeamAI runs on the owner's machine, which may sleep. Webhook post, failure
  posts and heartbeats go through a durable outbox on the server, retried with backoff and kept for
  a bounded time (the builder picks it). Silence counts only time TeamAI itself was up: after TeamAI
  starts, each package gets a fresh grace period before it can be called silent. Posts are
  idempotent: each carries an id, and TeamAI ignores one it has already taken.
- **Secrets of the package's own webhooks.** TeamAI generates them when a package is deployed. The
  deployer writes them to the package's settings file, and to a second file readable only by root
  and the package user, for the site's ops to be given by the owner. The owner sees each one once on
  the deploy result. Rotating one, or rotating a TeamAI webhook secret a deployed package posts to,
  is a **settings push**: a fourth deployer operation that rewrites the package's settings and
  restarts it. It waits for approval like a deploy. A TeamAI webhook secret that a deployed package
  uses cannot be deleted. Rotating it keeps the old secret valid until the push lands.
- **Storage in a package.** `folder` storage is refused in packages, because its path is on the
  owner's machine. Managed storage lives in the package user's data folder. It persists across runs
  and updates, and a rollback does not restore it. A removal deletes it, and the removal's approval
  page says so with its size.
- **Only approved code ships.** A package holds only code the code gate has already approved, as at
  run time in TeamAI.
- **Bursts.** The package runs at most N runs at once (a package setting, default 2) and queues the
  rest up to a cap. A post that finds the queue full gets 429.

## Not decided here *(owner, 2026-11-22)*

What a package spends, how its runs are limited, and what it does with each job are the workflow's.
The owner builds the workflow and the package with the Operator. These tools only make building,
shipping and reaching a package possible. They add no spending policy of their own.

## Build order

1. Webhooks: the Settings section, `POST /hooks/<name>`, Webhook input, the Operator's read access
   and skill section.
2. The packager: the node checks, the archive, the headless engine, the package's own webhook,
   Webhook post, agents through the API, health posts and the `package` wake.
3. The deployer: Servers, the approval page, deploy, update, rollback, remove, and the Operator's
   tools.

Each part ships on its own PR.

## Later (noted, not built)

- Packaging for hosts without systemd, or for containers.
- A run history of deployed packages in TeamAI's canvas.
- Streaming a package's logs live.

## Left to the builder

- The HMAC header names, the timestamp window and the body size cap.
- The heartbeat interval, and how many missed ones count as silence.
- The archive format, and how the headless engine is cut out of the backend (a separate entry
  point is expected, not a fork).
- How the API agent loop is built (the provider's SDK or plain HTTP), as long as the model and
  provider come from the package settings.
- The service unit's exact form.
