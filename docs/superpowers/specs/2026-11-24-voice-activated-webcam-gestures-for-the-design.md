## Goal

Let a user control the TeamAI desktop workflow canvas with hand gestures in front of the computer's webcam. Use the existing TeamAI phone voice input to start and stop the session. Mobile app development and TV casting are outside this scope.

## Behavior

- “Start gestures” enables tracking on the active desktop canvas for that user. Route start and stop through the existing owner-authenticated voice path. Any device approval checks apply through TeamAI’s shared identity layer when available. If zero or multiple eligible desktop tabs have that workflow open, show an actionable message in the existing phone recorder and leave all cameras off. The owner can close the extra tab and repeat the command. The phone uses the existing recorder and status area. Respect browser camera permission and show when tracking is active.
- Point to move a mirrored on-canvas cursor. A brief pinch and release selects a node. A double-pinch opens it through the existing node-opening action. A pinch held while moving drags the node. Release drops it through the existing position persistence path.
- Two pinched hands moving apart or together zoom around their midpoint. Suppress drag and click while zoom is active. Distinguish clicks from drags by movement and bound zoom to the existing canvas limits.
- “Stop gestures” releases the webcam and cancels any unfinished drag. Clear tracking state on tracking loss and release capture on page exit or workflow change. Preserve ordinary pointer and keyboard interaction and respect canvas edit permissions.

## Implementation approach

The current movement-recognition workflow contains a Goal and Operator. The node registry provides no browser camera input or controls for the active canvas. The TeamAI React Flow frontend owns position, selection, opening, and viewport behavior, so implement gestures there using the same actions as existing input. Reuse the existing phone transcription path for activation.

Start with lightweight hand landmark inference in the desktop browser. Keep video frames in the browser and out of storage and logs. Use smoothing and pinch thresholds that prevent repeated toggles near the boundary. If measurements show that inference delays dragging or zooming, compare the browser’s MediaPipe CPU and WebGL GPU delegates with the same model, camera input and workload before choosing the default.

## Acceptance

Verify start and stop from the existing phone voice interface against the intended desktop session. With a real desktop webcam, verify selection, opening, persistent dragging, and midpoint zoom. Check that zoom does not move nodes, tracking loss does not leave a drag active, camera denial is visible, stopping releases the camera, and mouse controls still work. Measure webcam-to-canvas delay during dragging and zooming on the target desktop. Cover gesture transitions and permission handling with automated checks where feasible.

## Build and release requirements

- Start implementation after the device-approval and shell-window branch merges. Recheck the voice endpoint, identity integration, app startup and canvas mount against the merged main branch before editing. Keep authorization in the shared owner identity layer.
- Pin `@mediapipe/tasks-vision` to `0.10.32` in the frontend manifest and lockfile. Copy its matching WebAssembly runtime from the locked npm package into the frontend build under `/assets/gestures/wasm/`. Vendor Google's Hand Landmarker float16 model version 1 at `frontend/public/assets/gestures/hand_landmarker.task`, with its upstream source, SHA-256 and applicable license notices alongside it. Include Apache-2.0 notices for the MediaPipe runtime and verify the model's redistribution terms before committing it. Serve runtime and model from TeamAI's origin and verify capture works with external requests blocked.
- Run automated tests only through `scripts/test.sh` and `scripts/test-web.sh`, including targeted checks. Use the frontend build separately for production bundle verification.
- Add an entry under Unreleased in `CHANGELOG.md` and a linked `docs/guide/gestures.md` page covering voice commands, desktop camera permission, gesture controls, how to stop and the one-tab requirement.
