# Master Nodes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The owner groups canvas nodes into one box that works like a wrap function. The
Operator tests a box and publishes it to the registry as a master node, with changes inside it
going out in one proposal. Boxes nest, and clicking one drills in read-only.

**Architecture:**
- **One graph shape for both kinds of box.** An `InnerGraph` (inner nodes, inner wires, box
  inputs, box outputs) describes both:
  - an unpublished **group**: a workflow node of built-in type `group` whose config is the graph;
  - a published **master node**: a library version whose spec is a `MasterSpec` holding the
    graph, registered as `lib:<name>@<N>` like any library node.
- **Unpacked before any run.** Before scheduling, `unpack()` replaces every box, recursively, with
  its inner nodes under path ids `<box>.<inner>`. It applies the skip rule for unwired inputs, so
  the scheduler, the gates, Storage mounting, logs and costs all work unchanged on plain nodes.
- **Group and ungroup are backend edits** to the saved workflow, with endpoints the canvas calls.
- **Tests and proposals.** Tests and proposals of boxes reuse piece 2. A master proposal carries
  draft inner nodes and names for nested groups. Approving it publishes them innermost first,
  then the master node, and retypes the proposing workflow's box.

**Tech Stack:** FastAPI, pydantic v2, asyncio, aiosqlite; React + TS, React Flow, zustand, vitest.

**Spec:** `docs/superpowers/specs/2026-11-19-master-nodes-design.md`. It builds on
`docs/superpowers/specs/2026-11-19-node-registry-design.md` (pieces 1 and 2).

## Global Constraints

- **Branch and tests.**
  - Work on branch `feat/master-nodes`.
  - Run tests only through `scripts/test.sh <paths relative to backend/>` and
    `scripts/test-web.sh`. Type-check with `npx tsc -b` in `frontend/`. Run `npm run build` after
    frontend changes.
  - TDD: each test is written and seen failing before the code it covers.
- **Public repo.** No real paths, hosts or IPs in code, tests or docs.
- **Commits.** Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- **Ids and types.**
  - Path separator for inner node ids: `.`. An inner node `render` in box `b1` runs as `b1.render`.
    Its title in runs and logs is `<box title> › <inner title or id>`.
  - Built-in type name of an unpublished box: `group`.
  - Node types that may never be inside a box: `operator`, `goal`, `storage`, `loop`.
  - Node types a **tested or published** box may contain: library nodes (`lib:...`), master nodes,
    nested `group` boxes, and the built-ins `text`, `condition`, `guard`.
- **Verbatim copy.**
  - Unpacking:
    - `"<box title>: input <input> is needed for output <output>"`
    - `"a box cannot contain itself"`
  - Group refusals:
    - `"select two or more nodes"`
    - `"a tool wire crosses the selection: <edge id>"`
    - `"a loop's back wire crosses the selection: <edge id>"`
    - `"<title or id> cannot go in a box"` (for the four never-inside types)
  - Test refusal: `"<type> cannot be in a tested box: only library nodes, boxes, text, condition and guard"`
  - Library delete refusal: HTTP 409 with `{"pinned_by": [<registry names>]}`. The UI shows
    `"used inside <names>"`.
  - Canvas wording:
    - the menu's Remove becomes `Remove from canvas`;
    - the menu items `Group` and `Ungroup`;
    - a box tag `not published`;
    - a breadcrumb `<workflow name> › <box name> · read-only`, where `<box name>` is the registry
      name for a master node and the title for a group.

## Review Focus

1. **Storage through a box.** A workflow Storage node wired to a box's storage input mounts at
   the inner node after unpacking, through `storage_wiring` on the unpacked id. Pinned in Task 3.
2. **Skipping across nesting.** An unwired input of an outer box skips steps inside a nested box,
   and an output that needs it fails with the unpacking copy. Pinned in Task 1.
3. **Shared outside sources.** One outside output feeding two selected nodes becomes one box input
   with two inner targets. One inner output feeding two outside nodes becomes one box output.
   Pinned in Task 2.
