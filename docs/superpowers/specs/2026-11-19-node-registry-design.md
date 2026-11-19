# Node registry, node tests and master nodes

Date: 2026-11-19. Status: design, approved in conversation piece by piece; this document is the whole.

## Why

TeamAI was always meant to be an agent that drives a workflow towards a goal: it understands
which of the available nodes it needs, uses them, and proposes new nodes only when none fit.

The 20 memory decks got done, but about 90% of their cost went to launching RunPod pods over
and over. The Operator could not see what a service really answered (the RunPod template list,
ComfyUI's readiness answer, ComfyUI's 400) until a paid run failed. Every fix was a new
proposal, an approval and another paid run. Every small change being its own proposal is also
tiring for the owner.

Three things fix that:

1. A **registry** that names nodes by what they do, then by variant, then by version, so the
   Operator finds where to start and new variants do not pile up as an endless flat list.
2. **Tests**: the Operator runs a node, or a group of nodes, on its own with inputs it chooses
   and outputs it expects, and sees the real result before anything touches a workflow run.
3. **Master nodes**: approved nodes grouped into one, tested as one, changed with one proposal.

Then the Operator skill is reviewed around this way of working.

## Goals

- The Operator finds the right starting nodes quickly, by function and variant.
- The Operator learns what services really answer by testing, not by failing paid runs.
- The owner approves fewer, larger changes, each with a passing test attached.
- Paid calls never happen without the owner's approval, tests included.

## Non-goals

- The owner editing nodes or master nodes on the canvas. The inside of a master node is for
  looking only; the Operator makes the changes.
