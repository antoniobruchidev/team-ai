# Point and Focus Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Work the desktop canvas by fingertip. The cursor is the index tip. A deliberate 0.5 s hold
makes a box or connection the candidate (it blinks), the focus move focuses it, and from then on
grab and release, open, remove and wiring act on the focused thing, wherever the hand is.

**Architecture:** The new platform-free `moves/pointer.ts` turns body frames into a cursor point and
a latched "held" point. The controller (`moves/controller.ts`) owns it. It emits `pointer` actions
every frame, aims `focus` at the held point, and learns from the canvas what is focused (`node`,
`port` or nothing). The canvas side (`gestures/canvasActions.ts`, with new `GestureCanvas` methods
implemented in `components/Canvas.tsx`) hit-tests candidates, keeps the focus, carries a box or a
wire, and reports marks (candidate rect, focused port rect, wire) that a small overlay draws.

**Tech Stack:** React 18, React Flow (@xyflow/react), zustand, vitest, FastAPI (one list entry).

**Spec:** `docs/superpowers/specs/2026-11-26-point-and-focus-design.md`

## Global Constraints

- Tests only through `scripts/test-web.sh` (frontend; paths like `src/test/x.test.ts`) and `scripts/test.sh` (backend; paths relative to `backend/`). Full runs use `WORKERS=1`. Never bare vitest or pytest.
- Run `npm run build` in `frontend/` after the frontend changes of each task.
- `moves/pointer.ts` and `moves/controller.ts` stay platform-free: no DOM, React or clock (time comes from the frames).
- Coordinates in body frames are mirrored 0..1 of the usable camera area, which maps onto the canvas bounds. Hand `pts` are 21 landmarks × (x, y, z): wrist 0, index PIP 6, index tip 8.
- Stage files by name. Never commit `config/models.yaml`, `data/` or `frontend/src/test/local/`.
- Commit trailer: `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- No CHANGELOG lines. This is all inside the unreleased body-moves entry.
- Values from the spec: `POINT_HOLD_MS = 500`, hold radius `POINT_RADIUS = 0.02` (of the width), `TAP_GRACE_MS = 600` (the spec's "about 400 ms" was raised by Claude, see Task 1), `WIRE_SNAP_PX = 60` (about one box-height).
- Only the moves that can act compete. Paused allows only resume, and carrying allows only stop_drag (built, ff5e26c). This plan keeps that.

## Review Focus

1. A tap whose fingertip leaves the hold radius must still focus the held target and not its neighbour. This is pinned by Task 1's grace test and Task 4's "tap lands on the held box".
2. A focus over empty canvas must keep the existing focus. Task 4 pins it, and inverts the opposite test from ff5e26c.
3. A wire end near a port that cannot take it (wrong type, taken single input, output to output) must never light up. Task 3 pins this in the store and Task 5 in the carry.
4. A grab with the focused box scrolled off-screen or the hand on the far side must still carry it by displacement only. Task 4 pins it.
5. A remove of the goal or operator box, or inside an open box, must do nothing and keep the focus. Task 4 pins it.

---

### Task 1: The pointer: index tip, hold, latch

**Files:**
- Create: `frontend/src/moves/pointer.ts`
- Test: `frontend/src/test/movePointer.test.ts`

**Interfaces:**
- Produces:
  ```ts
  export const POINT_HOLD_MS = 500
  export const POINT_RADIUS = 0.02
  export const TAP_GRACE_MS = 600
  export interface PointerState { at: Point | null; held: Point | null }
  export interface Pointer { update(f: BodyFrame, active: boolean): PointerState; reset(): void }
  export function createPointer(): Pointer
  ```
  `Point` is the controller's `{x, y}`. Import it, or move it into pointer.ts and re-export it from controller.ts.
- Behaviour:
  - `at` is the index tip of the pointing hand, in frame coordinates, or null with no hand.
  - The pointing hand is a hand whose index is extended: tip-to-wrist distance greater than PIP-to-wrist distance, with x scaled by `f.aspect`. When both hands point, the hand that pointed last frame stays. When no hand points, `at` is still the last pointing hand's tip if that hand is in the frame, so the cursor shows during a claw or a fist.
  - `held` starts after the tip has stayed within `POINT_RADIUS` of where the hold began (distance `hypot(dx, dy / f.aspect)`) for `POINT_HOLD_MS`. The timer runs only while the index is extended and `active` is true. The held point is the mean tip over the hold.
  - After the tip leaves the radius, `held` stays for `TAP_GRACE_MS`, then clears. A new hold that completes elsewhere replaces it at once.
  - `active` false (paused) clears `held` and stops the timer. `at` is still reported.

- [ ] **Step 1: Write the failing tests** in `movePointer.test.ts`, with a frame helper that places a right hand's landmarks 0, 6 and 8 for an extended or a bent index:
  - `the cursor is the index tip, not the thumb-index midpoint`: `at` equals landmark 8's x and y.
  - `a steady fingertip holds after 500 ms, not before`: frames every 33 ms at the same tip. `held` is null at t = 466 and equals the tip at t ≥ 500.
  - `moving away keeps the held point for the grace, then clears it`: hold, then move the tip 0.1 away. `held` is still set 500 ms later and null at ≥ 600 ms.
  - `a tap that bends the finger keeps the held point`: hold, then 300 ms with the index bent and the tip 0.03 off. `held` is unchanged.
  - `a hold elsewhere replaces the held point at once`.
  - `a bent index never starts a hold`: 1 s steady with the index bent gives `held` null and `at` non-null.
  - `inactive clears the held point and keeps the cursor`.
  - `two pointing hands: the one already pointing keeps the cursor`.
- [ ] **Step 2: Run** `scripts/test-web.sh src/test/movePointer.test.ts`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** `createPointer()` in `frontend/src/moves/pointer.ts`, with the behaviour above.
- [ ] **Step 4: Run it again.** Expected: PASS.
- [ ] **Step 5: Update the spec line** under "Claude's calls" in `docs/superpowers/specs/2026-11-26-point-and-focus-design.md`: `TAP_GRACE_MS` is about 600 ms. A tap's match fires after the tap ends, plus FIRE_SETTLE_STEPS, which is more than 400 ms after the tip first moves.
- [ ] **Step 6: Commit** `feat: the moves pointer follows the index tip and latches a deliberate hold` (both files and the spec).

### Task 2: The controller: pointer actions, focus on the held point, what the canvas focused, open and remove

**Files:**
- Modify: `frontend/src/moves/controller.ts`, `frontend/src/moves/functions.ts`, `backend/app/moves.py` (FUNCTIONS and the `Function` Literal)
- Test: `frontend/src/test/moveController.test.ts`, `backend/tests/api/test_moves.py`

**Interfaces:**
- Consumes: Task 1's `createPointer`, `PointerState`.
- Produces (MoveAction changes):
  - added `{ type: 'pointer'; at: Point | null; held: Point | null }`, sent every frame;
  - `{ type: 'focus'; at: Point }`, where `at` is now the held point;
  - `{ type: 'open' }` (no `at`: opens the focused box);
  - added `{ type: 'remove' }`.

  `MoveOutcome` gains `focus?: 'node' | 'port' | null`, the kind now focused, sent whenever it changed. `focusMissed` is removed.
- Function `remove` is added after `open` in the backend FUNCTIONS (`("remove", "trigger")`) and in FUNCTION_INFO: `remove: { label: 'Remove', description: 'Remove the focused box from the canvas; Undo brings it back', kind: 'trigger' }`. Copy updates:
  - focus: `'Focus the box or connection your pointing finger holds on'`
  - start_drag: `'Grab the focused box, or pull a wire from the focused connection, wherever your hand is'`
  - stop_drag: `'Drop what you are carrying; a wire connects to the connection that lights up'`
  - open: `'Open the focused box'`

- [ ] **Step 1: Write the failing tests** in `moveController.test.ts`. The frame helper needs an index-extended right hand with landmarks 0, 6 and 8.
  - `sends the pointer every frame, paused too, with no held point while paused`.
  - `focus aims at the held point and is offered only while one is held`: `allowed()` lacks the focus move before the hold, has it after, and `update(..., match('mf'))` gives `{type:'focus', at: <held>}`.
  - `start_drag grabs whatever the canvas says is focused, wherever the hand is`: after `canvasSaid({focus:'node'})`, a `mturn` match with the hand at (0.9, 0.9) gives `dragStart`. With `focus: null` it is not allowed and gives nothing.
  - `the focus outlives a drag, a pause and a resume`: drag, release, then `mturn` is allowed again without a new focus.
  - `open and remove act on a focused box only`: `canvasSaid({focus:'port'})` leaves both out of `allowed()`. `{focus:'node'}` puts them in, and the matches give `[{type:'open'}]` and `[{type:'remove'}]`.
  - Update `with no focus move, a drag picks up the box under the hand cursor` into `with nothing focused, the claw does nothing`. The aimed drag from ff5e26c is removed.
  - Update `start_drag_needs_a_focus_and_stop_drag_needs_a_drag` and `the_canvas_outcome_disarms_a_missed_focus...` to the `focus` outcome, and `every_backend_function_has_copy` to the list with `'remove'` after `'open'`.
  - Backend `test_moves.py`: the function id list gains `"remove"` after `"open"`.
- [ ] **Step 2: Run** `scripts/test-web.sh src/test/moveController.test.ts` and `scripts/test.sh tests/api/test_moves.py`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement.**
  - The controller owns a `createPointer()` and calls `update(f, !isPaused)` first in `update`. It pushes `pointer` before the other actions.
  - `focused` becomes `focusKind: 'node' | 'port' | null`, set only by `canvasSaid`. It is kept across pause and resume, and cleared by `reset()`.
  - `canAct`:
    - focus needs `held`;
    - start_drag needs `focusKind !== null` and not busy;
    - open and remove need `focusKind === 'node'`;
    - select is unchanged.
  - `act('focus')` uses the held point.
  - `act('start_drag')` no longer reads `links.focus` or aims anywhere, and no longer clears the focus.
  - Delete the aimed-drag branch and the `match.from` focus from ff5e26c. Keep the stop_drag `dragMove` at `match.from`.
  - `select` keeps `match.at`. `centre_on_focus` and `undo` are unchanged.
- [ ] **Step 4: Run both test files.** Expected: PASS. Then `npx tsc -b` in `frontend/`: fix the call sites of `open` (`at` removed) and of `focusMissed`, in `canvasActions.ts` and its tests. Keep their behaviour until Task 4. `open` uses the focused node, as Task 4 specifies, so do that part of Task 4's open handling here.
- [ ] **Step 5: Commit** `feat: the controller points with the index tip, focuses the held point and acts on what the canvas focused`.

### Task 3: The store says whether a wire can connect, without making it

**Files:**
- Modify: `frontend/src/store/workflow.ts` (`connect`, `connectTool`)
- Test: `frontend/src/test/workflowStore.test.ts`

**Interfaces:**
- Produces: `canConnect: (edge: EdgeRequest) => boolean` on `WorkflowState`. It is true exactly when `connect(edge)` would add an edge now, applying the same rules: locked, ports exist, types match, storage, duplicate, fan-in, back-edges, and the tool rules with their cycle check. It has no side effects. `connect` becomes "`canConnect`, then add". Build both on one private helper that returns the `WfEdge` it would add, or null.

- [ ] **Step 1: Write the failing tests.**
  - `canConnect agrees with connect and changes nothing`: number→text, any, storage, duplicate, taken single input, tool→tools and a tool cycle. For each, `canConnect(req) === connect(req)` on a fresh store, and after `canConnect` alone, edges and `canUndo` are unchanged.
  - `canConnect is false while a box is open`.
- [ ] **Step 2: Run** `scripts/test-web.sh src/test/workflowStore.test.ts`. Expected: FAIL.
- [ ] **Step 3: Implement** as above.
- [ ] **Step 4: Run it again, plus** `src/test/workflowSync.test.ts`. Expected: PASS.
- [ ] **Step 5: Commit** `refactor: the workflow store can say whether a wire would connect`.

### Task 4: The canvas side: candidates, a focus that stays, grab anywhere, open and remove

**Files:**
- Modify: `frontend/src/gestures/canvasActions.ts`, `frontend/src/components/Canvas.tsx` (rootCanvas handlers), `frontend/src/components/BoxView.tsx` (its handlers)
- Test: `frontend/src/test/moveCanvas.test.tsx`

**Interfaces:**
- Consumes: Task 2's MoveActions and `MoveOutcome.focus`, and Task 3's `canConnect`.
- Produces:
  ```ts
  export type GestureTarget =
    | { kind: 'node'; id: string }
    | { kind: 'port'; node: string; port: string; side: 'source' | 'target' }
  export const PORT_HIT_PX = 20
  export interface GestureMarks {
    candidate: DOMRect | null      // the held target's box, viewport coordinates
    focusedPort: DOMRect | null    // a focused connection's dot (a focused box shows as the selection)
    wire: { from: Point; to: Point; lit: DOMRect | null } | null   // Task 5 fills it
  }
  ```
  - `GestureCanvas` gains:
    - `targetAt(clientX, clientY): GestureTarget | null`. A connection wins: the nearest `.react-flow__handle` centre within `PORT_HIT_PX`, read from `data-nodeid`, `data-handleid` and the `source`/`target` class. Otherwise `nodeAt`.
    - `rectOf(t: GestureTarget): DOMRect | null`.
    - `remove(id: string): void`, which is `useWorkflow.getState().removeNode`.

    BoxView's `targetAt` returns nodes only and its `remove` does nothing. `GestureNodeHandlers` gains the three.
  - `GestureApplierDeps` gains `onMarks?: (m: GestureMarks) => void`. It is called only when the marks changed.
  - `focused` in the applier becomes `{ target: GestureCanvas; what: GestureTarget } | null`.

- [ ] **Step 1: Write the failing tests** in `moveCanvas.test.tsx`. Use the existing `hit` mock for nodes. Add a handle element with `data-nodeid`, `data-handleid` and class `source` to the rendered node for ports.
  - `a held point over a box makes it the candidate, and moving off clears it`: `pointer` with `held` over box a gives `onMarks` a candidate rect. `held: null` gives a null candidate.
  - `a held point near a connection dot makes the dot the candidate, not its box`.
  - `focus focuses the target under the held point and reports its kind`: box gives the selection and outcome `{focus:'node'}`. Port gives no selection change and `{focus:'port'}`, with `focusedPort` set.
  - `a focus over empty canvas keeps the focus there was`: invert `a focus that misses forgets the box focused before…` from ff5e26c. The outcome does not change the focus.
  - `the grab carries the focused box from anywhere`: focus box a, then `dragStart` and `dragMove`s around (0.95, 0.95). The box moves by the displacement and commits on `dragEnd`.
  - `open opens the focused box; remove removes it and clears the focus`: the outcome is `{focus:null}` after remove.
  - `remove of the goal box, or inside an open box, does nothing and keeps the focus`.
  - Update the existing focus, drag and `open` tests to the new action shapes.
- [ ] **Step 2: Run** `scripts/test-web.sh src/test/moveCanvas.test.tsx`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - In the applier, `pointer` hit-tests `held` (frame point to viewport via `client()`) with `targetAt` and keeps `candidate`.
  - `focus` uses `targetAt(at)`. On a hit it sets `focused`: a node also gets `target.focus(id)` and centres when centre-on is set, as now. On a miss it does nothing.
  - `said.focus` is reported whenever the kind changes, including when the focused node disappears from the canvas.
  - `dragStart` with a focused node is today's carry. With a focused port it is Task 5, and until then it ends at once with `said.dragEnded`.
  - `open` and `remove` act on `focused.what` when it is a node.
  - Remove the `focused = null` on a miss from ff5e26c.
  - Wire `targetAt`, `rectOf` and `remove` in Canvas.tsx and BoxView.tsx.
- [ ] **Step 4: Run** `moveCanvas.test.tsx`, `CanvasGestureActions.test.tsx` and `moveController.test.ts`. Expected: PASS. Then `npx tsc -b` and `npm run build`.
- [ ] **Step 5: Commit** `feat: gestures focus a box or a connection by the held point and act on it from anywhere`.

### Task 5: Wiring by gesture

**Files:**
- Modify: `frontend/src/gestures/canvasActions.ts`, and `frontend/src/components/Canvas.tsx` (handlers `ports()` and `connect`)
- Test: `frontend/src/test/moveCanvas.test.tsx`

**Interfaces:**
- Consumes: Task 3's `canConnect` and `connect`, and Task 4's `GestureTarget`, `GestureMarks` and `onMarks`.
- Produces:
  - `GestureCanvas` gains:
    - `ports(): { at: Point; port: Extract<GestureTarget, { kind: 'port' }> }[]`, the viewport centres of every handle on screen;
    - `canWire(from, to): boolean` and `wire(from, to): boolean`.

    Both take two ports and orient them into an `EdgeRequest`: an output to an input is source→target, and an input pulled toward an output is reversed. Then they call the store's `canConnect` or `connect`. BoxView's versions return `[]` and false.
  - `export const WIRE_SNAP_PX = 60`.

- [ ] **Step 1: Write the failing tests.**
  - `a focused output pulled by the hand draws a wire that follows the displacement`: `dragStart`, then `dragMove`s. `marks.wire.from` is the port centre, and `to` is from + displacement × canvas size.
  - `the nearest port that can take the wire, within 60 px, lights up`: two inputs, one of a wrong type and nearer. Only the valid one is `lit`. At 61 px nothing is lit.
  - `release over a lit port connects through the store, once`: `connect` is called with the oriented request, the edge exists, and `wire` is null after.
  - `release with nothing lit makes no edge`.
  - `pulling from an input looks for outputs and connects the right way round`.
  - `a taken single input never lights up`.
- [ ] **Step 2: Run** `scripts/test-web.sh src/test/moveCanvas.test.tsx`. Expected: FAIL.
- [ ] **Step 3: Implement.**
  - A `wireCarry { target; from: port; start: Point; at: Point | null; lit: port | null }` sits beside `carry`. `dragStart` with a focused port starts it.
  - `dragMove` moves `at` by the displacement, as `carry` does, and sets `lit` to the nearest `ports()` entry within `WIRE_SNAP_PX` with `canWire`.
  - `dragEnd` with commit and `lit` calls `wire`. Every end clears it and reports `wire: null`.
  - Real input interrupts it as it does `carry` (`interrupt`, the pointer-down rule).
- [ ] **Step 4: Run it again, plus** `CanvasGestureActions.test.tsx`. Expected: PASS. Then `npx tsc -b` and `npm run build`.
- [ ] **Step 5: Commit** `feat: a focused connection pulls a wire that connects to the port that lights up`.

### Task 6: What the owner sees: the fingertip cursor, the blinking candidate, the focused dot, the wire

**Files:**
- Modify: `frontend/src/components/CanvasGestures.tsx`, `frontend/src/components/Canvas.tsx`, `frontend/src/theme.css`
- Create: `frontend/src/components/GestureMarks.tsx`
- Test: `frontend/src/test/CanvasGestures.test.tsx`, `frontend/src/test/moveCanvas.test.tsx`

**Interfaces:**
- Consumes: Task 2's `pointer` action and Task 4's `GestureMarks` and `onMarks`.
- Produces: `GestureMarks({ marks, bounds })`, a component that draws the following inside the canvas bounds:
  - a `.gesture-candidate` outline that blinks (a CSS animation of about 0.8 s);
  - a `.gesture-focus-port` ring;
  - an SVG line `.gesture-wire`, plus a `.gesture-wire-lit` ring on the lit port.

  It is `aria-hidden`.

- [ ] **Step 1: Write the failing tests.**
  - `CanvasGestures.test.tsx`: `in moves mode the cursor is the pointer, and pinch cursors are not drawn`. One `.gesture-cursor` sits at the pointer's `at` × bounds, and none at the pinch cursor's place. Outside moves mode the pinch cursor is drawn as before.
  - `moveCanvas.test.tsx`: `the candidate, the focused dot and the wire are drawn where the marks say`. These are element positions from the marks the applier reported.
- [ ] **Step 2: Run both files.** Expected: FAIL.
- [ ] **Step 3: Implement.**
  - CanvasGestures' `perform` takes `pointer` actions into a single cursor state in pixels. In moves mode it no longer calls `showCursors` for pinch actions.
  - Canvas keeps `marks` state from the applier's `onMarks` and renders `<GestureMarks>` beside `<CanvasGestures>`.
  - The CSS uses the theme tokens: `--acc` for the candidate and the wire, and `--ok` for lit.
- [ ] **Step 4: Run** both files, then the full `WORKERS=1 scripts/test-web.sh` and `npm run build`. Expected: all PASS.
- [ ] **Step 5: Commit** `feat: the gestures cursor is the fingertip, and the candidate, focused dot and wire are drawn`.
- [ ] **Step 6: File eyeball tasks** after the commit, one claim each, path `/?workflow=example-loop`, feature `point-and-focus`:
  - the cursor sits on the index fingertip;
  - holding 0.5 s on a box makes it blink;
  - the focus move focuses the blinking box, and the previous one is no longer highlighted;
  - a claw on the far side carries the focused box;
  - a focused dot plus a claw draws a wire, and a valid port lights up;
  - release over the lit port leaves a wire there after reload.

### Task 7: Full verification

- [ ] **Step 1:** `WORKERS=1 scripts/test.sh`, `WORKERS=1 scripts/test-web.sh` and `npm run build`. Expected: everything passes. Report the counts.
- [ ] **Step 2:** `git status --short` shows only `config/models.yaml` modified.
