# Node Library Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The operator builds the nodes its goal needs, as library nodes the owner approves; every piece of operator-written code and every write to the outside waits for the owner; LLM nodes call wired nodes as tools.

**Architecture:** A code gate (approved-code hashes, checked where a node runs) and a write gate (a per-run approval wait, in the scheduler's generic node path) sit under everything. On top: a file-backed library of versioned node specs registered as `lib:<name>@<v>` types, run through the Python node's subprocess in a per-pin-set venv, with secrets from a write-only store; proposals (SQLite) decided by owner-only endpoints and paged through the existing escalation machinery; provider tool calls and tool edges for LLM nodes. The canvas gets approval dialogs, a library view, secret fields and a Last run tab.

**Tech Stack:** FastAPI + asyncio + aiosqlite (backend), pydantic v2, Jinja2 `SandboxedEnvironment`, `python -m venv` + pip for node envs; React + React Flow + zustand (frontend); vitest, pytest.

**Spec:** `docs/superpowers/specs/2026-10-27-harness-canvas-node-library-design.md`

## Global Constraints

- Tests only via `scripts/test.sh` (backend) and `scripts/test-web.sh` (frontend); never bare pytest/vitest.
- Frontend lint/build: `cd frontend && source ~/.nvm/nvm.sh && npx tsc -b && npx oxlint src && npm run build`, 0 warnings.
- Ports 7440 (backend), 7441 (Vite). Commit after each task with the message the task gives, ending with the session's Co-Authored-By line.
- Owner-only (`require_owner`): approve, reject, decide a write, set/delete a secret, create a library version directly, delete a version. The remote (phone) token is `kind="owner"`, so it may; the operator token never may.
- Only the owner's buttons (bot callback, canvas) decide a proposal or a write. `answer` and `relay` never resolve a write approval or a proposal.
- No API response, event, workflow file, Export, log line or operator tool result carries a secret value.
- Library code and the Python node run through `run_python` (one execution path); library code never runs in the backend's interpreter.
- In `monitor` mode the new write tools (`propose_code`, `propose_node`) are absent and the API refuses them (existing `require_write` path).
- UI claims are verified by the owner through eyeball tasks filed after the commit.

## Review Focus

1. **A side door around the code gate:** operator code that runs unapproved through a route no task names (a tool call, run-from-here, a live `apply`, an imported file). Expected: every run path calls the same gate; Task 1 and Task 9 test run-from-here and tool calls.
2. **A write that runs unasked:** a write node reached by a tool call, by run-from-here, or after a backend restart while its approval was pending. Expected: it waits (or, after a restart, the run is interrupted like any live run). Tasks 3 and 9 test both reach paths.
3. **A secret leaking through a node's own output or log:** a node printing its token. Expected: masked before storing (Task 4 tests log and output masking).
4. **Purging a version a workflow still uses**, including a workflow that is open in the canvas but not saved. Expected: refused with 409 while any saved workflow uses it (Task 5 tests).
5. **The owner's own edits paging them:** the owner editing a Python node, saving, and running. Expected: no approval, no page (Task 1 tests owner PUT approves; Task 3 tests `effect: read` default).

---

### Task 1: Code gate (approved code, Jinja sandbox)

**Files:**
- Create: `backend/app/engine/codegate.py`
- Modify: `backend/app/nodes/base.py` (add `code_texts`), `backend/app/nodes/builtin/{python_code,condition,loop,guard}.py`, `backend/app/store/runs.py` (table `approved_code`), `backend/app/templating.py`, `backend/app/engine/scheduler.py`, `backend/app/engine/runner.py`, `backend/app/api/workflows.py`, `backend/app/main.py`
- Test: `backend/tests/engine/test_codegate.py`, `backend/tests/api/test_code_gate_api.py`

**Interfaces:**
- Produces:
  - `NodeType.code_texts(self, config: BaseModel) -> list[str]` (default `[]`; Python node: `[config.code]`; Condition: `[config.expression]`; Loop: `[config.until]`; Guard: `[r.expression for r in config.rules]`).
  - `codegate.code_hash(text: str) -> str` (sha256 hex of the UTF-8 text).
  - `class CodeGate`: `async load(run_store)`, `is_approved(text: str) -> bool` (sync, in-memory), `async approve(texts: Iterable[str], via: str)`, `unapproved(wf: Workflow, registry) -> dict[str, list[str]]` (node id -> its unapproved texts).
  - `RunStore.code_approved_all() -> set[str]`, `RunStore.code_approve(hashes: list[str], via: str)`.
  - `Scheduler(..., gate: Callable[[str, int, NodeType, Any, dict], Awaitable[bool]] | None = None)`: awaited in `_fire` after `node_started` and before `run`; raising `NodeError` fails the node; returning `False` means "finished with no outputs, propagate nothing" (Task 3 uses it).
  - `app.state.code_gate`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/engine/test_codegate.py
async def test_unapproved_python_code_fails_the_node_and_approved_runs(run_store, registry): ...
    # run a workflow with a python_code node whose code is not approved:
    # node_failed error == "code waits for the owner's approval"
    # approve the text, run again: completed
def test_code_texts_cover_python_condition_loop_and_guard(registry): ...
def test_templates_cannot_reach_python_internals():
    with pytest.raises(NodeError):
        render("{{ ''.__class__.__mro__[1].__subclasses__() }}", {})

# tests/api/test_code_gate_api.py
def test_owner_put_approves_the_code_it_saves(client): ...      # python node saved by owner -> run completes
def test_operator_put_saves_but_does_not_approve(client, operator): ...
    # PUT 200; GET workflow issues contain {"level": "warning", "node_id": "py",
    #   "message": "code waits for the owner's approval: propose it"}; run -> node_failed
def test_code_on_disk_at_first_start_is_approved(settings): ...  # a workflow file written before create_app runs
def test_run_from_here_and_apply_check_the_gate(client, operator): ...
def test_import_by_the_owner_approves_the_file_code(client): ...
```

- [ ] **Step 2: Run them to see them fail** — `scripts/test.sh tests/engine/test_codegate.py tests/api/test_code_gate_api.py`, expected FAIL (no module `app.engine.codegate`).

- [ ] **Step 3: Implement**
  - `approved_code (hash TEXT PRIMARY KEY, approved_at REAL NOT NULL, via TEXT NOT NULL)` in `_SCHEMA`.
  - Lifespan: `CodeGate.load`; if `tg_state_get("code_gate_seeded")` is unset, approve every code text of every workflow `workflow_store.list()` returns (via `"seed"`), then set the flag.
  - `RunManager` passes a gate to `Scheduler` that raises `NodeError("code waits for the owner's approval")` when any `code_texts` of the node's parsed config is unapproved.
  - `PUT /workflows/{slug}`, `POST /workflows`, `POST /workflows/import`: when the principal is the owner, `approve` the saved workflow's code texts (via `"owner"`). `GET`/`PUT` responses append one warning issue per node from `unapproved(...)`.
  - `templating._env = jinja2.sandbox.SandboxedEnvironment(...)` (same options); a `SecurityError` becomes `NodeError`.

- [ ] **Step 4: Run the full backend suite** — `scripts/test.sh`, expected all pass (existing tests run owner PUTs, so their code is approved; fix any test that saves code with the operator token by approving in the test).

- [ ] **Step 5: Commit** — `feat(engine): code gate, operator-written code runs only once approved`

---

### Task 2: Effects and the escalation kinds

**Files:**
- Modify: `backend/app/nodes/base.py`, `backend/app/nodes/builtin/python_code.py`, `backend/app/nodes/registry.py`, `backend/app/store/runs.py` (escalations columns), `backend/app/operator/escalation.py`
- Test: `backend/tests/nodes/test_effects.py`, `backend/tests/operator/test_escalation.py`

**Interfaces:**
- Produces:
  - `NodeType.effect(self, config: BaseModel) -> Literal["read", "write"]` (default `"read"`); `PythonCodeConfig.effect: Literal["read", "write"] = "read"`, returned by `PythonCode.effect`.
  - `Registry.export()` is unchanged here: the Python node's `effect` shows as an ordinary config field; library effects reach the canvas through Task 5's `library` field.
  - escalations columns `kind TEXT NOT NULL DEFAULT 'page'`, `ref INTEGER` (migrated in `_migrate`).
  - `EscalationService.open(slug, text, run_id=None, *, kind="page", ref=None) -> int`; buttons by kind: `page` -> `[("Acknowledge", f"ack:{id}")]`; `proposal` -> `[("Approve", f"prop:a:{ref}"), ("Reject", f"prop:r:{ref}")]`; `write` -> `[("Approve", f"wr:a:{ref}"), ("Reject", f"wr:r:{ref}")]`.
  - `EscalationService.on_decision: Callable[[str, int, bool], Awaitable[None]] | None` — called from `on_callback` for `prop:`/`wr:` data as `(kind, ref, approved)`; set by Tasks 3 and 6.
  - `EscalationService.close_ref(kind: str, ref: int, via: str)` — acknowledges the open escalation of that kind/ref (stops paging).

- [ ] **Step 1: Failing tests** — `test_python_node_effect_defaults_to_read_and_is_a_setting`; `test_a_proposal_page_has_approve_and_reject_buttons`; `test_an_approve_button_calls_on_decision_and_stops_paging` (fake telegram callback `prop:a:7` -> `on_decision("proposal", 7, True)` and `close_ref` acks); `test_old_escalation_rows_migrate_to_kind_page`.
- [ ] **Step 2: Run** — `scripts/test.sh tests/nodes/test_effects.py tests/operator/test_escalation.py`, FAIL.
- [ ] **Step 3: Implement** as in Interfaces; `escalation_text` unchanged for `page`; for the other kinds the text is the caller's (it already says what to decide) plus the reminder line.
- [ ] **Step 4: Run** — `scripts/test.sh`, PASS.
- [ ] **Step 5: Commit** — `feat: node effects and approve/reject pages`

---

### Task 3: Write gate (every run of a write node waits)

**Files:**
- Modify: `backend/app/engine/scheduler.py`, `backend/app/engine/runner.py`, `backend/app/engine/events.py`, `backend/app/store/runs.py` (table `write_approvals`), `backend/app/api/runs.py`, `backend/app/main.py`
- Test: `backend/tests/engine/test_write_gate.py`, `backend/tests/api/test_write_approvals_api.py`

**Interfaces:**
- Consumes: Task 1 `gate`, Task 2 `effect`, `EscalationService.open(kind="write")`, `on_decision`, `close_ref`.
- Produces:
  - table `write_approvals (id INTEGER PK, run_id TEXT, workflow_slug TEXT, node_id TEXT, iteration INTEGER, inputs TEXT, status TEXT  -- pending|approved|rejected, reason TEXT, created REAL, decided_at REAL, via TEXT)`.
  - events `write_approval_requested {approval_id, inputs}` and `write_approval_decided {approval_id, approved, reason, via}` (add to `EventType`).
  - `Scheduler.wait_approval(node_id: str, approval_id: int) -> tuple[bool, str | None]`; `Scheduler.decide(approval_id: int, approved: bool, reason: str | None) -> None` (KeyError if not pending). A pending approval makes `status` `"waiting"`; `stop()` cancels it.
  - `RunManager.decide_write(run_id: str, approval_id: int, approved: bool, reason: str | None, via: str)` (raises `RunNotLive`, `KeyError`).
  - `RunManager.write_gate(live, node_id, iteration, inputs) -> tuple[bool, str | None]` — records the row, emits `write_approval_requested`, opens a `write` escalation (text: `"<workflow>: <node title> wants to run. Inputs: <inputs, cut to 600 chars>"`), waits, emits `write_approval_decided`, closes the escalation. Used by the scheduler gate (step) and by Task 9 (tool call).
  - Step semantics: rejected -> the gate calls `stop(f"write rejected: {reason or 'by the owner'}")` and returns `False` (node_finished, no outputs).
  - `POST /api/runs/{run_id}/approvals/{approval_id}` body `{"approve": bool, "reason": str | None}`, `require_owner`, 202; 404 not live, 409 not pending. `GET /api/runs/{run_id}` events already carry the requests.

- [ ] **Step 1: Failing tests**

```python
async def test_a_write_step_waits_and_runs_on_approve(...)     # status waiting; decide True -> completed, outputs kept
async def test_a_rejected_write_step_stops_the_run_with_the_reason(...)  # run_finished reason "write rejected: no"
async def test_a_read_node_never_waits(...)
async def test_stop_cancels_a_pending_write_approval(...)
def test_only_the_owner_decides_a_write(client, operator)       # operator token 403; operator `answer` to the node 409
def test_the_bot_approve_button_decides_the_write(client, fake_telegram)  # callback "wr:a:<id>"
def test_run_from_here_on_a_write_node_waits(client)
```

- [ ] **Step 2: Run** — `scripts/test.sh tests/engine/test_write_gate.py tests/api/test_write_approvals_api.py`, FAIL.
- [ ] **Step 3: Implement**; `main.py` sets `escalations.on_decision` to dispatch `write` to `run_manager.decide_write(..., via="telegram")` (the row gives the run id) and `proposal` to Task 6's handler (stub that logs until then).
- [ ] **Step 4: Run** — `scripts/test.sh`, PASS.
- [ ] **Step 5: Commit** — `feat(engine): every run of a write node waits for the owner`

---

### Task 4: Secrets

**Files:**
- Create: `backend/app/store/secrets.py`, `backend/app/api/secrets.py`
- Modify: `backend/app/nodes/subprocess_runner.py`, `backend/app/main.py`, `backend/app/config.py`
- Test: `backend/tests/store/test_secrets.py`, `backend/tests/api/test_secrets_api.py`, `backend/tests/nodes/test_subprocess_runner.py`

**Interfaces:**
- Produces:
  - `SECRET_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")`.
  - `class SecretStore(path: Path)`: `names() -> set[str]`, `set(name, value)`, `delete(name)`, `get_many(names: Iterable[str]) -> dict[str, str]` (missing names absent). File `settings.tokens_dir / "secrets.json"`, written atomically, mode 600, never under `data/`.
  - `mask(text: str, values: Iterable[str]) -> str` (each value of length >= 4 replaced by `***`).
  - `run_python(..., python: str = sys.executable, extra: dict | None = None, secrets: dict[str, str] | None = None)`: `extra` keys and `secrets` enter the snippet's namespace (`config`, `secrets`); every LOG line and the RESULT values (recursively, strings) are masked with the secrets' values before they leave the runner.
  - `GET /api/secrets` (owner) -> `{"secrets": [{"name", "set"}], "exposed": settings.operator_os_user is None}`; `PUT /api/secrets/{name}` body `{"value": str}` (owner, 204, 422 on a bad name); `DELETE /api/secrets/{name}` (owner, 204). No route returns a value.
  - `app.state.secrets`.

- [ ] **Step 1: Failing tests** — `test_secret_file_is_mode_600_and_outside_data`; `test_no_route_returns_a_value` (set, then GET has only name/set); `test_operator_cannot_list_or_set_secrets` (403); `test_a_printed_secret_is_masked_in_logs_and_outputs` (snippet prints and returns `secrets["T"]`, log and result show `***`); `test_bad_secret_name_is_422`.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — `scripts/test.sh`, PASS.
- [ ] **Step 5: Commit** — `feat: write-only secret store, masked in node logs and outputs`

---

### Task 5: The library (store, types, environments, owner create and purge)

**Files:**
- Create: `backend/app/library/__init__.py`, `backend/app/library/spec.py`, `backend/app/library/store.py`, `backend/app/library/node.py`, `backend/app/library/envs.py`, `backend/app/api/library.py`
- Modify: `backend/app/nodes/registry.py`, `backend/app/nodes/base.py`, `backend/app/engine/runner.py` (last-ran), `backend/app/store/runs.py` (table `library_runs`), `backend/app/main.py`, `backend/app/config.py`
- Test: `backend/tests/library/test_spec.py`, `test_store.py`, `test_envs.py`, `test_node.py`, `backend/tests/api/test_library_api.py`

**Interfaces:**
- Produces:
  - `spec.LibraryInput(name: str, type: PortType = "any", description: str)`, `spec.LibraryOutput(name: str, type: PortType = "any")`.
  - `spec.LibrarySpec(name: str  # slug, title: str, description: str, inputs: list[LibraryInput], outputs: list[LibraryOutput], config_schema: dict = {"type": "object", "properties": {}}, secrets: list[str] = [], packages: list[str] = [], effect: Literal["read","write"], code: str)`; validators: `name == slugify(name)`, secret names match `SECRET_NAME`, each package matches `PIN = r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?==[A-Za-z0-9.+!_-]+$"`, input/output names are identifiers and unique.
  - `spec.LibraryVersion(spec: LibrarySpec, version: int, proposal: dict | None, proposed_by: str, proposed_at: float, approved_by: str, approved_at: float)`; `type_key` property -> `f"lib:{name}@{version}"`.
  - `store.LibraryStore(directory: Path)`: `versions() -> list[LibraryVersion]`, `get(name, version)`, `latest(name) -> LibraryVersion | None`, `add(spec, *, proposal, proposed_by, proposed_at, approved_by) -> LibraryVersion` (next version number; files `<dir>/<name>/v<N>.json`, immutable), `delete(name, version)`. Directory: `settings.data_dir / "library"`.
  - `envs.pins_key(packages: list[str]) -> str` (sha256 of the sorted pins, first 16 hex; `"base"` for none). `class LibraryEnvs(root: Path, *, base_python: str = sys.executable, run: Callable[[list[str]], Awaitable[tuple[int, str]]] | None = None)`: `python_for(packages) -> str` (path of that env's interpreter, `base_python` for no packages), `async ensure(packages) -> str` (creates `root/<key>` with `python -m venv`, then `pip install --no-input <pins>`; raises `EnvError(output)` on failure; idempotent), `purge(keep_keys: set[str])`. Root: `settings.data_dir / "library-envs"`. `run` is injectable so tests never touch the network.
  - `node.LibraryNodeType(version: LibraryVersion, envs: LibraryEnvs, secrets: SecretStore)`: `name = type_key`, `family = "library"`, `title`, `description`, ports from the spec, `Config` = a pydantic model with `extra="allow"`, `effect(config) -> spec.effect`, `code_texts(config) -> []` (approved with the version), `run` -> `run_python(spec.code, inputs, outputs, 300, python=envs.python_for(spec.packages), extra={"config": config.model_dump()}, secrets=secrets.get_many(spec.secrets))`; a missing secret raises `NodeError("secret GITHUB_TOKEN is not set")`.
  - `NodeType.config_schema(self) -> dict` (default `Config.model_json_schema()`; library: the spec's) used by `Registry.export`; export rows gain `"library": {"name", "version", "effect", "secrets", "packages"} | None`.
  - `Registry.register_library(t: LibraryNodeType)`, `Registry.unregister(name: str)`.
  - `GET /api/library` (owner and operator) -> list of `{name, version, type, title, description, effect, secrets: [{name, set}], packages, used_by: [slug], last_ran: float | None, proposal, proposed_by, approved_at}`.
  - `POST /api/library` (owner) body `LibrarySpec` -> 201 the new `LibraryVersion` (the owner's own save: no proposal; builds the env first, 422 with the installer output on failure).
  - `DELETE /api/library/{name}/{version}` (owner) -> 204; 409 `{"used_by": [...]}` when a saved workflow (user dir or example) has a node of that type. Purges envs no remaining version uses.
  - table `library_runs (type TEXT PRIMARY KEY, last_ran REAL NOT NULL)`, written on `node_finished` of a `lib:` type.

- [ ] **Step 1: Failing tests**

```python
def test_spec_refuses_unpinned_packages_and_bad_names(): ...
def test_add_makes_the_next_version_and_keeps_the_old(tmp_path): ...
async def test_ensure_builds_one_env_per_pin_set_and_reuses_it(tmp_path):  # fake `run` records calls
async def test_a_failed_install_raises_env_error_with_the_output(tmp_path): ...
async def test_library_node_runs_in_its_env_with_config_and_secrets(...): ...
def test_owner_post_registers_the_type_and_it_runs_in_a_workflow(client): ...
def test_operator_cannot_post_or_delete(client, operator): ...
def test_delete_refuses_a_version_a_workflow_uses(client): ...
def test_library_types_are_registered_at_start(settings): ...
```

- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement**; lifespan registers every stored version after the builtins.
- [ ] **Step 4: Run** — `scripts/test.sh`, PASS.
- [ ] **Step 5: Commit** — `feat: versioned node library with its own environments`

---

### Task 6: Proposals (operator proposes, owner decides)

**Files:**
- Create: `backend/app/library/proposals.py`, `backend/app/api/proposals.py`
- Modify: `backend/app/store/runs.py` (table `proposals`), `backend/app/nodes/builtin/operator.py` (INFO port `proposal`), `backend/app/operator/wake.py`, `backend/app/main.py`
- Test: `backend/tests/library/test_proposals.py`, `backend/tests/api/test_proposals_api.py`

**Interfaces:**
- Consumes: Task 1 `CodeGate.approve`, Task 2 escalations, Task 5 `LibraryStore.add`, `LibraryEnvs.ensure`, `Registry.register_library`.
- Produces:
  - `Case(why: str = Field(min_length=200), reach: str = Field(min_length=1), effect: Literal["read","write"])`.
  - `CodeProposal(case: Case, node_id: str)` — the backend reads that node's `code_texts` from the saved workflow when the proposal is made and stores them; it also stores `effect`, which is written into the node's config on approve when the node is a Python node.
  - `NodeProposal(case: Case, spec: LibrarySpec, replaces: int | None = None)` — `replaces` must be an existing version of `spec.name`; without it, `spec.name` must be new; `case.effect == spec.effect`.
  - table `proposals (id INTEGER PK, workflow_slug TEXT, kind TEXT  -- code|node, body TEXT, code TEXT, status TEXT  -- pending|approved|rejected|failed, reason TEXT, error TEXT, created REAL, decided_at REAL, via TEXT, result TEXT)`.
  - `class ProposalService(run_store, code_gate, library_store, envs, registry, escalations, wake, workflow_store)`: `async submit(slug, kind, body) -> dict`, `async decide(id, approved: bool, reason: str | None, via: str) -> dict` (approve: code -> `code_gate.approve`; node -> `envs.ensure` (EnvError -> status `failed`, error kept, the page stays open), `library_store.add(proposed_by=f"operator:{slug}")`, `register_library`; both close the page and wake the operator on port `proposal` with `{"id", "status", "reason", "type"?}`), `async get(id)`, `async list(slug=None, status=None)`.
  - The page text: `"[<slug>] wants to <add node <title> | change <title> to v<N> | run new code in <node title>>. Reach: <reach>. <read|write>. Secrets: <names|none>. Packages: <pins|none>. Why: <first 300 chars of why>"`.
  - `POST /api/workflows/{slug}/proposals` (`require_write`: owner or the operator of that slug, not in monitor) body `{"kind": "code", ...CodeProposal}` or `{"kind": "node", ...NodeProposal}` -> 201 `{"id", "status": "pending"}`; 422 on a missing or short case.
  - `GET /api/proposals?status=` (owner: all; operator: own slug), `GET /api/proposals/{id}`, `POST /api/proposals/{id}/approve`, `POST /api/proposals/{id}/reject` body `{"reason": str | None}` (both `require_owner`; 409 unless pending or failed).
  - Wake content for port `proposal`: `"Proposal <id> <approved|rejected|failed>: <reason or error>."`, informational like `run_end`.

- [ ] **Step 1: Failing tests** — `test_a_short_why_is_refused`; `test_a_code_proposal_approves_exactly_that_code` (approve -> node runs; edit the code -> unapproved again); `test_a_node_proposal_adds_the_next_version_and_wakes_the_operator`; `test_a_failed_install_marks_the_proposal_failed_and_keeps_it_decidable`; `test_reject_wakes_with_the_reason`; `test_operator_cannot_approve` (403 on approve/reject); `test_monitor_mode_refuses_proposals` (403 `monitor_mode`); `test_the_bot_buttons_decide_a_proposal` (`prop:a:<id>`).
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement**; `main.py` routes `on_decision("proposal", ...)` to `ProposalService.decide(..., via="telegram")`.
- [ ] **Step 4: Run** — `scripts/test.sh`, PASS.
- [ ] **Step 5: Commit** — `feat: operator proposals, decided by the owner from the bot or the canvas`

---

### Task 7: The operator's tools and skill

**Files:**
- Modify: `backend/app/operator/mcp_server.py`, `.claude/skills/operator/SKILL.md`
- Test: `backend/tests/operator/test_mcp_server.py`

**Interfaces:**
- Consumes: Task 5 `GET /api/library`, Task 6 proposal routes.
- Produces (in `TOOLS`):
  - `propose_code(node_id, why, reach, effect)` write -> `POST .../proposals {"kind": "code", ...}`.
  - `propose_node(name, title, description, inputs, outputs, code, effect, why, reach, config_schema?, secrets?, packages?, replaces?)` write -> `{"kind": "node", "spec": {...}, "case": {...}, "replaces"}`.
  - `get_library()` read, `get_proposal(id)` read.
  - `INSTRUCTIONS` gains one sentence: code you write runs only after the owner approves it; propose it and wait for the `proposal` wake.
- Skill section "Building what the goal needs": prefer an existing library node, then a new version, then a new node; the case (goal, what is missing, how the graph changes, what was tried); reach and read/write stated plainly; secrets by name only (never ask the owner for a value in chat); packages pinned; waiting is normal; a rejected proposal's reason is an instruction.

- [ ] **Step 1: Failing tests** — `test_propose_tools_are_absent_in_monitor`; `test_propose_node_posts_the_spec_and_case` (fake API records the body); `test_get_library_and_get_proposal_are_reads`.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement**; write the skill section.
- [ ] **Step 4: Run** — `scripts/test.sh`, PASS.
- [ ] **Step 5: Commit** — `feat(operator): propose_code, propose_node, get_library, get_proposal`

---

### Task 8: Tool calls in the provider layer

**Files:**
- Modify: `backend/app/providers/base.py`, `anthropic_provider.py`, `openai_compat.py`, `fake.py`
- Test: `backend/tests/providers/test_tool_calls.py`

**Interfaces:**
- Produces:
  - `ToolSpec(name: str, description: str, input_schema: dict)`; `ToolCall(id: str, name: str, arguments: dict)`.
  - `Message.role` gains `"tool"`; `Message.tool_calls: list[ToolCall] = []` (assistant); `Message.tool_call_id: str | None = None` (tool).
  - `ProviderRequest.tools: list[ToolSpec] | None = None`.
  - `Done.tool_calls: list[ToolCall] = []` (non-empty means the model wants them run; `stop_reason` `"tool_use"` / `"tool_calls"` as the API says).
  - Anthropic: `tools=[{"name","description","input_schema"}]`; assistant `tool_use` blocks and user `tool_result` blocks rebuilt from `Message`s; final message `tool_use` blocks -> `Done.tool_calls`.
  - OpenAI-compatible: `tools=[{"type": "function", "function": {...}}]`; streamed `delta.tool_calls` accumulated by index (arguments JSON concatenated, parsed at the end; unparsable -> `ProviderError`); `role: "tool"` messages with `tool_call_id`.
  - `FakeProvider(script: list[Done] | None = None)`: when given, each `stream` call yields the next scripted `Done` (text streamed as today).

- [ ] **Step 1: Failing tests** — request mapping for both providers (respx for OpenAI-compatible; a stub client for Anthropic, as the existing provider tests do), streamed tool-call accumulation across chunks, a malformed arguments chunk raising `ProviderError`, the fake script.
- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — `scripts/test.sh`, PASS.
- [ ] **Step 5: Commit** — `feat(providers): tool definitions and tool calls`

---

### Task 9: Tool edges and the LLM tool loop

**Files:**
- Modify: `backend/app/engine/graph.py` (validation), `backend/app/engine/scheduler.py`, `backend/app/engine/runner.py`, `backend/app/engine/events.py`, `backend/app/nodes/base.py`, `backend/app/nodes/builtin/llm_call.py`
- Test: `backend/tests/engine/test_tool_edges.py`, `backend/tests/nodes/test_llm_tools.py`

**Interfaces:**
- Consumes: Task 1 gate, Task 3 `write_gate`, Task 8 provider types.
- Produces:
  - A tool edge: `Edge(kind="tool", source=<tool node>, source_port="tool", target=<llm node>, target_port="tools")`. Validation errors: target type lacks `accepts_tools = True` (class attribute on `NodeType`, `True` only on `llm_call`); source is goal or operator; a back edge of kind tool.
  - The scheduler ignores tool edges for readiness, dirtiness and propagation (a tool node with only tool edges never runs on its own).
  - `RunContext.tools() -> list[ToolSpec]`: one per tool edge into this node: name = slug of the source title (else its id), deduplicated with `-2`...; description = the node type's description (library: the spec's) plus its input descriptions; `input_schema` = an object of its input ports not wired by data edges (library inputs carry their descriptions).
  - `RunContext.call_tool(name: str, arguments: dict) -> dict` -> outputs, or raises `ToolRefused(reason)`; inputs = held values of wired ports (the scheduler's `_values`) plus `arguments`; runs the tool node out of band through the same code gate and `write_gate` (rejection -> `ToolRefused`), without emitting on its output edges or advancing its iteration; emits `tool_called {tool, node_id, arguments}` and `tool_result {tool, node_id, outputs | error}` on the calling node.
  - `LlmCallConfig.max_tool_rounds: int = 8`. The loop: call; while `done.tool_calls` and rounds remain, run each call (`ToolRefused` and `NodeError` become the tool result text `"refused: <reason>"` / `"error: <message>"`), append the assistant and tool messages, call again; past the limit, fail with `NodeError("tool rounds exhausted (8)")`.

- [ ] **Step 1: Failing tests**

```python
async def test_a_tool_only_node_never_runs_on_its_own(...)
async def test_llm_calls_a_wired_tool_and_gets_its_outputs(...)      # fake script: tool call then final text
async def test_only_wired_tools_are_offered(...)
async def test_a_write_tool_call_waits_and_a_rejection_goes_back_to_the_llm(...)
async def test_an_unapproved_tool_is_refused_to_the_llm(...)
async def test_wired_inputs_are_fixed_and_not_parameters(...)
def test_tool_edge_into_a_node_that_takes_no_tools_is_an_error(...)
```

- [ ] **Step 2: Run** — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — `scripts/test.sh`, PASS.
- [ ] **Step 5: Commit** — `feat(engine): tool edges and the LLM tool loop`

---

### Task 10: Last run of a node (backend)

**Files:**
- Modify: `backend/app/store/runs.py`, `backend/app/api/runs.py`, `backend/app/operator/mcp_server.py` (`node_history` description only, if it changes)
- Test: `backend/tests/api/test_last_run.py`

**Interfaces:**
- Produces: `RunStore.node_last_run(slug, node_id) -> dict | None`: `{run_id, iteration, status, started_at, finished_at, inputs, outputs, error, logs: [{ts, level, message}], tool_calls: [{ts, tool, arguments, outputs | error}]}` from the latest `node_io` row plus that run's `log`, `tool_called`, `tool_result` events of the node and iteration. `GET /api/workflows/{slug}/nodes/{node_id}/last-run` (`require_same_slug`) -> that, or `null`.

- [ ] **Step 1: Failing test** — a run with a Python node that prints twice: the last-run has both log lines with timestamps, its outputs, and times; a node that never ran -> `null`.
- [ ] **Step 2: Run** — FAIL. **Step 3: Implement.** **Step 4:** `scripts/test.sh`, PASS.
- [ ] **Step 5: Commit** — `feat: last run of a node with its log and tool calls`

---

### Task 11: Canvas — approvals (proposals and writes)

**Files:**
- Create: `frontend/src/components/Proposals.tsx`, `frontend/src/components/WriteApprovalDialog.tsx`, `frontend/src/store/approvals.ts`
- Modify: `frontend/src/api/client.ts`, `frontend/src/types.ts`, `frontend/src/components/TopBar.tsx`, `frontend/src/store/run.ts`, `frontend/src/theme.css`
- Test: `frontend/src/test/Proposals.test.tsx`, `frontend/src/test/WriteApprovalDialog.test.tsx`

**Interfaces:**
- Consumes: Task 6 and Task 3 routes; `write_approval_requested/decided` events.
- Produces:
  - client: `proposals(status?)`, `proposal(id)`, `approveProposal(id)`, `rejectProposal(id, reason)`, `decideWrite(runId, approvalId, approve, reason)`.
  - Top bar badge `Proposals N` (pending + failed, polled every 15 s like the picker); opens a panel listing them; a proposal view leads with workflow, what it wants, reach, read/write, secrets, packages, then the full case, then the code (read-only `CodeEditor`; for a new version, a side-by-side diff against the replaced version), then `Approve` and `Reject` with a reason field. A failed proposal shows the installer error and `Approve` again.
  - The run store keeps `pendingWrite: {approvalId, nodeId, inputs} | null` from the events; `WriteApprovalDialog` shows the node title, the exact inputs (`OutputView`), `Approve`, `Reject` with a reason; it also opens from the node card.

- [ ] **Step 1: Failing tests** — the badge counts pending proposals; approve calls the API and refreshes; reject sends the reason; the dialog appears on `write_approval_requested` and closes on `write_approval_decided`.
- [ ] **Step 2: Run** — `scripts/test-web.sh`, FAIL. **Step 3: Implement.** **Step 4:** `scripts/test-web.sh` and the lint/build line, PASS.
- [ ] **Step 5: Commit** — `feat(ui): approve or reject proposals and writes`

---

### Task 12: Canvas — library, secrets, notices, Save to library

**Files:**
- Create: `frontend/src/components/LibraryView.tsx`, `frontend/src/components/SecretFields.tsx`, `frontend/src/components/SaveToLibrary.tsx`
- Modify: `frontend/src/components/Library.tsx` (palette), `frontend/src/components/Inspector.tsx`, `frontend/src/components/nodes/*` (card notices), `frontend/src/api/client.ts`, `frontend/src/types.ts`, `frontend/src/theme.css`
- Test: `frontend/src/test/LibraryView.test.tsx`, `SecretFields.test.tsx`, `SaveToLibrary.test.tsx`, additions to the palette and card tests

**Interfaces:**
- Consumes: Task 4, Task 5 routes; registry rows' `library` field; workflow issues from Task 1.
- Produces:
  - Palette family `library`: latest version of each node; older versions under a disclosure.
  - Card notices: `code waits for approval` (from the Task 1 issue for that node), `v<N> (latest v<M>)` with `Use v<M>` (changes the node's type, keeps config and wires whose ports still exist; ports that vanished drop their edges with the existing prune warning), `secret <NAME> not set`.
  - Inspector: for a node whose type declares secrets, `SecretFields` (one write-only field per name: `set` + `Replace`, or an input + `Save`; `used by N nodes` from the library list; when `exposed` is true the note "The operator runs as you, so it could read this from disk").
  - `SaveToLibrary` on a Python node: name, title, description, input descriptions, effect, secrets, packages, prefilled from the node; `POST /api/library`; on success the node's type becomes the new `lib:` type.
  - `LibraryView` (from the palette): every version with effect, secrets, packages, used by, last ran, proposal case; `Delete` on unused versions (409 shows who uses it).

- [ ] **Step 1: Failing tests** — palette shows only the latest with older ones on disclosure; secret field never renders a value and calls PUT; `Use vM` changes the type; Save to library posts the spec; Delete is disabled when used.
- [ ] **Step 2: Run** — FAIL. **Step 3: Implement.** **Step 4:** `scripts/test-web.sh` and lint/build, PASS.
- [ ] **Step 5: Commit** — `feat(ui): library view, secret fields, Save to library`

---

### Task 13: Canvas — tool handles and the Last run tab

**Files:**
- Modify: `frontend/src/components/nodes/*` (handle), `frontend/src/components/Canvas.tsx`, `frontend/src/components/edges/*`, `frontend/src/store/workflow.ts`, `frontend/src/components/Inspector.tsx`, `frontend/src/components/runpanel/*` (tool rows)
- Test: `frontend/src/test/ToolEdges.test.tsx`, `frontend/src/test/LastRun.test.tsx`

**Interfaces:**
- Consumes: Task 9 edge shape and events; Task 10 route.
- Produces:
  - Every card except goal and operator has an `as tool` source handle (id `tool`); `llm_call` cards have a `tools` target handle. Connecting them creates `kind: "tool"` edges, drawn dashed. A data handle never connects to a tool handle.
  - The timeline nests `tool_called`/`tool_result` rows under the LLM node's step.
  - Inspector tab `Last output` becomes `Last run`: started/ended (local time), status, inputs, outputs (`OutputView`), log lines with timestamps, tool calls with arguments and results; "No runs yet" otherwise.

- [ ] **Step 1: Failing tests** — connecting `tool` to `tools` makes a tool edge; tool to a data port is refused; Last run renders the log lines with times.
- [ ] **Step 2: Run** — FAIL. **Step 3: Implement.** **Step 4:** `scripts/test-web.sh` and lint/build, PASS.
- [ ] **Step 5: Commit** — `feat(ui): tool edges and the Last run tab`

---

### Task 14: Docs and acceptance

**Files:**
- Modify: `README.md` (sections: Node library, Approvals, Secrets, Tools for LLM nodes; Security updated: approved code still runs as you until the sandbox), `docs/superpowers/followups.md` (prompt-injection detection node; trust switch per workflow; sandbox next), `CLAUDE.md` (Current work)
- [ ] **Step 1:** Write the docs.
- [ ] **Step 2:** `scripts/test.sh` and `scripts/test-web.sh`, PASS; lint/build clean.
- [ ] **Step 3:** Commit — `docs: node library, approvals, secrets and tools`
- [ ] **Step 4:** File eyeball tasks (one claim each): a proposal page on the phone with Approve/Reject; approving from the canvas shows the code and adds the node to the palette; a write step waits and Reject stops the run with the reason; an LLM node calls a wired library tool (Anthropic model) and the timeline shows the call; a secret field never shows the value; Purge refuses a used version; Last run shows timestamped logs.
