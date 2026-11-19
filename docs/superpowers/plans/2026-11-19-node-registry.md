# Node Registry (piece 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every library node gets a registry name `family[variant][vN]`. The Operator finds nodes by family, then variant. New nodes are proposed with a family and variant. Today's nodes are sorted into families by one Operator proposal.

**Architecture:** Library versions stay where and how they are (`data/library/<name>/v<N>.json`, type key `lib:<name>@<N>`), so no file moves and every workflow and run keeps resolving. A new index file, `data/library/registry.json`, maps each library `name` to its `{family, variant}` and holds one description per family. Node proposals carry `family`/`variant`. A new proposal kind `registry` assigns families to existing names. Read routes and Operator tools expose the registry. The canvas palette groups library nodes by family and variant. Pinning and the "newer version" notice with its `Use vN` button already exist (`frontend/src/components/nodes/NodeNotices.tsx`); this plan only relabels them.

**Tech Stack:** FastAPI + pydantic (backend), React + zustand + vitest (frontend).

**Spec:** `docs/superpowers/specs/2026-11-19-node-registry-design.md`, section "Piece 1: the registry". Pieces 2-4 are out of scope.

## Global Constraints

- Tests run only through `scripts/test.sh` (backend) and `scripts/test-web.sh` (frontend). Never bare `pytest` or `vitest`. Type check the frontend with `cd frontend && npx tsc -b`.
- Registry name display form: `family[variant][vN]`, for example `template-picker[runpod][v8]`. Family and variant are slugs with the existing `slugify` rule (`backend/app/engine/graph.py:59`): lower-case letters, digits and single hyphens.
- A (family, variant) pair belongs to exactly one library `name`. One `name` has at most one registry entry.
- Nothing in a workflow changes when a version is published. Workflows stay pinned to `lib:<name>@<N>`.
- The Operator picks family and variant names. The owner approves them with the proposal.
- Library names that have no registry entry yet show under the family `unsorted` (display only; it is never stored, and a proposal may not use it as a family).
- The repo is public: no hosts, IPs, emails, secrets or local paths in commits.
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- UI claims are checked by the owner through eyeball tasks filed after the commit. Never state a UI change works.

## Review Focus

1. **A family assigned twice in one proposal or across concurrent proposals:** two pending proposals both claim `image-render[comfyui]`. The second to be approved must fail with a clear error, not overwrite the first (test in Task 2 and Task 3).
2. **Approving the same proposal again after a crash between publish and index write:** the version exists but the index lacks the entry. Re-approval must write the entry and must not publish a second version (test in Task 2).
3. **A corrupt or missing `registry.json`:** a missing file is an empty registry. An unreadable file must not take the library down: reads return an empty registry, and writes refuse with an error instead of overwriting (test in Task 1).
4. **A `replaces` proposal whose family/variant differ from the name's entry:** refused, because changing a variant's identity is a `registry` proposal, not a node change (test in Task 2).
5. **An operator token reading the registry:** it sees every family and variant (shared nodes), but only its own workflow's proposal cases, as `/api/library` already does (test in Task 4).

---

### Task 1: The registry index

**Files:**
- Create: `backend/app/library/registry_index.py`
- Test: `backend/tests/library/test_registry_index.py`
- Modify: `backend/app/main.py:312` (wire `app.state.registry_index = RegistryIndex(settings.data_dir / "library" / "registry.json")` next to `app.state.library`)

**Interfaces:**
- Produces:
  - `class Entry(BaseModel): family: str; variant: str` (both validated as slugs, not `unsorted`)
  - `class RegistryIndex(path: Path)` with:
    - `entry(name: str) -> Entry | None`
    - `name_for(family: str, variant: str) -> str | None`
    - `families() -> dict[str, str]` (family to description)
    - `entries() -> dict[str, Entry]` (library name to entry)
    - `check(assign: dict[str, Entry], families: dict[str, str]) -> None`: raises `RegistryError` when a name already has a different entry, a (family, variant) pair is taken by another name (including twice inside `assign`), or a family used in `assign` has no description either already stored or in `families`
    - `apply(assign: dict[str, Entry], families: dict[str, str]) -> None`: `check` then an atomic write under a lock. Re-assigning a name to the entry it already has is a no-op, not an error. A family description in `families` replaces the stored one.
  - `class RegistryError(Exception)`
  - `display_name(entry: Entry | None, version: int) -> str`: `f"{family}[{variant}][v{version}]"`, or `f"unsorted[{name}][v{version}]"`. Take `name` as a keyword argument for the unsorted case.
