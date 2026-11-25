# Body moves — design

Date: 2026-11-25. Status: for the owner to read and approve. Builds on PR #48
(hand gestures on the desktop canvas, started by phone voice).

## Intent

Control the TeamAI canvas with the whole body, through moves the owner
invents and teaches by showing them to the camera. The hand-pinch gestures in
#48 were a starting point: the owner wants a vocabulary of their own (arms,
hand shapes, turns, frames), not a fixed set. That is why the tracking needs
the GPU: the body skeleton and both hands' fingers, every frame.

Two places use it:

- **Desktop:** the owner faces the computer's webcam, mostly with arm moves.
- **Mobile app (not built yet; the design must allow it):** the phone stands on
  a stand under a big display, back camera facing the owner, casting its screen
  to that display. The owner stands back and moves.

## Goals

- Track the body skeleton and both hands together in the browser, on the GPU,
  with the CPU as a fallback.
- **Teach by showing.** The owner names a move, records 5–10 examples, and
  saves it. TeamAI recognises it from then on. No model training on a GPU, no
  data leaves the machine.
- A fixed list of **functions** (what TeamAI does). The owner links each
  function to one move per place: one for the desktop, one for the mobile app.
  Either can be empty.
- **Pause** and **Resume** are functions too, and must be set for a place
  before gestures can start there.
- Settings gets a **Moves** tab to manage it all (layout below).

## The owner's first moves (their words, not to be reinterpreted)

1. Grabbing one side of the screen with both arms and pushing it to the other
   side → change workflow.
2. The claw: the hand wide open, fingers held stiff and curled as if about to
   grab something, moving forward toward a box → focus that box.
3. Following focus, turning the hand clockwise → start dragging.
4. Turning it counter-clockwise → stop dragging.
5. Both hands, thumb and index finger forming two opposite corners of a
   square: spreading apart → zoom in, closing in → zoom out.

More will follow; the owner defines them. These five are the first ones the
owner will record, not built-in rules.

## Non-goals

- Building the mobile app, or casting. The design leaves room for both; the
  build is desktop only.
- Training or fine-tuning a neural network. MediaPipe's ready-made body and hand
  models see the skeleton; only the small layer that recognises the owner's
  moves learns, from their examples.
- Moves shared between people or sold as presets. The vocabulary is the
  owner's.
- Video anywhere outside the browser.

## Anti-goals (a failure even if it technically works)

- A move firing when the owner did not mean it: talking with the hands,
  stretching, reaching for a cup. Pause/Resume exists for this, and recognition
  must favour missing a move over firing a wrong one.
- A recording that holds video or images. A recording is skeleton points over
  time, nothing else.
- A move taught at the desk silently used on the mobile app, or the reverse.
- The canvas moving because of a gesture while the owner uses the mouse or
  keyboard (as in #48: real input wins).
- Gestures starting on a place that has no Pause and Resume moves.

## Constraints

- Browser: MediaPipe's Pose Landmarker and Hand Landmarker, in the same
  `@mediapipe/tasks-vision` package #48 pinned, GPU (WebGL) delegate by default,
  CPU when GPU initialisation fails. The owner's Chrome runs WebGL on the AMD
  RX 7800 XT (ANGLE over Mesa radeonsi, WebGL 2), checked 2026-11-24.
- Models downloaded at build time with a pinned SHA-256 and size, served from
  TeamAI's own origin, as #48 does for the hand model.
- Everything in #48 stays: voice "start gestures" / "stop gestures", one
  eligible desktop tab, the Stop button, camera release on every exit, desktop
  only (not the phone web page).
- The phone web page stays basic (AGPL; the store app is where the mobile half
  lands).
- Public repo: no real hosts, IPs or secrets.

## Design (what the owner decided)

### Moves and functions

- A **move** is a name plus its recorded examples (skeleton sequences) and the
  **place** it was taught on (`desktop` or `mobile`). It can be used only on
  that place.
- A **function** is one of TeamAI's canvas actions. Each is either a
  **trigger** (fires once when the move is recognised) or **continuous**
  (follows the body while the move is held, such as zoom following the
  distance between the hands).
- A **link** joins a function to a move on one place. One move per function per
  place.

### Pause and Resume

- Both are functions in the list and must be linked on a place before gestures
  start there. "start gestures" without them is refused with a message naming
  the Moves tab.
- While paused, only Resume is recognised.

### Settings → Moves tab (the owner approved the mockup, eyeball preview #286)

- A searchable list of functions, each with its kind (trigger or continuous)
  and one line on what it does.
- A **Desktop** column and a **Mobile app** column. Each shows the linked move's
  name or "not set", a **Set** button (**Change** once set) and **Show**.
- The Mobile column is visible but disabled until the mobile app exists.
- **Set/Change** opens a modal for that function and place:
  - the moves already stored for that place, with their example count, each with
    **Show** and **Delete**; one is picked and **Use selected** links it;
  - **Add a new move**: a name, **Record example** with a short countdown, 5–10
    examples, then **Save move**;
  - a preview that plays a stored move back as a stick figure.
- **Show** plays the linked move back as a stick figure.

## Claude's calls (the owner may override)

- **The #48 pinch gestures** (tap to select, double pinch to open, pinch drag,
  two-hand pinch zoom) keep covering any function that has no linked move on
  that place; a linked move replaces the pinch for that function. Pause applies
  to both: while paused, neither pinches nor moves act. The functions list
  includes the pinch actions (select node, open node, pan canvas, stop
  gestures) so the owner can give them moves too.
