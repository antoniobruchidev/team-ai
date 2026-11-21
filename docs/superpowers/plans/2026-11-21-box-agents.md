# Box Agents Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Any box can have an agent: a Claude Code subagent of the Operator that looks after that box only, under a named permission profile the owner approved, shown as a fourth registry tag.

**Architecture:**
- **Profiles:** each profile lives in the run store. Each box agent is a field on the box node.
- **Agent definitions:** for each box agent, the backend writes a subagent definition file into the repo's gitignored `.claude/agents/teamai/`. That is the Operator's cwd, and Claude Code watches it.
- **Agent tools:** each definition declares its own stdio MCP server, `harness_box`. It runs `app.operator.mcp_server` in a box mode, with a token bound to one workflow and one box.
- **Enforcement:** the backend refuses every route to a box token except `/api/agent/*`. It checks the profile on each call there. Wakes about a box go to the Operator, which hands them to the box's subagent.

**Tech Stack:** FastAPI, asyncio, pydantic, SQLite (run store), React + zustand, Claude Code 2.1.330 subagents.

**Spec:** `docs/superpowers/specs/2026-11-20-box-agents-services-skills-design.md`, Part 2 (and the "Calls made after the builder check").

## Global Constraints

- Run tests only through `scripts/test.sh` (backend) and `scripts/test-web.sh` (frontend). Run `npm run build` in `frontend/` after frontend changes.
- Commit after every task with the message the task gives. End each commit with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- The repo is public: no real hosts, IP addresses or personal paths in code, tests or docs. Tests use `127.0.0.1` and example names.
- "The harness enforces the permission profile on every action. It never relies on the agent's instructions." Every agent action is checked in the backend against the profile as stored when the call arrives.
- "Everything not in the profile reaches the owner as a proposal." Code or setting changes and new ports are never agent actions. The agent reports them to the Operator, which proposes them.
- "Widening one is a new approval. Narrowing one applies at once."
- "A box with no agent has no fourth tag, so every existing name stays valid."
- "Moving a workflow to a new version keeps its profile tag. Changing the profile is its own switch, and the owner approves it."
- The tag reads `family[variant][version][profile]`, for example `orders[docker][v2][watch]`.
- Box agents are built for a Claude Code Operator only. For an OpenCode or Codex Operator, the box section says box agents need a Claude Code Operator, and no definition files are written.

## Rulings made while planning (spike 2026-11-21, Claude Code 2.1.330)

- **The spike:**
  - A subagent file at `<trusted repo>/.claude/agents/<sub>/<name>.md` with an inline `mcpServers: [ {harness_box: {type: stdio, command, args, env}} ]` works. The subagent called the server's tool, and the parent session could not call it.
  - `tools:` must use the wildcard `mcp__harness_box__*`. The exact tool name was refused, though only in an untrusted folder.
  - Inline servers load only in a trusted folder. The Operator runs in the repo root, so this holds there. It cannot be tested here as `harness-operator`; the owner's live try checks it.
- **`read` is in every profile and is not listed.** The listed actions are exactly `rerun_step`, `run_tests`, `restart_service` and `stop_service`. A profile with none of them is a watch-only profile.
- **Profiles are owner-made.**
  - When the owner creates or edits one in Settings → Agents, that save is the approval.
  - The Operator proposes a new or wider profile (proposal kind `profile`). A narrowing proposal is applied at once and recorded as approved with `via="narrowing"`.
- **The agent on a box is a node field,** `Node.agent: BoxAgent | None`. Only the owner changes it. An Operator save that changes any node's `agent` is refused with 403: "a box's agent is the owner's: propose it with propose_box_agent". So is an Operator ungroup of a box that has an agent.
- **Restart re-runs the same approved config in the same run without a new write approval.** The owner approved that exact config for that run, and the profile that allows restart was approved too.
- **"Rerun a step"** starts a child run of one node inside the box (`from_node`, `parent_run_id`, `continue_downstream=false`). While a run of the workflow serves, that is refused with Part 1's 409.
- **"Run the box's tests"** re-runs every distinct passed test recorded for the box's library version in this workflow. A box that is not published has none, and the call is refused with "this box is not published: it has no tests".
- **What counts as an error line** in a service's output:
  - a line matching `\b(ERROR|CRITICAL|FATAL)\b`, or one starting with `Traceback (most recent call last):`;
  - or a `TEAMAI-EVENT` record whose JSON object has `"level": "error"`.
