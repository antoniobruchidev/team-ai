# Prices for Paid Services Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Price every non-LLM paid service a node calls, so its cost reaches the node and the run total. This covers a Services tab in Settings, per-image and per-second model prices, and a `spend()` call for library code.

**Architecture:**
- A `ServiceCatalog` loads `config/external-resources.yaml` and `config/local-external-resources.yaml`, the way `Catalog` loads the model files. A `ServiceStore` edits them with piece 1's drift-checked writes.
- Nodes report quantities: `RunContext.spend` for built-ins, a `SPEND` stdout line from library code. The runner prices each report and feeds the same `live.usage`, `runs.cost` and `usage` event that LLM usage feeds.
- Media prices extend `ModelInfo` and `Usage`, so image edit and video render report through the existing `RunContext.usage`.

**Tech Stack:** FastAPI, pydantic, PyYAML, SQLite store. React, TypeScript, zustand and vitest on the frontend.

**Spec:** `docs/superpowers/specs/2026-11-18-paid-services-design.md` (read it first). Piece 1's spec, `docs/superpowers/specs/2026-11-17-settings-models-design.md`, is background.

## Global Constraints

- **Tests:**
  - Run them only through `scripts/test.sh` (backend) and `scripts/test-web.sh` (frontend). Never run bare `pytest` or `vitest`.
  - Typecheck the frontend with `cd frontend && npx tsc -b`. `tsc --noEmit -p .` checks nothing.
  - No real paid calls, and no real claude, opencode or codex, in tests.
- **Ports:** 7440 and 7441. Port 8000 is taken.
- **Commits:** commit after every task with the message the task gives, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- **Public repo:** no hosts, IPs, emails, secrets or local paths in commits. The shared `config/external-resources.yaml` ships with no services.
- **Keys:** keys never appear in argv, logs, API responses, error text, yaml files or the repo. A service key is a `SecretStore` secret (`~/.config/harness/secrets.json`, 0600).
- **Prices:** prices come only from the owner (Settings or an approved proposal). Node code reports quantities, never a cost.
- **Charge kinds:** only `hour` and `unit`. The id pattern is `[a-z0-9][a-z0-9-]*`. `per` is an integer ≥ 1, defaulting to 1. `price` is ≥ 0, or absent (unpriced).
- **Exact copy:**
  - Missing key: `add a key for <service> in Settings → Services`.
  - Unpriced service: `No price for this service. Its use is counted as $0 until it has one.`
  - Proposal collision: `exists already; the node will use the existing price`.
  - Drift: `` `<file>` changed on disk; reload Settings ``.
- **Refused `SPEND` reports:** the node never fails. The log line is level `warn`, the cost is $0, and the warning is recorded on the node run.
- **Errors:** the Settings API is owner-only. Drift returns 409, validation returns 422.

## Review Focus

1. **A library node that calls `spend()` and then crashes.** The reports it already wrote are still priced and counted. Test in Task 6: `test_spend_before_crash_still_counted`.
2. **A service deleted, or its price cleared, between approval and run.** The quantity is recorded, the cost is $0 and there is a warning. Nothing crashes. Test in Task 5: `test_spend_unknown_service_records_zero_with_warning`.
3. **A huge or odd quantity** (`1e308`, `"12"`, `True`, `NaN`) in a `SPEND` line. Only finite non-bool numbers ≥ 0 are priced. Test in Task 6: `test_spend_rejects_bool_string_nan`.
4. **A service key also declared directly in a node's `secrets`.** It is handed over once and masked once. Test in Task 6: `test_service_key_and_declared_secret_same_name`.
5. **Editing a service in Settings while the file was hand-edited.** The save is refused with 409 and the drift message, and nothing is written. Test in Task 3: `test_put_service_drift_409`.

---

### Task 1: Service catalog (load and price)

