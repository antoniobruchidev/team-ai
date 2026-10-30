# Workflow Rename Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rename a workflow from either workflow menu, moving everything keyed on its slug to the slug of the new name.

**Architecture:** Each store gets one rename helper: the run database (one transaction), tickets, library versions and the in-memory replies. A new owner-only route, `POST /workflows/{slug}/rename`, checks what the spec refuses and holds the Operator's start lock. It writes the new file, moves the database rows, runs the other helpers (collecting `warnings`), and deletes the old file. The frontend adds `renameWorkflow` and a `Rename…` item after `Delete…` in both menus.

**Tech Stack:** Python 3.13, FastAPI, aiosqlite (backend); React, TypeScript, Vitest (frontend).

**Spec:** `docs/superpowers/specs/2026-10-30-workflow-rename-design.md`

## Global Constraints

- Tests run only through `scripts/test.sh` (backend, paths relative to `backend/`) and `scripts/test-web.sh` (frontend). Never bare `pytest` or `vitest`.
- The route is owner only: `Depends(require_owner)`, as `DELETE /workflows/{slug}`.
- Liveness refusal: 409 `"stop the operator and the run first"` when `operator.is_running(slug)` or `slug in run_manager.live_by_slug()`.
- Leftover-history refusal: 409 `"a deleted workflow with that name left its history; pick another name"`.
- Tables moved: `runs`, `memory`, `workflow_settings`, `operator_sessions`, `wake_queue`, `telegram_messages`, `escalations`, `write_approvals`, `proposals`, and the `telegram_state` row `last_selected` when its value is the old slug.
- `runs.workflow_snapshot` is never rewritten.
- Toasts (exact): `Stop the operator and the run before renaming the workflow.` / `A workflow named "<name>" already exists.` / `Could not rename the workflow: <message>` / `"<name>" is a shipped example and cannot be renamed.`
- Prompt (exact): `window.prompt('New name of the workflow', <current name>)`.
- UI claims are filed as eyeball tasks after the commit, never claimed as working.

## Review Focus

1. **A rename to a name that differs only in case or punctuation** (`Combo fees` to `Combo Fees`, same slug): only `name` changes, revision bumps, nothing moves, no 409 for "slug taken". Task 2, `test_rename_same_slug_changes_only_the_name`.
2. **The new slug has history from a deleted workflow:** 409, and neither slug's rows change. Task 2, `test_rename_refuses_a_slug_with_leftover_history`.
3. **The database step fails:** the new file is gone, the old file and rows are untouched, 500. Task 2, `test_rename_rolls_back_the_new_file_when_the_database_fails`.
4. **A later helper fails** (tickets folder unreadable): the rename stands and `warnings` names it. Task 2, `test_rename_reports_a_failed_step_as_a_warning`.
5. **A user copy shadowing a shipped example:** 400, nothing moves. Task 2, `test_rename_refuses_examples_and_their_copies`.

---

### Task 1: Rename helpers in the stores

**Files:**
- Modify: `backend/app/store/runs.py` (two methods on `RunStore`)
- Modify: `backend/app/store/tickets.py` (one method on `TicketStore`)
- Modify: `backend/app/library/store.py` (one method on `LibraryStore`)
- Modify: `backend/app/operator/replies.py` (one method on `ReplyService`)
- Modify: `backend/app/operator/service.py` (a public lock accessor)
- Test: `tests/store/test_runs.py`, `tests/store/test_tickets.py`, `tests/library/test_store.py`, `tests/operator/test_replies.py`

**Interfaces:**
- Produces:
  - `RunStore.slug_has_rows(slug: str) -> bool`: true when any moved table has a row with `workflow_slug = slug`. `telegram_state` doesn't count.
  - `RunStore.rename_workflow(old: str, new: str) -> None`: one transaction, `@_serialized`. `UPDATE ... SET workflow_slug = new WHERE workflow_slug = old` on every moved table, plus `telegram_state` `last_selected` when its value is `old`. Then a single `commit()`; on any exception, `rollback()` and re-raise.
  - `TicketStore.rename_workflow(old: str, new: str) -> list[int]`: under `self._lock`. Every readable ticket with `workflow == old` gets `workflow = new`, and `filed_by == f"operator:{old}"` becomes `f"operator:{new}"`. Saved with `_save`, body untouched. Returns the changed ids. Unreadable tickets are skipped. A missing folder returns `[]`.
  - `LibraryStore.rename_proposer(old_by: str, new_by: str) -> int`: under `self._lock`. Every `v<N>.json` whose `proposed_by == old_by` is rewritten with `new_by`, all other fields equal, written to a temp file in the same folder and `os.replace`d. Returns the count.
  - `ReplyService.rename(old: str, new: str) -> None`: moves `_replies[old]` and `_causes[old]` to `new`. If `new` already has entries, they're replaced.
  - `OperatorService.lock(slug: str) -> asyncio.Lock`: returns `self._lock(slug)`.