- **Box wakes:**
  - A node failing inside the box wakes the agent at once.
  - The first error line of a service wakes it at once. After that, errors wake at most once per 60 s, with a count.
  - The first outside connection wakes it. After that, connections wake at most once every 300 s, with a count and up to 5 samples (peer address and time).
  - With nested boxes, the nearest enclosing box that has an agent is the one woken.
- **Isolation between workflows:**
  - Every Operator session runs as the same OS user, so each can already read the others' work folders.
  - Agent files of other workflows are visible too, and their names carry the workflow slug. The skill tells the Operator to use only its own slug's agents. This adds no new exposure, and it is recorded in followups.

## Review Focus

1. **A box token on any other route,** HTTP or WebSocket: the request gets 403 "box agents use /api/agent only", never an Operator's powers. (Task 3)
2. **Ids that only look like the box's:** a box agent naming a node outside its box, including the prefix trick `b1x.node` for box `b1`, gets a 403 and nothing runs. (Tasks 3, 4)
3. **A profile narrowed mid-work:** the agent's next call for the removed action is refused. No restart is needed. (Task 4)
4. **A box removed, ungrouped or given another agent:** its token stops working and its definition file is gone after the next sync. (Task 6)
5. **A service printing hundreds of error lines a second:** one wake, then at most one a minute with a count. (Task 7)

---

### Task 1: Permission profiles

**Files:**
- Create: `backend/app/agents/__init__.py`, `backend/app/agents/profiles.py`, `backend/app/api/agent_profiles.py`
- Modify: `backend/app/store/runs.py` (table + methods), `backend/app/main.py` (router, `app.state.profiles`)
- Test: `backend/tests/agents/test_profiles.py`, `backend/tests/api/test_agent_profiles_api.py`

**Interfaces:**
- Produces:
  - `ACTIONS: tuple[str, ...] = ("rerun_step", "run_tests", "restart_service", "stop_service")`
  - `NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,23}$")`
  - `class Profile(BaseModel): name: str; actions: list[str]`. Validators: the name matches `NAME_RE`; actions are a subset of ACTIONS, sorted and deduplicated.
  - `class ProfileStore` (constructed with the run store):
    - `async get(name) -> Profile | None`
    - `async list() -> list[Profile]`
    - `async put(profile: Profile) -> None`
    - `async delete(name) -> None`
    - `widens(old: Profile | None, new: Profile) -> bool`, a staticmethod. It is True when `old` is None or when new has an action old lacks.
  - Table `agent_profiles(name TEXT PRIMARY KEY, actions TEXT NOT NULL, updated REAL NOT NULL)`.
  - API. Owner and Operator can GET; only the owner (`require_owner`) can PUT and DELETE:
    - `GET /api/agent-profiles` returns `{"profiles": [...], "actions": ACTIONS}`.
    - `PUT /api/agent-profiles/{name}`, body `{actions}`.
    - `DELETE /api/agent-profiles/{name}`. It returns 409 "profile {name} is used by box {node} of {slug}" while any stored workflow has a box agent with it (Task 2 adds the field; the delete check uses `box_agent_uses(name) -> list[tuple[slug, node_id]]`, defined in Task 2, so in Task 1 stub it to return []).

- [ ] **Step 1: Write the failing tests**
  - `test_profile_rejects_unknown_actions_and_bad_names`: `Profile(name="Ops", actions=[])` raises. So does `Profile(name="ops", actions=["deploy"])`. `Profile(name="ops", actions=["stop_service","rerun_step","stop_service"]).actions == ["rerun_step","stop_service"]`.
  - `test_widens`:
    - `widens(None, p)` is True.
    - `widens(Profile(name="w", actions=["rerun_step"]), Profile(name="w", actions=[]))` is False.
    - The reverse is True.
  - `test_store_round_trip`: put, get, list, delete.
  - The API tests:
    - The owner can PUT, GET and DELETE.
    - An operator token gets 403 on PUT.
    - The GET body lists `actions` equal to ACTIONS.