**Files:**
- Create: `backend/app/services/__init__.py`, `backend/app/services/catalog.py`
- Create: `config/external-resources.yaml`. It holds a comment showing the format from the spec's "The files" section, then `services: {}`.
- Modify: `.gitignore`. Add `config/local-external-resources.yaml`.
- Modify: `backend/app/config.py`. Add `services_yaml` and `local_services_yaml` next to `models_yaml` and `local_models_yaml`, with the same defaults pattern.
- Modify: `backend/tests/conftest.py`. Redirect both new paths to temporary copies, the way the piece-1 session guard redirects `models_yaml`.
- Test: `backend/tests/services/test_catalog.py`

**Interfaces:**
- **Produces:**
  - `ServiceInfo(BaseModel)`, with fields:
    - `id: str`, `title: str = ""`
    - `charge: Literal["hour", "unit"]`
    - `unit: str | None = None`, `per: int = 1`
    - `price: float | None = None`
    - `key: str | None = None`

    Validators: the id pattern; `unit` is required iff `charge == "unit"`; `per >= 1`; `price >= 0` and finite; `key` matches `app.store.secrets.SECRET_NAME`. It also has the property `priced -> bool`, true when `price is not None`.
  - `ServiceCatalog(shared: Path, local: Path)`, with attributes `services: dict[str, ServiceInfo]` and `errors: list[str]`, and methods:
    - `source(id) -> Literal["shared", "local"] | None`
    - `find(id) -> ServiceInfo | None`
    - `cost(id, quantity: float) -> float`: `quantity * price / per`, or 0.0 when unknown or unpriced
    - `replace_with(other)`, which swaps in place like `Catalog.replace_with`

    A missing file is empty. A broken file adds to `errors` and keeps the other file's entries. Local shadows shared.

- [ ] **Step 1: Write the failing tests:**
  - `test_load_shared_and_local_local_shadows`
  - `test_missing_files_are_empty`
  - `test_broken_file_reported_other_kept`: `errors` names the file.
  - `test_unit_required_for_unit_refused_for_hour`
  - `test_cost_unit`: a unit service at `price=1.5, per=1000` costs `0.51` for 340 (pytest.approx).
  - `test_cost_hour`: an hour service at `price=0.69` costs `1.035` for 1.5.
  - `test_cost_unknown_or_unpriced_is_zero`
  - `test_bad_key_name_refused`
- [ ] **Step 2: Run** `scripts/test.sh backend/tests/services/test_catalog.py`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement.** Reuse `_load`'s top-level-mapping check style from `backend/app/providers/catalog.py`.
- [ ] **Step 4: Run it again.** Expected: PASS. Then run the full `scripts/test.sh`. Expected: green.
- [ ] **Step 5: Commit** `feat(services): service catalog with hour and unit prices`

### Task 2: ServiceStore (edit the two files)

**Files:**
- Create: `backend/app/services/store.py`
- Modify: `backend/app/providers/catalog_store.py`. Only if needed: move the shared helpers (`_hash`, `_locked`, atomic write, `DriftError`, `CatalogEditError`) to module level so `ServiceStore` imports them. Behaviour is unchanged.
- Test: `backend/tests/services/test_store.py`

**Interfaces:**
- **Consumes:** `ServiceCatalog` from Task 1.
- **Produces:** `ServiceStore(shared: Path, local: Path, catalog: ServiceCatalog)`, with methods:
  - `reload()`
  - `put_service(id: str, fields: dict, file: Literal["shared", "local"], create: bool = False) -> None`. `fields` are the `ServiceInfo` fields except `id`. With `create=True`, an existing id in either file raises `CatalogEditError(f"{id} exists already")`. Without `create`, the entry is written to the file it already lives in, and `file` applies only to a new id.
  - `delete_service(id) -> ServiceInfo`, which returns the deleted entry.
  - `move_service(id, to)`, which writes the destination first, like piece 1's moves.
  - `add_if_missing(id, fields) -> bool`, which writes to local and returns False without writing when the id exists. Task 7 uses it.

  Every write validates through `ServiceInfo`, is atomic and locked, raises `DriftError` with the drift message when a file's hash changed since the last load, and ends with `catalog.replace_with(...)`.