4. **Gates still fire inside.** A write node inside a box still asks for approval, a python_code
   node still needs its code approved, and both show the path id `b1.<inner>`. Pinned in Task 3.
5. **Pins protect inner versions.** Deleting a version a master node pins is refused. Deleting a
   master version leaves its inner versions. Pinned in Task 4.

---

### Task 1: The inner graph and unpacking

**Files:**
- Create: `backend/app/engine/boxes.py`
- Test: `backend/tests/engine/test_boxes_unpack.py`

**Interfaces:**
- Produces, in `app/engine/boxes.py`:
  - Models:
    - `BoxInput(BaseModel)`: `name: str`, `type: PortType = "any"`,
      `targets: list[tuple[str, str]]` (inner node id, port).
    - `BoxOutput(BaseModel)`: `name: str`, `type: PortType = "any"`, `node: str`, `port: str`.
    - `InnerGraph(BaseModel)`: `nodes: list[Node]`, `edges: list[Edge]`,
      `inputs: list[BoxInput]`, `outputs: list[BoxOutput]`.
  - Constants: `SEP = "."`, `GROUP_TYPE = "group"`, `NEVER_INSIDE = {"operator", "goal", "storage", "loop"}`.
  - `class UnpackError(ValueError)`.
  - `@dataclass class Unpacked`:
    - `workflow: Workflow`
    - `inputs: dict[str, dict[str, list[tuple[str, str]]]]`: box id → input name → unpacked targets.
    - `outputs: dict[str, dict[str, tuple[str, str]]]`: box id → output name → unpacked source.
    - `skipped: set[str]`: unpacked ids left out.
  - `graph_of(node: Node, registry) -> InnerGraph | None`: the graph of a `group` node from its
    config, or of a master node type (Task 4 adds `MasterNodeType.graph`; until then only `group`).
  - `unpack(wf: Workflow, registry) -> Unpacked`. It is recursive, and a workflow with no boxes
    comes back equal.
  - `optional_inputs(graph: InnerGraph, registry) -> set[str]`: the inputs whose unwiring reaches
    no output.
- The skip rule, applied once per box:
  - wires from an unwired box input are left out;
  - an inner node that loses a wire into a port whose `Port.required` is true is skipped, and its
    outgoing wires are left out; repeat until nothing changes;
  - a node that loses a wire into a port that is not required keeps running;
  - if a box output's source is skipped, raise `UnpackError` with the copy.
- Box ids are prefixed at each level, so a nested box gives `outer.inner.render`.

- [ ] **Step 1: Write the failing tests.** Use the fake node types from
  `tests/engine/test_scheduler.py`'s `Harness`, copying the pattern into a local helper.
  - `test_a_workflow_without_boxes_is_unchanged`
  - `test_a_box_becomes_its_inner_nodes_with_path_ids_and_titles`: box `b1` titled `Render` holds
    `render`. Expect a node `b1.render` with title `Render › render`, and the outside wires
    rewired to it.
  - `test_an_unwired_input_skips_the_steps_that_need_it_but_not_optional_ports`: the reference
    chain is skipped, and the render, whose reference port is not required, stays.
  - `test_an_output_that_needs_an_unwired_input_fails`: the copy, word for word.
  - `test_skipping_spreads_into_a_nested_box` (Review Focus 2).
  - `test_optional_inputs_are_derived`: `{"reference"}` for the ComfyUI shape.
  - The self-containment check (`"a box cannot contain itself"`) lives in `unpack`, but its test
    is in Task 4: only master types can recur.
- [ ] **Step 2: Run** `scripts/test.sh tests/engine/test_boxes_unpack.py`. Expected: FAIL on the import.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `feat(engine): boxes unpack into their inner nodes, skipping what an unwired input needs`.

### Task 2: Group, ungroup and the group node type