- [ ] **Step 2: Run them.** `scripts/test.sh tests/agents tests/api/test_agent_profiles_api.py -q` fails (module missing).
- [ ] **Step 3: Implement** `profiles.py`, the store methods and the router.
- [ ] **Step 4: Run them again.** Same command; they pass.
- [ ] **Step 5: Commit.** `feat(agents): permission profiles the owner approves (read plus rerun_step, run_tests, restart_service, stop_service)`

### Task 2: The agent on a box, and the fourth tag

**Files:**
- Modify:
  - `backend/app/engine/graph.py`: `Node.agent`, and a validate error for an agent on a non-box node.
  - `backend/app/api/workflows.py`: the owner-only guard in `put_workflow`, the profile-exists check.
  - `backend/app/api/boxes.py`: the guard on ungroup, `agent` and the tag in `GET box`.
  - `backend/app/library/registry_index.py`: `with_profile`.
  - `backend/app/agents/profiles.py`: the real `box_agent_uses`.
- Test: `backend/tests/engine/test_box_agent_field.py`, `backend/tests/api/test_box_agent_api.py`

**Interfaces:**
- Consumes: `ProfileStore` (Task 1).
- Produces:
  - `class BoxAgent(BaseModel): profile: str; instructions: str = Field("", max_length=4000)` in `engine/graph.py`, and `Node.agent: BoxAgent | None = None`.
  - `with_profile(registry_name: str, profile: str | None) -> str` returns `f"{registry_name}[{profile}]"`, or `registry_name` unchanged when profile is None.
  - `GET /api/workflows/{slug}/box/{node}` gains `"agent": {"profile","instructions"} | None`, and its `registry_name` carries the tag.
  - `box_agent_uses(name) -> list[tuple[str, str]]` scans the stored workflows, top level and inner graphs.
  - `def box_agents(wf: Workflow) -> dict[str, BoxAgent]`, path → agent, for every box at any depth. Inner paths use `boxes.SEP`.

- [ ] **Step 1: Write the failing tests**
  - `test_agent_on_a_box_validates_and_on_a_plain_node_is_an_error`: a `group` node with `agent={"profile":"watch"}` gives no issue. A `text` node with an agent gives an error issue, "only a box can have an agent".
  - `test_use_version_keeps_the_agent`: a workflow node `lib:orders@2` with an agent. After `use_version` (mutate the type through the MCP edit path, as `tests/operator` does), `agent` is unchanged.
  - `test_box_agents_finds_nested_paths`: `box_agents(wf)` returns `{"b1": ..., "b1.b2": ...}`.
  - API tests:
    - The owner saves an agent with an existing profile: 200.
    - An unknown profile: 400 "unknown profile: nope".
    - The Operator saving a changed `agent`: 403, with the ruling's message.
    - The Operator ungrouping a box with an agent: 403, same message.
    - `GET box` of a published master with profile `watch` returns `registry_name` ending in `][watch]`. A plain group returns `"agent"` with no tag change.
    - DELETE of a used profile: 409.
- [ ] **Step 2: Run them.** `scripts/test.sh tests/engine/test_box_agent_field.py tests/api/test_box_agent_api.py -q` fails.
- [ ] **Step 3: Implement.** Compare the agents by node path between the stored and the new workflow, using `box_agents`, for `p.kind == "operator"`.
- [ ] **Step 4: Run them again.** They pass. Then `scripts/test.sh tests/engine tests/api -q` stays green.
- [ ] **Step 5: Commit.** `feat(agents): a box's agent is a node field only the owner sets; the registry name carries its profile tag`

### Task 3: Box tokens, deny by default, and the agent's read API

**Files:**
- Modify:
  - `backend/app/tokens.py`: issue, resolve and revoke box tokens.
  - `backend/app/api/identity.py`: `Principal.box`, the deny-by-default rule.
  - `backend/app/serving/manager.py`: `logs()`.
