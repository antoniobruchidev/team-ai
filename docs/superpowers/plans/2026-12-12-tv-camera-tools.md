# The Operator moves the TV's camera — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** While a workflow is cast, its Operator gets four TV tools (focus a node by name, zoom out, open a box by name, go back) that move the TV's view, and `start_run` can start from a node.

**Architecture:** TeamAI keeps one camera per cast workflow (`app/tv/camera.py`: the open box path and the focused node) and counts the open `/ws/tv` feeds per workflow. Operator-only routes read "is it cast" and change the camera; the feed sends the camera to every TV of that workflow (relay and direct alike) as a new `camera` message that carries the open boxes' inner graphs and ports, since a TV cannot call the owner's box routes. The Operator's MCP server polls "is it cast", lists the TV tools only while it is, and sends `notifications/tools/list_changed` when that flips. The TV page draws the open level, zooms to the focused node and shows a last run panel beside it.

**Tech Stack:** FastAPI + asyncio (backend), the harness MCP server (JSON-RPC over stdio), React + React Flow + zustand (TV page), Vitest, pytest.

**Spec:** `docs/superpowers/specs/2026-12-12-tv-camera-tools-design.md` (read it first). Builds on `docs/superpowers/specs/2026-12-11-tv-cast-design.md`.

## Global Constraints

- Branch `feat/tv-cast`, main checkout `/media/dev/team-ai`. No merge, no push, no PR.
- Tests only through `scripts/test.sh` (backend), `scripts/test-web.sh` (frontend), `scripts/test-mobile.sh` (app). Never bare `pytest`/`vitest`. Test temp files never in `/tmp`.
- Ports: backend 7440, Vite 7441.
- Commit after every task with the message the task gives, ending `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- `CHANGELOG.md` (Keep a Changelog): one plain-language line per user-noticeable change under `## [Unreleased]`, in the same commit.
- `FILETREE.md`: run `/filetree:update` in the same commit when files are added, removed or change purpose.
- Public repo: only `example.com` hosts in code, tests and docs.
- Only the workflow's own Operator may read "is it cast" or move the camera: a principal with `kind == "operator"`, `slug == slug` and `box is None`. Everything else gets 403: the owner (desktop or phone), other workflows' Operators, box agents (operator principals with `box` set) and TV tokens. The super-operator has no workflow Operator token, so it is refused by the same rule.
- The Operator never answers Human input or Picker windows; nothing here touches them.
- Camera tools change nothing saved: not the workflow, not a run. They work in monitor mode.
- Name matching (spec): exact match ignoring case first; if none, nodes whose name contains the words; more than one fit → refused with the candidates. A node's name is its title, else its type's title.
- "Go back": clears the focus if there is one, else leaves the innermost open box; at the top with nothing focused it changes nothing and says so.
- Camera lifetime: whole view when the first feed of a workflow opens; dropped when its last feed closes.
- Edits: focused node deleted → zoom out on its level; a box on the open path deleted → top. The whole view keeps the existing refit-on-bounds policy (tv-cast spec "Framing"); a focused view moves only when the camera changes or its target disappears.
- Feed message `camera` is additive at `v: 1`; a TV page that does not know it ignores it.
- UI claims are verified by the owner through Eyeball tasks filed after the commit.

## Review Focus

