/**
 * Turns the matcher's matches into canvas actions: the functions a move is linked to, with their
 * context (paused, focus before drag, no zoom or workflow change while dragging) and what each one
 * follows (the turning hand, the two hands' distance, the arms' push). Also passes #48's pinch
 * actions for the functions that have no linked move.
 *
 * Platform-free (no DOM, React or clock; time comes from the frames) so a native app can port it.
 * Coordinates are the frame's: mirrored 0..1 of the usable camera area; the caller maps them.
 */
import type { BodyFrame, Side } from './bodyTracker'
import type { MoveMatch } from './matcher'
import type { GestureAction } from '../gestures/recognizer'

/** The push direction is the wrist midpoint's displacement over this long before the match. */
export const MATCH_SPAN_MS = 1000
/** A drag whose turning hand is missing for longer than this ends reverted. */
export const DRAG_LOST_MS = 500

export interface Point {
  x: number
  y: number
}

export type MoveAction =
  | { type: 'pause' }
  | { type: 'resume' }
  | { type: 'workflow'; step: 1 | -1 }
  | { type: 'focus'; at: Point }
  | { type: 'select'; at: Point }
  | { type: 'open'; at: Point }
  | { type: 'dragStart'; hand: Side }
  | { type: 'dragMove'; at: Point }
  /** commit false: revert (lost hand or body, pause, stop gestures, reset), as #48's cancel. */
  | { type: 'dragEnd'; commit: boolean }
  | { type: 'zoomStart'; separation: number; mid: Point }
  | { type: 'zoomUpdate'; separation: number; mid: Point }
  | { type: 'zoomEnd' }
  | { type: 'pan'; dx: number; dy: number }
  | { type: 'centreToggle' }
  | { type: 'stopGestures' }
  | { type: 'pinch'; actions: GestureAction[] }

export interface MoveControllerDeps {
  /** The matcher's stillHeld: the hands that made the move are tracked and in its hand shape. */
  stillHeld(moveId: string, f: BodyFrame): boolean
}

export interface MoveController {
  update(f: BodyFrame, match: MoveMatch | null, pinch: GestureAction[]): MoveAction[]
  paused(): boolean
  /** Back to paused with nothing in progress; returns the ends (reverted) of what was. */
  reset(): MoveAction[]
}

/** Function ids whose #48 pinch gestures cover them when they have no linked move. */
const PINCH_TAP = ['select', 'open']
const PINCH_DRAG = ['pan', 'start_drag']
const PINCH_ZOOM = ['zoom']

const LEFT_WRIST = 15
const RIGHT_WRIST = 16
const THUMB_TIP = 4
const INDEX_TIP = 8

function pointerOf(pts: Float32Array): Point {
  return {
    x: (pts[THUMB_TIP * 3] + pts[INDEX_TIP * 3]) / 2,
    y: (pts[THUMB_TIP * 3 + 1] + pts[INDEX_TIP * 3 + 1]) / 2,
  }
}

function handPointer(f: BodyFrame, side: Side): Point | null {
  const h = f.hands.find((x) => x.side === side)
  return h ? pointerOf(h.pts) : null
}

/** The midpoint of the two wrists: the pose's, else the hands' own. */
function wristMid(f: BodyFrame): Point | null {
  const p = f.pose
  if (p && p.length >= RIGHT_WRIST * 4 + 2) {
    return {
      x: (p[LEFT_WRIST * 4] + p[RIGHT_WRIST * 4]) / 2,
      y: (p[LEFT_WRIST * 4 + 1] + p[RIGHT_WRIST * 4 + 1]) / 2,
    }
  }
  if (f.hands.length === 0) return null
  let x = 0
  let y = 0
  for (const h of f.hands) {
    x += h.pts[0]
    y += h.pts[1]
  }
  return { x: x / f.hands.length, y: y / f.hands.length }
}