- Create: `backend/app/api/agent.py`
- Test: `backend/tests/api/test_agent_api.py`

**Interfaces:**
- Consumes: `box_agents`, `ProfileStore`.
- Produces:
  - `Principal.box: str | None = None`. A box token resolves to `Principal(kind="operator", slug=slug, box=path)`.
  - `TokenStore`:
    - `issue_box(slug, box) -> str`, with the file at `tokens_dir/boxes/<slug>/<box>`.
    - `revoke_box(slug, box)`, `revoke_boxes(slug)`, `revoke_all_boxes()` (at boot, next to `revoke_all_operators`).
    - `box_paths(slug) -> list[str]`.
  - The rule: in `principal()` and `principal_ws()`, a principal with `box` set and a request path not starting with `/api/agent/` gets 403 "box agents use /api/agent only". WebSockets are always refused for it.
  - `def in_box(box: str, node_id: str) -> bool` is `node_id == box or node_id.startswith(box + SEP)`.
  - `async def agent_of(request) -> tuple[Principal, BoxAgent, Profile]`, a dependency. It reloads the workflow and the profile on each call. It gives 403 "this box has no agent now" when the box's agent is gone, and 403 "box agents only" for a principal without `box`.
  - Read routes:
    - `GET /api/agent/me` returns `{slug, box, profile, actions}`.
    - `GET /api/agent/box`: as the boxes GET.
    - `GET /api/agent/runs` returns `{"runs": [...]}`, the workflow's runs.
    - `GET /api/agent/runs/{run_id}` returns `{run, events, services}`. Only events whose `node_id` is in the box are kept, plus `run_*` events.
    - `GET /api/agent/runs/{run_id}/services/{node}/logs` returns `{"logs": str}`.
  - `ServiceManager.logs(run_id, node_id) -> str` is the service's `tail_text()`, or `""`. Raise `TAIL_CHARS` to `8000`.

- [ ] **Step 1: Write the failing tests**
  - `test_a_box_token_is_refused_everywhere_but_the_agent_api`:
    - GET `/api/workflows/flow` with a box token gets 403.
    - So does POST `/api/workflows/flow/runs`.
    - The WebSocket `/ws/operator/flow/channel` is refused.
    - `GET /api/agent/me` is 200, with `actions` from the profile.
  - `test_events_of_other_boxes_are_hidden`: a run with nodes `b1.a`, `b1x.a` and `c`. The agent of `b1` sees only `b1.a` plus the `run_started` and `run_finished` events.
  - `test_logs_of_a_service_outside_the_box_are_403`.
  - `test_an_agent_removed_from_the_box_loses_access`: the owner clears `agent`, and the next `GET /api/agent/me` gets 403 "this box has no agent now".
- [ ] **Step 2: Run them.** `scripts/test.sh tests/api/test_agent_api.py -q` fails.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them again,** then the full `scripts/test.sh -q`. Both pass.
- [ ] **Step 5: Commit.** `feat(agents): box tokens reach only /api/agent, and see only their box`

### Task 4: Agent actions, checked against the live profile

**Files:**
- Modify:
  - `backend/app/api/agent.py`
  - `backend/app/serving/manager.py`: `restart`, `relaunch` on start.
  - `backend/app/nodes/builtin/app_service.py`, `backend/app/nodes/builtin/docker_service.py`: pass `relaunch`.
  - `backend/app/library/tester.py`: `rerun_passed`.
- Test: `backend/tests/api/test_agent_actions.py`, `backend/tests/serving/test_restart.py`

