# Test Storage Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A node test can run a node that has Storage ports. A port the Operator names reads one
of this workflow's real Storage folders, read-only, and only after the owner approves that test.
Every other Storage port gets a scratch folder that is thrown away. The results list what the node
wrote there.

**Architecture:** A test run is a one-node run with no wires, so `ctx.storage_mounts` finds
nothing and the run fails with `storage <port>: not mounted`. The Tester resolves the mounts
itself, in a new `app/library/test_storage.py`:

- a named port gets the Storage node's real folder, re-checked as the runner checks it, and always
  read-only;
- any other port gets a fresh scratch folder.

Both reach the node through a new `LibraryNodeType.storage_override`. When the override is set,
the node uses it instead of `ctx.storage_mounts`.

A test that names any Storage node waits for the owner. The approval page and the canvas card
name each port, the folder it reads, and the Storage node it comes from.

**Tech Stack:** FastAPI, pydantic v2, asyncio, React + TS, vitest.

**Spec:** This plan's Design section below, decided in conversation on 2026-11-19 (the owner
chose option 2). It builds on `docs/superpowers/specs/2026-11-19-node-registry-design.md` (node
tests) and on the local services work on this branch.

## Design (owner's decisions)

- A test never writes into real storage. A read-write port in a test always gets a scratch folder.
- Real storage is readable in a test only for ports the Operator names, and only once the owner
  approves that test, having seen which folder each port reads. Read access lets a draft send file
  contents back to the Operator through its outputs and log, so it is a grant, like `lan` and
  `host_ports`.
- A test that names no Storage node gets scratch folders only, and its storage adds nothing to
  the approval rule.

## Global Constraints

- Work on branch `feat/local-services`, in the checkout that holds it. Never commit the worktree
  symlinks.
- Tests only through `scripts/test.sh <paths relative to backend/>` and `scripts/test-web.sh`.
  Types: `npx tsc -b` in `frontend/`. After frontend changes: `npm run build`.
- The repo is public: no real paths, hosts or IPs in code, tests or docs. Tests use `tmp_path`.
- A test never mounts real storage writable.
- A named Storage node must be in the test's own workflow (`slug`). Its folder goes through the
  same checks the runner makes before mounting: `refused_reason`, the managed folder staying under
  `data_dir/storage`, the folder existing, and the Storage node's own code texts being approved.
- Verbatim copy:
  - refusal of an unknown port: `"<title> has no Storage port <port>"`
  - refusal of an unknown node: `"<id> is not a Storage node of this workflow"`
  - the approval page line: `"Reads your files: <port> ← <storage title or id> (<where>), read-only. "`.
    `<where>` is `managed folder` for a managed Storage node and `a folder you chose` for a
    folder one. The path itself is never shown.
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **A named port backed by a read-write Storage node** is mounted read-only in the test. Pinned
   in Task 1.
2. **The scratch folder is deleted however the test ends**: passed, failed, error, a cancel or a
   restart. `recover()` at startup removes leftover scratch folders. Pinned in Task 2.
3. **A Storage node whose own config is not approved, or whose folder was swapped for a symlink**,
   is refused, as the runner refuses it. Pinned in Task 1.
4. **A scratch write that goes over the scratch cap** fails the node with the existing Storage cap
   message. Covered because scratch mounts are ordinary `StorageMount`s with
   `cap_bytes = SCRATCH_CAP_GB`; Task 1 asserts the cap.
5. **A test of an approved library version with Storage ports** gets the same treatment as a
   draft. Pinned in Task 2.

---

### Task 1: Resolving a test's Storage

**Files:**
- Create: `backend/app/library/test_storage.py`
- Test: `backend/tests/library/test_test_storage.py`

