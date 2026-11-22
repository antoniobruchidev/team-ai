# Box agents, service nodes and skills — design

Status: draft for the owner's approval (2026-11-20). It follows the master-nodes work
(`2026-11-19-master-nodes-design.md`) and replaces piece 4 ("the skill review") of
`2026-11-19-node-registry-design.md`. That review is now part 5 here, written last.

## Why

Workflows are getting bigger. The owner pictures a whole web service on a canvas. Drawn as
single nodes it would be thousands of nodes, too many for the owner to read and too many for
one Operator to keep in mind. Master nodes already keep the canvas readable. This design adds
four things:

- **Hands for the Operator.** An agent can be attached to a box. It looks after that box only,
  so a big workflow gets helpers with small contexts.
- **Agents for judgment work.** A box can contain a step that needs judgment, which code can't
  do: judging research, or rewriting a machine translation so it reads right (machine
  translation is never accurate).
- **Long-running services as nodes.** A Docker container that listens on ports, or a program
  the owner installed (for example a packaged Streamlit app), runs as a node. The run that
  starts it stays alive while it serves.
- **Skills from marketplaces.** The owner can search them, install them after reading them,
  and grant each one only where they allow it.

Then the Operator skill is rewritten for how things work now.

## Goals

1. **A Docker node and an App node.** Each starts a long-running service. While a service in a
   run is serving, the run stays live.
2. **An agent on any box,** set by the owner or proposed by the Operator. Its permissions are a
   named profile, approved once and carried in the registry name.
3. **An agent step.** An agent works inside a box as one of its steps, and its answer is the
   step's output.
4. **A Skills tab in Settings.** It searches marketplaces, installs a skill after the owner
   reads and approves it, and grants each skill per agent.
5. **The Operator skill, rewritten** around registry nodes, tests, master nodes, groups, box
   agents, services and skills.

## Non-goals

- Reaching a service from the internet: no tunnels, no public addresses. The furthest a port
  reaches is the home network.
- Starting team-ai as a user service at login or boot, and resuming serving runs at startup.
  This is noted for later (see "Later").
- Agents for an OpenCode or Codex Operator. Box agents are built for a Claude Code Operator
  first.
- Paid skills, publishing skills, or editing a skill inside team-ai.

## Anti-goals (failure even if it works)

- **An agent acting beyond what the owner granted.** The harness enforces the permission
  profile on every action. It never relies on the agent's instructions, since an agent can
  ignore those.
- **A skill changing after the owner approved it.** Every install is pinned to one exact commit.
- **A container or program left running with nothing using it.** When the harness stops, it
  stops what its runs started.
- **A port opened without the owner seeing it.** Every port that listens beyond the box is
  approved by number and reach.
- **A second approval path.** Everything an agent or the Operator wants to change still reaches
  the owner as a proposal, on the canvas or in Telegram, like today.

## Part 1: service nodes and serving runs

### The two nodes

- **Docker node.** It runs a container from an image. Settings: image (pinned by digest once
  approved), command, environment, and the container's ports. *(Part 1 built: no Storage mounts
  yet; they are a follow-up.)*
- **App node.** It runs a program the owner installed on this machine, with arguments and
  environment, in the code-node sandbox with no time limit. The app listens on `0.0.0.0:<port>`
  inside the sandbox. Example: a packaged Streamlit app.