**Files:**
- Modify: `backend/app/engine/boxes.py`
- Create: `backend/app/nodes/group.py`; register it with the built-ins.
- Create: `backend/app/api/boxes.py`; mount it in `backend/app/main.py`.
- Test: `backend/tests/engine/test_boxes_group.py`, `backend/tests/api/test_boxes_api.py`

**Interfaces:**
- Consumes: Task 1.
- Produces:
  - `group(wf: Workflow, node_ids: list[str], registry, *, title: str = "") -> tuple[Workflow, str]`.
    - It returns the new workflow and the new box id (the existing id scheme for new nodes).
    - The box sits at the selection's centre. Its title defaults to `"Group"`.
    - A Storage node in the selection stays outside, still wired.
    - Data wires that cross the selection's edge become box inputs and outputs. They are named
      after the inner port and suffixed `-2`, `-3`… on a clash. Port types come from the inner
      ports.
    - One outside output feeding several inner ports is one input. One inner output feeding
      several outside ports is one output.
    - It raises `UnpackError` with the group refusal copy.
  - `ungroup(wf: Workflow, box_id: str, registry) -> Workflow`.
    - It works on a `group` box or a master node.
    - The inner nodes come back with their own ids: a clash gets `-2`… and inner wires follow.
    - They are placed at the box's position plus their inner offsets, and wired as they were.
  - `GroupNodeType`: `name = "group"`, `Config = InnerGraph`, `ports(config)` built from
    `config.inputs` and `config.outputs`. An input is `required=False` when it is in
    `optional_inputs`. Its `run` is never called: it raises
    `RuntimeError("a group runs unpacked")`.
  - Routes, owner and Operator principals as for workflow edits:
    - `POST /api/workflows/{slug}/group`, body `{"nodes": [ids], "title": str = ""}` →
      `{"workflow": ..., "box": id}`, saved with a revision bump.
    - `POST /api/workflows/{slug}/ungroup`, body `{"node": id}` → `{"workflow": ...}`.
    - A refusal returns 400 with `{"detail": <copy>}`.

- [ ] **Step 1: Write the failing tests.**
  - `test_group_makes_one_box_with_crossing_wires_as_ports`
  - `test_a_shared_outside_source_is_one_input_and_a_shared_inner_output_is_one_output`
    (Review Focus 3).
  - `test_a_storage_node_in_the_selection_stays_outside_and_wired`
  - `test_group_refuses_tool_wires_back_wires_and_never_inside_types`: each copy, word for word.
  - `test_ungroup_puts_the_nodes_back_wired_as_they_were`: group then ungroup gives the same nodes
    and wires (ids and edge ids equal).
  - `test_group_ports_mark_optional_inputs_not_required`
  - API: `test_group_and_ungroup_routes_save_the_workflow`, and
    `test_group_route_refusal_is_a_400_with_the_copy`.
- [ ] **Step 2: Run** `scripts/test.sh tests/engine/test_boxes_group.py tests/api/test_boxes_api.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same command plus `tests/engine`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(engine): group and ungroup nodes into a box`.

### Task 3: Runs unpack their boxes

**Files:**
- Modify: `backend/app/engine/runner.py`, `backend/app/engine/graph.py` (`validate`),
  `backend/app/api/runs.py`
- Test: `backend/tests/engine/test_box_runs.py`

**Interfaces:**
- Consumes: Task 1 `unpack` and `Unpacked`, and Task 2 `GroupNodeType`.
- Produces:
  - **Every path that hands a workflow to the Scheduler unpacks it first.** That is
    `RunManager.start`, before `_goal`, `_seed` and `create_run`, and the live-edit apply path in
    `runner.py`. The run's snapshot is the unpacked workflow.
  - **`from_node` naming a box** means its entry nodes: inner nodes fed by a box input, or inner
    sources.
  - **`inputs` keyed by a box id** is translated through `Unpacked.inputs`, so one box seeds
    several inner nodes. The "exactly one node" rule applies to the caller's keys.
  - **`RunRecord.boxes`**: a new field, `dict[str, dict]`, holding the `Unpacked.inputs` and
    `.outputs` maps. Store it as a JSON column on `runs`, migrated like the others. Task 5 reads
    outputs through it.
  - **Validation.** `validate(wf, registry)` also validates `unpack(wf).workflow`.
    - An inner issue is reported on the box's node id, with the message prefixed by the inner
      path: `"b1.render: ..."`.
    - An `UnpackError` is reported as an error on the box.

