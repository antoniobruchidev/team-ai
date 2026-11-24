# Desktop Webcam Gestures Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use subagent-driven-development (recommended) or executing-plans to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal** Let the owner start and stop desktop webcam control with the existing phone voice interface and use hand gestures to select, open, drag and zoom on the active workflow canvas.

**Architecture** The existing voice endpoint recognizes two exact commands and sends them to a single eligible desktop tab for the same workflow. The desktop processes camera frames locally, converts hand landmarks to gesture actions, and applies those actions through the existing canvas controls.

**Tech stack** FastAPI, React, TypeScript, React Flow, browser media capture, MediaPipe Hand Landmarker, pytest and Vitest.

**Spec** `docs/superpowers/specs/2026-11-24-voice-activated-webcam-gestures-for-the-design.md`

## Global constraints

- Mobile app development and TV casting are outside this scope.
- Keep video frames in the browser and out of storage and logs.
- Preserve ordinary pointer and keyboard interaction and respect canvas edit permissions.
- Start with the MediaPipe CPU delegate. Compare the browser’s WebGL GPU delegate with the same model, camera input and workload only if measurement shows inference delays dragging or zooming.
- Run automated tests from the repository root exclusively through `scripts/test.sh` and `scripts/test-web.sh`, including targeted tests. Run the production build separately.
- Start implementation after the device-approval and shell-window branch merges. Before editing, update the feature branch from merged main and recheck `backend/app/main.py`, `backend/app/api/voice.py`, shared `backend/app/api/identity.py`, `frontend/src/components/Canvas.tsx` and the shell mount. Preserve the merged ownership checks and mount one gesture controller for the active canvas.

## Review focus

- Two visible desktop tabs for one workflow must produce a clear ambiguity error, with neither tab starting.
- A late camera permission result after stop or navigation must release every returned track.
- A hand disappearing mid-drag must revert the preview and produce no position write.
- A pinch remaining closed after two-hand zoom must produce no click or drag until release.
- A real mouse drag and a gesture drag must never simultaneously own a node position preview.

## File map

- `backend/app/api/voice.py` recognizes commands and preserves the current transcription and Operator delivery for other speech. `backend/app/api/canvas_gestures.py` handles desktop presence and delivery. `backend/app/main.py` registers and initializes the in-memory broker.
- `frontend/src/api/client.ts` implements typed requests. `frontend/src/components/phone/Recorder.tsx` reports voice delivery outcomes.
- `frontend/src/gestures/recognizer.ts` holds the gesture state machine. `frontend/src/gestures/useCameraGestures.ts` manages camera and model lifecycle. `frontend/src/components/CanvasGestures.tsx` owns desktop presence, session status and cursor rendering.
- `frontend/src/components/Canvas.tsx` binds gesture actions to React Flow. `frontend/src/components/BoxView.tsx` exposes the corresponding selection and open actions for nested canvases where supported.

### Task 1 — Route phone commands to one desktop canvas

**Files** Create `backend/app/api/canvas_gestures.py` and `backend/tests/api/test_canvas_gestures.py`. Modify `backend/app/api/voice.py`, `backend/app/main.py`, and `backend/tests/api/test_voice_api.py`.

**Interfaces** `parse_gesture_command(text: str) -> Literal["start", "stop"] | None`. Owner-only `POST /workflows/{slug}/canvas-gestures/{tab_id}/poll` refreshes a short-lived presence lease and returns `{command: {id, action} | null}`. Owner-only `POST /workflows/{slug}/canvas-gestures/{tab_id}/ack` accepts `{id, status}` with statuses `active`, `stopped`, `permission_required`, `unavailable`. An optional `{gesture: {action, status}}` extends the existing voice success payload. Apply the shared `require_owner` dependency to every route. Device approval applies through that dependency when present. Use the authenticated owner scope and random per-tab IDs to bind leases. Reuse a device identifier from the principal only if the shared identity layer exposes one. Do not add a separate approval mechanism.

- [ ] Add API tests for exact case-insensitive commands with whitespace and trailing sentence punctuation, ordinary dictation containing the same words, owner-only access, different workflow isolation and wrong-tab acknowledgments. Assert zero and two eligible leases yield actionable 409 responses and queue nothing. Assert a stop still reaches an active or starting session after a second eligible tab opens, cancels a queued start, and sends nothing to the second tab. Assert a recognized command never reaches the Operator and works with its process stopped. Assert other speech retains the process identity check and existing guarded delivery.
- [ ] Run `scripts/test.sh tests/api/test_voice_api.py tests/api/test_canvas_gestures.py -q`. Expect the new behavior tests to fail before implementation.
- [ ] Implement a per-app in-memory broker using monotonic expiry and bounded storage. Poll every second on the client with a five-second lease. Give commands unique IDs and short delivery deadlines. Repeated polls may return the same ID until acknowledged, so consumers deduplicate. Expired start commands cannot turn on a camera after a tab reconnects. Dispatch a stop preferentially to the active or starting session for that workflow and invalidate any pending start there. If a start becomes ambiguous before pickup, cancel it. Bound the wait for an acknowledgment and report absence of acknowledgment clearly. Clean up expired state on access and remove the lease on explicit desktop disconnect when possible.
- [ ] Match commands after existing transcription and before Operator delivery. Capture the process identity at upload start if one exists, then require the original live process only for ordinary dictation. Preserve size limits, busy handling and temporary audio cleanup.
- [ ] Rerun the API tests and commit as `feat: route voice gesture commands to the desktop canvas`.