- Automatic upgrades of workflows to new versions.
- Docker as a second sandbox (see Testing). Not ruled out forever; not part of this.
- Per-service agent guides (issue #25): related, planned separately, after this.

## Anti-goals (a failure even if it works)

- More approvals than today for the same work.
- A test path that can spend money without the owner's approval.
- Draft code reaching anything a node cannot reach today: the repo, the owner's files, the
  keys, this machine, the home network.
- A workflow changing behaviour because a node it uses got a new version.

## Today (what this builds on)

- Library nodes are immutable versions at `data/library/<name>/v<N>.json`
  (`backend/app/library/store.py`), with `highest` keeping the last number so it is never
  reused. A workflow node's type is `lib:<name>@<version>` (`LibraryVersion.type_key`), so
  workflows are already pinned to a version.
- Proposals (`backend/app/library/proposals.py`) have kinds `node`, `code` and `limits`. The
  owner approves or rejects in the canvas or on the phone page; approval writes the new version.
- Node code runs in the sandbox (`backend/app/sandbox/`): a systemd unit for limits (memory,
  CPU, processes, run time), bwrap for what the code sees (read-only `/usr`, its own env, its
  own `/tmp`, only declared mounts, a clean environment, only declared secrets), and, only if
  the node asks for network, pasta with nft rules that drop this machine and the home network.
  Network today is all or nothing: on means the whole internet.
- Paid calls go through `spend()` (services with a price) or `start_pod` / `stop_pod`
  (RunPod), counted by TeamAI against the run budget. The RunPod key never reaches a node.

## Piece 1: the registry

### Names

Every node, single or master, has a registry name `family[variant][version]`, for example
`template_picker[runpod][v8]`.

- **family**: what the node does (`template_picker`, `image_render`, `pdf_text`).
- **variant**: usually the service or provider it is for (`runpod`, `comfyui`), or a short
  word that tells variants of the same job apart. A family can have one variant.
- **version**: a number per variant, with its own history. `template_picker[runpod]` and
  `template_picker[vast]` count versions independently.

The Operator picks family and variant names as part of a proposal; the owner approves the
names along with the node. Names are slugs, the same rules as today's node names.

### Pinning and new versions

- A workflow node points at one exact `family[variant][version]`. It stays on that version
  until upgraded.
- When a newer version of the same family and variant exists, the canvas shows it on the node
  (a badge). Upgrading is a deliberate step: by the owner from the node, or by the Operator in
  a proposal.
- Nothing changes in a workflow by itself when a version is published.

### Finding nodes

The Operator looks nodes up by family first, then variant, then picks a version (normally the
newest). Its tools return the families with a one-line description each, then the variants of
a family, then a variant's versions with their changes. The flat list of every node and every
version is no longer the first thing it sees.

### Moving today's nodes in

Existing library nodes (`runpod`, `flux2-ref`, `docker-run`, `pdf-text`, ...) are sorted into
families and variants in one proposal by the Operator, approved by the owner. Their version
histories move with them. Workflows that use them keep working: their old type keys still
resolve to the same code.

## Piece 2: tests

### What a test is

A test runs one node, or later one master node, on its own: the Operator gives the inputs and
the outputs it expects, TeamAI runs it, and records what came out.

The test record, shown to the owner, holds:

- the inputs used;
- the outputs the Operator expected;
- the actual outputs (and the node's log);
- whether they matched.

### Draft code

The Operator can test code it has not proposed yet (draft code). That is the point: it learns
before it proposes. Draft code runs in the same sandbox as approved nodes, with the same limits
and the same view, so it cannot reach the repo, the owner's files, the keys, this machine or
the home network.

### Network in tests: allowed sites per service

- Each service gets a list of allowed sites (hosts), for example `*.proxy.runpod.net` for the
  RunPod GPU service, or `huggingface.co` for a model download service.
- The owner approves the list when the service is added, and again whenever it is edited.
- A test gets network only to the allowed sites of the services its nodes declare. Nothing else.
- This needs a new sandbox mode next to "off" and "on": "only these hosts". The builder's
  call is how (for example a filtering proxy inside the existing pasta setup); Docker is not
  needed for it.
- Free services join the service catalog too, priced at zero, so they can carry an allowed
  sites list (a model download service on `huggingface.co`, for example). A node that needs
  network declares the services it talks to; a draft with network but no service gets none.
  *(My call.)*
- The Operator proposes a service's sites list in a proposal (as it proposes new services
  today); the owner approves it there. *(My call.)*
- Package installs for a draft's `packages` reach PyPI only, as a built-in service.
  *(My call.)*
- Draft tests get `lan` or `host_ports` only when the owner approves that test, after seeing its
  code and what it asks for; drafts that do not ask stay sites-only. *(Owner's decision, 2026-11-19.)*
  Approved nodes keep what their approved spec grants.
- "Only these hosts" is for tests at first. Workflow runs keep today's network behaviour until
  decided otherwise. *(My call.)*

### Keys, paid and free tests

- Draft code gets no secrets and no service keys unless the owner approves that test run.
- A test where nothing inside makes a paid call (no `spend()` service, no `start_pod`) and
  nothing needs a key or secret runs without asking.
- A test where any node makes a paid call, or needs a key or secret, needs the owner's
  approval before it runs. The approval names the keys and services it uses and covers that
  one test run; it is not approval of a change. With it, draft code gets only the keys of the
  services it declares, and network only to those services' allowed sites.
- A paid test runs under the workflow the Operator is working on, counts against that
  workflow's budget and ceiling, and shows in its run history as a test. TeamAI stops its
  pods exactly as for runs, however the test ends. *(My call.)*

### Tests and proposals

- A proposal that adds or changes node code (a single node or a master node) must carry a
  test that passed, run on exactly the code proposed. A proposal without one cannot be
  submitted.
- **The owner approves the change from its test results**: the page that shows the inputs,
  the expected outputs, the actual outputs and whether they match is where the change is
  approved or rejected, in the canvas and on the phone page.
- So a free change is one approval (on its results). A paid or keyed change is two: one to
  run the test, then one on its results.
- No test is needed for budget limit proposals, for the one-time move of today's nodes into
  families (their code does not change), or for a proposal that only upgrades a workflow node
  to a newer version. *(My call.)*
- Test records are kept at least until their proposal is decided.

## Piece 3: master nodes

- A master node groups approved nodes, as many as needed, and their wires into one node with
  its own inputs and outputs.
- It lives in the same registry as single nodes, with its own family, variant and versions, so
  a tested "ComfyUI renderer on RunPod" can be reused in other workflows.
- The Operator tests a master node on its own like a single node, wired straight to itself:
  it supplies the master node's inputs and reads its outputs.
- The same paid rule applies: any paid call inside means the test needs approval.
- How a master node runs (a nested graph, or flattened into the workflow at run start with
  each inner node keeping its own sandbox) is settled in piece 3's own design. *(My call.)*
- One proposal changes the master node and any of the nodes inside it. Approving it publishes
  each changed inner node as its next version in the registry (for every workflow to use, not
  only this master node) and the master node's next version.
- Workflows using the old versions stay on them and show that a new version exists.
- On the canvas a master node is one box. The owner can open it to see the nodes and wires
  inside, read-only. A badge shows when the master node, or a node inside it, has a newer
  version.

## Piece 4: the Operator skill review

The Operator skill (`.claude/skills/operator/SKILL.md`, copied into the Operator's workspace at
Start) is rewritten around this way of working, not just extended:

- work towards the goal by choosing registry nodes first;
- test before proposing, and read what services really answer;
- propose new nodes or versions only when nothing fits, with a passing test;
- prefer master nodes for groups of nodes that are changed together.

## Order

1. Registry: names, pinned versions, the "new version" badge, moving today's nodes in.
2. Tests: single-node tests with draft code and expected outputs, per-service allowed sites,
   paid-test approval, passing test required on proposals.
3. Master nodes: grouping, the box you can open, one proposal with a passing test.
4. The skill review.

Each piece is its own spec-to-plan-to-PR cycle; this document is the shared design they argue
from. The test runner alone would have saved most of the pod spend on the 20 decks.

## Left to the builder

- Storage layout for families and variants, and how old `lib:<name>@<version>` keys map to
  registry names.
- The Operator tool shapes for finding nodes and running tests.
- How "only these hosts" is enforced in the sandbox.
- How expected and actual outputs are compared (exact, or per output with a rule).
- The test record's storage and retention after a proposal is decided.