- [ ] **Step 1: Write the failing tests.** They are end to end through `RunManager`, with fake
  node types.
  - `test_a_run_with_a_box_runs_its_inner_nodes_and_logs_them_by_path`: events carry `b1.render`.
  - `test_storage_wired_to_a_box_input_mounts_at_the_inner_node` (Review Focus 1).
  - `test_a_write_node_inside_a_box_still_asks_and_names_its_path` (Review Focus 4), plus the
    same check for an unapproved python_code node inside.
  - `test_inputs_for_a_box_seed_its_inner_nodes`
  - `test_validate_reports_an_inner_issue_on_the_box`
  - `test_a_live_edit_of_a_running_workflow_with_a_box_is_unpacked`
- [ ] **Step 2: Run** `scripts/test.sh tests/engine/test_box_runs.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test.sh tests/engine tests/api tests/library`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(engine): runs unpack boxes, so inner nodes keep their gates, mounts and logs`.

### Task 4: Master nodes in the library

**Files:**
- Modify: `backend/app/library/spec.py`, `backend/app/library/store.py`,
  `backend/app/library/node.py`, `backend/app/nodes/registry.py` (`register_library`),
  `backend/app/api/library.py` (`delete_version`, registry names), `backend/app/engine/boxes.py`
  (`graph_of`)
- Test: `backend/tests/library/test_master_nodes.py`

**Interfaces:**
- Consumes: Task 1 `InnerGraph`, and Task 2 `GroupNodeType.ports` (reused for a master node's
  ports).
- Produces:
  - `MasterSpec(BaseModel)`:
    - fields `kind: Literal["master"] = "master"`, `name` (slug, as `LibrarySpec.name`), `title`,
      `description`, `graph: InnerGraph`, `drafts: dict[str, LibrarySpec] = {}`;
    - `LibrarySpec` gains `kind: Literal["node"] = "node"`;
    - `LibraryVersion.spec: LibrarySpec | MasterSpec`, discriminated on `kind`. Stored versions
      without `kind` read as `"node"`;
    - a published `MasterSpec` has empty `drafts`, and no `group` or `draft:` types in its graph.
  - `MasterNodeType(NodeType)`:
    - `family = "library"`, `name = type_key`;
    - `graph: InnerGraph`, with ports as `GroupNodeType`;
    - `library()` gives the registry name, version, family and variant like `LibraryNodeType`,
      plus `"master": True` and `"inside": <count of inner nodes>`;
    - its `run` raises `RuntimeError("a master node runs unpacked")`.
  - **Registration.** `register_library` registers a `MasterNodeType` for a master version.
    `graph_of` returns its graph.
  - **Delete guard.** `delete_version` refuses with 409 `{"pinned_by": [registry names]}` when any
    master version's graph pins `lib:<name>@<version>`.
  - **Graph types.** Graph nodes may use the type `draft:<key>`, resolved from `drafts`, only
    inside tests and proposals (Tasks 5 and 6).

- [ ] **Step 1: Write the failing tests.**
  - `test_a_master_version_round_trips_and_registers_with_its_ports`
  - `test_old_versions_without_kind_still_load`
  - `test_a_run_of_a_workflow_using_a_master_node_unpacks_it`
  - `test_deleting_a_version_a_master_pins_is_refused` (Review Focus 5).
  - `test_deleting_a_master_version_leaves_its_inner_versions` (Review Focus 5).
  - `test_get_library_version_returns_the_master_graph`
  - `test_a_master_that_contains_itself_is_refused`: the unpack copy `"a box cannot contain itself"`.
- [ ] **Step 2: Run** `scripts/test.sh tests/library/test_master_nodes.py`. Expected: FAIL.
- [ ] **Step 3: Implement.** Every reader of `version.spec` that assumes a `LibrarySpec` must
  branch on `kind` or skip master versions: envs, code gate, `spends_money`, the library and
  registry APIs, `using_type`. List each one you touched in the report.
- [ ] **Step 4: Run** `scripts/test.sh tests/library tests/api tests/engine tests/nodes`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(library): master nodes are library versions holding a graph`.