**Interfaces:**
- Consumes: `agent_of`, `in_box` (Task 3).
- Produces:
  - `ServiceManager.start(ctx, service, *, exposed, relaunch: Callable[[], Awaitable[Service]] | None = None)`.
  - `async ServiceManager.restart(run_id, node_id) -> dict[str, str]`. It halts the old service but keeps the proxies and the hold, awaits `relaunch()`, and swaps the entry. It emits `service_started` with the new addresses and exposures. It raises `KeyError` for an unknown service, and `RuntimeError("this service cannot restart")` without `relaunch`.
  - The App and Docker `relaunch` closures re-create the service with the same config, host port and mounts, and wait for readiness the way `run()` does.
  - `async Tester.rerun_passed(slug, name, version) -> list[dict]`. It resubmits each distinct body (by `spec_hash` and inputs) whose latest test passed and whose `target.library` is `{name, version}`. With none, it raises `TestError("no passed tests of {name} v{version} to run again")`.
  - Routes (each checks `action in profile.actions` and gives 403 "your profile does not allow {action}" otherwise):
    - `POST /api/agent/runs/{run_id}/rerun`, body `{node}`. Action `rerun_step`; returns 201 with the run.
    - `POST /api/agent/tests` takes no body. Action `run_tests`; returns `{"tests": [...]}`. A box that is not published gets 409 "this box is not published: it has no tests".
    - `POST /api/agent/runs/{run_id}/services/{node}/restart`. Action `restart_service`; returns 202.
    - `POST /api/agent/runs/{run_id}/services/{node}/stop`, body `{reason}`. Action `stop_service`. It calls `ServiceManager.stop(run_id, node, "stopped by the {box} agent: {reason}")` and returns 202.
  - A node outside the box gets 403 "node {node} is not in box {box}".

- [ ] **Step 1: Write the failing tests**
  - `test_each_action_needs_its_profile_entry`: with profile actions `[]`, every route gets 403 "your profile does not allow …". With all four actions they succeed (the fake service from `tests/serving_fake.py`).
  - `test_narrowing_applies_to_the_next_call`: stop is allowed, then the owner PUTs the profile without `stop_service`, and the next stop gets 403.
  - `test_restart_keeps_the_proxy_port_and_the_hold`: on a fake relaunchable service, after `restart`, the exposure port still connects, `has_services` is True, and the old fake saw `stop()`.
  - `test_rerun_outside_the_box_is_refused` covers `b1x.a` for box `b1`.
  - `test_tests_of_a_group_are_refused` returns 409.
  - `test_rerun_passed_resubmits_distinct_passed_tests`: two passed tests with the same body and one failed test give one resubmission.
- [ ] **Step 2: Run them.** `scripts/test.sh tests/api/test_agent_actions.py tests/serving/test_restart.py -q` fails.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them again,** then `scripts/test.sh tests/serving tests/nodes tests/api -q`. Both pass.
- [ ] **Step 5: Commit.** `feat(agents): rerun a step, run the box's tests, restart or stop its service, as the profile allows`

### Task 5: The box agent's MCP server

**Files:**
- Modify: `backend/app/operator/mcp_server.py`, which gets the box mode.
- Test: `backend/tests/operator/test_box_mcp.py`

**Interfaces:**
- Consumes: the `/api/agent/*` routes (Tasks 3 and 4).
- Produces:
  - `HARNESS_AGENT=box` selects `BOX_TOOLS`. `HARNESS_TOKEN_FILE` is read as the token when it is set; it wins over `HARNESS_OPERATOR_TOKEN`. The box mode has no wake channel.
  - `BOX_TOOLS` names, each mapping to one route:
    - `get_box`, `list_runs`, `get_run(run_id)`, `service_logs(run_id, node_id)`: always listed.
    - `rerun_step(run_id, node_id)`, `run_box_tests()`, `restart_service(run_id, node_id)`, `stop_service(run_id, node_id, reason)`: listed only when `GET /api/agent/me` says the action is in the profile.
  - `tools/list` re-reads `/api/agent/me` on each call, so a narrowed profile shows at once. The backend enforces it anyway.

- [ ] **Step 1: Write the failing tests** (pattern: the existing `tests/operator` MCP tests with a fake API):
  - `test_box_mode_lists_only_allowed_tools`: me returns actions `["stop_service"]`, so the tools are the four read tools plus `stop_service`.
  - `test_token_file_wins`.
  - `test_a_403_comes_back_as_a_tool_error_with_its_message`.
