## Goal

Let a user control the TeamAI desktop workflow canvas with hand gestures in front of the computer's webcam. Use the existing TeamAI phone voice input to start and stop the session. Mobile app development and TV casting are outside this scope.

## Behavior

- “Start gestures” enables tracking on the active desktop canvas for that user. Route start and stop through the existing authenticated voice path. If there is no unambiguous desktop target, report that to the user. Respect browser camera permission and show when tracking is active.
- Point to move a mirrored on-canvas cursor. A brief pinch and release selects a node. A double-pinch opens it through the existing node-opening action. A pinch held while moving drags the node. Release drops it through the existing position persistence path.
- Two pinched hands moving apart or together zoom around their midpoint. Suppress drag and click while zoom is active. Distinguish clicks from drags by movement and bound zoom to the existing canvas limits.
- “Stop gestures” releases the webcam and cancels any unfinished drag. Clear tracking state on tracking loss and release capture on page exit or workflow change. Preserve ordinary pointer and keyboard interaction and respect canvas edit permissions.

## Implementation approach

The current movement-recognition workflow contains a Goal and Operator. The node registry provides no browser camera input or controls for the active canvas. The TeamAI React Flow frontend owns position, selection, opening, and viewport behavior, so implement gestures there using the same actions as existing input. Reuse the existing phone transcription path for activation.

Start with lightweight hand landmark inference in the desktop browser. Keep video frames in the browser and out of storage and logs. Use smoothing and pinch thresholds that prevent repeated toggles near the boundary. The local ComfyUI service on the RX 7800 XT is available, but its queued prompt API stays out of the live control loop. If measurement shows inference delays dragging or zooming, compare CPU and supported local GPU inference with the same model and camera input before choosing the default.

## Acceptance

Verify start and stop from the existing phone voice interface against the intended desktop session. With a real desktop webcam, verify selection, opening, persistent dragging, and midpoint zoom. Check that zoom does not move nodes, tracking loss does not leave a drag active, camera denial is visible, stopping releases the camera, and mouse controls still work. Measure webcam-to-canvas delay during dragging and zooming on the target desktop. Cover gesture transitions and permission handling with automated checks where feasible.