- File format: `{"families": {"<family>": "<description>"}, "entries": {"<name>": {"family": "...", "variant": "..."}}}`, written with `tempfile.mkstemp` + `os.replace` like `LibraryStore`.

- [ ] **Step 1: Write the failing tests** in `backend/tests/library/test_registry_index.py`:
  - `test_missing_file_is_an_empty_registry`: `entries() == {}` and `families() == {}`.
  - `test_apply_then_read_back`: apply `{"runpod": Entry(family="image-render", variant="comfyui")}` with `{"image-render": "Renders images"}`. Then `entry("runpod").family == "image-render"`, `name_for("image-render", "comfyui") == "runpod"`, and a fresh `RegistryIndex` on the same path reads the same.
  - `test_pair_taken_by_another_name_refused`: after the above, applying `{"other": Entry(family="image-render", variant="comfyui")}` raises `RegistryError` matching `"image-render[comfyui] is already"`.
  - `test_same_pair_twice_in_one_apply_refused`.
  - `test_name_with_a_different_entry_refused`: re-assigning `runpod` to `pdf[x]` raises.
  - `test_same_entry_again_is_a_noop`.
  - `test_family_needs_a_description`: assigning to a new family with no description raises, matching `"needs a description"`.
  - `test_unsorted_is_not_a_family`: `Entry(family="unsorted", variant="x")` raises `ValidationError`.
  - `test_non_slug_refused`: `Entry(family="Image_Render", variant="x")` raises `ValidationError`.
  - `test_corrupt_file_reads_empty_and_refuses_writes`: write `"{not json"` to the path. `entries() == {}`, and `apply(...)` raises `RegistryError` matching `"cannot be read"`. The file still holds `"{not json"`.
  - `test_display_name`: `display_name(Entry(family="template-picker", variant="runpod"), 8) == "template-picker[runpod][v8]"`, and `display_name(None, 3, name="flux2-ref") == "unsorted[flux2-ref][v3]"`.

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test.sh tests/library/test_registry_index.py`
Expected: FAIL, `ModuleNotFoundError: app.library.registry_index`.

- [ ] **Step 3: Implement `backend/app/library/registry_index.py`** with the interfaces above, then wire it in `main.py`.

- [ ] **Step 4: Run the tests to see them pass**

Run: `scripts/test.sh tests/library/test_registry_index.py`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add backend/app/library/registry_index.py backend/tests/library/test_registry_index.py backend/app/main.py
git commit -m "feat(library): registry index of families and variants"
```

### Task 2: Node proposals carry family and variant

**Files:**
- Modify: `backend/app/library/proposals.py`: `NodeProposal` (line 101), `submit` node branch (lines 158-187), `_apply` (lines 475-522), constructor (pass the index in)
- Modify: `backend/app/main.py` (pass `registry_index` to the proposals service)
- Modify: `backend/app/operator/mcp_server.py`: the `propose_node` tool schema and `tool_propose_node` (line 617)
- Modify: test helpers that build node proposals for **new** nodes (`backend/tests/library/test_proposals*.py`, `test_library_pods.py`, and any other test that posts `kind: "node"` with `replaces` unset) so they pass `family`/`variant`/`family_description`
- Test: `backend/tests/library/test_proposals_registry.py`

**Interfaces:**
- Consumes: `RegistryIndex`, `Entry`, `RegistryError`, `display_name` from Task 1.
- Produces: `NodeProposal` gains `family: str | None = None`, `variant: str | None = None` and `family_description: str | None = Field(default=None, max_length=300)`.
  - A **new** node (`replaces is None`) must give `family` and `variant`. `family_description` is required only when the family is not in the index yet.
  - A **replacing** proposal may omit them. If it gives them, they must equal the name's entry.
  - A name with no entry may be replaced without them; it stays unsorted.