- [ ] **Step 2: Run them.** `scripts/test.sh tests/operator/test_box_mcp.py -q` fails.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them again.** They pass.
- [ ] **Step 5: Commit.** `feat(agents): the box agent's own MCP server, listing only what its profile allows`

### Task 6: Definition files and their sync

**Files:**
- Create: `backend/app/agents/definitions.py`
- Modify:
  - `backend/app/operator/agents/claude_code.py`: sync on launch.
  - `backend/app/operator/service.py`: sync on change and remove on stop; clear at boot.
  - `backend/app/operator/files.py`: `_ALLOW` gains `"mcp__harness_box__*"`.
  - `backend/app/api/workflows.py` (`save_edit`) and `backend/app/api/agent_profiles.py`: call `sync` after a change.
  - `.gitignore`: `.claude/agents/teamai/`.
- Test: `backend/tests/agents/test_definitions.py`

**Interfaces:**
- Consumes: `box_agents`, `TokenStore.issue_box/revoke_box/box_paths`, `ProfileStore`.
- Produces:
  - `AGENTS_DIR = REPO / ".claude" / "agents" / "teamai"`.
  - `agent_name(slug, box) -> str` is `"box-" + slug + "-" + box.replace(".", "-")` in Claude Code's alphabet (lowercase, digits, single hyphens), cut so that `"-" + sha256((slug + "\0" + box).encode()).hexdigest()[:6]`, always appended, keeps it within 64 characters (ruled in Task 6 review: every Operator loads every workflow's files, so names must never collide).
  - `def render(slug, box, title, agent: BoxAgent, profile: Profile, *, api_url, python, token_file) -> str`. It returns the file text.
    - Frontmatter keys: `name`, `description` (`"Looks after box {title} ({box}) of workflow {slug}. The Operator hands it wakes about this box."`), `tools: mcp__harness_box__*`, `model: inherit`.
    - `mcpServers` holds one inline stdio server `harness_box`. Its command is `python`, its args are `["-P", "-m", "app.operator.mcp_server"]`, and its env is `HARNESS_API`, `HARNESS_SLUG`, `HARNESS_AGENT=box`, `HARNESS_TOKEN_FILE` and `PYTHONPATH`.
    - The body: a fixed preamble naming the box, the profile and its actions, and "Anything else, report back to the Operator, who proposes it to the owner". Then the owner's instructions.
  - `class BoxAgentFiles`:
    - `async sync(slug, wf: Workflow | None)`. It writes or replaces one file and one token per box agent: the file at `AGENTS_DIR/<slug>/<name>.md` (mode 0o644), the token at `<operator work>/agents/<name>.token` (via `files._write_private`). It deletes files and revokes tokens of boxes no longer having an agent. `wf=None` removes all.
    - `remove(slug)` and `clear_all()`, the latter at boot.
    - It runs only while the slug's Operator is running with the Claude Code agent. Otherwise it is a no-op, except removal.

- [ ] **Step 1: Write the failing tests** (tmp `AGENTS_DIR` and tokens dir):
  - `test_render_has_inline_server_and_wildcard_tools_and_no_token`: the YAML parses, `tools == "mcp__harness_box__*"`, the token text is not in the file, and the env has `HARNESS_TOKEN_FILE`.
  - `test_sync_writes_and_removes`: two box agents give two files and two tokens. After an agent is cleared and synced again, one remains, and the old token resolves to None.
  - `test_sync_is_a_noop_for_a_codex_operator`.
  - `test_clear_all_at_boot`.
- [ ] **Step 2: Run them.** `scripts/test.sh tests/agents/test_definitions.py -q` fails.
- [ ] **Step 3: Implement,** and wire the calls.
- [ ] **Step 4: Run them again,** then the full `scripts/test.sh -q`. Both pass.
- [ ] **Step 5: Commit.** `feat(agents): each box agent becomes a Claude Code subagent file with its own scoped MCP server`

### Task 7: Box wakes

