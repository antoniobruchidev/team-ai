# Point and focus: the desktop canvas by fingertip

Status: draft for the owner's review. Builds on the body-moves branch
(`docs/superpowers/specs/2026-11-25-body-moves-design.md`, branch spec/body-moves).

## Intent

On the body-moves branch the owner can teach moves and link them to canvas functions, but working
on a box doesn't work in practice. The cursor sits between the thumb and index tips, so it moves
whenever the hand changes shape. A grab aims wherever the cursor drifted during the claw turn. And
focus, grab and release all depend on where the hand is at that moment.

The owner's model is pointer-first and focus-first. **Point** at a thing with the index finger.
**Focus** it with a deliberate tap. Then every move acts on **the focused thing**, wherever the
hand is.

## The owner's words (binding, not to be reinterpreted)

- "the cursor ... should not follow the hand, it should follow the tip of the pointing finger."
- "the focus move is always where the pointing finger is, one has to hold to that for 0.5s on
  purpose, then focus. if it moves away it moves away. if you think that holding steady for 0.5s is
  too much then lower it."
- "when one thing is focused i should be able to claw anywhere ... it should grab it even if clawed
  in the other side of the screen"
- "one box should not let go of its focus until a new one is set, pointing finger is always on, if
  a different box is pointed at, it starts blinking (the focused one highlighted) the focus move
  switch."
- Focused box: "it can be opened (with a defined move, if openable), it can be dragged and dropped,
  i should be able to remove it. i should be able to start wiring from its inputs and outputs."
- Wiring: "point again on connection and focus a connection then using the drag and drop moves to
  create the wire (when close to another connection which can receive that wire that connection
  should highlight)"
- Drag (settled earlier): "claw in -> clockwise turn -> drag -> counter clockwise turn to release".
- The focus move: a tap with the pointing finger, which the owner records.
- Only the moves that can act in the current state compete. "resume should not fight with
  anything ... stop dragging should not fight with anything while something is dragged". This is
  built as ff5e26c, and this design keeps it.

## Goals

1. **Cursor.** The cursor is the index fingertip (hand landmark 8), mirrored and mapped like
   today's pointer. It is always shown while gestures run and are not paused.
2. **Pointing.** When the fingertip stays within a small radius for `POINT_HOLD_MS` (0.5 s, a single
   constant), the target under it becomes the **candidate**. A target is a box, or one of a box's
   connections (an input or output dot, including the tool and tools dots). The candidate blinks.
   When the fingertip leaves the radius, the candidate is cleared and the blinking stops.
3. **Focus.** When the focus move (the owner's index tap) matches, the candidate becomes the
   **focused** thing. That works only when there is a candidate; a tap with no candidate changes
   nothing. Exactly one thing is focused, and it stays highlighted until another focus replaces it.
   Pointing elsewhere, other moves, pausing and resuming do not clear it. The focused box is also
   the canvas selection, as now.
4. **Grab anywhere.** The start_drag move (claw in, clockwise turn) grabs the focused thing,
   wherever the hand is. While carried, it moves by the hand's displacement since the grab. The
   stop_drag move (counter-clockwise turn) releases it.
   - **A focused box** is previewed while it moves and committed on release, as now. A release
     during which the hand drifts (the turn) does not shift the box: the position used is the one
     from before the release turn began.
   - **A focused connection** pulls a new wire from that connection. While the wire is carried,
     the nearest connection that can accept it, within `WIRE_SNAP` of the wire's end, is
     highlighted. Release over a highlighted connection connects them through the same store path
     as a mouse connect (`connect` in `store/workflow.ts`, including its type, fan-in and
     tool-port rules). Release with nothing highlighted creates nothing.
5. **Open.** The open function, with its own linked move, opens the focused box when it can be
   opened (a group box, a display or picker node), the same way a double click does. On anything
   else it does nothing.
6. **Remove.** A new remove function, with its own linked move, removes the focused box through
   `removeNode` (goal and operator boxes, and locked workflows, are refused as now). Focus then
   becomes empty. No confirmation: Undo brings it back.
7. **States.** Only the moves that can act in the current state compete:
   - Paused: only resume.
   - Carrying something: only stop_drag.
   - Otherwise: focus whenever there is a candidate, start_drag, open and remove whenever something
     suitable is focused, plus the always-on functions (pause, change workflow, ...).

## Non-goals

- No change to pinch gestures (#48), the phone, or the Moves tab's recording flow beyond adding the
  remove function to the list.
- No moving or deleting existing wires by gesture in this round.
- No gestures inside an open box's inner view beyond what works there today.

## Anti-goals (a failure even if it technically works)

- Focus that jumps on its own, because the hand moved, a move misfired, or the finger drifted.
- A tap that focuses the neighbour of the box the owner held on.
- A claw that does nothing because the hand isn't over the box.
- A release that shifts the box or the wire end from where the owner had it.
- A wire created that the mouse could not create.

## Constraints

- Everything on the spec/body-moves branch rules stays: tests via `scripts/test-web.sh`, the
  CHANGELOG rule, no new dependencies, and the build after frontend changes.
- The controller stays platform-free (no DOM or React), so a native app can port it. Hit-testing
  of boxes and connections lives on the canvas side (`GestureCanvas` in
  `gestures/canvasActions.ts`).

## Claude's calls (the owner may override)

- `POINT_HOLD_MS` = 500 ms, and the hold radius is about 2 % of the canvas width. Both are
  constants, to tune after the owner tries them.
- `WIRE_SNAP` is about one box-height in screen pixels, measured from the wire's end to the
  connection dot.
- During a claw the index finger is bent, but its tip is still tracked. The carried thing follows
  that tip's displacement, so there is one point for everything.
- When a connection is pointed at, it wins over the box it belongs to: a dot under the fingertip
  is the target, otherwise the box.
- Pulling a wire from an input goes the other way (the wire's end looks for outputs). Both
  directions use the same connect rules.
- The candidate blink and the focus highlight reuse the canvas theme colours. Their exact look is
  left to the builder and checked by eyeball.
- The tap moves the fingertip, so the candidate is latched: after the tip leaves the hold radius
  it stays the candidate for `TAP_GRACE_MS` (about 600 ms). A tap's match fires after the tap
  ends, plus FIRE_SETTLE_STEPS, which is more than 400 ms after the tip first moves. A focus
  match inside that window focuses it. The tip settling on another target replaces it at once. This is what "the hold sets
  the point" means, and it is how the tap is kept from landing on a neighbour.
- The hold timer only runs while the index finger is extended (its tip farther from the wrist than
  its middle joint). The cursor still shows during a claw or a fist, but it creates no candidate
  then.
- One pointing hand: the hand whose index is extended. When both are, it stays the hand that was
  already pointing.
- A carried thing moves like a mouse drag: hand displacement × canvas size in screen pixels,
  divided by the zoom for flow coordinates (as the current carry code does).
- With a connection focused, open and remove do nothing. Only a focused box opens or is removed.
- The old "start_drag aims at the cursor when no focus move is linked" behaviour (ff5e26c) is
  replaced: start_drag acts only on the focused thing.

## Settled with the owner

- Remove asks for no confirmation. The owner chose an undo instead: the canvas Undo button,
  Ctrl+Z and the Undo move (built as 10f7ed9) bring a removed box back with its wires.

## Left to the builder

- How the canvas exposes connection hit-testing and dot positions to the gesture layer (React Flow
  handles are DOM elements in `components/nodes/BaseNode.tsx`).
- How the wire preview is drawn while carried.
- Test structure, and the split between the controller and canvasActions.