### Task 2 — Classify gestures from landmarks

**Files** Create `frontend/src/gestures/recognizer.ts` and `frontend/src/test/gestureRecognizer.test.ts`.

**Interfaces** Export `createGestureRecognizer(): GestureRecognizer`, with `update(frame: GestureFrame): GestureAction[]` and `reset(): GestureAction[]`. A frame contains a monotonic timestamp and up to two consistently identified hands with a smoothed pointer in canvas-relative CSS pixels and thumb-to-index distance divided by palm size. Publish cursor, pinch start, pinch release, drag start, drag move, drop, cancel and zoom start/update/end actions. The canvas owns node hit-testing and same-node double-pinch timing.

- [ ] Add timestamped fixture tests. Assert threshold jitter does not toggle a pinch, small pointer travel produces a tap, and a held pinch crossing the movement threshold produces one drag start and one drop. Assert tracking loss emits cancel with no drop. Assert a second pinched hand cancels any drag preview, zoom reports midpoint and separation, and exiting zoom has no click or drag until all pinches release.
- [ ] Run `scripts/test-web.sh src/test/gestureRecognizer.test.ts`. Expect the new tests to fail before implementation.
- [ ] Implement the recognizer as state transitions with timestamps supplied by the caller. Use separate close and release thresholds normalized to palm size, smoothing on pointer positions and a CSS-pixel drag threshold. Keep initial tuning constants named and local. Require a fresh visible release after reacquisition before accepting a new pinch.
- [ ] Rerun the test and commit as `feat: classify desktop hand gestures`.

### Task 3 — Connect desktop commands to local camera capture

**Files** Create `frontend/src/gestures/useCameraGestures.ts`, `frontend/src/components/CanvasGestures.tsx` and `frontend/src/test/CanvasGestures.test.tsx`. Modify `frontend/src/api/client.ts`, `frontend/src/components/phone/Recorder.tsx`, `frontend/src/test/Recorder.test.tsx`, `frontend/package.json` and `frontend/package-lock.json`. Create `frontend/scripts/prepare-gesture-model.mjs` and `frontend/public/assets/gestures/THIRD_PARTY_NOTICES.md`. Add an exact ignore rule for the generated `frontend/public/assets/gestures/hand_landmarker.task`. Modify `frontend/vite.config.ts` for matching runtime assets in development and the production build.

**Interfaces** `useCameraGestures({onFrame, onReset}): {start: () => Promise<CameraStatus>, stop: () => void, status: CameraStatus}`. Camera status includes idle, requesting, active, permission-required and unavailable. `CanvasGestures` receives the current workflow slug, canvas bounds and an action callback. The parent mounts one controller for the visible desktop canvas.

- [ ] Add tests with an injected fake tracker and media stream. Assert receiving a new start calls camera capture once, duplicate IDs are acknowledged without restarting, and stop, workflow change, hidden tab and unmount release tracks and clear state. Resolve a permission promise after stop and assert all late tracks stop. Assert denial is visible and reported to the phone. Assert an authenticated desktop workflow change invalidates old commands and the phone shows success or a short actionable error in the existing recorder status area while ordinary voice responses keep their current copy. Keep the current recorder and navigation.
- [ ] Run `scripts/test-web.sh src/test/CanvasGestures.test.tsx src/test/Recorder.test.tsx`. Expect new tests to fail before implementation.
- [ ] Implement visibility-aware polling with one request in flight and cancellation on scope change. Poll only from the desktop canvas. Report startup success only once capture and tracking are ready. If the browser needs local permission or interaction, give the desktop a clear enable prompt and give the phone a permission-required result. Remove stale prompts on stop. Release the session after loss of backend contact beyond its lease.
- [ ] Before editing the frontend manifest, verify the exact `0.10.32` release and its publish timestamp against the official npm registry (`npm view @mediapipe/tasks-vision time --json`, read the `0.10.32` entry). Require at least 14 days since publication. Pin the verified version in the manifest and lockfile. Serve its matching WASM loader and binaries from `/assets/gestures/wasm/` in Vite development and production.
- [ ] Prepare Google's Hand Landmarker float16 v1 at build and dev setup time. Wire the same preparation script into `prebuild` and `predev`. Fetch only from `https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task` into a temporary file. The expected SHA-256 is `fbc2a30080c3c557093b5ddfc334698132eb341044ccee322ccf8bcf3607cde1` and the expected size is 7,819,105 bytes. Verify the hash before moving the file to the ignored public asset path. Check the hash on cached files too. A missing download or a digest mismatch must fail setup with an actionable error. Never derive the expected digest from the same download or silently update it.
- [ ] Confirm model redistribution terms before shipping and record the Google source, fixed digest and applicable terms beside the runtime's Apache-2.0 notices. The checksum matches the [LiteRT community model card](https://huggingface.co/litert-community/MediaPipe-HandLandmarker-Full) and the [Vercel vGPU provenance record](https://github.com/vercel-labs/vgpu/blob/canary/apps/docs/public/models/mediapipe-hands/provenance.md) for the exact Google URL. The operator's environment could not fetch the binary directly. Test that corrupted bytes are rejected and that the built app uses only same-origin assets for capture.
- [ ] Load the local CPU tracker lazily, request video only and use one outstanding inference per frame. Prefer off-main-thread inference where the chosen runtime supports it. Drop stale frames and ignore results from prior sessions. Mirror horizontal coordinates once, smooth pointer positions and convert to canvas-relative coordinates. Stop callbacks, dispose model resources and stop tracks on every exit. Display camera status and a cursor that never intercepts pointer events.
- [ ] Rerun the frontend tests and commit as `feat: capture webcam gestures locally`.