**Files:**
- Create: `backend/app/agents/wakes.py`
- Modify:
  - `backend/app/nodes/builtin/operator.py`: `BOX = "box"`, added to `INFO_PORTS`.
  - `backend/app/operator/wake.py`: the `box` text.
  - `backend/app/serving/manager.py`: an `on_line` hook for non-event lines and error records; `on_connection` from the proxy with the peer.
  - `backend/app/main.py`: wiring for `node_failed` and the hooks.
- Test: `backend/tests/agents/test_box_wakes.py`

**Interfaces:**
- Consumes: `box_agents`, `agent_name`, `WakeService.enqueue`.
- Produces:
  - `ERROR_RE = re.compile(r"\b(ERROR|CRITICAL|FATAL)\b|^Traceback \(most recent call last\):")`, `ERROR_GAP_S = 60` and `CONNECTION_GAP_S = 300`.
  - `class BoxWakes` with `node_failed(slug, run_id, node_id, error)`, `line(slug, run_id, node_id, text)`, `error_event(slug, run_id, node_id, record)` and `connection(slug, run_id, node_id, peer: str)`.
    - Each finds the nearest enclosing box with an agent; without one it does nothing.
    - It enqueues on port `BOX` with value `{box, agent, reason, run_id, node_id, count?, samples?}`.
    - It takes an injectable clock.
  - The wake text: `"Box {box} of workflow {slug}: {reason}. Hand it to the box's agent: Agent(subagent_type=\"{agent}\") with this wake; it reports back to you."`

- [ ] **Step 1: Write the failing tests**
  - `test_a_failure_inside_wakes_the_nearest_agent`: box `b1` with an agent and `b1.b2` without one. A failure of `b1.b2.x` wakes `b1` once.
  - `test_no_agent_no_wake`.
  - `test_error_burst_wakes_once_then_once_a_minute_with_a_count`: 500 error lines at t=0 give one wake. At t=61, one more line gives a wake with count 500.
  - `test_connections_first_then_every_five_minutes_with_samples`: 7 connections at t=0..10 give one wake. At t=301, a wake with count 6 and 5 samples.
  - `test_non_error_lines_do_not_wake`.
- [ ] **Step 2: Run them.** `scripts/test.sh tests/agents/test_box_wakes.py -q` fails.
- [ ] **Step 3: Implement,** and wire the hooks.
- [ ] **Step 4: Run them again,** then the full `scripts/test.sh -q`. Both pass.
- [ ] **Step 5: Commit.** `feat(agents): box wakes on failures inside, service errors and outside connections, rate-limited`

### Task 8: Proposals for box agents and profiles, and the Operator's tools

**Files:**
- Modify: `backend/app/library/proposals.py`, `backend/app/api/proposals.py`, `backend/app/operator/mcp_server.py`
- Test: `backend/tests/library/test_box_agent_proposals.py`

**Interfaces:**
- Consumes: `ProfileStore.widens`, `save_edit`, `BoxAgentFiles.sync`.
- Produces:
  - `BoxAgentProposal{node: str, profile: str | None, instructions: str = "", why: str}`, kind `box_agent`. `profile=None` removes the agent. The profile must exist and the node must be a box. Applying it sets `Node.agent` and saves one revision on.
  - `ProfileProposal{name, actions, why}`, kind `profile`. When `widens(old, new)` is False, submit applies it at once and records the proposal approved with `via="narrowing"`. The return is `{"id", "status": "approved"}`. Otherwise it is pending as usual.
  - MCP tools:
    - `list_profiles()` returns GET `/api/agent-profiles`.
    - `propose_box_agent(node, profile, instructions, why)`.
    - `propose_profile(name, actions, why)`.

- [ ] **Step 1: Write the failing tests**
  - `test_box_agent_proposal_applies_on_approve`.
  - `test_box_agent_proposal_on_a_plain_node_is_refused` (422).
  - `test_a_narrowing_profile_proposal_applies_at_once`.
  - `test_a_widening_profile_proposal_waits`.
  - `test_a_new_profile_waits`.
- [ ] **Step 2: Run them.** `scripts/test.sh tests/library/test_box_agent_proposals.py -q` fails.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them again,** then `scripts/test.sh tests/library tests/operator -q`. Both pass.
- [ ] **Step 5: Commit.** `feat(agents): the Operator proposes box agents and profiles; a narrowing profile applies at once`

