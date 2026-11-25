# Body Moves Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The owner teaches TeamAI full-body moves by showing them to the desktop webcam, links each to a canvas function per place (desktop now, mobile app later), and controls the canvas with them on the GPU.

**Architecture:** The backend stores moves (skeleton points only), links and "not a move" recordings behind the owner identity layer, and refuses "start gestures" until Pause and Resume are linked. In the browser, one tracker runs MediaPipe Pose + Hand on the GPU (CPU fallback). A pure feature extractor and template matcher recognise the owner's moves, and a move controller turns matches into function actions, applied to the canvas through the existing gesture applier. Settings gets a Moves tab to record, show, link and delete.

**Tech Stack:** FastAPI, React, TypeScript, React Flow, `@mediapipe/tasks-vision` 0.10.32 (already pinned), pytest, Vitest.

**Spec:** `docs/superpowers/specs/2026-11-25-body-moves-design.md`. It builds on PR #48 (branch `spec/canvas-gestures`): read `docs/guide/gestures.md` and the module headers of `frontend/src/gestures/recognizer.ts`, `useCameraGestures.ts`, `canvasActions.ts` and `frontend/src/components/CanvasGestures.tsx` first.

## Global Constraints

- Everything in #48 stays: voice "start gestures" / "stop gestures", one eligible desktop tab, the Stop button, camera release on every exit, desktop only (not the phone web page), real input (mouse, wheel, keyboard) wins over gestures.
- A recording is skeleton points over time, never video or images; nothing leaves the machine except to TeamAI's own backend.
- Models are downloaded at build time with a pinned SHA-256 and size and served from TeamAI's origin. Pose model: `https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_full/float16/1/pose_landmarker_full.task`, SHA-256 `5134a3aad27a58b93da0088d431f366da362b44e3ccfbe3462b3827a839011b1`, 9,398,198 bytes, served at `/assets/gestures/pose_landmarker_full.task` (verified by the planner 2026-11-25).
- GPU (WebGL) delegate by default; CPU when GPU initialisation fails.
- A move can be used only on the place it was taught on (`desktop` or `mobile`). The mobile column is visible but disabled.
- Recognition favours missing a move over firing a wrong one.
- Speed floor: 15 frames per second for body plus both hands.
- Tests only through `scripts/test.sh` and `scripts/test-web.sh`. `npm run build` after frontend changes.
- CHANGELOG: one plain line per user-visible change under `## [Unreleased]`.
- Public repo: no real hosts, IPs or secrets. Never commit `config/models.yaml` or model binaries.

## Review Focus