### Task 4 — Apply gestures to the active React Flow canvas

**Files** Modify `frontend/src/components/Canvas.tsx` and `frontend/src/components/BoxView.tsx`. Create `frontend/src/test/CanvasGestureActions.test.tsx`.

**Interfaces** Consume `GestureAction[]` from `CanvasGestures`. Share the same selection, open and position helpers used by the mouse handlers. The current root canvas uses `onNodesChange`, `openBoxNode`, `useWindows.getState().openDisplay` and `useWorkflow.getState().moveNode`; use the current nested canvas store actions for operations supported there.

- [ ] Add integration tests with injected action sequences. Assert a pinch selects one node and two taps on the same node within 350 ms open it once through the existing action. Assert pointer travel converts correctly at non-unit zoom and a drop commits one snapped position. Assert cancellation, stop, permission changes and concurrent mouse input produce no gesture write. Assert zoom preserves the flow point under its midpoint, clamps to the canvas limits and never changes node positions. Assert ordinary click, double click and drag still take their existing paths.
- [ ] Run `scripts/test-web.sh src/test/CanvasGestureActions.test.tsx src/test/CanvasMenu.test.tsx src/test/BoxView.test.tsx`. Expect new integration cases to fail before implementation.
- [ ] Bind the controller to the current canvas. Resolve the topmost eligible node at pinch start within its bounds and avoid controls or overlays. Preview drag using the existing transient position state. On drop, snap with the same grid and write once via the normal persistence action after rechecking permissions and node identity. Cancel preview on tracking loss, zoom takeover, conflicting pointer input or canvas identity change. A nested read-only canvas permits navigation actions allowed by its existing UI and cannot persist node moves.
- [ ] On zoom start capture the baseline separation, zoom and flow-space point under the midpoint. Scale zoom by the separation ratio and compute the viewport translation that maps that flow-space point to the current midpoint. Use existing bounds and avoid overlapping animated viewport writes.
- [ ] Rerun frontend tests and confirm the tests pass.
- [ ] Add one plain-language line under `## [Unreleased]` → Added in `CHANGELOG.md`. Create `docs/guide/gestures.md` and link it from `docs/guide/phone-voice.md`. Cover both voice commands, desktop camera permission, browser-local processing, each gesture, how to stop, and how to resolve the one-tab requirement for starting.
- [ ] Commit the canvas changes, changelog and guide together as `feat: control the workflow canvas with hand gestures`. For a cloud build, list the unverified UI claims in the commit body for the owner’s local check, in accordance with `CLAUDE.md`.

### Task 5 — Verify the build and hand off real-device checks

- [ ] Run `scripts/test.sh tests/api/test_voice_api.py tests/api/test_canvas_gestures.py -q` and `scripts/test-web.sh` and `(cd frontend && npm run build)` from the repository root in separate shells. Require passing tests and a successful production build.
- [ ] For a local session with the hardware available, follow the repository’s eyeball process after the commit. In a GitHub Actions build, run the automated checks above, skip eyeball filing and real-device checks, and hand them to the operator for local verification after merge. For that verification, use the real phone and computer webcam and say both commands, then verify selection, opening, drag persistence after reload and two-hand zoom. With two desktop tabs, verify that start is refused. Start with one tab, then open a second and verify that stop still releases the camera. Repeat with denied camera permission, tracking loss during a drag and a workflow switch. Use the browser camera indicator to verify stop releases capture. Verify mouse and keyboard still operate.
- [ ] During local verification, record browser, CPU, camera frame rate and observed drag and zoom latency. Use frame timing to measure inference and frame-to-canvas update times separately, plus an external view of hand and screen if measuring full physical motion-to-display delay. Record median and 95th-percentile times for both gestures. If inference is the source of visible lag, repeat the measurements on the same desktop using MediaPipe’s browser WebGL GPU delegate (`baseOptions.delegate: 'GPU'`) with the same model and input. Choose based on end-to-end latency and tracking reliability. Keep CPU as the fallback if GPU initialization fails.
- [ ] Report automated results with the build review. List real-device claims as unverified until the local check and report those results separately after merge.