- The proposal's facts text gains `Registry: <display_name with the version the proposal would get>. ` right after `wants to ...`. For a new node, the version is `v1`. For a replacement, use the existing `latest + 1` logic.

- [ ] **Step 1: Write the failing tests** in `backend/tests/library/test_proposals_registry.py`, using the `client`/`operator` fixtures and the `_NoEnvs` pattern from `test_proposals.py`:
  - `test_new_node_without_family_refused`: 422, message contains `"family and variant"`.
  - `test_new_family_without_description_refused`: 422, message contains `"needs a description"`.
  - `test_pair_taken_refused_at_submit`: index has `image-render[comfyui]` for `runpod`, and a new node `other` claims it. 422.
  - `test_approve_writes_the_entry`: propose `name="picker"`, `family="template-picker"`, `variant="runpod"`, with a description. Approve as owner. Then `client.app.state.registry_index.entry("picker") == Entry(family="template-picker", variant="runpod")`.
  - `test_second_claim_fails_at_approval` (Review Focus 1): two pending proposals for different names claim the same pair. Approving the first succeeds. Approving the second ends `failed`, its error contains `"already"`, and no second library name is published.
  - `test_reapprove_after_crash_writes_missing_entry` (Review Focus 2): approve once, then delete the entry from `registry.json` by hand, then call `proposals._apply(row)` again. The entry is back, and `library.versions()` still has one version of the name.
  - `test_replaces_with_other_family_refused` (Review Focus 4).
  - `test_replaces_without_family_keeps_entry`.
  - `test_page_text_shows_registry_name`: the escalation text contains `Registry: template-picker[runpod][v1].`

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test.sh tests/library/test_proposals_registry.py`
Expected: FAIL (unknown fields are ignored and new nodes are accepted without a family).

- [ ] **Step 3: Implement.**
  - In `submit`, check with `registry_index.check(...)` (catch `RegistryError` and re-raise as `ProposalError`).
  - In `_apply`, call `check` before `publish_version` and `apply` after it, inside the same `library_lock` block.
  - In the idempotent "published already" branch, also `apply` the entry when it is missing.
  - Add `family`, `variant` and `family_description` to the `propose_node` tool schema (optional strings, with the description text `"Registry family and variant (slugs); required for a new node. family_description only for a new family."`) and pass them through in `tool_propose_node`.
  - Update the existing test helpers listed under Files.

- [ ] **Step 4: Run the library and operator suites**

Run: `scripts/test.sh tests/library tests/operator/test_mcp_server.py`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add -A backend
git commit -m "feat(library): node proposals name a registry family and variant"
```

### Task 3: The `registry` proposal kind (sorting today's nodes)

**Files:**
- Modify: `backend/app/library/proposals.py` (new `RegistryProposal` model, `submit` branch `kind == "registry"`, `_apply` branch)
- Modify: `backend/app/operator/mcp_server.py` (new tool `propose_registry`)
- Test: `backend/tests/library/test_proposals_registry.py` (add to it)

**Interfaces:**
- Consumes: Task 1's `RegistryIndex.check` and `apply`.
- Produces:
  - `class RegistryProposal(BaseModel)`, with fields:
    - `assign: dict[str, Entry]` (library name to entry; 1 to 200 items)
    - `families: dict[str, str] = {}` (family to description, each 1 to 300 characters)
    - `reason: str` (1 to 2000 characters)
  - Every name in `assign` must exist in the library. Otherwise refuse, saying `"<name> is not a library node"`.
  - No test is needed for this kind (spec: renaming only).
  - Stored with `kind = "registry"`, escalated like the others.
  - Page text: `wants to sort library nodes into the registry: <name> → <family>[<variant>], ...` (clip with the existing `clip` helper to fit `MAX_TEXT`; refuse with `"too many nodes to show on one page: sort fewer at once"` if the facts part alone does not fit), followed by `Why: <reason>`.
  - The MCP tool `propose_registry(assign: object, families: object, reason: string)` posts `{"kind": "registry", ...}` to `{wf}/proposals`. Its description: `"Sort existing library nodes into registry families and variants; the owner approves. assign maps a library name to {family, variant}; families gives a one-line description for each new family."`