1. Mirror-image moves (the owner's clockwise and counter-clockwise turns) must never be confused: a clockwise example must not fire the counter-clockwise function. Task 3 tests it.
2. Gestures start paused. While paused, neither a linked move nor a #48 pinch acts; only Resume does. Task 4 tests it.
3. Deleting or unlinking the Pause or Resume move while gestures are on stops the session with a message naming the Moves tab, never leaving it stuck paused or unpausable. Tasks 1 and 6 test it.
4. Change workflow at the first or last workflow in the sidebar does nothing (no wrap-around) and keeps the camera on. Task 5 tests it.
5. A GPU initialisation failure falls back to the CPU, still tracks, and the chip names the delegate in use. Task 2 tests it.

---

### Task 1: Store moves, links and "not a move" recordings

**Files:**
- Create: `backend/app/moves.py`, `backend/app/api/moves.py`, `backend/tests/api/test_moves.py`
- Modify: `backend/app/main.py` (create the store, mount the router), `backend/app/api/canvas_gestures.py` (refuse a start without Pause and Resume)

**Interfaces:**
- Produces: `FUNCTIONS: tuple[tuple[str, Literal["trigger","continuous"]], ...]` in `backend/app/moves.py`, in this order: `pause`, `resume`, `change_workflow`, `focus`, `start_drag`, `stop_drag`, `zoom` (continuous), `centre_on_focus`, `select`, `open`, `pan` (continuous), `stop_gestures`.
- Produces: `class MoveStore(path: Path)` saved with `write_private_json` to `data_dir / "moves.json"`, with `list() -> dict`, `add(name, place, examples) -> dict`, `delete(move_id) -> list[tuple[str, str]]` (the links it cleared), `link(place, function, move_id | None)`, `set_idle(place, example | None)`, `ready(place) -> bool` (Pause and Resume linked).
- Produces routes (router prefix `/moves`, `require_owner` on each, mounted under `/api` like the others):
  - `GET /api/moves` → `{"functions": [{"id", "kind"}], "moves": [{"id", "name", "place", "created_at", "examples": [...]}], "links": {"desktop": {fn: move_id}, "mobile": {...}}, "idle": {"desktop": example | null, "mobile": ...}}`
  - `POST /api/moves` `{name, place, examples}` → the move (201)
  - `DELETE /api/moves/{id}` → 204
  - `PUT /api/moves/links/{place}/{function}` `{"move_id": str | null}` → 204
  - `PUT /api/moves/idle/{place}` `{"example": ... | null}` → 204
- Example shape: `{"frames": [{"t": float, "pose": [132 floats] | null, "hands": [{"side": "left"|"right", "pts": [63 floats]}]}]}`, 0–2 hands per frame.

- [ ] **Step 1: Write the failing tests** in `test_moves.py`:
  - `test_a_move_round_trips` (POST then GET returns the same frames)
  - `test_examples_must_be_five_to_ten` (4 and 11 → 422)
  - `test_an_example_is_numbers_only` (a string or a nested object in `pose` or `pts`, wrong lengths, or more than 120 frames → 422; a body over 2 MB → 413)
  - `test_place_and_function_are_checked` (unknown place or function → 422; linking a move taught on `desktop` to `mobile` → 409)
  - `test_deleting_a_move_clears_its_links`
  - `test_idle_holds_one_example_per_place` (up to 900 frames, about 30 s)
  - `test_moves_are_owner_only` (operator and anonymous → 401/403)
  - `test_the_file_is_private` (mode 600)
  - in the broker tests: `test_start_is_refused_until_pause_and_resume_are_linked`. The voice start gets 409 `"Set Pause and Resume moves in Settings → Moves first."`; a stop still works.
  - `test_unlinking_pause_or_resume_stops_a_running_session`: the broker queues a stop to the holders. Review Focus 3.
- [ ] **Step 2: Run** `scripts/test.sh tests/api/test_moves.py tests/api/test_canvas_gestures.py -q`. Expected: the new tests fail.
- [ ] **Step 3: Implement** `MoveStore`, the routes with pydantic models enforcing the shapes and limits above (name 1–60 characters, ids from `secrets.token_urlsafe(9)`), and `ready()` checked in the broker's start dispatch for place `desktop`. Wire `on_unready(place)` from the store to the broker so an unlink or delete of Pause or Resume stops sessions.
- [ ] **Step 4: Run** the same command plus `WORKERS=1 scripts/test.sh tests/api`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: store body moves and their links`.

### Task 2: Track the body and both hands on the GPU

**Files:**
- Create: `frontend/src/moves/bodyTracker.ts`, `frontend/src/test/bodyTracker.test.ts`
- Modify: `frontend/scripts/prepare-gesture-model.mjs` (a second pinned model), `frontend/src/gestures/useCameraGestures.ts` (use the body tracker; keep feeding the #48 recognizer), `frontend/src/components/CanvasGestures.tsx` (chip shows delegate and fps), `frontend/public/assets/gestures/THIRD_PARTY_NOTICES.md`, `.gitignore`

**Interfaces:**
- Produces: `interface BodyFrame { t: number; pose: Float32Array | null /* 33×[x,y,z,visibility], mirrored, 0..1 of the usable area */; hands: { id: string; side: 'left' | 'right'; pts: Float32Array /* 21×[x,y,z] */ }[] }`, matching Task 1's stored frame (`pose` 132, `pts` 63).
- Produces: `loadBodyTracker(opts: { delegate: 'GPU' | 'CPU' }): Promise<BodyTracker>` with `detect(video, t): BodyFrame | Promise<BodyFrame>`, `delegate: 'GPU' | 'CPU'`, `handsAroundPose: boolean`, `close()`. GPU first; if GPU creation throws, it retries with CPU.
- Produces: `useCameraGestures` gains `onBody?: (f: BodyFrame) => void` and returns `stats: { fps: number; delegate: 'GPU' | 'CPU' | null }` (fps over the last 2 s).
- Consumes: the #48 hand pipeline. `measureHand` and `assignHandIds` keep producing `TrackedFrame` for the recognizer from the same hand landmarks.

- [ ] **Step 1: Write the failing tests** (fake MediaPipe modules):
  - `test_gpu_is_tried_first_and_cpu_follows_a_gpu_failure`: the delegate is reported. Review Focus 5.
  - `test_one_pose_and_one_hand_landmarker_per_page`: the #48 loader-script rule.
  - `test_frames_are_mirrored_once_and_hands_keep_ids_by_position`.
  - `test_below_15_fps_hands_run_around_the_pose_wrists`: after 2 s under 15 fps, `handsAroundPose` turns on, and the hand landmarker is called on crops around the pose's wrist points.
  - `test_the_chip_shows_delegate_and_fps`: for example `Gestures on · GPU · 28 fps`.
  - In the prepare-script tests: the pose model is verified like the hand model (corrupt and wrong-size files are rejected).
- [ ] **Step 2: Run** `scripts/test-web.sh src/test/bodyTracker.test.ts src/test/CanvasGestures.test.tsx src/test/prepareGestureModel.test.ts`. Expected: the new tests fail.
- [ ] **Step 3: Implement.** Use `PoseLandmarker` (`numPoses: 1`, `runningMode: 'VIDEO'`) and `HandLandmarker` (`numHands: 2`). Add the pose model's URL, digest and size from Global Constraints to the prepare script, next to the hand model's. Record the pose model in the notices.
- [ ] **Step 4: Run** the tests, then `scripts/test-web.sh` and `cd frontend && npm run build`. Expected: PASS, and dist holds both models.
- [ ] **Step 5: Commit** `feat: track the body and both hands on the GPU`.

### Task 3: Recognise the owner's moves from examples

**Files:**
- Create: `frontend/src/moves/features.ts`, `frontend/src/moves/matcher.ts`, `frontend/src/test/moveMatcher.test.ts`

**Interfaces:**
- Consumes: `BodyFrame` (Task 2) and the stored example shape (Task 1).
- Produces: `features(f: BodyFrame): Float32Array`. Pose points are relative to the shoulder midpoint and scaled by shoulder width. Per hand: finger curl and spread, palm roll angle, and palm size over shoulder width (the depth cue for "toward the screen").
- Produces: `createMoveMatcher(moves: { id: string; examples: BodyFrame[][] }[], idle: BodyFrame[] | null): MoveMatcher` with `update(f: BodyFrame): MoveMatch | null` and `reset()`. `MoveMatch = { moveId: string; hand: 'left' | 'right' | null; at: { x: number; y: number } | null }`. `hand` and `at` are the hand that moved most during the match and its last position.
- Exported tuning constants: `MATCH_MARGIN` (best distance over second best; the second best includes idle windows), `MATCH_COOLDOWN_MS` (the same move cannot fire again within it).

- [ ] **Step 1: Write the failing tests** with synthetic skeleton sequences built by helpers in the test file:
  - `a_move_fires_once_on_a_performance_like_its_examples`
  - `clockwise_never_fires_counter_clockwise`, and the reverse. Review Focus 1.
  - `idle_movement_fires_nothing_with_an_idle_recording`
  - `without_an_idle_recording_thresholds_are_stricter`: a borderline match fires with idle present and not without it.
  - `two_similar_moves_below_the_margin_fire_neither`
  - `the_cooldown_stops_a_double_fire`
  - `training_ten_examples_of_six_moves_takes_under_one_second`
- [ ] **Step 2: Run** `scripts/test-web.sh src/test/moveMatcher.test.ts`. Expected: FAIL.
- [ ] **Step 3: Implement** template matching. Use DTW over the feature sequences in a sliding window as long as each move's examples, plus or minus 30%. A move's threshold comes from its examples' leave-one-out distances.
- [ ] **Step 4: Run** the test. Expected: PASS.
- [ ] **Step 5: Commit** `feat: recognise body moves from the owner's examples`.

### Task 4: Turn matches into functions

**Files:**
- Create: `frontend/src/moves/functions.ts`, `frontend/src/moves/controller.ts`, `frontend/src/test/moveController.test.ts`

**Interfaces:**
- Consumes: `MoveMatch` (Task 3), `BodyFrame` (Task 2), the #48 `GestureAction` stream, links from `GET /api/moves` (Task 1).
- Produces: `FUNCTION_INFO: Record<string, { label: string; description: string }>` for the ids in Task 1, with copy as in eyeball preview #286 (for example `change_workflow` → "Change workflow" / "Switch to the next workflow").
- Produces: `createMoveController(links: Record<string, string>, deps?): MoveController` with `update(f: BodyFrame, match: MoveMatch | null, pinch: GestureAction[]): MoveAction[]`, `paused(): boolean` and `reset()`. `MoveAction` is one of:
  - `{ type: 'pause' }`, `{ type: 'resume' }`
  - `{ type: 'workflow'; step: 1 | -1 }`
  - `{ type: 'focus'; at }`, `{ type: 'select'; at }`, `{ type: 'open'; at }`
  - `{ type: 'dragStart'; hand }`, `{ type: 'dragMove'; at }`, `{ type: 'dragEnd' }`
  - `{ type: 'zoomStart'; separation; mid }`, `{ type: 'zoomUpdate'; separation; mid }`, `{ type: 'zoomEnd' }`
  - `{ type: 'pan'; dx; dy }`, `{ type: 'centreToggle' }`, `{ type: 'stopGestures' }`
  - `{ type: 'pinch'; actions: GestureAction[] }`, which passes on #48 pinches for functions with no link.
- Rules (spec "Claude's calls" and "Settled with the owner"):
  - Starts paused; while paused only a Resume match acts.
  - Workflow direction comes from the arms' motion over the match: left or down → `step: 1`; right or up → `step: -1`.
  - `start_drag` only after a `focus`. While dragging, the node follows the hand that made the turn. `stop_drag` only while dragging.
  - `zoom` and `change_workflow` never while dragging.
  - Zoom follows the distance between the two hands that made the move, until one of them leaves the move's hand shape or tracking.

- [ ] **Step 1: Write the failing tests:**
  - `starts_paused_and_only_resume_acts`: a linked move and a pinch both do nothing while paused. Review Focus 2.
  - `push_left_or_down_is_next_right_or_up_is_previous`
  - `start_drag_needs_a_focus_and_stop_drag_needs_a_drag`
  - `the_node_follows_the_turning_hand`
  - `zoom_follows_the_hands_that_made_it`
  - `no_zoom_or_workflow_change_while_dragging`
  - `a_pinch_passes_only_for_unlinked_functions`
  - `losing_the_body_mid_drag_ends_the_drag_reverted`: `dragEnd` with no commit, as in #48.
- [ ] **Step 2: Run** `scripts/test-web.sh src/test/moveController.test.ts`. Expected: FAIL.
- [ ] **Step 3: Implement** the controller as a small state machine with caller-supplied time.
- [ ] **Step 4: Run** the test. Expected: PASS.
- [ ] **Step 5: Commit** `feat: turn body moves into canvas functions`.

### Task 5: Apply functions on the canvas

**Files:**
- Modify: `frontend/src/gestures/canvasActions.ts` (add `focus`, `centreOn`; apply `MoveAction`s), `frontend/src/components/Canvas.tsx` (the Centre on focus button; mount the move pipeline), `frontend/src/components/CanvasGestures.tsx` (feed bodies to matcher and controller; carry the session across a move-made workflow change), `frontend/src/components/workflowActions.ts` (open the next or previous workflow in sidebar order)
- Create: `frontend/src/test/moveCanvas.test.tsx`

**Interfaces:**
- Consumes: `MoveAction` (Task 4), `GestureCanvas` and `GestureApplier` (#48), `api.workflows()` (the sidebar's order).
- Produces: `GestureCanvas.focus(id)`, the same path as `select`. `GestureCanvas.centreOn(id)` sets the viewport so the node's centre is the canvas centre, at the same zoom, with no animation.
- Produces: `stepWorkflow(current: string, step: 1 | -1): Promise<string | null>`. It opens the neighbour in `api.workflows()` order and returns its slug, or null at either end (no wrap).
- Produces: a canvas control button `Centre on focus` (`aria-pressed`). While it is on, every focus change centres on the focused node. The `centreToggle` action flips it. The state is per tab and not saved.

- [ ] **Step 1: Write the failing tests:**
  - `focus_selects_like_a_click`
  - `centre_on_focus_keeps_the_focused_node_centred_and_the_button_toggles_it`
  - `a_workflow_move_opens_the_sidebar_neighbour_and_keeps_the_camera_on`. The session reappears under the new slug with poll session `active`.
  - `at_the_first_or_last_workflow_nothing_happens`. Review Focus 4.
  - `changing_workflow_any_other_way_still_ends_the_session`: #48 behaviour.
  - `move_zoom_keeps_the_midpoint_and_clamps`, using the #48 zoom path.
  - `the_mouse_still_wins_over_a_move_drag`
- [ ] **Step 2: Run** `scripts/test-web.sh src/test/moveCanvas.test.tsx src/test/CanvasGestureActions.test.tsx src/test/CanvasGestures.test.tsx`. Expected: the new tests fail.
- [ ] **Step 3: Implement.** Load links and moves from `GET /api/moves` when the session starts. Build the matcher from that place's moves and idle recording. Desktop is the only place built.
- [ ] **Step 4: Run** the tests, then `scripts/test-web.sh`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: body moves drive the canvas`.

### Task 6: Settings → Moves tab

**Files:**
- Create: `frontend/src/components/settings/MovesTab.tsx`, `frontend/src/components/settings/MoveModal.tsx`, `frontend/src/components/settings/StickFigure.tsx`, `frontend/src/test/MovesTab.test.tsx`
- Modify: `frontend/src/components/settings/SettingsWindow.tsx` (a `moves` tab after Devices), `frontend/src/api/client.ts` (`movesApi` for Task 1's routes), `frontend/src/theme.css`, `CHANGELOG.md`, `docs/guide/gestures.md`

**Interfaces:**
- Consumes: Task 1's routes, `FUNCTION_INFO` (Task 4), `BodyFrame` and `useCameraGestures` with `onBody` (Task 2).
- The layout follows eyeball preview #286, which the owner approved:
  - a search box;
  - rows of label, kind and description;
  - Desktop and Mobile app columns, each with the linked move's name or "not set", `Set`/`Change` and `Show`;
  - the Mobile app column disabled, marked "needs the mobile app";
  - the modal: stored moves for the place, each with example count, "also used by …", `Show` and `Delete`; `Add a new move` with a name, `Record example` behind a 3-2-1 countdown, 5–10 examples and `Save move`; a stick-figure preview; `Use selected` and `Cancel`.
- Also on the tab: "Record ordinary movement" per place, 30 s, stored as the idle example, with a line saying it cuts down moves firing by accident. And a banner while Pause or Resume isn't linked on Desktop: "Gestures need a Pause and a Resume move before they can start."
- Recording uses its own camera session. While gestures are on, `Record example` is disabled with "Stop gestures to record".

- [ ] **Step 1: Write the failing tests:**
  - `search_filters_functions`
  - `set_opens_the_modal_for_that_function_and_place`
  - `recording_needs_five_examples_before_save`
  - `use_selected_links_the_move`
  - `delete_clears_every_link_to_the_move`: if the move was Pause or Resume and gestures are on, the canvas shows `Gestures stopped: set Pause and Resume in Settings → Moves`. Review Focus 3.
  - `the_mobile_column_is_disabled`
  - `recording_is_disabled_while_gestures_are_on`
  - `a_recording_sends_numbers_only` (no image data in the POST body)
- [ ] **Step 2: Run** `scripts/test-web.sh src/test/MovesTab.test.tsx`. Expected: FAIL.
- [ ] **Step 3: Implement.** Add one CHANGELOG line under Unreleased → Added: "Teach TeamAI your own body moves in Settings → Moves and link them to canvas actions; they run on the GPU." Add a section to `docs/guide/gestures.md` covering moves, Pause and Resume, recording, ordinary movement, the desktop and mobile places, and Centre on focus.
- [ ] **Step 4: Run** the test, then `scripts/test-web.sh`, `cd frontend && npm run build`, and `WORKERS=1 scripts/test.sh tests/api`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: teach and link body moves in Settings`.

### Task 7: Measure on the owner's desktop and hand off

- [ ] Run `scripts/test.sh tests/api/test_moves.py tests/api/test_canvas_gestures.py tests/api/test_voice_api.py -q`, `scripts/test-web.sh` and `cd frontend && npm run build`. All must pass.
- [ ] File eyeball checks (local session), one claim each:
  - record the five owner moves plus Pause and Resume;
  - Resume, then each move does its function: workflow both directions, focus, drag start and stop, frame zoom;
  - Pause stops everything;
  - Centre on focus;
  - "not a move" recording;
  - the chip shows `GPU` and fps, and the owner notes the number;
  - mouse and keyboard still win.
- [ ] Report the fps the owner sees for GPU and, if asked, CPU, plus any move that fired when it shouldn't. Tuning constants (`MATCH_MARGIN`, `MATCH_COOLDOWN_MS`) change only from those reports.