### Task 5: Testing a box

**Files:**
- Modify: `backend/app/library/node_tests.py` (`TestTarget`), `backend/app/library/tester.py`
- Test: `backend/tests/library/test_box_tests.py`

**Interfaces:**
- Consumes: Tasks 1, 3 and 4.
- Produces:
  - **The target.** `TestTarget` gains `master: MasterSpec | None`, exactly one of
    spec/library/master. `TestRequest.storage` and `inputs` are keyed by box input names.
  - **The run.**
    - The tester builds the one-node workflow with node `NODE_ID` of the master's type key.
    - For a draft master, it registers `MasterNodeType(spec)` plus a `DraftNodeType` per
      `drafts` entry under `draft:<key>`, using the same overlay `types=` it uses today.
    - Inputs are keyed by `NODE_ID`, so Task 3 translates them.
    - Outputs are read through `RunRecord.boxes[NODE_ID]["outputs"]`, and the checks compare them
      as for a single node.
    - Library inner nodes in a test get the `test=True` overlay, with their test settings, test
      keys and test storage, as single-node tests do.
  - **Refusal.** A graph, at any depth, holding a type outside the tested-box set raises
    `TestError` with the copy.
  - **Approval.** `approval_needed_box(spec: MasterSpec, *, reads) -> dict | None` returns
    `{"nodes": {<inner path>: <need>}, "storage": [...]}`, where each inner need is what
    `approval_needed` gives that node's spec (drafts with `draft=True`). Any non-empty need makes
    the test wait.
  - **The page.** One line per inner node with a need: `Inside: <path> (<registry name or
    draft title>): <the single-node need text>`. These lines are never clipped.
  - **Hashing.** `spec_hash(MasterSpec)` hashes the whole spec, drafts included.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_free_box_test_runs_at_once_and_checks_its_outputs`
  - `test_a_box_with_a_keyed_inner_node_waits_and_the_page_names_the_inner_node`
  - `test_a_draft_inner_node_runs_in_the_box_test`
  - `test_a_box_with_an_llm_call_inside_is_refused`: the copy, word for word.
  - `test_storage_inputs_of_a_box_follow_test_storage`
  - `test_a_nested_group_inside_a_tested_box_runs`
- [ ] **Step 2: Run** `scripts/test.sh tests/library/test_box_tests.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test.sh tests/library tests/api/test_tests_api.py`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(library): a box is tested like a node, and its page names every inner grant`.

### Task 6: Master proposals

**Files:**
- Modify: `backend/app/library/proposals.py`, `backend/app/api/proposals.py`
- Test: `backend/tests/library/test_master_proposals.py`