- [ ] **Step 1: Write the failing tests:**
  - `test_registry_proposal_assigns_on_approval`
  - `test_registry_proposal_unknown_name_refused`
  - `test_registry_proposal_conflict_fails_at_approval` (the index changed between submit and approval)
  - `test_registry_proposal_page_text`: the escalation text contains `runpod → image-render[comfyui]`
  - `test_mcp_propose_registry_posts_kind_registry`, following the existing `test_mcp_server.py` pattern for `propose_node`

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test.sh tests/library/test_proposals_registry.py tests/operator/test_mcp_server.py`
Expected: the new tests fail with `unknown proposal kind 'registry'` or unknown tool.

- [ ] **Step 3: Implement** as specified.

- [ ] **Step 4: Run the tests to see them pass**

Run: `scripts/test.sh tests/library tests/operator/test_mcp_server.py`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add -A backend
git commit -m "feat(library): registry proposals sort existing nodes into families"
```

### Task 4: Reading the registry (API and Operator tools)

**Files:**
- Modify: `backend/app/library/node.py` (`LibraryNodeType.library()` gains `"family"`, `"variant"` and `"registry_name"`; the node type needs the index, so pass it through `publish_version` and the startup registration loop in `main.py:77`)
- Modify: `backend/app/api/library.py` (`list_library` rows gain the same three keys; new route `GET /library/registry`)
- Modify: `backend/app/operator/mcp_server.py` (tools `list_families`, `get_family` and `use_version`)
- Test: `backend/tests/library/test_registry_api.py`, plus additions to `backend/tests/operator/test_mcp_server.py`

**Interfaces:**
- Consumes: Task 1's `RegistryIndex` and `display_name`.
- Produces:
  - `GET /api/library/registry`, open to the owner and to operator tokens, returns:
    `{"families": [{"family": str, "description": str, "variants": [{"variant": str, "name": str, "versions": [{"version": int, "type": str, "title": str, "description": str, "registry_name": str, "approved_at": float, "why": str | None}]}]}]}`
    - families are sorted by name, with `unsorted` last;
    - variants are sorted by name;
    - versions run newest first;
    - `why` is the proposal case's `why`, shown only where `_proposal_for` allows it, else `None`;
    - `unsorted` has the description `"Library nodes not sorted into a family yet"`, and one variant per unsorted name, with `variant` = the name.
  - The library dict on `/api/nodes` and on `/api/library` rows gains `family: str | None`, `variant: str | None` and `registry_name: str`.
  - MCP tools:
    - `list_families()`: `GET /api/library/registry`, reduced to `[{family, description, variants: [{variant, latest_version, title}]}]`. Tool description: `"Start here to find a node: registry families (what a node does) with their variants."`
    - `get_family(family: string)`: that family's full entry from the same route. Unknown families raise a tool error `"no family <family>"`.
    - `use_version(id: string, version: integer)`: a graph edit like `update_node`. It sets the node's `type` to `lib:<name>@<version>` for the same library name. It refuses a node that is not a library node, and a version that does not exist (check with `GET /api/library/{name}/{version}`). Tool description: `"Move a library node of this workflow to another version of the same node (workflows never move by themselves)."`

  > **Ruling carried from the spec:** the spec says the Operator upgrades "in a proposal". The Operator already edits the graph directly in edit mode (it can remove a node and add the new version today), so a proposal here would only add an approval. `use_version` is a plain graph edit. The owner is told this at the plan handoff.

- [ ] **Step 1: Write the failing tests:**
  - `test_registry_route_groups_by_family`
  - `test_registry_route_lists_unsorted_last`
  - `test_registry_route_operator_sees_only_own_why` (Review Focus 5)
  - `test_nodes_export_has_registry_name`: the `/api/nodes` library dict has `registry_name == "image-render[comfyui][v1]"` after assignment, and `"unsorted[x][v1]"` before it
  - `test_mcp_list_families`
  - `test_mcp_get_family_unknown`
  - `test_mcp_use_version_retypes_node`
  - `test_mcp_use_version_refuses_missing_version`
  - `test_mcp_use_version_refuses_builtin_node`

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test.sh tests/library/test_registry_api.py tests/operator/test_mcp_server.py`
Expected: the new tests fail (404 on the route, missing keys, unknown tools).

- [ ] **Step 3: Implement** as specified. A registry change must show up without a restart: read the index at request time, not at registration time.

- [ ] **Step 4: Run the full backend suite**

Run: `scripts/test.sh`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add -A backend
git commit -m "feat(library): registry route and operator tools to find nodes by family"
```

