# Run budget, ceiling and RunPod pods Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Per-run budget (ask the owner) and ceiling (stop by itself) for every workflow, RunPod pods that TeamAI starts, always stops and bills from RunPod's record, a run history, Operator proposals for limits, and a no-limit banner.

**Architecture:**
- The live run keeps a running total of its cost. Every cost path (model usage, `spend()`, pod time) adds to it through one RunManager method, and `RunLimits` checks the budget and ceiling there.
- Budget pings reuse the escalation pager (a new `budget` kind with its own buttons and a fixed hourly repeat).
- Pods live in a new `app/pods/` package: a RunPod REST client, pod records in the runs database, and a `PodManager` with a background loop. The loop accounts estimates, retries stops, settles bills and sweeps orphans at startup.
- Library nodes reach the PodManager through a request/reply line protocol on the child's stdin/stdout.

**Tech Stack:** FastAPI, asyncio, aiosqlite, httpx (MockTransport in tests), pydantic; React + zustand + vitest.

**Spec:** `docs/superpowers/specs/2026-11-18-run-budget-design.md`

## Global Constraints

- Tests only via `scripts/test.sh` (backend) and `scripts/test-web.sh` (frontend), from the repo root; `cd frontend && npx tsc -b` must be clean. Never bare pytest or vitest.
- No real RunPod or Telegram calls in tests: RunPod is faked with `httpx.MockTransport`, Telegram with `tests/fake_telegram.py`.
- The RunPod key never appears in argv, logs, events, API responses, the repo, or anything a node can read (its env, its payload, its secrets).
- Public repo: no hosts, IPs, pod ids or account details in commits. Test pod ids are made up (`pod-test-1`).
- RunPod REST v2 base `https://api.runpod.io/v2`: `POST /pods`, `GET /pods/{id}`, `DELETE /pods/{id}` (204), `GET /pods` (tag filter), `GET /billing/pods?podId=…&bucketSize=hour`. Bearer auth. 429 means back off.
- Exact copy (verbatim from the spec):
  - "the ceiling must be higher than the budget"
  - "This workflow has paid nodes and no spending limit."
  - "stopped by you"
  - "ceiling of $X reached" (X with two decimals, e.g. `ceiling of $40.00 reached`)
  - "this run already has a RunPod pod running: <service>, started by <node>"
  - "<service>: RunPod charges $<rate>/h, above the $<price>/h set in Settings → Services"
  - "TeamAI could not stop RunPod pod <id> for <slug> run #<short>: stop it in the RunPod console."
  - "<service>: pod time is counted by TeamAI"
- Budget ping repeats every 3600 s, with no doubling. The heads-up is sent once, at 80% of the budget. A bill is awaited for up to 24 h. The estimate refreshes every 60 s. The "could not stop" page goes out after 300 s of failed stops.
- Commit after every task with the message the task gives, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **A pod started, and TeamAI crashes before the pod id is stored.** After a restart, the sweep finds the pod by its install-id tag, gives it a record, terminates it and bills it. Pinned in Task 10 by `test_sweep_adopts_tagged_pod_with_no_record`.
2. **A stop that fails** (RunPod 500 or a timeout). It's retried, never marked stopped, and paged once after 300 s. A later success settles it. Pinned in Task 10 by `test_failed_stop_retries_then_pages_once`.
3. **The bill arrives after the run ended.** It replaces the estimate in `runs.cost` and in the node's `usage_json` exactly once, even if settle runs twice. Pinned in Task 10 by `test_settle_replaces_estimate_once`.
4. **Pressing Keep running on Telegram twice, or after the run ended.** The second tap answers "Already decided" and changes nothing. Pinned in Task 4 by `test_budget_answer_twice_is_stale`.
5. **Pods from other installs or the owner's console.** They are never listed for termination. Pinned in Task 10 by `test_sweep_ignores_foreign_pods`.

---

### Task 1: Limits settings and the paid-nodes check

**Files:**
- Modify: `backend/app/store/runs.py` (workflow_settings: add `budget_usd REAL`, `ceiling_usd REAL` through `_migrate`, both NULL by default; extend `get_workflow_settings`)
- Create: `backend/app/api/limits.py`; register it in `backend/app/main.py`
- Create: `backend/app/engine/paid.py`
- Test: `backend/tests/api/test_limits_api.py`, `backend/tests/engine/test_paid_nodes.py`