export function createMoveController(
  links: Record<string, string>,
  deps: MoveControllerDeps = { stillHeld: () => false },
): MoveController {
  let isPaused = true
  /** A focus happened, it is the latest, and no drag has started since. */
  let focused = false
  let drag: { hand: Side; seen: number } | null = null
  let zoom: { moveId: string } | null = null
  let pan: { moveId: string; hand: Side | null; last: Point | null } | null = null
  let trail: { t: number; p: Point }[] = []

  const linked = (fn: string, moveId: string) => links[fn] === moveId
  const free = (fns: string[]) => fns.every((fn) => links[fn] === undefined)

  /** Ends what is in progress, reverted. */
  function endActive(out: MoveAction[]) {
    if (drag) out.push({ type: 'dragEnd', commit: false })
    if (zoom) out.push({ type: 'zoomEnd' })
    drag = null
    zoom = null
    pan = null
  }

  /** The workflow step from the wrist midpoint's displacement over the last MATCH_SPAN_MS. */
  function pushStep(f: BodyFrame): 1 | -1 | null {
    const first = trail.find((s) => s.t >= f.t - MATCH_SPAN_MS)
    const last = trail[trail.length - 1]
    if (!first || !last || first === last) return null
    const dx = (last.p.x - first.p.x) * f.aspect
    const dy = last.p.y - first.p.y
    if (dx === 0 && dy === 0) return null
    // Mirrored x grows toward the owner's right; y grows downward.
    if (Math.abs(dx) >= Math.abs(dy)) return dx < 0 ? 1 : -1
    return dy > 0 ? 1 : -1
  }

  function twoHands(f: BodyFrame) {
    const left = f.hands.find((h) => h.side === 'left')
    const right = f.hands.find((h) => h.side === 'right')
    if (left && right) return [left, right]
    return f.hands.length >= 2 ? [f.hands[0], f.hands[1]] : null
  }

  function zoomGeometry(f: BodyFrame) {
    const two = twoHands(f)
    if (!two) return null
    const a = pointerOf(two[0].pts)
    const b = pointerOf(two[1].pts)
    return { separation: Math.hypot(b.x - a.x, b.y - a.y), mid: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 } }
  }

  /** The turning hand, or the pan hand: the match's, else the only hand in view. */
  function pickHand(f: BodyFrame, match: MoveMatch): Side | null {
    return match.hand ?? f.hands[0]?.side ?? null
  }

  function follow(f: BodyFrame, out: MoveAction[]) {
    if (drag) {
      const at = handPointer(f, drag.hand)
      if (at) {
        drag.seen = f.t
        out.push({ type: 'dragMove', at })
      } else if (f.t - drag.seen > DRAG_LOST_MS) {
        out.push({ type: 'dragEnd', commit: false })
        drag = null
      }
    }
    if (zoom) {
      if (!deps.stillHeld(zoom.moveId, f)) {
        out.push({ type: 'zoomEnd' })
        zoom = null
      } else {
        const g = zoomGeometry(f)
        if (g) out.push({ type: 'zoomUpdate', ...g })
      }
    }
    if (pan) {
      if (!deps.stillHeld(pan.moveId, f)) {
        pan = null
      } else if (pan.hand) {
        const at = handPointer(f, pan.hand)
        if (at) {
          if (pan.last) out.push({ type: 'pan', dx: at.x - pan.last.x, dy: at.y - pan.last.y })
          pan.last = at
        }
      }
    }
  }

  function act(fn: string, f: BodyFrame, match: MoveMatch, wasPaused: boolean, out: MoveAction[]) {
    switch (fn) {
      case 'pause':
        if (wasPaused) return
        endActive(out)
        isPaused = true
        out.push({ type: 'pause' })
        return
      case 'resume':
        if (!wasPaused) return
        isPaused = false
        out.push({ type: 'resume' })
        return
    }
    // Only the state the match found counts: one match never pauses and resumes, nor acts on resume.
    if (wasPaused) return
    switch (fn) {
      case 'change_workflow': {
        if (drag) return
        const step = pushStep(f)
        if (step) out.push({ type: 'workflow', step })
        return
      }
      case 'focus':
        if (drag || !match.at) return
        focused = true
        out.push({ type: 'focus', at: match.at })
        return
      case 'start_drag': {
        if (drag || !focused) return
        const hand = pickHand(f, match)
        if (!hand) return
        focused = false
        drag = { hand, seen: f.t }
        out.push({ type: 'dragStart', hand })
        return
      }
      case 'stop_drag':
        if (!drag) return
        drag = null
        out.push({ type: 'dragEnd', commit: true })
        return
      case 'zoom': {
        if (drag || zoom) return
        const g = zoomGeometry(f)
        if (!g) return
        zoom = { moveId: match.moveId }
        out.push({ type: 'zoomStart', ...g })
        return
      }
      case 'centre_on_focus':
        out.push({ type: 'centreToggle' })
        return
      case 'select':
      case 'open':
        if (match.at) out.push({ type: fn, at: match.at })
        return
      case 'pan': {
        if (pan) return
        const hand = pickHand(f, match)
        pan = { moveId: match.moveId, hand, last: hand ? handPointer(f, hand) : null }
        return
      }
      case 'stop_gestures':
        endActive(out)
        out.push({ type: 'stopGestures' })
        return
    }
  }

  /** The #48 pinch actions the canvas should still see. */
  function passPinch(pinch: GestureAction[]): GestureAction[] {
    const tap = free(PINCH_TAP)
    const dragFree = free(PINCH_DRAG)
    const zoomFree = free(PINCH_ZOOM)
    return pinch.filter((a) => {
      switch (a.type) {
        case 'cursor':
        case 'cursorLost':
          return true
        case 'tap':
          return tap
        case 'dragStart':
        case 'dragMove':
        case 'drop':
          return dragFree
        case 'pinchStart':
        case 'pinchRelease':
        case 'cancel':
          return tap || dragFree
        case 'zoomStart':
        case 'zoomUpdate':
        case 'zoomEnd':
          return zoomFree
      }
    })
  }

  // The function ids in the backend's order, so one move linked to several acts in a fixed order.
  const ORDER = [
    'pause', 'resume', 'change_workflow', 'focus', 'start_drag', 'stop_drag', 'zoom',
    'centre_on_focus', 'select', 'open', 'pan', 'stop_gestures',
  ]

  return {
    update(f, match, pinch) {
      const out: MoveAction[] = []
      const mid = wristMid(f)
      if (mid) trail.push({ t: f.t, p: mid })
      while (trail.length > 1 && trail[0].t < f.t - MATCH_SPAN_MS * 2) trail.shift()

      follow(f, out)
      if (match) {
        const wasPaused = isPaused
        for (const fn of ORDER) if (linked(fn, match.moveId)) act(fn, f, match, wasPaused, out)
      }
      if (!isPaused) {
        const passed = passPinch(pinch)
        if (passed.length) out.push({ type: 'pinch', actions: passed })
      } else {
        const cursors = pinch.filter((a) => a.type === 'cursor' || a.type === 'cursorLost')
        if (cursors.length) out.push({ type: 'pinch', actions: cursors })
      }
      return out
    },
    paused: () => isPaused,
    reset() {
      const out: MoveAction[] = []
      endActive(out)
      isPaused = true
      focused = false
      trail = []
      return out
    },
  }
}