- [ ] **Step 1: Write the failing tests:**
  - `test_put_new_defaults_to_given_file`
  - `test_create_never_overwrites`: the message is `pdf-parse exists already`.
  - `test_put_existing_stays_in_its_file`
  - `test_delete_returns_entry`
  - `test_move_shared_to_local`
  - `test_drift_refused`: edit the file on disk after the load, then `put_service` raises `DriftError` and the file is unchanged.
  - `test_add_if_missing_never_overwrites`
  - `test_invalid_fields_refused_nothing_written`
- [ ] **Step 2: Run** `scripts/test.sh backend/tests/services/test_store.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run it again, then run the full `scripts/test.sh`.** Expected: PASS and green. The piece-1 catalog store tests are unchanged.
- [ ] **Step 5: Commit** `feat(services): edit the services files with drift checks`

### Task 3: Settings API for services and their keys

**Files:**
- Create: `backend/app/api/settings_services.py`
- Modify: `backend/app/main.py`. Build the `ServiceCatalog` and `ServiceStore` at startup next to the model catalog, put both on app state, and include the router.
- Test: `backend/tests/api/test_settings_services.py`

**Interfaces:**
- **Consumes:** Tasks 1 and 2, `SecretStore` (`names()`, `set`, `delete`) and `require_owner`, mirroring `backend/app/api/settings_models.py`.
- **Produces:** routes under `/api/settings/services`:
  - `GET ""` returns `{"services": [{id, title, charge, unit, per, price, key, source, key_state}], "errors": [...]}`. `key_state` is `"set"`, `"none"` or `"not_needed"` (when there is no `key`).
  - `POST /reload`
  - `PUT /services/{id}` takes the body `ServiceBody` = the `ServiceInfo` fields without `id`, plus `file: Literal["shared","local"] = "local"` and `create: bool = False`.
  - `DELETE /services/{id}` takes the query `forget_key: bool = False`. It forgets the key only when no other service names the same `key`.
  - `POST /move` takes `{id, to}`.
  - `PUT /services/{id}/key` takes the body `{"value": str}`. The body is parsed by hand so it is never echoed; a service with no `key` returns 422. `DELETE /services/{id}/key` forgets it.
  - Errors: `DriftError` returns 409, while `CatalogEditError` and validation return 422.
  - The client constant is `const SS = '/api/settings/services'` (used in Task 9).

- [ ] **Step 1: Write the failing tests:**
  - `test_get_lists_services_with_key_state`
  - `test_non_owner_403`, on every route
  - `test_put_create_and_update`
  - `test_put_service_drift_409`: the body's `detail` contains `changed on disk; reload Settings`, and the file is unchanged.
  - `test_put_invalid_422`
  - `test_create_existing_422`
  - `test_key_put_never_echoed`: the response, and a 422 for a bad body, do not contain the value.
  - `test_key_put_without_key_name_422`
  - `test_delete_forget_key_only_if_unshared`
  - `test_move`
- [ ] **Step 2: Run** `scripts/test.sh backend/tests/api/test_settings_services.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run it again, then run the full suite.** Expected: PASS and green.
- [ ] **Step 5: Commit** `feat(api): Settings endpoints for paid services and their keys`

### Task 4: Media prices on models

**Files:**
- Modify:
  - `backend/app/providers/catalog.py` (`ModelInfo`, `Catalog.cost`, `priced`)
  - `backend/app/providers/base.py` (`Usage`)
  - `backend/app/providers/catalog_store.py` (`_price_entry`, `put_model`)
  - `backend/app/api/settings_models.py` (`ModelBody`)
  - `backend/app/engine/runner.py` (`usage()`)
- Test: `backend/tests/providers/test_catalog_media.py`, plus additions to `backend/tests/api/test_settings_models.py`

**Interfaces:**
- **Produces:**
  - **`ModelInfo`** gains `per_image: float | None = None`, `per_input_image: float | None = None` and `per_second: float | dict[str, float] | None = None`. `priced` is now true when any token price or any media price is set.
  - **`Usage`** gains `images: int = 0`, `input_images: int = 0`, `seconds: float = 0`, `resolution: str | None = None` and `reported_cost: float | None = None`.
  - **`Catalog.cost`** adds `images*per_image + input_images*per_input_image + seconds*per_second_for(resolution)` to the token cost, where a missing price counts 0.
    - `per_second_for` takes the number, or the map entry for `resolution`; a missing entry is 0.
    - When `usage.reported_cost is not None`, `cost` returns it instead of the priced number.
  - **The runner's `usage()`** is unchanged apart from going through `Catalog.cost`. Tokens stay 0 for media-only usage.
  - **`ModelBody`** and `_price_entry` carry the three new fields. A `per_second` map is validated as `{str: float >= 0}`.
  - **The proxy's own `Usage`** (`backend/app/operator/proxy/usage.py`) is not touched.