**Interfaces:**
- Consumes: Tasks 2, 4 and 5.
- Produces:
  - `MasterProposal(BaseModel)`, kind `"master"`:
    - `case: Case` and `test_id: int`;
    - `spec: MasterSpec`, which may hold drafts and nested `group` nodes;
    - `family`, `variant` and `family_description`, as for node proposals;
    - `replaces: int | None`;
    - `draft_names: dict[str, RegistryNames]`: per draft key, its library name, family and
      variant;
    - `group_names: dict[str, RegistryNames]`: per nested group path, its library name, title,
      family and variant;
    - `box: str | None` and `group_nodes: list[str] | None`, at most one of them.
    - `RegistryNames`: `name`, `family`, `variant`, and `title` (for groups).
  - **Submit** runs, under `library_lock`, the node checks per draft (effect, services, RunPod
    keys, registry), then `_check_test` with `spec_hash(spec)`, then `_check_registry` for the
    master and every nested group.
  - **The page** lists:
    - the master's registry name;
    - each draft as "publishes <registry name> v<N>";
    - each nested group as "publishes <registry name> v1";
    - every inner grant, reusing Task 5's lines;
    - "In this workflow: box <id> moves to <registry name> v<N>; other workflows keep their
      version."
  - **Approve** happens under `library_lock`, in this order:
    1. publish each draft as its next version;
    2. rewrite `draft:<key>` types in the graph to `lib:<name>@<N>`;
    3. publish nested groups, innermost first, each as a `MasterSpec` v1, and replace them with
       their type keys;
    4. publish the master;
    5. in the proposing workflow, retype `box` to the new type key with config `{}`, or first
       `group(wf, group_nodes)` and then retype the new box;
    6. save the workflow.

    If any step fails, the steps already done are undone and the proposal stays pending.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_master_proposal_needs_a_passing_test_of_exactly_that_spec`
  - `test_approving_publishes_drafts_then_nested_groups_then_the_master`: versions and pins
    are checked in the published graph.
  - `test_approving_retypes_the_proposing_box_and_leaves_other_workflows`
  - `test_group_nodes_are_grouped_into_the_new_master_on_approval`
  - `test_the_page_lists_inner_grants_and_what_moves`
  - `test_a_failure_midway_undoes_what_was_published`
- [ ] **Step 2: Run** `scripts/test.sh tests/library/test_master_proposals.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test.sh tests/library tests/api`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(library): one proposal publishes a master node and the nodes changed inside it`.

### Task 7: The Operator's tools, skill and guide

**Files:**
- Modify: `backend/app/operator/mcp_server.py`, `.claude/skills/operator/SKILL.md`,
  `docs/guide/node-library.md`
- Test: `backend/tests/operator/test_mcp_server.py`, `backend/tests/operator/test_mcp_tests.py`

**Interfaces:**
- Consumes: Tasks 2, 5 and 6.
- Produces:
  - `run_test` accepts `master` in its target. Extend the schema and the description.
  - New tool `propose_master_node`, with the `MasterProposal` fields and this description:
    "Propose a master node: a box of approved nodes and their wires, with drafts for inner nodes
    you change and names for nested groups. It needs a passing test of exactly this spec. Name
    `box` (a group in this workflow) or `group_nodes` (nodes to group)."
  - New tool `get_box` (`node` id) returns a box's `InnerGraph`, whether it is a group or a
    master node. The Operator never groups nodes on the canvas itself.
  - The skill's Tests section gains a short master-nodes part:
    - test a box with `master`;
    - propose it with `propose_master_node`;
    - keep boxes small, since the owner refuses big ones and asks to split them.
  - The guide's Library section gains the same, in the owner's words.