**Interfaces:**
- Produces:
  - `RunStore.set_limits(slug: str, budget_usd: float | None, ceiling_usd: float | None, by: str) -> None`
  - `get_workflow_settings(slug)` now includes `budget_usd`, `ceiling_usd`.
  - `paid_nodes(workflow: Workflow, registry: Registry, catalog: Catalog, services: ServiceCatalog) -> list[str]`: the ids of nodes whose type has `spends_money`, whose type declares services, or an `llm_call` node whose configured provider/model is `token_priced` in the catalog.
  - `GET /api/workflows/{slug}/limits` (same-slug: owner or that workflow's Operator) returns `{"budget_usd", "ceiling_usd", "paid_nodes": [...]}`.
  - `PUT /api/workflows/{slug}/limits` (owner only) takes `{"budget_usd": float|null, "ceiling_usd": float|null}`. It returns the same shape as GET and calls `app.state.run_limits.limits_changed(slug)` when that exists (Task 4 sets it).

- [ ] **Step 1: Write the failing tests**
  - `test_limits_default_none`: GET on a fresh workflow returns `{"budget_usd": None, "ceiling_usd": None, ...}`.
  - `test_put_limits_roundtrip`: PUT `{20, 40}`, then GET returns 20.0 and 40.0.
  - `test_ceiling_must_exceed_budget`: PUT `{20, 20}` returns 422 with detail `"the ceiling must be higher than the budget"`.
  - `test_negative_or_nan_refused`: PUT `{-1, null}` returns 422.
  - `test_operator_cannot_put_limits`: an Operator token on PUT gets 403. On GET it gets 200.
  - `test_paid_nodes_*`: an image_edit node is listed; a text node isn't; an llm_call node with a priced model is listed and with an unpriced model it isn't; a library node declaring a service is listed.
- [ ] **Step 2: Run them.** `scripts/test.sh tests/api/test_limits_api.py tests/engine/test_paid_nodes.py`. Expected: FAIL (route missing).
- [ ] **Step 3: Implement.** The store column migration follows the existing `operator_cap_usd` pattern at runs.py:193. Validation lives in the request model (finite, ≥ 0, ceiling > budget when both are set).
- [ ] **Step 4: Run again.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat(limits): per-workflow budget and ceiling settings`

### Task 2: Live run cost, stop reasons, cancelled-node usage, run history API

**Files:**
- Modify: `backend/app/engine/runner.py`, `backend/app/store/runs.py`, `backend/app/api/runs.py`
- Test: `backend/tests/engine/test_run_cost.py`, `backend/tests/api/test_run_history.py`

**Interfaces:**
- Produces:
  - `_LiveRun.cost: float` (starts at 0.0).
  - `RunManager.add_cost(live: _LiveRun, cost: float) -> None`, synchronous. It adds to `live.cost`, then calls `self.on_cost(live)` if set. `NodeContext.usage` and `NodeContext.spend` call it.
  - `RunManager.on_cost: Callable[[_LiveRun], None] | None`.
  - `RunManager.add_node_cost(run_id: str, node_id: str, iteration: int, service: str, quantity: float, cost: float) -> bool`. It adds a service line to a **live** run's node accumulator, `add_cost`, `run_store.add_usage` and a `usage` event (the same payload shape as `_record_spend`). It returns False when the run isn't live. Task 10 uses it for pod estimates.
  - `runs.stop_reason TEXT` column, written by `set_status` from the `run_finished` reason. `RunRecord.stop_reason: str | None`.
  - A node cancelled by a stop now gets `record_node_io(... status="cancelled" ..., usage)`. It's recorded at `_drive`'s finish for every `live.io` key still open.
  - `GET /api/runs?workflow=<slug>&before=<started_at float>&limit=<n, default 50, max 200>` returns runs newest first, each with `cost`, `started_at`, `finished_at`, `status`, `stop_reason`, and `cost_pending: bool` (always False here; Task 10 fills it).
  - `RunStore.adjust_cost(run_id: str, node_id: str, iteration: int, service: str, delta: float, quantity: float | None) -> None`: for a finished run, it adds `delta` to `runs.cost` and to the node's `usage_json` service line and total `cost`. When `quantity` is not None it also sets that line's quantity (creating the line if needed).

- [ ] **Step 1: Write the failing tests**
  - `test_live_cost_tracks_usage_and_spend`: a run whose node calls `ctx.usage` ($0.10) and `ctx.spend` ($0.05) ends with `live.cost == 0.15`, and `on_cost` was called twice.
  - `test_stop_reason_stored`: `manager.stop(run_id, "stopped by you")` gives `get_run(...).stop_reason == "stopped by you"`, status `stopped`.
  - `test_cancelled_node_usage_saved`: a node that spends $0.30 and then blocks is stopped. `node_history` has its row with status `cancelled` and `usage_json.cost == 0.30`.
  - `test_run_history_pages`: 5 runs, `limit=2` returns the newest 2, and `before=<2nd's started_at>` returns the next 2.
  - `test_adjust_cost_finished_run`: after the run finished, `adjust_cost(+0.25, quantity=1.5)` raises `runs.cost` by 0.25 and sets the node's service line to quantity 1.5.
- [ ] **Step 2: Run them.** `scripts/test.sh tests/engine/test_run_cost.py tests/api/test_run_history.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** The existing `list_runs(workflow)` callers keep working: the new parameters are optional and the default limit applies only to the API.
- [ ] **Step 4: Run again, then the full `scripts/test.sh`.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat(runs): live run cost, stop reasons and paged run history`

### Task 3: The `budget` escalation kind

**Files:**
- Modify: `backend/app/operator/escalation.py`
- Test: `backend/tests/operator/test_escalation_budget.py`

**Interfaces:**
- Produces:
  - `EscalationService.open(slug, text, run_id=None, *, kind="page", ref=None, interval_s: float | None = None)`. When `interval_s` is given, the row uses `interval_s` for both interval and cap, so it never doubles.
  - Kind `budget`. Buttons `[("Keep running", "bud:a:<ref>"), ("Stop run", "bud:r:<ref>")]`. Its reminder line reads "I will message again every hour until you tap Keep running or Stop run." (`Reminder n: ` prefix from the second send on.)
  - `on_callback("bud:a:<ref>")` reaches `on_decision("budget", ref, True)`. A False result answers "Already decided"; True answers "Keeping it running" or "Stopping the run".

- [ ] **Step 1: Write the failing tests.**
  - `test_budget_buttons_and_text`: the fake Telegram receives those two buttons and the reminder line.
  - `test_budget_interval_fixed`: after two sends, `interval_s` is still 3600.
  - `test_budget_callback_routes`: a tap reaches `on_decision` with `("budget", 7, False)` for `bud:r:7`.
- [ ] **Step 2: Run.** `scripts/test.sh tests/operator/test_escalation_budget.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** Add `"budget": "bud"` to `DECISION_PREFIX`, and branch `_buttons` and `escalation_text` by kind.
- [ ] **Step 4: Run, then the full suite.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat(escalation): budget pages with Keep running and Stop run`

### Task 4: RunLimits — heads-up, budget ping, answers, ceiling

**Files:**
- Create: `backend/app/engine/limits.py`
- Modify: `backend/app/store/runs.py` (`budget_pings` table), `backend/app/main.py` (wiring, `on_decision` branch `budget`), `backend/app/api/runs.py` (answer route; open ping in run detail), `backend/app/operator/mcp_server.py` (Operator stop reason prefix)
- Test: `backend/tests/engine/test_limits.py`, `backend/tests/api/test_budget_answer.py`

**Interfaces:**
- Consumes: `RunManager.on_cost`, `RunManager.stop`, `RunStore.get_workflow_settings` (Task 1), `EscalationService.open(..., interval_s=3600)` and `close_ref`/`retext` (Task 3).
- Produces:
  - Table `budget_pings(id INTEGER PK, run_id TEXT, workflow_slug TEXT, budget_usd REAL, status TEXT, via TEXT, created REAL, answered REAL)`. Status is `open | kept | stopped | withdrawn | closed`.
  - `class RunLimits(run_store, manager, escalations, clock=time.time)`:
    - `on_cost(live) -> None` (sync; schedules work, one check at a time per run);
    - `async answer(ping_id: int, keep: bool, via: str) -> bool` (False when the ping isn't open);
    - `async limits_changed(slug: str) -> None`;
    - `async run_finished(live) -> None` (closes an open ping as `closed`);
    - `async tick() -> None` (retexts open pings with fresh numbers; called every 60 s by Task 10's loop or its own);
    - `open_ping(run_id) -> dict | None`.
  - Per-run state (in memory, keyed by run id): `headsup_sent`, `kept`, `ping_id`, `ceiling_hit`.
  - Ping text (the escalation adds the `[slug]` prefix): `run #<short> reached its budget of $<b> (spent $<s>). Running: RunPod pod <service>, <h>h <mm>m, $<rate>/h. Ceiling: $<c>.` Leave out the `Running:` part when there's no pod, and `Ceiling:` when no ceiling is set. Pod lines come from `PodManager.running_for_run(run_id)` when Task 8's manager is attached (`run_limits.pods`); without it there are no pod lines.
  - Heads-up (plain `say`, sent once at ≥ 80%): `run #<short> has spent $<s> of its $<b> budget`.
  - Ceiling: `manager.stop(run_id, f"ceiling of ${c:.2f} reached")`, then `say` with the final cost.
  - Stop run answer: `manager.stop(run_id, "stopped by you")`.
  - The Operator's `stop_run` tool sends reason `f"stopped by the Operator: {reason}"`. A stop for any reason other than the ceiling closes the open ping (`closed`) through `run_finished`.
  - `POST /api/runs/{run_id}/budget/{ping_id}` (owner only) takes `{"keep": bool}`. It returns 200 with `{"status": ...}`, or 409 "this ping is no longer open". `GET /api/runs/{id}` gains `budget_ping: {id, budget_usd, spent} | null`.
  - `app.state.run_limits`; `manager.on_cost = run_limits.on_cost`; `on_run_finished` also calls `run_limits.run_finished`.

- [ ] **Step 1: Write the failing tests** (use a fake clock, FakeTelegram and a scripted node that spends on demand)
  - `test_no_limits_no_pings`: spend $100 with no limits set. Nothing is sent.
  - `test_headsup_at_80_percent_once`: budget 10. Spending 8.10 sends the heads-up; spending more doesn't send it again.
  - `test_budget_ping_opens_and_repeats_hourly`: spend reaches 10, and one ping with the two buttons is sent. Advancing the clock 3600 s and ticking the escalations sends `Reminder 2` with fresh spend numbers.
  - `test_keep_running_stops_pings_until_ceiling`: keep → status `kept`, no reminder after 3600 s; spending reaches the ceiling of 20 → the run is stopped with reason `ceiling of $20.00 reached`.
  - `test_stop_run_answer_stops`: Stop run → run status `stopped`, reason `stopped by you`.
  - `test_ceiling_without_budget`: ceiling 5 only, spend 5 → stopped, no ping.
  - `test_budget_raised_withdraws_ping`: a ping is open, `set_limits(50, ...)` + `limits_changed` → ping `withdrawn`, escalation closed, `answer(...)` returns False.
  - `test_budget_change_clears_keep`: kept, then budget lowered below the spend → a new ping opens.
  - `test_ceiling_lowered_below_spend_stops`.
  - `test_operator_stop_closes_ping`: the ping is `closed`, and the reason starts with `stopped by the Operator: `.
  - `test_budget_answer_twice_is_stale` (Review Focus 4): the second `on_callback("bud:a:N")` answers "Already decided", and so does one after the run ended.
  - `test_answer_route_owner_only` and `test_answer_route_409_when_closed`.
- [ ] **Step 2: Run.** `scripts/test.sh tests/engine/test_limits.py tests/api/test_budget_answer.py`. Expected: FAIL.
- [ ] **Step 3: Implement** `RunLimits` and the wiring. Limits are read from the store on each check (they're one row), so a mid-run change applies at once.
- [ ] **Step 4: Run, then the full suite.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat(limits): budget ping, Keep running / Stop run, ceiling stop`

### Task 5: Service providers in the catalog, store and Settings API

**Files:**
- Modify: `backend/app/services/catalog.py`, `backend/app/services/store.py`, `backend/app/api/settings_services.py`, `config/external-resources.yaml` (format comment only)
- Test: `backend/tests/services/test_providers.py`, `backend/tests/api/test_settings_providers.py`

**Interfaces:**
- Produces:
  - `ProviderFields(title: str = "", kind: Literal["plain", "runpod"] = "plain", key: str | None)` and `ProviderInfo(ProviderFields)` with a slug `id` (the same rule as `SERVICE_ID`).
  - `ServiceFields` gains `provider: str | None` and `gpu: GpuSpec | None`, where `GpuSpec(type: str, count: int ≥ 1)`. Rules:
    - a service with `provider` has no `key`;
    - a service whose provider is `runpod` must have `charge: hour` and `gpu`;
    - `gpu` is only allowed on a RunPod service.
    - An unknown provider id is an error listed in `ServiceCatalog.errors` (the service is dropped, the rest of the file loads).
  - The file gains a top-level `providers:` mapping. Both files may define providers, and a service may name a provider from either file.
  - `ServiceCatalog.providers: dict[str, ProviderInfo]`, `ServiceCatalog.provider_of(service_id) -> ProviderInfo | None`, and `ServiceCatalog.key_of(service_id) -> str | None` (the provider's key, else the service's own).
  - `ServiceStore.put_provider(id, fields, file, create=False)`, `add_provider_if_missing(id, fields) -> bool` (writes to local, as `add_if_missing` does), `delete_provider(id)` (refused with "<id> still has services: <ids>" while any service names it), `move_provider(id, to)`. Drift and atomic write work as for services.
  - Routes:
    - `GET /api/settings/services` now returns `{"providers": [...], "services": [...], "errors": [...]}`, each provider with `key_state`;
    - `PUT/DELETE /api/settings/services/providers/{id}`;
    - `PUT/DELETE /api/settings/services/providers/{id}/key`, hand-parsed and never echoed, as the service key routes are.
  - Library nodes now look keys up with `key_of` (`backend/app/library/node.py::_service_keys`), so a service under a `plain` provider gets the provider's key. RunPod services are handled in Task 9.

- [ ] **Step 1: Write the failing tests.**
  - `test_provider_loads_and_shares_key`: two services under the `plain` provider `acme` → `key_of` returns `ACME_KEY` for both.
  - `test_runpod_service_needs_gpu_and_hour`: a runpod service with `charge: unit` is an error, and so is one with no gpu.
  - `test_service_with_provider_and_key_refused`.
  - `test_unknown_provider_drops_only_that_service`.
  - `test_delete_provider_in_use_refused`.
  - API tests: owner-only; the key is never in any response; drift returns 409.
- [ ] **Step 2: Run.** `scripts/test.sh tests/services/test_providers.py tests/api/test_settings_providers.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** `_load` returns `(providers, services)`; provider references are validated after both files are read.
- [ ] **Step 4: Run, then the full suite** (the piece 2 service tests must still pass unchanged).
- [ ] **Step 5: Commit.** `feat(services): service providers with one shared key; RunPod GPU services`

### Task 6: Proposals for RunPod services, new providers, and the node time limit

**Files:**
- Modify: `backend/app/library/spec.py` (`LibrarySpec.timeout_minutes: int = 5`, 1..1440), `backend/app/library/proposals.py`, `backend/app/library/node.py` (pass `timeout_minutes * 60` to `run_python`), `backend/app/operator/mcp_server.py` (`propose_node` gains `new_providers` and `timeout_minutes`)
- Test: `backend/tests/library/test_proposals_pods.py`

**Interfaces:**
- Consumes: `ServiceCatalog.provider_of`, `key_of`, and `ProviderFields` (Task 5).
- Produces:
  - `NodeProposal.new_providers: dict[str, ProviderFields]`. On approval they're added with `ServiceStore.add_provider_if_missing(id, fields)` before the services.
  - Services text for a RunPod service: `RunPod <count>× <gpu type>, $<price>/h, started and stopped by TeamAI` (`no price, cannot start pods` when unpriced). A new provider is shown as `<provider title> (new)`.
  - The Secrets facts list a provider's key once, as `KEY (provider <id>)`. **A RunPod provider's key is not listed**, because the node never gets it (the services line says TeamAI holds it).
  - The facts gain `Time limit: <n> min` when `timeout_minutes != 5`.
  - The web card (`frontend/src/components/Proposals.tsx`) follows the same rules. The frontend part lands in Task 12; this task only changes the backend and the row shape: each service row gains `provider`, `gpu`, `provider_kind`.

- [ ] **Step 1: Write the failing tests.**
  - `test_runpod_service_text_on_phone`: the phone page contains `RunPod 1× NVIDIA GeForce RTX 4090, $0.69/h, started and stopped by TeamAI`, and `Secrets:` doesn't contain `RUNPOD_API_KEY`.
  - `test_plain_provider_key_listed_once`: two services under `acme` → `ACME_KEY (provider acme)` appears once.
  - `test_new_provider_written_on_approval`.
  - `test_timeout_minutes_shown_and_bounded`: 180 shows `Time limit: 180 min`; 0 and 1441 are refused.
  - `test_library_node_timeout_used`: a node with `timeout_minutes: 1` whose code sleeps 70 s fails with `timed out after 60` (use the fake sandbox clock if available, otherwise `timeout_minutes` scaled by a module constant the test patches).
- [ ] **Step 2: Run.** `scripts/test.sh tests/library/test_proposals_pods.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run, then the full suite.**
- [ ] **Step 5: Commit.** `feat(proposals): RunPod services, new providers and a node time limit on the approval pages`

### Task 7: RunPod REST client

**Files:**
- Create: `backend/app/pods/__init__.py`, `backend/app/pods/runpod.py`
- Test: `backend/tests/pods/test_runpod_client.py`

**Interfaces:**
- Produces:
  - `class RunPodError(Exception)` carrying `status: int | None`, and `class RunPodClient(key: str, *, base: str = "https://api.runpod.io/v2", transport: httpx.AsyncBaseTransport | None = None)` with:
    - `async create_pod(body: dict) -> dict`;
    - `async get_pod(pod_id: str) -> dict | None` (404 → None);
    - `async terminate(pod_id: str) -> None` (204 and 404 both succeed);
    - `async list_pods(tags: dict[str, str]) -> list[dict]` (filtered by the given tags);
    - `async pod_billed(pod_id: str, since: float) -> float | None`: the sum of the records' total amount for that pod from `since`, hourly buckets; None when there are no records.
  - Errors raise `RunPodError`, whose message never contains the key or the Authorization header. A 429 raises `RunPodError(status=429)`.

- [ ] **Step 1: Write the failing tests** with `httpx.MockTransport`:
  - `test_create_sends_bearer_and_body` (and the key isn't in `str(exc)` of a failing call);
  - `test_get_pod_404_none`;
  - `test_terminate_204_and_404_ok`;
  - `test_list_pods_passes_tags`;
  - `test_pod_billed_sums_records`;
  - `test_pod_billed_none_when_empty`;
  - `test_429_raises_with_status`.
- [ ] **Step 2: Run.** `scripts/test.sh tests/pods/test_runpod_client.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** Read the billing amount field and the tag query shape from the docs (`mcp__runpod-docs` or docs.runpod.io `api-reference-v2/billing/get-pod-billing-history` and `pods/list-pods`). The test's fake responses must use the documented field names.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit.** `feat(pods): RunPod REST client`

### Task 8: Pod records and PodManager start/stop

**Files:**
- Create: `backend/app/pods/manager.py`
- Modify: `backend/app/store/runs.py` (`pods` table and its methods), `backend/app/main.py` (create `app.state.pods`; set `run_limits.pods`)
- Test: `backend/tests/pods/test_pod_manager.py`

**Interfaces:**
- Consumes: `RunPodClient` (Task 7); `ServiceCatalog.find`, `provider_of`, `key_of` (Task 5); `SecretStore.get_many`.
- Produces:
  - Table `pods(id INTEGER PK, run_id TEXT, workflow_slug TEXT, node_id TEXT, iteration INTEGER, service TEXT, provider TEXT, pod_id TEXT, status TEXT, rate REAL, started_at REAL, stopped_at REAL, counted REAL NOT NULL DEFAULT 0, billed REAL, settled INTEGER NOT NULL DEFAULT 0, stop_failing_since REAL, paged INTEGER NOT NULL DEFAULT 0, last_error TEXT)`. Status is `starting | running | stopping | stopped | failed`.
  - `RunStore` methods: `pod_add(...) -> int`, `pod_get(id)`, `pod_update(id, **fields)`, `pods_where(status=None, run_id=None, settled=None) -> list[dict]`, `pod_by_pod_id(pod_id)`.
  - `install_id(data_dir: Path) -> str`: reads or creates `data_dir / "install-id"` (16 random hex characters, 0600).
  - Tags on every pod: `{"teamai-install": <install id>, "teamai-run": <run id>}`. Name: `teamai-<run short>-<node id>`.
  - `class PodManager(run_store, services: ServiceCatalog, secrets: SecretStore, data_dir: Path, *, clock=time.time, transport=None, poll_s: float = 5.0, start_timeout_s: float = 900.0)`. Its methods:
    - `async start(run_id, slug, node_id, iteration, service: str, spec: dict) -> dict`. It returns `{"pod_id", "ports", "proxy_url"}` once the pod is RUNNING, or raises `PodError(message)`.
    - `async stop(record_id: int) -> bool` (True once RunPod confirms).
    - `async stop_node(run_id, node_id, iteration) -> None`.
    - `async stop_run(run_id) -> None`.
    - `running_for_run(run_id) -> list[dict]`.
  - `start` checks, in order:
    1. the service is declared, a RunPod service, and priced — otherwise `PodError("<service>: no price, cannot start pods")`;
    2. no `starting`/`running`/`stopping` pod of that provider in this run — otherwise the exact "this run already has a RunPod pod running…" copy;
    3. a key is set — otherwise "add a key for <provider> in Settings → Services".

    Then it inserts the record (`starting`, before any RunPod call), creates the pod with `gpuTypeIds`/`gpuCount` from the service and the image, ports, disk and env from `spec`, and stores `pod_id`.
    - If the returned hourly `costPerHr`/`cost` is above the price, it terminates the pod and raises the exact "RunPod charges…" copy.
    - It polls `get_pod` every `poll_s` until RUNNING. An ERROR status or the `start_timeout_s` runs out → it terminates, marks the record `failed` and raises `PodError`.
  - Allowed `spec` keys: `image` (required, str), `ports` (list[str]), `disk_gb` (int 1..2000), `env` (dict[str, str]). Others → `PodError("unknown pod setting <key>")`.

- [ ] **Step 1: Write the failing tests** (fake transport, fake clock):
  - `test_start_records_before_create`: the record exists with status `starting` when the fake transport receives the create.
  - `test_start_tags_and_gpu_from_service`.
  - `test_second_pod_same_provider_refused` (exact copy).
  - `test_rate_above_price_refused_and_terminated` (exact copy, plus a DELETE seen).
  - `test_unpriced_service_cannot_start`.
  - `test_missing_key_message`.
  - `test_start_error_status_terminates`.
  - `test_stop_marks_stopped_only_on_confirm`.
  - `test_install_id_stable_and_private`.
- [ ] **Step 2: Run.** `scripts/test.sh tests/pods/test_pod_manager.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run, then the full suite.**
- [ ] **Step 5: Commit.** `feat(pods): PodManager starts and stops RunPod pods for a run`

### Task 9: Library nodes call `start_pod` / `stop_pod`

**Files:**
- Modify: `backend/app/nodes/subprocess_runner.py`, `backend/app/library/node.py`, `backend/app/engine/runner.py` (`NodeContext.pods` property → `manager.pods`)
- Test: `backend/tests/library/test_library_pods.py`

**Interfaces:**
- Consumes: `PodManager.start`, `stop`, `stop_node` (Task 8).
- Produces:
  - Child protocol:
    - the payload is now the **first line** of stdin (JSON), and stdin stays open;
    - the child calls `start_pod(service, spec)`, which writes `POD {"op": "start", "n": <seq>, "service": ..., "spec": ...}` and blocks reading stdin for `REPLY {"n": <seq>, "ok": true, "value": ...}` or `{"n", "ok": false, "error": "..."}`;
    - `stop_pod(pod_id)` sends `{"op": "stop", "pod_id": ...}`;
    - an error reply raises `RuntimeError(error)` in the child.
  - `run_python(..., on_pod: Callable[[dict], Awaitable[dict]] | None = None)`: without it the child has no `start_pod`/`stop_pod`, and a `POD` line is refused with a warning. Replies are written in request order.
  - `LibraryNodeType.run`:
    - a node declaring a RunPod service gets `on_pod`;
    - the RunPod provider's key is **not** in the values passed to the child;
    - whatever way the node ends (return, raise, cancel, timeout), `ctx.pods.stop_node(run_id, node_id, iteration)` is awaited in a `finally` shielded from cancellation;
    - `spend()` for a RunPod service is refused with the warning `<service>: pod time is counted by TeamAI`.
  - `stop_pod` with a pod id this node didn't start → error "not a pod this node started".

- [ ] **Step 1: Write the failing tests** (fake sandbox, fake PodManager recording calls):
  - `test_start_pod_roundtrip`: the child gets `{"pod_id": "pod-test-1", ...}` and outputs it.
  - `test_start_pod_error_raises_in_child`.
  - `test_node_end_stops_its_pods` (a normal return), `test_node_cancel_stops_its_pods`, `test_node_raise_stops_its_pods`.
  - `test_runpod_key_not_given_to_child`: the child's `secrets` doesn't contain `RUNPOD_API_KEY`.
  - `test_spend_on_runpod_service_refused`.
  - `test_stop_foreign_pod_refused`.
  - The existing subprocess tests still pass with the first-line payload.
- [ ] **Step 2: Run.** `scripts/test.sh tests/library/test_library_pods.py tests/nodes`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run, then the full suite.**
- [ ] **Step 5: Commit.** `feat(library): start_pod and stop_pod for library nodes`

### Task 10: Pod lifecycle loop — estimates, stops, bills, startup sweep

**Files:**
- Modify: `backend/app/pods/manager.py`, `backend/app/main.py` (startup `sweep()`, background `run_loop()`, run end → `stop_run`), `backend/app/api/runs.py` (`cost_pending`)
- Test: `backend/tests/pods/test_pod_lifecycle.py`

**Interfaces:**
- Consumes: `RunManager.add_node_cost` and `RunStore.adjust_cost` (Task 2); `EscalationService.say` (Task 3); `RunLimits.tick` (Task 4).
- Produces:
  - `PodManager.tick() -> None`. Each tick:
    - **(a) Estimates.** For each `running`/`stopping` pod, the estimate is `rate × (now or stopped_at − started_at) / 3600`, and the change since `counted` is added: through `add_node_cost(..., service, quantity=hours, cost=delta)` while the run is live, else through `adjust_cost`.
    - **(b) Stop retries.** Each `stopping` pod is retried. When `now − stop_failing_since ≥ 300` and it hasn't been paged, the owner is paged once (the exact "TeamAI could not stop RunPod pod…" copy, through `escalations.open(kind="page")`) and `paged=1` is set.
    - **(c) Bills.** For each `stopped` pod that isn't settled, `pod_billed(pod_id, started_at)` is read. When it returns a number: `adjust_cost(delta=billed − counted, quantity=hours)`, then `billed`, `counted=billed`, `settled=1`, all in one store transaction. Once 24 h have passed since `stopped_at`, `settled=1` with the estimate standing and the warning "RunPod sent no bill for pod <id>; the estimate stands" added to the node's usage warnings.
  - `PodManager.run_loop(every_s: float = 60.0)` calls `tick()` and then `self.limits.tick()` when set.
  - Attributes main sets after construction: `PodManager.manager` (RunManager), `PodManager.escalations`, `PodManager.limits` (RunLimits).
  - `PodManager.sweep()` runs at startup:
    1. every record still `starting`/`running`/`stopping` whose run isn't live becomes `stopping`;
    2. `list_pods({"teamai-install": id})` is called for each RunPod provider that has a key;
    3. any returned pod with no record gets one (from its tags, as `stopping`, `started_at` from the pod's `createdAt`);
    4. one tick runs.
  - `RunManager.on_run_finished` (wired in main) awaits `pods.stop_run(run_id)`.
  - Run history `cost_pending` is True while any of the run's pods isn't settled.

- [ ] **Step 1: Write the failing tests** (fake clock, fake transport, real RunStore):
  - `test_estimate_counts_toward_live_run`: after 2 h at $0.50/h the run cost is $1.00, and the node's usage line has quantity 2.0.
  - `test_estimate_reaches_ceiling`: with ceiling $0.75 the run is stopped by the tick.
  - `test_failed_stop_retries_then_pages_once` (Review Focus 2).
  - `test_settle_replaces_estimate_once` (Review Focus 3): the estimate is $1.00 and the bill $0.93, so the run cost becomes $0.93 and stays $0.93 after a second tick.
  - `test_no_bill_after_24h_estimate_stands_with_warning`.
  - `test_sweep_adopts_tagged_pod_with_no_record` (Review Focus 1).
  - `test_sweep_ignores_foreign_pods` (Review Focus 5): pods tagged with another install id, or with no tag, get no DELETE.
  - `test_run_end_stops_pods`.
  - `test_history_cost_pending`.
- [ ] **Step 2: Run.** `scripts/test.sh tests/pods/test_pod_lifecycle.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** A 429 or any `RunPodError` in a tick is logged and skipped for that pod only.
- [ ] **Step 4: Run, then the full suite.**
- [ ] **Step 5: Commit.** `feat(pods): estimates, confirmed stops, billed cost and startup sweep`

### Task 11: The Operator proposes limits

**Files:**
- Modify: `backend/app/library/proposals.py` (kind `limits`), `backend/app/operator/mcp_server.py` (`propose_limits`, `get_limits`, `list_runs` tools), `.claude/skills/operator/SKILL.md`
- Test: `backend/tests/library/test_proposals_limits.py`

**Interfaces:**
- Consumes: `RunStore.set_limits` (Task 1); `RunLimits.limits_changed` (Task 4); `GET /api/runs` paging (Task 2).
- Produces:
  - Proposal kind `limits` with body `{"budget_usd": float|null, "ceiling_usd": float|null, "reason": str}`, validated like Task 1. Phone text: `test-workflow: budget $100.00 → $2.00, ceiling $150.00 → $5.00. Reason: <reason>` ("none" for an unset value). Approval calls `set_limits(..., by="owner")` and then `limits_changed`.
  - Tools:
    - `propose_limits(budget_usd, ceiling_usd, reason)`;
    - `get_limits()` (the GET from Task 1);
    - `list_runs(before?, limit?)` (the Task 2 route).
    - No tool sets limits or answers a budget ping.
  - SKILL.md gets a "Limits" section saying when to propose: limits far above or far below what the runs cost, paid nodes with no limits, or a ceiling hit by runs that were otherwise fine. It also tells the Operator to cite the run history in `reason`.

- [ ] **Step 1: Write the failing tests.**
  - `test_limits_proposal_text`: the exact phone text above.
  - `test_limits_proposal_approve_sets`;
  - `test_limits_proposal_reject_keeps`;
  - `test_limits_proposal_ceiling_below_budget_refused`;
  - `test_operator_has_no_set_tool`: the tool list contains `propose_limits` but no tool whose name starts with `set_limits` or `budget`.
- [ ] **Step 2: Run.** `scripts/test.sh tests/library/test_proposals_limits.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run, then the full suite.**
- [ ] **Step 5: Commit.** `feat(operator): propose_limits and run history for the Operator`

### Task 12: Frontend — providers in the Services tab, RunPod rows on the proposal card

**Files:**
- Modify: `frontend/src/components/settings/ServicesTab.tsx`, `frontend/src/store/services.ts` (or the piece 2 store file), `frontend/src/api/client.ts`, `frontend/src/types.ts`, `frontend/src/components/Proposals.tsx`
- Test: `frontend/src/test/ServicesTab.test.tsx`, `frontend/src/test/Proposals.test.tsx`

**Interfaces:**
- Consumes: Task 5's routes and Task 6's row fields.
- Produces:
  - The Services tab groups services by provider (services without one are under "No provider"). A provider row shows its title, kind, file chip and key chip, with the same write-only key field and `Save key` / `Forget` as piece 2.
  - Add/edit provider. A RunPod service's edit form shows GPU type and GPU count instead of unit/per.
  - A service under a provider shows no key field.
  - Proposal card:
    - a RunPod service row reads `RunPod 1× <gpu>, $0.69/h, started and stopped by TeamAI`;
    - Secrets lists `KEY (provider <id>)` for plain providers and never a RunPod provider's key;
    - a limits proposal card shows the before → after values and the reason, with Approve/Reject.

- [ ] **Step 1: Write the failing tests:**
  - `groups services under their provider`;
  - `provider key is write-only`;
  - `runpod service form asks for gpu not unit`;
  - `runpod row on the proposal card`;
  - `runpod key not in Secrets`;
  - `limits proposal card`.
- [ ] **Step 2: Run.** `scripts/test-web.sh src/test/ServicesTab.test.tsx src/test/Proposals.test.tsx`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run, then the full `scripts/test-web.sh` and `npx tsc -b`.**
- [ ] **Step 5: Commit.** `feat(ui): service providers and RunPod services`

### Task 13: Frontend — run history, limits, budget ping, no-limit banner

**Files:**
- Create: `frontend/src/components/runpanel/HistoryTab.tsx`, `frontend/src/components/LimitBanner.tsx`, `frontend/src/components/BudgetPing.tsx`
- Modify: `frontend/src/components/RunPanel.tsx` (`TABS` gains `History`), `frontend/src/App.tsx` (mount `LimitBanner` above the canvas), `frontend/src/api/client.ts`, `frontend/src/store/run.ts` (the `budget_ping` from the run detail, refreshed on `usage` and `notified` events), `frontend/src/theme.css`
- Test: `frontend/src/test/HistoryTab.test.tsx`, `frontend/src/test/LimitBanner.test.tsx`, `frontend/src/test/BudgetPing.test.tsx`

**Interfaces:**
- Consumes: Task 1's GET/PUT limits, Task 2's paged runs, and Task 4's `budget_ping` plus the answer route.
- Produces:
  - **History tab:**
    - a limits editor at the top (Budget $, Ceiling $, Save; the 422 detail shown inline);
    - a table of runs: started (local time), cost (`$1.23`, with `estimate` after it when `cost_pending`), duration (`3h 02m`, `45s`, or `running`), and result (`completed`, `failed`, `interrupted`, `running`, or the `stop_reason` text when stopped);
    - `Load older` pages with `before`;
    - clicking a row attaches to that run.
  - **LimitBanner:** shown when `budget_usd` and `ceiling_usd` are both null and `paid_nodes` isn't empty. Text "This workflow has paid nodes and no spending limit." plus a `Set a limit` button that opens the run panel on History. It can't be dismissed and re-reads the limits after a save and after a workflow save.
  - **BudgetPing:** a bar on the run panel while `budget_ping` is set. "This run reached its budget of $20.00 (spent $20.14)." with `Keep running` and `Stop run` buttons, each calling the answer route. A 409 answer clears the bar.

- [ ] **Step 1: Write the failing tests:**
  - `history lists cost duration and result`;
  - `history shows stop reason text`;
  - `history marks estimate`;
  - `load older pages`;
  - `limits save shows ceiling error`;
  - `banner shows with paid nodes and no limits`;
  - `banner hidden once a limit is set`;
  - `budget ping buttons answer`;
  - `budget ping 409 clears`.
- [ ] **Step 2: Run.** `scripts/test-web.sh src/test/HistoryTab.test.tsx src/test/LimitBanner.test.tsx src/test/BudgetPing.test.tsx`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run, then the full `scripts/test-web.sh` and `npx tsc -b`.**
- [ ] **Step 5: Commit.** `feat(ui): run history, limits, budget ping and no-limit banner`

### Task 14: Docs

**Files:**
- Create: `docs/guide/limits.md`, `docs/guide/runpod.md`
- Modify: `docs/guide/services.md` (providers), `CLAUDE.md` ("Current work" → `Run budget, ceiling and RunPod pods (PR pending); next: let a cloud session reach the owner.`)

- [ ] **Step 1: Write the guides.**
  - `limits.md`: what the budget and ceiling do, the ping and its buttons, the heads-up, mid-run changes, stop reasons, the banner, and that the Operator cap is separate.
  - `runpod.md`: the provider and GPU services setup, `start_pod`/`stop_pod` with a short example, terminate-not-stop (copy results off first), estimate versus bill, restart cleanup by install id, the "could not stop" page, `timeout_minutes`.
  - Every button and message quoted in the docs must match the code exactly. Grep each one.
- [ ] **Step 2: Run the full `scripts/test.sh` and `scripts/test-web.sh`.** Expected: PASS.
- [ ] **Step 3: Commit.** `docs: run limits and RunPod pods`
