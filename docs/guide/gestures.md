# Hand gestures on the canvas

You can work the desktop canvas with your hands in front of the computer's webcam: select a node, open it, drag it, and zoom. You turn gestures on and off by voice from the phone. This page covers starting and stopping, the camera, each gesture, and what to do when a start is refused.

## Start and stop

On the phone, open the workflow, tap the record button and say only **"start gestures"**. Say **"stop gestures"** to turn them off. The clip must hold just the phrase. Any case works, and a final full stop or question mark is fine. Anything longer goes to the Operator as a normal message.

Both commands work while the Operator is stopped. The record button stays on, and its hint reads "The operator is not running: only “start gestures” and “stop gestures” work now." Other messages need a running Operator.

The phone shows the outcome:

- "Gestures on: the computer's camera is tracking" means gestures are working.
- "Allow the camera on the computer, in the browser's prompt or with Enable camera" means the browser on the computer is waiting for you. See the camera section below.
- "The computer's camera is unavailable: check it and say it again" means no camera could be opened.
- "Hand tracking could not load on the computer" means the hand tracker failed to load in the computer's browser, so the camera was never turned on. Reload the TeamAI page on the computer and say it again.
- "Hand tracking is still loading on the computer: say it again in a moment" means the tracker took too long to load the first time. The camera was not turned on. The tracker keeps loading, so saying it again a little later usually works.
- "Gestures off: the computer's camera is released" confirms a stop.

On the computer, a status chip at the top of the canvas reads `Gestures on` while the camera is tracking.

## One desktop tab

A start goes to the one desktop tab that has this workflow open on screen. Only a desktop counts: a window wider than phone width that is driven by a mouse or trackpad. A phone or tablet held sideways is wide enough but does not count. Two cases are refused:

- "No desktop tab has this workflow open: open it on the computer and say it again." Open TeamAI on the computer, open the same workflow, keep the tab in front, and say the command again.
- "More than one desktop tab has this workflow open: close the extra ones and say it again." Close the other tabs or windows that show this workflow, or switch them to another workflow, and say it again. A tab hidden in the background does not count.

A stop reaches every tab whose camera is on, however many tabs are open.

## The camera

- To turn gestures off from the computer, click `Stop` on the status chip. It shows while hand tracking loads, while the camera is starting and while gestures are on. You do not need the phone for this.
- Hand tracking loads first, and the camera turns on only after that, so the camera light comes on only when tracking can start.
- The first start asks the browser for camera permission on the computer. Allow it there. If you blocked it once, the chip reads "Camera blocked: allow it for this site, then" with an `Enable camera` button. Allow the camera in the browser's site settings, then click the button.
- The camera works only on a secure page: https, or `localhost` on the computer itself. On a plain http address the chip reads "The camera needs HTTPS or localhost".
- Video stays in the browser. Hand tracking runs locally in the page, and frames are never sent to TeamAI, stored or logged.
- The camera turns off when you say "stop gestures", click `Stop`, switch to another workflow, hide or close the tab, or when the tab loses contact with TeamAI. If the camera is unplugged or its permission is taken away, gestures stop by themselves.

## The gestures

Hold your hand up with the palm toward the camera. A round cursor follows the point between your thumb and index fingertips. The view is mirrored, so moving your hand right moves the cursor right. A pinch means touching your thumb and index fingertips together.

- **Select**: pinch briefly over a node and let go. The node is selected, as with a mouse click.
- **Open**: pinch twice quickly on the same node. The second must come within 350 ms of the first. A box opens to show its inside, and a Display or Picker node opens its window. This is the same thing a double click or a click does.
- **Drag**: pinch on a node, hold the pinch, and move. The node follows your hand. Let go to drop it. It snaps to the canvas grid and the new position is saved once, as with a mouse drag.
- **Zoom**: pinch with both hands. Move them apart to zoom in or together to zoom out. The canvas zooms around the point between your hands and stops at the canvas's usual zoom limits. Zooming never moves nodes. While both hands are pinched, nothing is selected or dragged.

Pinching over empty canvas, the zoom buttons or the minimap does nothing. A pinch on a button or a field inside a node selects that node, as a click there does, but it never drags the node.

## Body moves

Besides pinching, you can teach TeamAI full-body moves and link each one to a canvas function in Settings → Moves. The moves run on the GPU in the browser when it can, with the CPU as a fallback, and the chip names the one in use.

- **The table.** Each row is a function (Pause, Resume, Change workflow, Focus, Start dragging, Stop dragging, Zoom, Centre on focus, Select, Open, Pan, Stop gestures) with a Desktop and a Mobile app column. `Set` or `Change` opens the stored moves for that place. Pick one and press `Use selected`, or `Unlink` to clear it. `Show` opens the same window with the linked move playing as a stick figure in its preview, and each stored move there has its own `Show`. One function has one move per place, and one move can serve several functions. Changes to moves and links apply the next time gestures start: a session that is already running keeps the moves it learned.
- **Desktop and mobile places.** Desktop moves are seen by the computer's webcam. The Mobile app column is greyed out until the mobile app exists.
- **Pause and Resume.** Gestures always start paused. Only your Resume move acts until then, and Pause stops moves and pinches again (the pointer still shows). Gestures cannot start until both are linked: the tab shows "Gestures need a Pause and a Resume move before they can start." If you delete or unlink Pause or Resume while gestures are on, they stop with "Gestures stopped: set Pause and Resume in Settings → Moves".
- **Recording a move.** In the modal, type a name and press `Record example`. After a 3-2-1 countdown it records for 3 seconds; `Stop` ends it early. Do the move each time, 5 to 10 examples, then `Save move`. For Change workflow, record pushes both ways, at least 3 each. Recording uses its own camera session and is disabled while gestures are on ("Stop gestures to record"). The camera is released when each recording ends.
- **What is kept.** Only numbers: body and hand positions, never pictures or video. A recording is at most 30 frames a second.
- **The check.** After each save, delete or ordinary-movement change TeamAI checks your moves and says so in plain words: "Can't fire yet: re-record it", "Example N didn't fit and isn't used", or "Looks like your ordinary movement, so it may rarely fire".
- **Ordinary movement.** `Record ordinary movement` records 30 seconds of how you normally sit and move. It cuts down moves firing by accident, and it is strongly recommended.
- **Centre on focus.** The Centre on focus move (and the button on the canvas) keeps the focused box in the middle of the canvas as you move around. It follows the box your Focus move picked: each new focus brings that box to the middle.
- **This browser.** The tab shows your WebGL renderer, whether WebGPU is available and the last gestures session's speed. This is read in the browser and never sent anywhere.

## When a gesture is cut short

A drag ends without saving, and the node goes back to where it was, if any of these happens:

- your hand leaves the camera's view, or the tracker loses it;
- you start a two-hand zoom;
- you click or touch the canvas with the mouse or a finger (the real pointer always wins);
- you turn the mouse wheel over the canvas (a two-hand zoom ends too);
- gestures are stopped, or the canvas changes (another workflow, or a box opened or closed).

A pinch that starts while you are holding the mouse button down on the canvas is ignored.

## Inside an open box

An open box is read-only. Gestures there select nodes, open nested boxes and windows, and zoom. Dragging moves nothing.

## Mouse and keyboard

The mouse and keyboard work as usual while gestures are on.