- [ ] **Step 1: Write the failing tests.**
  - `test_runs.py`:
    - `test_rename_workflow_moves_every_table`: seed one row per moved table for `old`, and `last_selected = "old"`. Use the store's existing insert methods where they exist; otherwise raw `db.execute`. After `rename_workflow("old", "new")`, every table has zero rows for `old` and the same count for `new`, `tg_state_get("last_selected") == "new"`, and a run's `workflow_snapshot` is byte-equal to before.
    - `test_rename_workflow_leaves_other_last_selected`: `last_selected = "other"` stays `"other"`.
    - `test_slug_has_rows`: false on an empty store; true after one `memory_set("new", "k", 1)`.
    - `test_rename_workflow_rolls_back_on_error`: monkeypatch so the third `UPDATE` raises. Afterwards all rows are still under `old`.
  - `test_tickets.py`, `test_rename_workflow_rewrites_headers_only`:
    - file two tickets for `old` and one for `other`;
    - `rename_workflow("old", "new")` returns both ids of `old`;
    - each now reads `workflow == "new"` and `filed_by == "operator:new"`, with revisions equal to before;
    - the `other` ticket is unchanged.
  - `tests/library/test_store.py`, `test_rename_proposer`: three versions, two by `operator:old` and one by `owner`. `rename_proposer("operator:old", "operator:new") == 2`, and the `owner` one is unchanged. Each rewritten version keeps its `version`, `spec` and `approved_at`.
  - `test_replies.py`, `test_rename_moves_replies_and_causes`: after `add("old", ...)` and `note_cause("old", "owner")`, `rename("old", "new")`. Then `list("new")` holds the reply, `list("old") == []`, and `pending_causes("new") == {"owner"}`.

- [ ] **Step 2: Run them.** `scripts/test.sh tests/store tests/library/test_store.py tests/operator/test_replies.py -q`. Expected: the new tests fail with `AttributeError`; the rest pass.

- [ ] **Step 3: Implement** the interfaces above. For `rename_workflow`, check that every table name is in the module-level tuple `_SLUG_TABLES`, which `slug_has_rows` shares.

