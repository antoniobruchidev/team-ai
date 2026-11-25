import { create } from 'zustand'
import type { TrackingStats } from '../gestures/useCameraGestures'

/** What the Moves tab may know of the canvas's gestures in this tab (CanvasGestures sets it). */
export interface GestureSessionState {
  /** The camera is being asked for, loading or running here. */
  on: boolean
  /** The last session's delegate, rate and time per frame (kept after it ends); null before any. */
  last: TrackingStats | null
  /** Ends the session with "Gestures stopped: set Pause and Resume in Settings → Moves"; null when no canvas is mounted. */
  stopWithMessage: (() => void) | null
}

export const useGestureSession = create<GestureSessionState>()(() => ({ on: false, last: null, stopWithMessage: null }))
