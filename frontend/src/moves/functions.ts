/**
 * The canvas functions a move can be linked to, with the copy the Moves tab shows (eyeball
 * preview #286). Ids match the backend's FUNCTIONS, in the same order. Platform-free.
 */
export interface FunctionInfo {
  label: string
  description: string
  kind: 'trigger' | 'continuous'
}

export const FUNCTION_INFO: Record<string, FunctionInfo> = {
  pause: { label: 'Pause', description: 'Stop acting on moves and pinches until Resume; the pointer still shows', kind: 'trigger' },
  resume: { label: 'Resume', description: 'Start acting on moves and pinches again', kind: 'trigger' },
  change_workflow: { label: 'Change workflow', description: 'Push left or down for the next workflow, right or up for the previous one', kind: 'trigger' },
  focus: { label: 'Focus', description: 'Focus the box under your hand', kind: 'trigger' },
  start_drag: { label: 'Start dragging', description: 'Pick up the focused box and carry it with your hand', kind: 'trigger' },
  stop_drag: { label: 'Stop dragging', description: 'Drop the box you are carrying', kind: 'trigger' },
  zoom: { label: 'Zoom', description: 'Zoom the canvas with the distance between your hands', kind: 'continuous' },
  centre_on_focus: { label: 'Centre on focus', description: 'Keep the focused box in the middle of the canvas', kind: 'trigger' },
  select: { label: 'Select', description: 'Select the box under your hand', kind: 'trigger' },
  open: { label: 'Open', description: 'Open the box under your hand', kind: 'trigger' },
  undo: { label: 'Undo', description: 'Undo the last change to the canvas, like Ctrl+Z', kind: 'trigger' },
  pan: { label: 'Pan', description: 'Move the canvas with your hand', kind: 'continuous' },
  stop_gestures: { label: 'Stop gestures', description: 'Turn the camera controls off', kind: 'trigger' },
}