- [ ] **Step 4: Run the suite.** `scripts/test.sh -q`. Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add backend/app/store/runs.py backend/app/store/tickets.py backend/app/library/store.py backend/app/operator/replies.py backend/app/operator/service.py backend/tests
git commit -m "feat(store): rename helpers that move a workflow's rows, tickets, library credit and replies"
```

### Task 2: The rename route

**Files:**
- Modify: `backend/app/api/workflows.py` (a `RenameRequest` model beside `CreateRequest`, and the route after `delete_workflow`)
- Test: `tests/api/test_workflows_api.py`

**Interfaces:**
- Consumes: everything Task 1 produces, plus `WorkflowStore.save/delete/_exists/load/list` and `TokenStore.revoke_operator`. The operator root comes from `OperatorService._work_dir(slug)`; add a public `work_dir(slug) -> Path` beside `lock` in Task 1's file if you prefer. Ruling: that's allowed.
- Produces: `POST /api/workflows/{slug}/rename`, body `{"name": str}`. 200 answers `{"workflow": <doc under the new slug>, "warnings": [str, ...]}`. Ruling: the spec's `warnings` needs a wrapper, so the answer is not the bare doc that `POST /workflows` returns.

The route, in order:

1. Find the row in `workflow_store.list()`. 404 if absent. 400 `"a shipped example cannot be renamed"` when `source == "example"` or `has_example`.
2. `new = slugify(body.name)`. 422 when it's empty.
3. Inside `async with state.operator.lock(slug)`, check the liveness rule (409). It also answers 409 with the same message when `slug in state.voice_busy`. That is the voice guard the spec asks for; the run manager has none, so a run started in the window is a residual for the PR body. Then:
   - When `new == slug`: save with `name` changed and the revision bumped, publish `workflow_changed` on the bus as `put_workflow` does, and return. `warnings` is `[]`.
   - When `new != slug`:
     1. 409 `"workflow already exists"` if `_exists(new)`.
     2. 409 with the leftover-history message if `await run_store.slug_has_rows(new)`.
     3. Save the loaded workflow with `slug = new`, `name = body.name.strip()` and the revision bumped.
     4. `await run_store.rename_workflow(slug, new)`. On an exception, delete `<new>.json` and raise 500 `"rename failed; nothing was renamed"`.
     5. Steps 3 to 7 of the spec, each in its own `try`. On an exception, log `"rename %s -> %s: %s failed"` and append a warning. The warnings are `"tickets still name <old>"`, `"library versions still credit operator:<old>"`, `"the Operator's folder <path> was not renamed"` and `"the old Operator token could not be revoked"`. Replies can't fail. The work folder moves with `Path.rename` only when the old one exists and the new one doesn't.
     6. Delete `<old>.json`.

- [ ] **Step 1: Write the failing tests** in `tests/api/test_workflows_api.py`. Use the `api` fixture and `_wf`, and reach stores through `api.app.state`.
  - `test_rename_moves_the_workflow_and_its_history`:
    - `_wf(api, "Combo fees")`;
    - seed `memory_set("combo-fees", "k", 1)` and file a ticket for `combo-fees` (run through the app's loop, the way other tests in the file await stores);
    - rename to `"Condo fees"`.
    - Expect: 200, `workflow.slug == "condo-fees"`, `workflow.name == "Condo fees"` and `warnings == []`.
    - Then `GET /api/workflows/combo-fees` is 404, `GET /api/workflows/condo-fees` is 200, the memory key is under `condo-fees`, and the ticket's `workflow == "condo-fees"`.
  - `test_rename_same_slug_changes_only_the_name`: `"Flow"` to `"FLOW"`. 200, slug `flow`, name `FLOW`, revision is the old one plus 1.
  - `test_rename_refuses_live_workflows`: monkeypatch `api.app.state.operator.is_running` to return True. Expect 409 with detail `"stop the operator and the run first"`, and the file is still under the old slug.
  - `test_rename_refuses_while_voice_is_busy`: `api.app.state.voice_busy.add("flow")`. Renaming gives 409.
  - `test_rename_refuses_a_taken_name`: two workflows; renaming one to the other's name gives 409.
  - `test_rename_refuses_a_slug_with_leftover_history`: `memory_set("new-one", "k", 1)` with no workflow `new-one`. Renaming `flow` to `"New one"` gives 409 with the leftover message. `flow` still exists, and the memory row is still under `new-one`.
  - `test_rename_refuses_an_empty_name`: `"!!!"` gives 422.
  - `test_rename_refuses_examples_and_their_copies`: give the `settings` fixture an `examples` folder holding `ex.json`, the same way an existing test does. If none does, write one into the folder that `WorkflowStore(examples=...)` reads in `create_app`. Renaming `ex` gives 400. Saving a user copy (`PUT`) and renaming it also gives 400.
  - `test_rename_is_for_the_owner_only`: with an operator token, as `test_import_is_for_the_owner_only` does, the answer is 403.
  - `test_rename_rolls_back_the_new_file_when_the_database_fails`: monkeypatch `run_store.rename_workflow` to raise. Expect 500, `condo-fees.json` doesn't exist, and `combo-fees` still loads.
  - `test_rename_reports_a_failed_step_as_a_warning`: monkeypatch `tickets.rename_workflow` to raise `OSError`. Expect 200, and `warnings == ["tickets still name combo-fees"]`.

- [ ] **Step 2: Run them.** `scripts/test.sh tests/api/test_workflows_api.py -q`. Expected: the new tests fail with 404 or 405 (no route).

- [ ] **Step 3: Implement** the route as listed above.

- [ ] **Step 4: Run the suite.** `scripts/test.sh -q`. Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add backend/app/api/workflows.py backend/app/operator/service.py backend/tests/api/test_workflows_api.py
git commit -m "feat(api): rename a workflow in place, moving everything keyed on its slug"
```

### Task 3: The menu item, the guide and the followup