- **A move switches a function on; the function decides what it follows.**
  Teaching gives a yes or no ("this move happened"), not a quantity. Each
  function fixes in code what it aims at and what it follows:
  - zoom follows the distance between the two hands that made the move;
  - focus aims at the box under the hand that made the move;
  - while dragging, the node follows the hand that made the turn (this answers
    "hand, arm or body": the hand);
  - change workflow takes the push's direction from the arms' motion (see the
    settled directions below).
- **Fixed context per function:** start drag only after a focus, stop drag only
  while dragging, zoom and change workflow never while dragging. This lives in
  code, not in the owner's settings.
- **"Not a move" examples:** the Moves tab offers a one-time recording per
  place of ordinary movement (talking with the hands, stretching, reaching for
  a cup) for about 30 seconds. Recognition treats it as the "no move" class. It
  is recommended, not required; without it, recognition uses stricter
  thresholds.
- **Speed floor:** if body plus both hands runs below 15 frames per second on
  the GPU, hand detection runs only around the hands the pose finds. If it is
  still below 15, gestures still ship and the measured speed is reported to the
  owner.
- **Change workflow keeps the session:** a workflow changed by the move keeps
  the camera on and the session moves with the tab to the new workflow. A
  workflow changed by any other means still ends the session, as in #48.
- **Start paused:** after "start gestures", nothing fires until the Resume move.
- **A move can be linked to more than one function.** The modal says which
  other functions use it. **Delete** removes the move and clears every link to
  it.
- **Where moves are stored:** on the backend, in the owner's data folder (as
  JSON skeleton points, never images), so the mobile app can use the same store
  later. Owner-only routes behind the shared identity layer, like every other
  setting.
- **Recognition favours precision:** a move fires only when it clearly matches
  its own examples better than any other move on that place and better than
  "no move". The exact matching method (for example template matching over
  normalised skeleton sequences) is the builder's, as long as it trains in the
  browser in seconds from 5–10 examples.
- **"Forward toward the screen"** is read from the hand growing larger in the
  image and from the pose depth MediaPipe gives, since a single camera judges
  depth poorly.
- **GPU first, measured:** the build records frames per second and the time
  per frame for body and hands together on the owner's desktop, and reports
  them.

## Settled with the owner after the builder check

- **Change workflow walks the sidebar's order, and direction matters:** pushing
  left or down goes to the next workflow; pushing right or up goes to the
  previous one.
- **Focus a box = a single click on it:** it selects the box, nothing more.
- **Centre on focus, as its own control and function:** the canvas gets a
  button that keeps the view centred on whatever is focused, and the functions
  list gets "Centre on focus" so the owner can give it a move too. Claude's
  reading: the button is a toggle (on: the view follows the focused node; off:
  the view stays where it is); the owner may say it should centre once instead.

## Left to the builder

- The matching method, its features and thresholds, within the precision rule.
- The recording format, the countdown length, and how the stick figure is drawn.
- How Pose and Hand landmarks are combined per frame, and whether hand
  detection runs only where the pose shows a hand.
- Exact copy, within the shapes above.