1. A spoken name that differs from the title in case, spacing or a prefix ("hazard finder" for "s9a · Hazard finder + its pi…") should still find the node by "contains" → Task 1 test `test_find_contains_ignores_case_and_spacing`.
2. Two feeds for one workflow (the phone's relay and a reconnecting socket overlap) must not report "not cast" when one closes → Task 1 test `test_casting_counts_feeds`.
3. A focused node or an open box deleted while cast must not leave the TV pointing at nothing → Task 2 test `test_feed_reconciles_camera_on_edit`.
4. An Operator's poll failing (backend restarting) must not flip the tools off or spam `list_changed` → Task 3 test `test_cast_watch_keeps_state_on_errors`.
5. A TV page built before this work receiving `camera` must ignore it → Task 4 test `ignores a message type it does not know`.

---

### Task 1: Camera state and name matching (backend core)

**Files:**
- Create: `backend/app/tv/camera.py`
- Test: `backend/tests/api/test_tv_camera.py`

**Interfaces:**
- Produces:
  - `@dataclass(frozen=True) class Camera: path: tuple[str, ...] = (); focus: str | None = None` — `path` holds box ids outermost first, each relative to the box before it (as the desktop's `openPath`); `focus` is the focused node's full dotted path id (`b1.render`), always inside `path`'s innermost level.
  - `@dataclass(frozen=True) class Match: id: str; name: str; box: bool` — `id` is the full dotted path id.
  - `class CameraError(Exception): code: str; detail: dict` — codes `no_match`, `ambiguous` (detail `{"candidates": [{"id", "name"}...]}`), `not_a_box`.
  - `find(wf: Workflow, registry, name: str, *, boxes_only: bool = False) -> Match` — searches every level (descending into each box via `app.engine.boxes.graph_of`); raises `CameraError`.
  - `focus(wf, registry, name) -> Camera`; `open_box(wf, registry, name) -> Camera`; `zoom_out(cam: Camera) -> Camera`; `back(cam: Camera) -> Camera | None` (None: at the top with nothing focused).
  - `reconcile(cam: Camera, wf, registry) -> Camera` — the spec's edit rules.
  - `message(cam: Camera, wf, registry) -> dict` — `feed.msg("camera", path=[...], focus=..., boxes=[box_view(...) per open level], ports={full path id: {"inputs", "outputs"}} for the open level's inner nodes)`; reuse `app.api.boxes.box_view` and `app.tv.feed.ports_for_workflow` (prefix ids with the box key and `.`).
  - `class TvCasts` (one per app, `app.state.tv_casts`): `open(slug) -> asyncio.Queue[Camera]`, `close(slug, queue)`, `casting(slug) -> bool`, `camera(slug) -> Camera`, `set(slug, cam: Camera) -> None` (stores and puts it on every open queue of the slug; no-op when equal), `on_change(cb: Callable[[str, bool], None])` (called with the slug when its casting state flips). Last `close` of a slug drops its camera.

- [ ] **Step 1: Write the failing tests** (fixtures: a workflow with top-level nodes titled `Plan`, `Plan review`, `s9a · Hazard finder + its pick`, and a `group` box `b1` titled `Prep` holding `render` titled `Render`; build it with `app.engine.graph.Workflow` and the test registry the other API tests use)

```python
def test_find_exact_wins_over_contains(): assert find(wf, reg, "plan").id == "plan"
def test_find_contains_ignores_case_and_spacing(): assert find(wf, reg, "  hazard   FINDER ").id == "s9a"
def test_find_ambiguous_lists_candidates():
    with pytest.raises(CameraError) as e: find(wf, reg, "pla")
    assert e.value.code == "ambiguous" and {c["id"] for c in e.value.detail["candidates"]} == {"plan", "plan_review"}
def test_find_descends_into_boxes(): assert find(wf, reg, "render").id == "b1.render"
def test_focus_inside_a_box_opens_it(): assert focus(wf, reg, "render") == Camera(path=("b1",), focus="b1.render")
def test_open_box_refuses_a_plain_node():  # CameraError code "not_a_box"
def test_back_clears_focus_then_leaves_the_box():
    cam = Camera(("b1",), "b1.render"); assert back(cam) == Camera(("b1",)); assert back(Camera(("b1",))) == Camera(); assert back(Camera()) is None
def test_zoom_out_keeps_the_level(): assert zoom_out(Camera(("b1",), "b1.render")) == Camera(("b1",))
def test_reconcile_focus_deleted_zooms_out(); def test_reconcile_box_deleted_goes_to_top()
def test_message_carries_open_boxes_and_prefixed_ports():  # message(Camera(("b1",)), ...): boxes[0]["node"] == "b1", "b1.render" in ports
def test_casting_counts_feeds():
    q1, q2 = casts.open("a"), casts.open("a"); casts.close("a", q1); assert casts.casting("a"); casts.close("a", q2); assert not casts.casting("a")
def test_last_close_resets_the_camera(); def test_set_reaches_every_open_queue(); def test_on_change_fires_only_on_flips()
```

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test.sh tests/api/test_tv_camera.py`
Expected: FAIL (module `app.tv.camera` not found)

- [ ] **Step 3: Implement `backend/app/tv/camera.py`** to the interfaces above. Normalise names for matching as `" ".join(s.split()).casefold()`; a node's name is `node.title` or its type's title from the registry. No FastAPI imports except through `box_view` (move `box_view` into `app/engine/boxes.py` or a new `app/tv`-free helper if importing `app.api.boxes` would cycle; keep `GET /workflows/{slug}/box/{node}` behaving the same).

- [ ] **Step 4: Run the tests**

Run: `scripts/test.sh tests/api/test_tv_camera.py tests/api/test_boxes_api.py`
Expected: PASS

- [ ] **Step 5: Commit** — `feat(tv): camera state and node matching for the TV`

---

### Task 2: Camera routes and the feed

**Files:**
- Modify: `backend/app/api/tv.py` (feed loop: open/close casts, camera after snapshot, camera queue, reconcile on `workflow_changed`; new owner-router routes), `backend/app/main.py` (`app.state.tv_casts = TvCasts()`; quiet the casting poll in the access-log filter)
- Test: `backend/tests/api/test_ws_tv.py`, `backend/tests/api/test_tv_camera_routes.py` (create)

**Interfaces:**
- Consumes: Task 1's `TvCasts`, `Camera`, `focus`, `open_box`, `zoom_out`, `back`, `reconcile`, `message`, `CameraError`.
- Produces:
  - `GET /api/workflows/{slug}/tv/casting` → `{"casting": bool}`.
  - `POST /api/workflows/{slug}/tv/camera` body `{"action": "focus"|"open"|"zoom_out"|"back", "name": str|None}` → 200 `{"camera": {"path": [...], "focus": ...}, "changed": bool}`; 409 `{"error": "not_casting"}`; 404 `{"error": "no_match"}` / `{"error": "not_a_box"}`; 409 `{"error": "ambiguous", "candidates": [...]}`; 422 when `name` is missing for focus/open. `back` at the top answers 200 with `"changed": false`.
  - Both routes: operator principal whose slug matches only; owner, other Operators and TV tokens → 403.
  - Feed: right after `snapshot`, a `camera` message (Task 1 `message`); then one per camera change; on `workflow_changed` the feed calls `reconcile` and `tv_casts.set`.

- [ ] **Step 1: Write the failing tests**

```python
def test_casting_follows_open_feeds(client, operator_headers):  # false; open /ws/tv → true; close → false
def test_camera_routes_refuse_owner_other_operator_box_agent_and_tv_token(...)  # 403 each
def test_camera_refused_when_not_casting(...)  # 409 not_casting
def test_feed_sends_camera_after_snapshot(...)  # first three types: hello, snapshot, camera; camera == {"path": [], "focus": None, ...}
def test_focus_reaches_every_feed_of_the_workflow(...)  # two sockets; POST focus "render" → both get camera path ["b1"], focus "b1.render", boxes[0].node "b1"
def test_feed_reconciles_camera_on_edit(...)  # focus a node, delete it through the workflow PUT → feed gets camera focus None same path
def test_back_at_top_changes_nothing(...)  # 200 changed False
def test_ambiguous_name_lists_candidates(...)
def test_camera_works_in_monitor_mode(...)
def test_casting_poll_is_not_logged():  # the access filter drops GET /api/workflows/x/tv/casting, keeps POST /tv/camera
```

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test.sh tests/api/test_tv_camera_routes.py tests/api/test_ws_tv.py`
Expected: FAIL (404 routes, no camera message)

- [ ] **Step 3: Implement.** Routes on `app/api/tv.py`'s owner `router` (it is mounted behind `principal`), checking `p.kind == "operator" and p.slug == slug and p.box is None` themselves. In `tv_feed`: `cam_q = tv_casts.open(slug)` after the token check, `tv_casts.close(slug, cam_q)` in `finally`; add a `cam_t` task to the wait set like `bus_t`. Extend `QuietGesturePolls` (rename it to describe both if you like, keeping `test_access_log_filter_is_installed_once` meaningful) to drop `GET …/tv/casting`.

- [ ] **Step 4: Run the tests**

Run: `scripts/test.sh tests/api/test_tv_camera_routes.py tests/api/test_ws_tv.py tests/api/test_canvas_gestures.py tests/api/test_tv_log.py`
Expected: PASS

- [ ] **Step 5: Commit** — `feat(tv): the Operator's camera routes and camera on the TV feed`

---

### Task 3: The Operator's tools

**Files:**
- Modify: `backend/app/operator/mcp_server.py`, `.claude/skills/operator/SKILL.md`, `backend/tests/operator/test_skill_tools.py`
- Test: `backend/tests/operator/test_mcp_server.py` (or a new `test_mcp_tv.py` beside it)

**Interfaces:**
- Consumes: Task 2's routes.
- Produces:
  - `TOOLS` entries, `write=False`: `tv_focus(name)`, `tv_zoom_out()`, `tv_open_box(name)`, `tv_back()`; each calls `POST {wf}/tv/camera` and returns the route's body; `ApiError` bodies come back as tool errors as other tools do.
  - `TV_TOOLS: frozenset[str]` of those four names; `_tool_list()` leaves them out unless `self._casting`.
  - `start_run(step=False, from_node: str | None = None, only_node: bool = False)`: with `from_node`, reads the newest run id (`GET {wf}/runs?limit=1`) and posts `{"step", "from_node", "parent_run_id", "continue_downstream": not only_node}`; no earlier run → tool error `{"error": "no_earlier_run"}`.
  - Both `initialize` answers advertise `"tools": {"listChanged": True}`.
  - `CAST_POLL_S = 2.0`; after `notifications/initialized` a watcher task polls `GET {wf}/tv/casting`; when the answer differs from `self._casting` it updates it and sends `{"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}`; a failed poll keeps the last state and sends nothing. The watcher runs for every runtime (Claude Code, OpenCode, Codex), not only with the wake channel; cancelled with the other tasks when `serve` ends.

- [ ] **Step 1: Write the failing tests** (drive `HarnessMcp.serve` over in-memory streams as the existing MCP tests do, with a fake API transport)

```python
async def test_tv_tools_hidden_until_cast(): # tools/list has none of TV_TOOLS; fake casting → after one poll a list_changed notification, then tools/list has all four
async def test_list_changed_when_cast_stops()
async def test_cast_watch_keeps_state_on_errors(): # casting true, then the poll raises/500s twice → no notification, tools still listed
async def test_initialize_advertises_list_changed(): # both claude=True and claude=False
async def test_tv_focus_posts_the_name(): # POST …/tv/camera {"action": "focus", "name": "Render"}
async def test_start_run_from_a_node_uses_the_newest_run(): # posts from_node, parent_run_id, continue_downstream True; only_node → False
async def test_start_run_from_a_node_without_runs_is_an_error()
```
Add to `test_skill_tools.py`: every name in `TV_TOOLS` appears in SKILL.md's `## The TV` section, and `from_node` appears in it.

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test.sh tests/operator/`
Expected: FAIL

- [ ] **Step 3: Implement**, and write SKILL.md's `## The TV` section: the tools exist only while the owner casts this workflow; the owner names nodes as they read on the canvas; on `ambiguous` ask the owner which candidate, never guess; "back to the workflow" is repeated `tv_back` until it says nothing changed; "run from it again" is `start_run` with `from_node` (the node's id, from `get_workflow`); never answer a Human input or Picker for the owner.

- [ ] **Step 4: Run the tests**

Run: `scripts/test.sh tests/operator/`
Expected: PASS

- [ ] **Step 5: Commit** — `feat(operator): TV camera tools while the workflow is cast, and start_run from a node` (CHANGELOG Added: "While you cast a workflow, its Operator can move the TV's view: show a node and its last run, zoom out, open a box and go back." and "The Operator can run a workflow again from a node, with that node's inputs from the last run.")

---

### Task 4: The TV follows the camera

**Files:**
- Create: `frontend/src/tv/camera.ts` (zustand store), `frontend/src/tv/TvLastRun.tsx`, `frontend/src/store/boxFlow.ts`
- Modify: `frontend/src/tv/protocol.ts`, `frontend/src/tv/applyFeed.ts`, `frontend/src/tv/TvCanvas.tsx`, `frontend/src/tv/TvApp.tsx`, `frontend/src/tv/tv.css`, `frontend/src/components/BoxView.tsx` (use `boxFlow`)
- Test: `frontend/src/tv/applyFeed.test.ts`, `frontend/src/tv/TvCanvas.test.tsx`, `frontend/src/tv/TvLastRun.test.tsx` (create), `frontend/src/test/BoxView.test.tsx` (must stay green)

**Interfaces:**
- Consumes: Task 2's `camera` message.
- Produces:
  - `protocol.ts`: `CameraMessage { type: 'camera'; v: number; path: string[]; focus: string | null; boxes: BoxData[]; ports: Record<string, NodePorts> }` in `TvMessage`.
  - `camera.ts`: `useTvCamera` store `{ path: string[]; focus: string | null; boxes: BoxData[]; ports: Record<string, NodePorts>; set(m: CameraMessage): void; reset(): void }`; `applyTvMessage` sets it on `camera` and resets it on `hello`.
  - `boxFlow.ts`: `boxFlow(box: BoxData, key: string, types: Map<string, NodeTypeInfo>, ports: Record<string, NodePorts>, measured: Measured) -> { nodes: ViewNode[]; edges: Edge[] }` — the inner nodes (ids prefixed `key + '.'`), the box's port nodes and wires, moved out of `BoxView`'s `Inside` unchanged.
  - `TvLastRun({ nodeId }: { nodeId: string })`: status pill, then `Inputs` and `Outputs` with `OutputView`, from `api.nodeLastRun` (the TV's `tvData`), refetched when that node settles in the live run (as `Inspector`'s `LastRunView` does); no logs, no tool calls, no history; "No runs yet" when null.
  - `TvCanvas`: draws the workflow when `path` is empty, else `boxFlow` of the innermost open box; `focus` set → `fitView({ nodes: [{ id: focus }], padding, duration: 600, minZoom: MIN_ZOOM })` with the panel beside it; no focus → today's fit-all policy for the level.

- [ ] **Step 1: Write the failing tests**

```ts
test('ignores a message type it does not know') // applyTvMessage({type: 'mystery', v: 1}) changes no store and does not throw
test('a camera message sets the camera, and hello resets it')
test('draws the open box's inner nodes with their path ids') // TvCanvas with camera path ['b1'] renders node 'b1.render', not the top-level nodes
test('shows the last run panel only while a node is focused')
test('TvLastRun shows inputs and outputs, and no logs') // mocked api.nodeLastRun with logs → no "Log" heading
test('TvLastRun says No runs yet for a node that never ran')
```

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test-web.sh src/tv src/test/BoxView.test.tsx`
Expected: FAIL

- [ ] **Step 3: Implement.** Move the mapping out of `BoxView` first and run `src/test/BoxView.test.tsx` green before touching the TV. Panel: right of the screen, about a third of its width, large type readable from a sofa; the focused node sits in the remaining space.

- [ ] **Step 4: Run the tests and type-check**

Run: `scripts/test-web.sh src/tv src/test/BoxView.test.tsx && (cd frontend && npx tsc --noEmit -p tsconfig.app.json)`
Expected: PASS, no type errors

- [ ] **Step 5: Rebuild the TV page and commit** — `npx vite build -c vite.tv.config.ts --outDir /media/dev/team-ai/frontend/dist-tv --emptyOutDir` and `npm run build` in `frontend/`; commit `feat(tv): the TV follows the Operator's camera and shows a node's last run`

---

### Task 5: Docs, runtimes, and the owner's checks

**Files:**
- Modify: `docs/guide/mobile-app.md` (casting section), `mobile/README.md` (casting section), `FILETREE.md`

- [ ] **Step 1:** Find out from each runtime's own docs or source whether OpenCode and Codex act on `notifications/tools/list_changed`. Write the answer in the guide's casting section: with Claude Code the TV tools appear and go as casting starts and stops; with a runtime that ignores the notice, they appear when its Operator next starts while casting.
- [ ] **Step 2:** Guide text: what to say ("show me the hazard finder", "zoom out", "open Prep", "go back", "go back to that node and run from it again"); the Operator asks when a name fits several nodes; the TV stays where it was put.
- [ ] **Step 3:** Run the full suites: `scripts/test.sh`, `scripts/test-web.sh`, `scripts/test-mobile.sh`. Expected: all pass (report any flaky timing test with its name and a passing rerun).
- [ ] **Step 4: Commit** — `docs: how to steer the TV through the Operator`
- [ ] **Step 5:** File Eyeball tasks for the owner (one each): focus a node by name with its panel; focus a node inside a box; zoom out; open a box and go back twice; a name that fits two nodes makes the Operator ask; tools appear when casting starts and vanish when it stops; run from a node again.