- [ ] **Step 1: Write the failing tests:**
  - `test_cost_images_and_input_images`: `per_image=0.067`, `per_input_image=0.067`, 1 image + 2 inputs gives `0.201`.
  - `test_cost_seconds_by_resolution`: `{"480p":0.115,"720p":0.249}`, 5 s at `720p` gives `1.245`.
  - `test_cost_seconds_flat_number`
  - `test_cost_missing_resolution_is_zero`
  - `test_reported_cost_wins`
  - `test_priced_true_with_media_only`
  - In `test_settings_models.py`: `test_put_model_media_prices_roundtrip` and `test_put_model_bad_per_second_map_422`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them again, then run the full suite.** Expected: PASS and green. The existing token-cost tests are unchanged.
- [ ] **Step 5: Commit** `feat(cost): per-image and per-second model prices`

### Task 5: `RunContext.spend` and service costs in the totals

**Files:**
- Modify:
  - `backend/app/nodes/base.py` (the `RunContext` protocol)
  - `backend/app/engine/runner.py` (the `spend` implementation, `live.usage` accumulation, the `usage` event)
  - `backend/app/store/runs.py`, only if `usage_json` needs a helper
- Test: `backend/tests/engine/test_spend.py`

**Interfaces:**
- **Consumes:** `ServiceCatalog` from Task 1, which the runner receives the way it receives `catalog`.
- **Produces:**
  - `RunContext.spend(service: str, quantity: float) -> None`. The runner:
    - prices it with `ServiceCatalog.cost`;
    - adds the cost to `live.usage[(node_id, iteration)]["cost"]`, and the quantity and cost to `acc.setdefault("services", {})[service]` as `{"quantity", "cost"}`, summing repeated calls;
    - calls `run_store.add_usage(run_id, 0, 0, cost)`;
    - emits `usage` with `{"tokens_in": 0, "tokens_out": 0, "model": None, "service": service, "quantity": quantity, "cost": cost}`.
  - **An unknown or unpriced service** records the quantity at $0. It appends `f"{service}: no price; counted as $0"` to `acc.setdefault("warnings", [])` and logs it at `warn`.
  - `usage_json` therefore carries `services` and `warnings` when present.
  - `RunContext.spend` does not validate declaration; Task 6 does, for library nodes.

- [ ] **Step 1: Write the failing tests**, using a fake node that calls `ctx.spend`:
  - `test_spend_adds_to_node_and_run_cost`: `runs.cost` and the node run's `usage_json.cost` both equal the priced number.
  - `test_spend_repeated_sums_quantities`
  - `test_spend_emits_usage_event_with_service`
  - `test_spend_unknown_service_records_zero_with_warning`
  - `test_spend_and_llm_usage_add_up`