- **Both nodes:**
  - The node starts the service and finishes its step once the service is listening. Its
    outputs are the service's addresses, one per port, so wired nodes can call it.
  - Whatever the service hands out (for example each request it logs, if it exposes them)
    reaches wired nodes downstream through the canvas wiring, step after step, while the run
    is live. How a service hands data to the canvas is left to the builder (see "Left to the
    builder").
  - Running a service needs the owner's approval, like a code node's: the image or program,
    its settings, and its ports. The approval page lists them all.

### What they run as *(owner, 2026-11-20)*

- **Docker node.** Containers run under **rootless Podman** as the Operator's OS user
  (`harness-operator`), never through the `docker` group, since membership of that group gives
  root-equivalent access. Containers get no host network. A port binds only as approved, on
  127.0.0.1, and the harness proxy is the only way in. In Part 1 a container with ports needs
  network on, and network on includes the home network: outbound blocking for containers is a
  follow-up; the approval page shows "network: on. home network: on". Part 1 has no Storage mounts for containers.
  Setup is `sudo scripts/setup-operator-user.sh --podman`, once. The Docker node keeps its name. Podman runs the same
  images, though a few images may behave differently.
- **App node.** It runs as code nodes run: in the same sandbox, the same way. It reaches only
  what was approved, and the owner's files only through Storage nodes. Mounts and the program's
  folder pass the same path guard Storage uses, so a hidden folder under the home directory
  (such as `~/.local`) is refused: install apps in a place like `/opt/<app>`. With network off
  an app can answer requests but cannot dial out. A writable Storage keeps its cap while the
  app serves, and a full one stops the app with "storage full".

### Ports

- **Inside the box,** a service is reached through the canvas wiring. Its address is an output
  of its node.
- **Beyond the box,** a port listens only if the owner approved it, naming the port and its
  reach: this machine only, or the home network. The internet is out of scope.
- **The harness sits in front of every port open beyond the box,** as a small proxy
  *(owner, 2026-11-20)*. The proxy enforces the approved reach and sees each request
  arrive. It passes requests to the service untouched. The service still answers.
- **Wakes from requests.** The first request wakes the box's agent. After that the agent gets at
  most one wake every few minutes, with a count and a sample of the requests since its last
  wake. An error always wakes it at once. A box without an agent wakes nobody.

### A run that serves

- A run that has started a service doesn't end while the service is serving. It shows as
  **serving**. Downstream nodes keep working on what the service hands them.
- **The service answers requests itself.** If the box has an agent, a request from outside
  also wakes the Operator, who hands it to that agent to watch and step in (Part 2). The agent
  is never in the request path.
- **How a run stops serving:**
  - the owner stops it from the canvas (the node shows it is serving, with a Stop button);
  - a box's agent stops it, if its profile allows. The Operator has no profile: it proposes a
    stop, or asks a box agent whose profile allows it *(my call)*;
  - or a timed stop fires. A timed stop is an Operator proposal the owner approves.
- When the last service stops, the run ends. A service that crashes is shown as failed. If the
  box has an agent, the agent is woken.
- **My call:** the spending limit and ceiling keep counting while the run is live, and its
  history grows with each step that runs.
- **Ruling:** while a run of the workflow holds a service, starting another run is refused
  with "a run of this workflow is serving: stop it first". It does not wait.
- Each service start is a write approval: the owner approves every start. Stop service on a
  node is the owner's. The Operator stops one service only by proposing a stop
  (`propose_service_stop`, the owner approves it), or the whole run with `stop_run`. Stop on
  the run stops everything. Pending timed
  stops close if the service stops first.
- A service hands data to the canvas with stdout lines `TEAMAI-EVENT <json>`. Each becomes one
  record on the node's `events` output and starts its own downstream round. The next record
  waits until the downstream nodes took the previous one. Bad lines are skipped and logged.
- Reach is "machine" or "home", through the harness proxy. Ports below 1024 and 7440/7441 are
  refused. The host side of an App or Docker port is a loopback port, so any local user can
  reach it directly, skipping the proxy's count (a follow-up).

### Restarts

- When the harness stops, it stops every container and program its runs started. When it
  starts again, serving runs stay stopped until someone starts them.

## Part 2: agents on boxes

### What a box's agent is

- It is a **subagent of the Operator**: the same kind of agent this coding session uses, from
  the Operator's own harness (Claude Code). It is not a second login or a second session. It
  bills to the same subscription and shares its usage limits.
- **Its definition.** For each box with an agent, the harness writes a definition file in the
  Operator's workspace. The file names the box, holds the instructions, and lists only the
  tools the box's profile allows. Tools reach only that box: its inside, its runs and logs, and
  its service's logs and tasks.
- **It works only through the Operator.** The harness wakes the Operator about the box, and
  the Operator hands the wake to the box's agent, which works and reports back. If the
  Operator session isn't running, box agents are quiet too. (The owner accepted this.)
- **What wakes it:**
  - a request from outside reaching the box's service, batched as Part 1 says;
  - an error the service logs (the builder decides what counts as an error);
  - a step inside the box failing;
  - the Operator asking it something.
- **Who attaches one:** the owner, in the box's settings, or the Operator, by proposal.

### Permission profiles

- **What a profile is.** A named list of what an agent may do on its own, for example `watch`
  or `ops`. The owner approves a profile once, and its name is short.
- **Actions a profile can allow** (the builder fixes the final list):
  - read the box's runs, logs, inside and service logs;
  - rerun a step;
  - run the box's tests;
  - restart the service;
  - stop the service.
- **Skills** a profile grants are listed in it too (Part 4).
- **Everything not in the profile** reaches the owner as a proposal, including any code or
  setting change and any new port.
- **Changing a profile:** widening one is a new approval. Narrowing one applies at once.
- **Enforcement:** the harness checks every action against the profile when the action is
  called.

### The fourth registry tag

- Registry names gain an optional fourth tag, the profile: `family[variant][version][profile]`.
  Example: `orders[docker][v2][watch]` in a live workflow and `orders[docker][v2][ops]` in a
  test workflow. Both run the same code with different permissions. Each workflow chooses by
  pointing at an entry.
- A box with no agent has no fourth tag, so every existing name stays valid.
- Moving a workflow to a new version keeps its profile tag. Changing the profile is its own
  switch, and the owner approves it.

## Part 3: agent steps

- **An agent step** is a node inside a box (or on the canvas) that hands its inputs to an agent
  and outputs the agent's answer. It is for judgment work: judging research, rewriting a
  translation so it reads naturally.
- **How it runs:**
  - It runs as a subagent of the Operator, like a box's agent.
  - The step waits while the harness wakes the Operator and the Operator runs the step's
    subagent, the way a Display waits for the owner.
  - The answer becomes the step's output.
- **Its instructions** are the node's settings. Its tools and skills come from a profile, the
  same as for box agents.
- **Compared with the LLM call node:** that node stays as it is. It is one API call billed per
  token, with tools wired to it. An agent step is many turns, can use files and skills, and
  bills to the subscription.

## Part 4: skills

### The Skills tab

- **Location:** the tab is in Settings and searches:
  - the Claude Code marketplaces the owner adds (`owner/repo`, which holds a
    `.claude-plugin/marketplace.json`);
  - one directory with a free public search API: Agent Skills Hub. More can be added later.
- **Results:** each one shows the skill's name, description, source repo, and any scan grade
  the directory gives. The grade is only a hint, never a replacement for the owner reading
  the skill.

### Installing

- **What is fetched.** Installing fetches the skill folder (`SKILL.md`, scripts, reference
  files) from GitHub, pinned to one commit.
- **What the owner approves.** The owner reads it in the tab: the instructions in full, every
  file, and what the scripts would run. Then they approve or refuse it.
- **Before a grant.** An installed skill is used by nothing until it is granted.
- **Updates.** A new commit is a new version, approved again, like library nodes.

### Granting

- A skill is granted per agent: to the Operator itself, or through a profile to box agents and
  agent steps. The owner grants it directly, or the Operator asks for it inside a proposal and
  the owner approves it there.
- A granted skill is placed where that agent's harness reads skills: the Operator's skills, or
  the box agent's definition. The skill's scripts run under the agent's existing rules and
  sandbox. A skill grants no reach of its own.

## Part 5: the Operator skill, rewritten

- `.claude/skills/operator/SKILL.md` is rewritten, not just extended, once Parts 1–4 exist.
- **What it is organised around:**
  - choosing registry nodes first;
  - testing before proposing, and reading what services really answer;
  - proposing new nodes or versions only when nothing fits, with a passing test;
  - grouping with `propose_group`, and preferring master nodes for nodes that change together;
  - attaching box agents with the smallest profile that works, and handing them their box's
    wakes;
  - agent steps for judgment work;
  - services and serving runs;
  - asking for skills.
- It stays one skill, read at Start, and its length should not grow past today's. Detail moves
  to reference files it points to, where that helps.

## Build order

Each part is its own plan and PR, in this order:

1. Part 1: service nodes and serving runs.
2. Part 2: box agents, profiles, and the fourth tag.
3. Part 3: agent steps.
4. Part 4: the Skills tab and skill grants.
5. Part 5: the skill rewrite.

## Later (noted, not built)

- **Team-ai as a user service.** It starts at login or boot, and a workflow switch resumes its
  serving runs at startup.
- Box agents for an OpenCode or Codex Operator.
- More skill directories.

## Calls made after the builder check (mine; the owner can overrule)

- **One credential per agent.** Each box agent gets its own tool server entry and its own token,
  scoped to its box and its profile, so the backend knows which agent made a call and enforces
  that agent's profile. The definition file lives in the Operator's workspace, so the Operator
  could act with a box agent's token. That gives it no more than the owner approved for that box.
- **Any box can have an agent,** published or not. An agent is not a setting, since it doesn't
  change what the box computes, so the master-nodes rule "a box has no settings" holds. For an
  unpublished group, the agent and its profile are stored on the box in the workflow and
  approved there.
- **The profile tag is on the workflow's pointer,** not a library entry of its own:
  `orders[docker][v2][watch]` is the workflow pointing at `orders[docker][v2]` with profile
  `watch`. Publishing v3 makes no new entries. Moving the pointer to v3 keeps `[watch]`.
- **Serving runs and the iteration cap.** While a run serves, each record a service hands out
  starts a new round downstream. The per-node iteration cap does not apply to those rounds. The
  spending limit and ceiling still do, and so does stopping the run.
- **Agent steps:**
  - In a test, an agent step gives back the answer the test supplies for it, so tests never
    wake the Operator or bill the subscription.
  - When the Operator isn't running, the step waits, the way a Display waits.
  - A step outside any box picks its profile on the node.
  - Several agent steps can run at once. The Operator runs their subagents in parallel.
- **Skill scoping is strict.** A granted skill is never put in a skills folder every agent can
  see. It is loaded only into the agents it is granted to, for example through their definition
  files. The directory is Agent Skills Hub at agentskillshub.top, with its public search API.

## Left to the builder

- How a service hands data to downstream nodes while the run serves (for example a log line or
  request record per step).
- What a service log line must look like to count as an error. *Settled (box agents, Part 2):* a
  `TEAMAI-EVENT` record whose `level` is `error`, `critical` or `fatal`, a plain line matching
  `ERROR`, `CRITICAL` or `FATAL`, or a Python traceback; see `backend/app/agents/wakes.py` and
  `docs/superpowers/plans/2026-11-21-box-agents.md`.
- The final action list for profiles, and where profiles are stored and edited. *Settled:* four
  actions (`rerun_step`, `run_tests`, `restart_service`, `stop_service`), read always allowed,
  profiles edited in Settings → Agents (`backend/app/agents/profiles.py`).
- How container images and installed programs are approved, cached and pinned.
- The format of the subagent definition files and of the per-box tools. *Settled:* one file per
  box under `.claude/agents/teamai/`, named `box-<slug>-<box>-<6 hex hash>-<6 hex version>`
  (`definitions.py` `agent_name`, `version_of`): the version hashes the definition, because a
  running Claude Code session keeps an agent it loaded even after its file is rewritten, while it
  picks up a new file; per-box tools are `BOX_TOOLS` in `backend/app/operator/mcp_server.py`.
- Agent steps (Part 3). *Settled:* the step's definition file is
  `step-<slug>-<path>-<hash>-<ver>.md` under `.claude/agents/teamai/` (`agent_name` with kind
  `step`); its MCP server is `harness_step` with `get_step` and `answer_step`; its instructions
  are read per call, not stored in the file; its token reaches only its own step. Profiles list
  Claude Code tools: `web` = WebSearch, WebFetch; `files` = Read, Write, Edit, Glob, Grep. The
  scratch folder is `<operator work dir>/steps/<run id>/<path>/`, made only for a profile with
  `files` and removed at run end. The wake port `agent_step` is not informational: it stays open
  until the step is answered or its run ends, is replayed on reconnect and is never re-sent.
  Output is text, or JSON with an optional schema; a misfit answer gets a 422. Only the owner
  sets a step's profile. `run_test` takes `agent_answers` keyed by the step's path in the box.
  *Known limit:* Claude Code's permission rules apply to the whole Operator session, not per
  subagent, so a `files` step can read what the Operator can read and a workflow with `web`
  steps gives its Operator web search and fetch too.
- How the Skills tab caches search results and respects directory rate limits.