**Files:**
- Modify: `frontend/src/api/client.ts` (`renameWorkflow`)
- Modify: `frontend/src/components/workflowActions.ts` (`renameWorkflow`)
- Modify: `frontend/src/components/CanvasMenu.tsx` and `frontend/src/components/WorkflowPicker.tsx` (the item, right after `Delete…`)
- Modify: `docs/guide/setup-and-run.md`, `docs/superpowers/followups.md`
- Test: `frontend/src/test/workflowActions.test.ts`, `frontend/src/test/CanvasMenu.test.tsx`, `frontend/src/test/WorkflowPicker.test.tsx`

**Interfaces:**
- Consumes: Task 2's route and answer.
- Produces:
  - `api.renameWorkflow(slug: string, name: string): Promise<{ workflow: Workflow; warnings: string[] }>`, which POSTs `/api/workflows/${enc(slug)}/rename`.
  - `renameWorkflow(slug: string): Promise<void>` in `workflowActions.ts`:
    1. Read `api.workflows()` to find the row; with none, it returns.
    2. On an example or a copy of one, it shows the example toast and stops.
    3. It prompts, prefilled with the row's name. Cancel, blank or an unchanged trimmed name returns.
    4. It calls the API.
    5. On success, when the slug changed, it moves `localStorage` `harness.heard.<old>` to `harness.heard.<new>`, inside try/catch.
    6. When `warnings` is non-empty, it shows them in one `window.alert`, joined by newlines.
    7. Then `openWorkflow(workflow.slug)`.
    8. Error toasts follow Global Constraints. A 409 whose detail is the liveness message gets the "Stop the operator…" toast. Any other 409 gets "A workflow named…".

- [ ] **Step 1: Write the failing tests.**
  - In `workflowActions.test.ts` (add `renameWorkflow` to the mocked `api`):
    - `Rename asks with the current name and opens the new slug`: rows `[row('combo')]`, the prompt returns `'Condo'`, and the API resolves `{ workflow: { ...WF, slug: 'condo' }, warnings: [] }`. Expect the prompt called with `('New name of the workflow', 'COMBO')`, the API with `('combo', 'Condo')`, and `nav.go('/?workflow=condo')`.
    - `Rename moves the heard list`: set `harness.heard.combo` to `'["1:1"]'` before. Afterwards `harness.heard.condo` holds it and `harness.heard.combo` is null.
    - `Rename does nothing on cancel, blank or the same name`: no API call.
    - `Rename refuses an example`: `row('ex', { source: 'example' })` gives the example toast, no prompt and no API call.
    - `Rename shows warnings before opening`: the alert is called with `'tickets still name combo'`, then `nav.go`.
    - `Rename toasts a live workflow and a taken name`: two 409 `ApiError`s, with the detail `'stop the operator and the run first'` and then `'workflow already exists'`. Expect the two toasts.
  - In `CanvasMenu.test.tsx` and `WorkflowPicker.test.tsx`: the menu item right after `Delete…` reads `Rename…`, and clicking it calls `renameWorkflow` with the current slug. Mock `workflowActions` the way these files already mock `deleteWorkflow`.

- [ ] **Step 2: Run them.** `scripts/test-web.sh src/test/workflowActions.test.ts src/test/CanvasMenu.test.tsx src/test/WorkflowPicker.test.tsx`. Expected: the new tests fail.

- [ ] **Step 3: Implement** the interfaces and both menu items, copying the markup of the `Delete…` item next to it.

- [ ] **Step 4: Docs.**
  - `docs/guide/setup-and-run.md`, beside the `Delete…` description: one short paragraph on `Rename…`. It moves everything (runs, memory, settings, the Operator's conversation, tickets, proposals). It needs the Operator stopped and no run live. Examples can't be renamed, and old links stop working.
  - `docs/superpowers/followups.md`: remove the "Rename from the UI" item. If the Workflows section is then empty, remove its heading too.

- [ ] **Step 5: Run both suites.** `scripts/test-web.sh` and `scripts/test.sh -q`. Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add frontend/src docs/guide/setup-and-run.md docs/superpowers/followups.md
git commit -m "feat(web): Rename… in both workflow menus"
```

- [ ] **Step 7: Eyeball tasks** (local session only, after the commit), feature `workflow-rename`, one claim each:
  - The canvas menu shows `Rename…` after `Delete…`, and renaming a scratch workflow reloads at `?workflow=<new slug>` with the new name in the top bar.
  - The top-bar picker's `Rename…` does the same.
  - After renaming a workflow with runs, the run history lists the same runs as before.
  - With the Operator running, `Rename…` shows the "Stop the operator…" toast and nothing changes.