### Task 9: The owner's screens

**Files:**
- Create: `frontend/src/components/settings/AgentsTab.tsx`
- Modify:
  - `frontend/src/components/settings/SettingsWindow.tsx`: the tab `{ id: 'agents', label: 'Agents' }` after Services.
  - `frontend/src/components/Inspector.tsx`: an Agent section in `BoxSummary`.
  - `frontend/src/components/Proposals.tsx`: `BoxAgentFacts`, `ProfileFacts`, and the missing `service_stop` view.
  - `frontend/src/types.ts`: `WfNode.agent`, proposal kinds `service_stop | box_agent | profile`.
  - `frontend/src/api/client.ts`: `agentProfiles()`, `putAgentProfile()`, `deleteAgentProfile()`.
- Test: `frontend/src/test/AgentsTab.test.tsx`, `frontend/src/test/BoxAgent.test.tsx`, additions to `frontend/src/test/Proposals.test.tsx`

**Interfaces:**
- Consumes: the Task 1 API; `GET box` (`agent`, tagged `registry_name`); the proposal bodies (Task 8).
- Copy:
  - The Agents tab lists profiles, each with checkboxes `Rerun a step`, `Run the box's tests`, `Restart its service`, `Stop its service` and the line `Every profile can read its box's runs, logs, inside and service logs.` It has `New profile` and `Delete`. A delete refusal shows the server's message.
  - The box section `Agent` holds:
    - a `Profile` select (`No agent` plus the profiles) and an `Instructions` textarea;
    - when the Operator isn't Claude Code, the note `Box agents need a Claude Code Operator.`
  - Changes save with the workflow, like other node edits. The Registry line shows the tagged name.
  - Proposals: `what()` gives:
    - `box_agent`: `give box {node} the agent {profile}`, or `remove the agent of box {node}`;
    - `profile`: `profile {name}: {actions or "read only"}`;
    - `service_stop`: `stop service {node} in {minutes} min`.

- [ ] **Step 1: Write the failing tests**
  - The tab lists the profiles from a mocked `agentProfiles()`. Ticking `Stop its service` and pressing `Save` calls `putAgentProfile("ops", ["stop_service"])`.
  - The box section: choosing `watch` sets `node.agent.profile` in the workflow store. The Registry line reads `orders[docker][v2][watch]` from the GET box mock.
  - The Proposals tests cover each `what()` line above.
- [ ] **Step 2: Run them.** `scripts/test-web.sh src/test/AgentsTab.test.tsx src/test/BoxAgent.test.tsx src/test/Proposals.test.tsx` fails.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them again,** then the full `scripts/test-web.sh`, `npx tsc -b` and `npm run build` in `frontend/`. All pass.
- [ ] **Step 5: Commit.** `feat(web): Settings → Agents profiles, a box's Agent section, and the new proposal views`

### Task 10: Docs

**Files:**
- Modify:
  - `.claude/skills/operator/SKILL.md`: a "Box agents" section.
    - A `box` wake is handed to `Agent(subagent_type=<agent>)`.
    - Use only agents named `box-<your slug>-…`.
    - Propose with `propose_box_agent` and `propose_profile`, and read profiles with `list_profiles`.
    - The agent reports back, and the Operator proposes anything beyond the profile.
  - `docs/guide/node-library.md`: a "Box agents" section, in the owner's words.
  - The spec: "Left to the builder" answered with links to this plan's rulings.
  - `docs/superpowers/followups.md`: the deferred items, including the workflow isolation note.
- Test: `scripts/test.sh tests/operator -q` (the skill's tool names checked against the MCP tool table, if such a test exists; otherwise add `test_skill_names_only_existing_tools` for the three new tool names).

- [ ] **Step 1: Write the docs, and the test if missing.**
- [ ] **Step 2: Run** `scripts/test.sh tests/operator -q`. It passes.
- [ ] **Step 3: Commit.** `docs: box agents in the Operator skill, the guide and the spec`