**Interfaces:**
- Produces:
  - `SCRATCH_CAP_GB = 1`, `SCRATCH_LIST_MAX = 50`.
  - `@dataclass(frozen=True) class StorageRead`, with fields `port: str`, `storage_id: str`,
    `title: str` and `kind: str` (`"managed"` or `"folder"`).
  - `resolve_storage(*, spec: LibrarySpec, named: dict[str, str], workflow: Workflow, registry,
    settings, code_gate, scratch_root: Path, title: str) -> tuple[list[StorageMount], list[StorageRead]]`.
    - It raises `TestError` with the copy above.
    - Each named port becomes a read-only `StorageMount` on the real folder, with
      `inside=f"/storage/{port}"`.
    - Each storage port that is not named becomes a writable `StorageMount` on
      `scratch_root/<port>` (created), with `cap_bytes=SCRATCH_CAP_GB * 1024**3` and
      `kind="managed"`.
    - Reuse the runner's checks: move the per-wire part of `RunContext.storage_mounts` in
      `backend/app/engine/runner.py` into a shared function both call. Do not copy it.
  - `scratch_listing(mounts: list[StorageMount]) -> dict[str, list[dict]]`: for each writable
    mount, the files under it as `{"name": <relative path>, "size": int}`. Sorted, at most
    `SCRATCH_LIST_MAX` per port, plus `{"more": n}` when there are more. Symlinks are not followed.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_named_port_reads_the_real_folder_read_only`: the Storage node has `access: read-write`,
    and the mount comes back with `writable is False` (Review Focus 1).
  - `test_an_unnamed_port_gets_a_scratch_folder_with_the_scratch_cap`.
  - `test_an_unknown_port_or_node_is_refused`: both copy strings.
  - `test_an_unapproved_storage_node_is_refused`.
  - `test_a_folder_swapped_for_a_symlink_is_refused` (Review Focus 3).
  - `test_scratch_listing_lists_written_files_and_caps_the_list`.
- [ ] **Step 2: Run** `scripts/test.sh tests/library/test_test_storage.py`. Expected: FAIL on the import.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the tests, then `tests/engine tests/nodes` (the runner refactor). Expected: PASS.
- [ ] **Step 5: Commit**, with the message `feat(library): a test resolves its Storage, real folders read-only and scratch for the rest`.

### Task 2: Tests run with their Storage

**Files:**
- Modify: `backend/app/library/node.py`, `backend/app/library/node_tests.py` (`TestRequest`),
  `backend/app/library/tester.py`, `backend/app/store/runs.py` (a `written` column, migrated like
  `granted`)
- Test: `backend/tests/library/test_tester.py`, `backend/tests/library/test_node.py`

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - `TestRequest.storage: dict[str, str] = {}`, which maps a port to a Storage node id.
  - `LibraryNodeType.storage_override: list[StorageMount] | None = None`. When it is not None,
    `run` uses it instead of `ctx.storage_mounts`.
  - The Tester:
    - `submit` resolves the Storage once, to validate it, and raises `TestError` before anything
      is stored. It then removes that scratch folder.
    - `approval_needed(spec, draft=, reads=)` adds `need["storage"] = [asdict(r) for r in reads]`,
      and any read makes the test wait.
    - `_approval_text` adds one unclipped line per read (copy above).
    - `_start` resolves again at run time, into
      `scratch_root = settings.data_dir / "test-scratch" / str(test_id)`.
      - For a draft, it sets `draft.storage_override`.
      - For a library target, it uses the `test=True` overlay type, with `storage_override` set.
        The overlay already exists for local services; it is now built whenever the spec has
        storage ports or local services.
    - When the test ends, however it ends, the result records
      `written = scratch_listing(mounts)`, and then `scratch_root` is removed.
    - `recover()` removes the whole `test-scratch` folder.
  - A test record has `written: dict | None`.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_test_with_unnamed_storage_runs_at_once_and_lists_what_it_wrote`: a draft writes
    `out.png` to `/storage/frames`, and `get` shows `written == {"frames": [{"name": "out.png", "size": ...}]}`.
    After the test, the scratch folder is gone.
  - `test_a_test_reading_real_storage_waits_and_the_page_names_it`: the escalation text contains
    the read line.
  - `test_the_scratch_folder_goes_when_the_test_errors` (Review Focus 2), and
    `test_recover_removes_leftover_scratch`.
  - `test_a_library_version_test_gets_its_storage` (Review Focus 5).
  - `test_unknown_storage_port_is_refused_before_storing`.
- [ ] **Step 2: Run** `scripts/test.sh tests/library/test_tester.py`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test.sh tests/library tests/api/test_tests_api.py tests/engine`. Expected: PASS.
- [ ] **Step 5: Commit**, with the message `feat(library): tests run nodes with Storage ports; real folders only with the owner's yes`.

### Task 3: API, Operator tool, skill and canvas

**Files:**
- Modify: `backend/app/api/tests.py`, `backend/app/operator/mcp_server.py`,
  `.claude/skills/operator/SKILL.md`, `docs/guide/node-library.md`
- Modify: `frontend/src/components/Proposals.tsx`, `frontend/src/components/TestResults.tsx`,
  `frontend/src/types.ts`
- Test: `backend/tests/api/test_tests_api.py`, `backend/tests/operator/test_mcp_server.py`, and the
  frontend tests that cover `Proposals` and `TestResults`

**Interfaces:**
- `POST /api/workflows/{slug}/tests` accepts `storage`.
- `GET /api/tests?status=waiting` rows carry
  `storage_reads: [{port, storage_id, title, kind}]`. Test records carry `written`.
- The MCP `run_test` gains `storage` (object, port to Storage node id). Its description: "Storage
  ports you name read that Storage node of this workflow, read-only, after the owner approves;
  every other Storage port gets an empty scratch folder, listed in `written` and then deleted."
- Skill, Tests section: name a read port's Storage node in `storage` when the node needs real files.
  Expect the owner's approval. What the node writes goes to scratch and is listed in `written`;
  nothing is saved.
- Canvas:
  - The waiting test card shows `Reads your files: <port> ← <title> (<where>), read-only` per read.
  - `TestResults` shows the `written` files per port, with names and sizes.

- [ ] **Step 1: Write the failing tests** for each item, backend first, then frontend.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement**, then write the skill and docs text.
- [ ] **Step 4: Run** `scripts/test.sh`, `scripts/test-web.sh`, `npx tsc -b` and `npm run build`. Expected: all pass.
- [ ] **Step 5: Commit**, with the message `feat(canvas): a test's Storage reads wait for you and its scratch files show in the results`.
  Then file eyeball tasks for the waiting card line and the written-files list.