- [ ] **Step 1: Write the failing tests** for the schemas, the tool routing and `get_box`.
- [ ] **Step 2: Run** `scripts/test.sh tests/operator`. Expected: FAIL.
- [ ] **Step 3: Implement**, then write the skill and guide text.
- [ ] **Step 4: Run** `scripts/test.sh tests/operator`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(operator): test and propose master nodes`.

### Task 8: Group, ungroup and the box on the canvas

**Files:**
- Modify:
  - `frontend/src/components/CanvasMenu.tsx`
  - `frontend/src/components/Canvas.tsx` (multi-selection)
  - `frontend/src/store/workflow.ts` (`group`, `ungroup` actions)
  - `frontend/src/api/client.ts`, `frontend/src/types.ts`
  - `frontend/src/components/nodes/BaseNode.tsx` and `NodeNotices.tsx`
  - `frontend/src/store/run.ts`, `frontend/src/store/flow.ts` (box state)
  - `frontend/src/components/LibraryView.tsx` (the `pinned_by` refusal)
- Test:
  - `frontend/src/test/CanvasMenu.test.tsx`
  - `frontend/src/test/workflowStore.test.ts`
  - `frontend/src/test/BoxNode.test.tsx` (new)
  - `frontend/src/test/LibraryView.test.tsx`

**Interfaces:**
- Consumes: Task 2 routes; Task 4 `library().master` and `inside`; Task 3 path ids in run events.
- Produces:
  - **Menu.**
    - `Group` shows when two or more nodes are selected; `Ungroup` shows on a box.
    - `Remove <kbd>Del</kbd>` becomes `Remove from canvas` (the Del key still works).
  - **Store actions.** `group(ids: string[]): Promise<void>` and `ungroup(id: string): Promise<void>`.
    - Each saves pending edits first, calls the route, and replaces the workflow with the one
      returned.
    - A 400 shows its detail in the existing issues area.
  - **The box.**
    - A box node (type `group`, or `library.master`) shows a purple border, its title, its
      registry name with `[variant][vN]` under it, and `<inside> inside`.
    - Its ports list optional inputs with `?`.
    - A `group` shows the tag `not published`.
    - Its run state is the combined state of the run events whose node id starts with `<box id>.`.
      The order is error, then running, then waiting, then done.
  - **Notices.** Besides the existing newer-version notice, a box shows `newer inside` when any
    pinned inner node has a newer version.
  - **Library view.** A 409 with `pinned_by` shows `used inside <names>`.

- [ ] **Step 1: Write the failing tests** for each item above.
- [ ] **Step 2: Run** `scripts/test-web.sh`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `scripts/test-web.sh`, `npx tsc -b` and `npm run build`. Expected: all pass.
- [ ] **Step 5: Commit** `feat(canvas): group nodes into a box, ungroup it, and see it run as one`.
  Then file eyeball tasks: the Group and Ungroup menu items; the box's look; its combined run
  state.

### Task 9: Drilling into a box

**Files:**
- Create: `frontend/src/components/BoxView.tsx`
- Modify: `frontend/src/components/Canvas.tsx`, `frontend/src/components/TopBar.tsx` (the
  breadcrumb), `frontend/src/store/workflow.ts` (`openBox`, `closeBox` and the open path)
- Test: `frontend/src/test/BoxView.test.tsx`

**Interfaces:**
- Consumes: Task 8's box node, and `get_box` data via `GET /api/workflows/{slug}/box/{node}`.
  Add that route in this task, in `backend/app/api/boxes.py`, with a backend test in
  `tests/api/test_boxes_api.py`.
- Produces:
  - **Opening.** Clicking a box (double-click on desktop, tap on the phone) opens it, following
    mockup B of eyeball preview #183. The whole canvas shows its `InnerGraph`, read-only.
  - **Read-only means:**
    - nodes can be selected, and the Inspector shows them;
    - nothing can be dragged, connected, edited or removed;
    - the menu shows no edit commands.
  - **Ports.** Box inputs show as dashed nodes on the left (`▸ <name>`, with `?` when optional),
    and outputs as dashed nodes on the right (`<name> ▸`).
  - **Breadcrumb.** It reads `<workflow name> › <box name> · read-only` and grows one step per
    nested box. Clicking an earlier step goes back to it.
  - **State.** `openPath: string[]` lives in the workflow store, and `openBox(id)` and
    `closeBox(depth)` change it. Closing returns to the canvas with its viewport unchanged.

- [ ] **Step 1: Write the failing tests:**
  - opening shows the inner nodes and the dashed ports;
  - edits are disabled;
  - the breadcrumb text, and that it grows when a nested box is opened;
  - going back.
- [ ] **Step 2: Run** `scripts/test-web.sh` and `scripts/test.sh tests/api/test_boxes_api.py`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** both suites, `npx tsc -b` and `npm run build`. Expected: all pass.
- [ ] **Step 5: Commit** `feat(canvas): open a box to see its inside, read-only, with a breadcrumb back`.
  Then file eyeball tasks: drilling in and the breadcrumb; read-only; a nested box.