- [ ] **Step 2: Run** `scripts/test.sh backend/tests/engine/test_spend.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run it again, then run the full suite.** Expected: PASS and green. Fake RunContexts in other tests gain a no-op `spend` where the protocol requires it.
- [ ] **Step 5: Commit** `feat(engine): nodes report service use and the run prices it`

### Task 6: Library nodes declare services and call `spend()`

**Files:**
- Modify:
  - `backend/app/library/spec.py`: `LibrarySpec.services: list[str] = []`, each matching the id pattern, with no duplicates.
  - `backend/app/library/node.py`
  - `backend/app/nodes/subprocess_runner.py`
  - `backend/app/nodes/base.py`: `NodeType.services: ClassVar[tuple[str, ...]] = ()`. `spends_money` is reported true when `services` is non-empty.
  - `backend/app/nodes/registry.py`: export `"services"`.
- Test: `backend/tests/library/test_services.py`, `backend/tests/nodes/test_subprocess_spend.py`

**Interfaces:**
- **Consumes:** `ServiceCatalog.find` from Task 1, and `RunContext.spend` from Task 5.
- **Produces:**
  - **The child namespace** gains `spend(service: str, quantity)`. It writes one line, `SPEND {"service": ..., "quantity": ...}`, and flushes immediately, so a later crash keeps it.
  - **`run_python`** gains `on_spend: Callable[[str, Any], None] | None = None`, called for each `SPEND` line as it arrives (not at exit). A line that is not valid JSON with a `service` string calls `on_log("spend refused: malformed SPEND line")`.
  - **`LibraryNodeType.run`:**
    - **Keys:** it resolves `secrets = spec.secrets ∪ {catalog.find(s).key for s in spec.services if that service has a key}`. A service whose key is unset raises `NodeError(f"add a key for {service} in Settings → Services")` before the code starts. A missing service, or one with no key, adds nothing.
    - **Each `SPEND` report:**
      - undeclared service: warn `spend refused: {service} is not declared by this node`;
      - quantity that is not a finite non-bool number ≥ 0: warn `spend refused: quantity must be a finite number ≥ 0`;
      - otherwise: `ctx.spend(service, float(quantity))`.

      Both refusals are also appended to the node run's `warnings`.
  - **The approved spec** shows `services` in `get_library`, read from `LibraryVersion`.

- [ ] **Step 1: Write the failing tests:**
  - `test_spec_services_validated`
  - `test_spend_line_priced`
  - `test_spend_before_crash_still_counted`: the code calls `spend` and then raises, and the run cost still includes it.
  - `test_spend_undeclared_refused_node_succeeds`
  - `test_spend_rejects_bool_string_nan`
  - `test_malformed_spend_line_logged`
  - `test_service_key_handed_and_masked`
  - `test_missing_service_key_fails_with_message`
  - `test_service_key_and_declared_secret_same_name`
  - `test_registry_exports_services_and_spends_money`
- [ ] **Step 2: Run both files.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them again, then run the full suite.** Expected: PASS and green.
- [ ] **Step 5: Commit** `feat(library): nodes declare paid services and report use with spend()`

### Task 7: Proposals carry services, and the Operator is told how

**Files:**
- Modify:
  - `backend/app/library/proposals.py`: `NodeProposal.new_services: dict[str, ServiceFields] = {}`, where `ServiceFields` is `ServiceInfo` without `id`.
  - `backend/app/operator/mcp_server.py`: `propose_node` gains `services` and `new_services`, and the tool description names both.
  - `.claude/skills/operator/SKILL.md`, in "Building what the goal needs"
  - `docs/guide/node-library.md`
- Test: additions to `backend/tests/library/test_proposals.py` and `backend/tests/operator/test_mcp_server.py` (or their current equivalents)

**Interfaces:**
- **Consumes:** `ServiceStore.add_if_missing` from Task 2.
- **Produces:**
  - **Submitting:**
    - every id in `spec.services` must either exist in the catalog or appear in `new_services`, otherwise `ProposalError(f"unknown service {id}: add it to new_services")`;
    - every `new_services` key must be listed in `spec.services`.
  - **The proposal row** returned by `get`/`list` gains `services: [{id, title, charge, unit, per, price, key, state}]`, where `state` is:
    - `"existing"`: the id is already in the catalog and the proposal carries no definition for it;
    - `"new"`: the proposal defines the id and it is not yet in the catalog;
    - `"conflict"`: the proposal defines an id that exists. The row also carries `existing: {...}` and the line `exists already; the node will use the existing price`.
  - **On approval**, `_apply` calls `add_if_missing` for each `new` service before registering the node. A `conflict` writes nothing.
  - **Operator guidance**, as in the spec's "Operator guidance" section: declare `services`, call `spend()`, put the price from the service's public pricing in `new_services` with the source named in `why`, and when neither charge kind fits, file a ticket instead of proposing.

- [ ] **Step 1: Write the failing tests:**
  - `test_propose_unknown_service_refused`
  - `test_new_service_must_be_declared`
  - `test_proposal_lists_service_states`, covering existing, new and conflict
  - `test_approve_writes_new_service_to_local`
  - `test_approve_conflict_keeps_existing`
  - `test_mcp_propose_node_passes_services`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement**, then update the skill and the guide text.
- [ ] **Step 4: Run them again, then run the full suite.** Expected: PASS and green.
- [ ] **Step 5: Commit** `feat(proposals): library proposals declare and define paid services`

### Task 8: Image edit and video render price from the catalog

**Files:**
- Modify:
  - `config/models.yaml`. Add these models with the prices currently in code:
    - `together`: `black-forest-labs/FLUX.1-kontext-pro` (`per_image: 0.04`), `black-forest-labs/FLUX.1-kontext-max` (0.08), `black-forest-labs/FLUX.1-kontext-dev` (0.025), and `ByteDance/Seedance-2.5` (`per_second: {"480p": 0.115, "720p": 0.249}`).
    - `deepinfra`: `google/nano-banana-2` (`per_image: 0.067`, `per_input_image: 0.067`) and `Wan-AI/Wan2.7-I2V` (`per_second: {"720P": 0.10, "1080P": 0.15}`).
  - `backend/app/nodes/builtin/image_edit.py`. Remove `PRICES` and `DEEPINFRA_INPUT_IMAGE_PRICES`. The price is `price_per_image` if set, else the catalog's `per_image` for (`provider`, model), and the input-image price comes from the catalog. The no-price refusal keeps its current message. On success it calls `ctx.usage(Usage(images=1, input_images=<sent>), model, provider)`. The `Quote` uses the same numbers.
  - `backend/app/render/providers.py` and `backend/app/nodes/builtin/video_render.py`. Remove `SEEDANCE_PRICE` and `WAN_PRICE` as price sources. The allowed-resolution checks keep their own constant sets. `estimate` takes the catalog's `per_second` for the resolution. With no price, the node raises `NodeError(f"no known price for {model}; add one in Settings → Models")` before submitting.
    - **On success:** `ctx.usage(Usage(seconds=secs, resolution=res, reported_cost=outcome.cost_reported), model, catalog_provider)`, where `catalog_provider` is `together` for Seedance and `deepinfra` for Wan.
    - **On `Ambiguous`:** the same call with `reported_cost=<estimate>`.
- Test: update `backend/tests/nodes/test_image_edit.py`, `backend/tests/render/test_providers.py` and `backend/tests/nodes/test_video_render.py` (or the current names)

- [ ] **Step 1: Write the failing tests:**
  - `test_image_edit_price_from_catalog`
  - `test_image_edit_config_price_overrides`
  - `test_image_edit_reports_usage_on_success`: the run cost is `0.067*2` for nano-banana with one input image.
  - `test_image_edit_unpriced_refused`
  - `test_video_estimate_from_catalog`
  - `test_video_unpriced_refused_before_submit`
  - `test_video_reported_cost_recorded`
  - `test_video_ambiguous_records_estimate`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** Tests whose fixtures relied on the code constants get a catalog fixture with the same prices.
- [ ] **Step 4: Run them again, then run the full suite.** Expected: PASS and green.
- [ ] **Step 5: Commit** `feat(nodes): image edit and video render price from Settings and count in the run`

### Task 9: Services tab

**Files:**
- Modify:
  - `frontend/src/api/client.ts`: `SS`, plus `services()`, `putService(id, body)`, `deleteService(id, forgetKey)`, `moveService(id, to)`, `putServiceKey(id, value)` and `deleteServiceKey(id)`.
  - `frontend/src/types.ts`: `ServiceEntry`, `ServicesResponse`.
  - `frontend/src/components/settings/SettingsWindow.tsx`: add `'services'` after `'models'`, labelled `Services`.
  - `frontend/src/theme.css`: reuse the `settings-*` classes, adding only what is missing.
- Create:
  - `frontend/src/store/services.ts`: `useServices`, with `data`, `load()` (in-flight guard, like `useModels`), and `apply(fn)`.
  - `frontend/src/components/settings/ServicesTab.tsx`
- Test: `frontend/src/test/ServicesTab.test.tsx`, `frontend/src/test/servicesStore.test.ts`, plus an addition to `SettingsWindow.test.tsx`

**Interfaces:**
- **Consumes:** Task 3's routes, and `PriceInput` from piece 1.
- **Produces:**
  - **The table:** one row per service, showing title, id, charge (`per hour`, or `per <per> <unit>`), price (`—` when unpriced), source chip (`shared` or `this machine`), key chip (`key set` or `no key`), and edit and delete actions.
  - **Add and edit form:**
    - fields for id (only when adding), title, charge, unit and per (only for `unit`), price, key name, and file (default `this machine`);
    - when the service has a key name, a write-only key field with `Save key` and `Forget`.
  - **Delete** asks for confirmation, with a `forget its key too` checkbox when the service has a key.
  - **Errors:** a 409 shows the drift message with `Reload`, and a first-load failure shows `Retry`.

- [ ] **Step 1: Write the failing tests:**
  - `services tab lists services with charge and price`
  - `unpriced service shows —`
  - `add a unit service puts it to local by default`
  - `unit fields hidden for hour`
  - `key field is write-only and cleared after save`
  - `delete asks and can forget the key`
  - `drift shows reload`
  - `Settings tabs are Models, Services, Telegram, GitHub, Routine, Codespaces`
  - `load is deduplicated`
- [ ] **Step 2: Run** them with `scripts/test-web.sh`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them again, then run the full web suite and `npx tsc -b`.** Expected: PASS and clean.
- [ ] **Step 5: Commit** `feat(ui): Services tab in Settings`

### Task 10: Media prices, services on nodes, proposals and costs in the UI

**Files:**
- Modify:
  - `frontend/src/components/settings/ModelsTab.tsx` and `ProviderEditor.tsx` (or wherever the model edit row lives). Add a second row for media prices, as the spec describes.
  - `frontend/src/components/ModelDetails.tsx`. List the media prices when they are set.
  - `frontend/src/components/Proposals.tsx`. Add a `Services` section listing each service with its price and state: `new service`, or the conflict line next to the existing definition.
  - `frontend/src/components/runpanel/CostTab.tsx`. Show service lines (`pdf-parse: 340 page, $0.51`) and warnings under each node.
  - The library node's body: find where the node card shows secrets, and render `ServiceDetails` there.
- Create: `frontend/src/components/ServiceDetails.tsx`, which shows one card per declared service: title, price and key state, and when unpriced, the exact warning, a `PriceInput`, `Save price` (written to the service's own file) and `open in Settings` (opens on `services`). Inputs are locked while the run is live, using the same `isLive` as `ModelField`.
- Test: `frontend/src/test/ServiceDetails.test.tsx`, plus additions to `ModelsTab.test.tsx`, `ModelDetails.test.tsx`, `Proposals.test.tsx` and the cost tab's test

- [ ] **Step 1: Write the failing tests:**
  - `model media prices edit and save`, including a per-resolution map
  - `model details lists per image and per second`
  - `service details shows price and key state`
  - `unpriced service shows the warning and a price input`, with the exact text
  - `save price puts to the service's file`
  - `proposal lists new and conflicting services`, including the exact conflict line
  - `cost tab shows service lines and warnings`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them again, then run the full web suite and `npx tsc -b`.** Expected: PASS and clean.
- [ ] **Step 5: Commit** `feat(ui): media prices, service details, proposal services and service costs`

### Task 11: Docs

**Files:**
- Create: `docs/guide/services.md`. It covers what a service is, the two charge kinds, keys, how nodes report use, what an unpriced service does, and filing a ticket for a new kind of charge.
- Modify:
  - `docs/guide/secrets.md`: keys can also be set from Settings → Services, in the same store.
  - The run-cost guide page, if one exists (search `docs/guide` for "cost"): service costs and media prices count in the run total.
  - `CLAUDE.md` "Current work": `Prices for paid services (PR pending); next: piece 3, one budget per workflow.`

- [ ] **Step 1: Write the docs.** There is no test. The full backend and web suites must still be green.
- [ ] **Step 2: Commit** `docs: paid services and their prices`