### Task 5: Canvas: palette by family and variant, registry names, registry proposals

**Files:**
- Modify: `frontend/src/types.ts`: the `library` type on `NodeTypeInfo` (line 28) gains `family?: string | null; variant?: string | null; registry_name?: string`. `Proposal.kind` (line 388) gains `'registry'`.
- Modify: `frontend/src/components/Library.tsx`: the `library` family group renders sub-groups per registry family, then one entry per variant. The newest version is labelled with its `registry_name`, and older versions sit under the existing `<details>` collapse. Unsorted comes last. Search also matches `registry_name`.
- Modify: `frontend/src/components/nodes/NodeNotices.tsx`: the older-version notice reads `` `${registry_name} (latest v${latest})` `` and keeps the `Use v${latest}` button.
- Modify: `frontend/src/components/Proposals.tsx`:
  - `what()` returns `sort library nodes into the registry` for `kind === 'registry'`;
  - a registry proposal shows a list of `name → family[variant]` rows, plus the new family descriptions and the reason, instead of the node facts;
  - a node proposal gains a `Registry` fact row showing `family[variant]`.
- Test: `frontend/src/test/Library.test.tsx`, `NodeNotices.test.tsx`, `Proposals.test.tsx` (add cases)

**Interfaces:**
- Consumes: the API fields from Task 4 and the `registry` proposal body from Task 3 (`assign`, `families` and `reason`).

- [ ] **Step 1: Write the failing tests:**
  - `Library.test.tsx`, `groups library nodes by registry family then variant`: two variants of `template-picker` plus one unsorted node. The family headings appear in that order, and the item label is `template-picker[runpod][v8]`.
  - `Library.test.tsx`, `search matches a registry name`.
  - `NodeNotices.test.tsx`, `older version notice shows the registry name`.
  - `Proposals.test.tsx`, `registry proposal lists each node and its new family`.
  - `Proposals.test.tsx`, `node proposal shows its registry family and variant`.

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test-web.sh src/test/Library.test.tsx src/test/NodeNotices.test.tsx src/test/Proposals.test.tsx`
Expected: the new cases fail.

- [ ] **Step 3: Implement** as specified.

- [ ] **Step 4: Run the web suite and the type check**

Run: `scripts/test-web.sh` then `cd frontend && npx tsc -b`
Expected: all pass, no type errors.

- [ ] **Step 5: Commit**

```bash
git add -A frontend
git commit -m "feat(canvas): library palette by registry family and variant"
```

### Task 6: Tell the Operator and the owner

**Files:**
- Modify: `.claude/skills/operator/SKILL.md`: a short **Registry** section placed before the library proposal text:
  - find nodes with `list_families`, then `get_family`;
  - a new node needs `family`/`variant` (and `family_description` for a new family), and the slugs describe what the node does, then which service or flavour;
  - unsorted nodes are sorted with `propose_registry`, many at once;
  - `use_version` moves a workflow's node to another version; nothing moves by itself.
  (The full skill rewrite is piece 4. Do not restructure the file.)
- Modify: `docs/guide/node-library.md`: a "Registry names" section covering the format, pinning, the `unsorted` family and how sorting is approved.

- [ ] **Step 1: Write both sections.** Check that every tool name and field name matches Tasks 2-4 exactly: `list_families`, `get_family`, `use_version`, `propose_registry`, `family`, `variant`, `family_description`.

- [ ] **Step 2: Run the full suites once more**

Run: `scripts/test.sh` and `scripts/test-web.sh`
Expected: all pass.

- [ ] **Step 3: Commit**

```bash
git add .claude/skills/operator/SKILL.md docs/guide/node-library.md
git commit -m "docs: the node registry for the Operator and the owner"
```
