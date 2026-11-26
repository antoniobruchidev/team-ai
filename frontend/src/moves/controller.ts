/**
 * Turns the matcher's matches into canvas actions: the functions a move is linked to, with their
 * context (paused, a held point to focus, what the canvas focused before a drag, open or remove,
 * no zoom or workflow change while dragging) and what each one follows (the turning hand, the two
 * hands' distance, the arms' push). Also passes #48's pinch actions for the functions that have
 * no linked move, and sends the index-tip pointer every frame.
 *
 * Platform-free (no DOM, React or clock; time comes from the frames) so a native app can port it.
 * Coordinates are the frame's: mirrored 0..1 of the usable camera area; the caller maps them.
 */
import type { BodyFrame, Side } from './bodyTracker'
import type { MoveMatch } from './matcher'
import type { GestureAction } from '../gestures/recognizer'
import { FUNCTION_INFO } from './functions'
import { createPointer, type PointerState } from './pointer'

/** The push direction is the wrist midpoint's displacement over this long before the match. */
export const MATCH_SPAN_MS = 1000
/** A push must move the wrist midpoint this many shoulder widths, or change_workflow does nothing. */
export const PUSH_MIN_SHOULDERS = 0.25
/** A drag whose turning hand is missing for longer than this ends reverted. */
export const DRAG_LOST_MS = 500
/** How far back the carrying hand's index tip is kept, for where the release turn began. */
export const RELEASE_SPAN_MS = 5000

import type { Point } from './pointer'
export type { Point }

export type MoveAction =
  /** The index-tip pointer, sent first in every batch; `held` is null while paused. */
  | { type: 'pointer'; at: Point | null; held: Point | null }
  | { type: 'pause' }
  | { type: 'resume' }
  | { type: 'workflow'; step: 1 | -1 }
  /** At the pointer's held point. */
  | { type: 'focus'; at: Point }
  | { type: 'select'; at: Point }
  /** Opens the focused box. */
  | { type: 'open' }
  /** Removes the focused box. */
  | { type: 'remove' }
  | { type: 'dragStart'; hand: Side }
  | { type: 'dragMove'; at: Point }
  /** commit false: revert (lost hand or body, pause, stop gestures, reset), as #48's cancel. */
  | { type: 'dragEnd'; commit: boolean }
  | { type: 'zoomStart'; separation: number; mid: Point }
  | { type: 'zoomUpdate'; separation: number; mid: Point }
  | { type: 'zoomEnd' }
  | { type: 'pan'; dx: number; dy: number }
  | { type: 'centreToggle' }
  | { type: 'undo' }
  | { type: 'stopGestures' }
  /** The session is over (reset): the canvas drops its focus and marks, as the controller has. */
  | { type: 'sessionEnd' }
  /** `linked`: the pinch functions that have a linked move, so the canvas can drop the half of a
   *  pinch drag (canvas pan or node drag, known after hit-testing) whose function is linked. */
  | { type: 'pinch'; actions: GestureAction[]; linked: string[] }

/** What the canvas did with a batch of actions, told back so the controller's state follows it. */
export interface MoveOutcome {
  /** What is focused now (a box, a connection, or nothing): sent on every focus that hit and on
   *  every drop of the focus, changed or not; absent when the batch left the focus alone. */
  focus?: 'node' | 'port' | null
  /** No move drag carries a box: the batch's dragStart was refused, or real input ended the carry. */
  dragEnded?: boolean
}

export interface MoveControllerDeps {
  /** The matcher's stillHeld: the hands that made the move are tracked and in its hand shape. */
  stillHeld(moveId: string, f: BodyFrame): boolean
}

export interface MoveController {
  update(f: BodyFrame, match: MoveMatch | null, pinch: GestureAction[]): MoveAction[]
  paused(): boolean
  /**
   * The linked moves that can act in the current state, for the matcher: only these compete.
   * Paused: resume only. Dragging: stop_drag only. Otherwise every function that would do
   * something now (focus only on a held point, start_drag only with something focused, open and
   * remove only with a box focused, zoom and pan only when nothing is in progress).
   */
  allowed(): ReadonlySet<string>
  /** What the canvas did with the actions update gave (what is focused now, a drag it ended). */
  canvasSaid(outcome: MoveOutcome): void
  /**
   * Back to paused with nothing in progress and nothing focused; returns the pointer gone, the ends
   * (reverted) of what was, and sessionEnd, so the canvas forgets its focus and marks too.
   */
  reset(): MoveAction[]
}

/** Function ids whose #48 pinch gestures cover them when they have no linked move. */
const PINCH_TAP = ['select', 'open']
const PINCH_DRAG = ['pan', 'start_drag']
const PINCH_ZOOM = ['zoom']
const PINCH_FUNCTIONS = [...PINCH_TAP, ...PINCH_DRAG, ...PINCH_ZOOM]
/** Pose landmarks count as seen above this visibility. */
const WRIST_VISIBLE = 0.5

const LEFT_SHOULDER = 11
const RIGHT_SHOULDER = 12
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

/** The hand's index fingertip: what a carried box follows, as the pointer does. */
function indexTip(f: BodyFrame, side: Side): Point | null {
  const h = f.hands.find((x) => x.side === side)
  return h ? { x: h.pts[INDEX_TIP * 3], y: h.pts[INDEX_TIP * 3 + 1] } : null
}

/** The sample at `t` or the nearest before it; the first one when all are later. */
function tipAt(tips: { t: number; p: Point }[], t: number): Point | null {
  let at: Point | null = tips.length ? tips[0].p : null
  for (const s of tips) {
    if (s.t > t) break
    at = s.p
  }
  return at
}

/** The midpoint of the two pose wrists when both are visible; null otherwise (one source only). */
function wristMid(f: BodyFrame): Point | null {
  const p = f.pose
  if (!p || p.length < RIGHT_WRIST * 4 + 4) return null
  if (p[LEFT_WRIST * 4 + 3] < WRIST_VISIBLE || p[RIGHT_WRIST * 4 + 3] < WRIST_VISIBLE) return null
  return {
    x: (p[LEFT_WRIST * 4] + p[RIGHT_WRIST * 4]) / 2,
    y: (p[LEFT_WRIST * 4 + 1] + p[RIGHT_WRIST * 4 + 1]) / 2,
  }
}

/** The shoulders' distance (in the frame's x units, aspect-corrected) when both are visible. */
function shoulderWidth(f: BodyFrame): number | null {
  const p = f.pose
  if (!p || p.length < RIGHT_SHOULDER * 4 + 4) return null
  if (p[LEFT_SHOULDER * 4 + 3] < WRIST_VISIBLE || p[RIGHT_SHOULDER * 4 + 3] < WRIST_VISIBLE) return null
  const w = Math.hypot((p[RIGHT_SHOULDER * 4] - p[LEFT_SHOULDER * 4]) * f.aspect, p[RIGHT_SHOULDER * 4 + 1] - p[LEFT_SHOULDER * 4 + 1])
  return w > 0 ? w : null
}

export function createMoveController(
  links: Record<string, string>,
  deps: MoveControllerDeps = { stillHeld: () => false },
): MoveController {
  let isPaused = true
  /** What the canvas says is focused; kept across pause and resume, cleared by reset. */
  let focusKind: 'node' | 'port' | null = null
  const pointer = createPointer()
  let point: PointerState = { at: null, held: null }
  /** `tips`: the turning hand's index tip over the drag, so the release finds where it was. */
  let drag: { hand: Side; seen: number; tips: { t: number; p: Point }[] } | null = null
  let zoom: { moveId: string } | null = null
  let pan: { moveId: string; hand: Side; last: Point | null } | null = null
  /** What the canvas has been given of a #48 pinch, so a pause can close it. */
  let openPinch: { hand: string; dragging: boolean } | null = null
  let openZoom: { x: number; y: number; separation: number } | null = null
  let trail: { t: number; p: Point }[] = []

  const linked = (fn: string, moveId: string) => links[fn] === moveId
  const free = (fns: string[]) => fns.every((fn) => links[fn] === undefined)
  const linkedPinch = () => PINCH_FUNCTIONS.filter((fn) => links[fn] !== undefined)
  const busy = () => drag !== null || zoom !== null || pan !== null

  /** Ends what is in progress, reverted. */
  function endActive(out: MoveAction[]) {
    // Nothing is sent for a body action that ends in the frame it was followed.
    for (let i = out.length - 1; i >= 0; i--) {
      if (out[i].type === 'dragMove' || out[i].type === 'zoomUpdate') out.splice(i, 1)
    }
    const close: GestureAction[] = []
    if (openPinch) close.push({ type: 'cancel', hand: openPinch.hand, reason: 'reset', dragging: openPinch.dragging })
    if (openZoom) close.push({ type: 'zoomEnd', ...openZoom, scale: 1 })
    openPinch = null
    openZoom = null
    if (close.length) out.push({ type: 'pinch', actions: close, linked: linkedPinch() })
    if (drag) out.push({ type: 'dragEnd', commit: false })
    if (zoom) out.push({ type: 'zoomEnd' })
    drag = null
    zoom = null
    pan = null
  }

  /**
   * The workflow step from the wrist midpoint's displacement over the last MATCH_SPAN_MS; none
   * under PUSH_MIN_SHOULDERS shoulder widths (or with no shoulders to measure by).
   */
  function pushStep(f: BodyFrame): 1 | -1 | null {
    const first = trail.find((s) => s.t >= f.t - MATCH_SPAN_MS)
    const last = trail[trail.length - 1]
    if (!first || !last || first === last) return null
    const dx = (last.p.x - first.p.x) * f.aspect
    const dy = last.p.y - first.p.y
    const width = shoulderWidth(f)
    if (width === null || Math.hypot(dx, dy) < PUSH_MIN_SHOULDERS * width) return null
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

  /** The turning hand, or the pan hand: the match's; a match with no hand has none. */
  function pickHand(match: MoveMatch): Side | null {
    return match.hand
  }

  function follow(f: BodyFrame, out: MoveAction[]) {
    if (drag) {
      const at = indexTip(f, drag.hand)
      if (at) {
        drag.seen = f.t
        drag.tips.push({ t: f.t, p: at })
        while (drag.tips.length > 1 && drag.tips[0].t < f.t - RELEASE_SPAN_MS) drag.tips.shift()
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
    if (pan && !drag) {
      if (!deps.stillHeld(pan.moveId, f)) {
        pan = null
      } else {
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
    if (wasPaused || isPaused) return
    switch (fn) {
      case 'change_workflow': {
        if (drag) return
        const step = pushStep(f)
        if (step) out.push({ type: 'workflow', step })
        return
      }
      case 'focus': {
        // where the pointing finger held still; the canvas tells back what it focused
        const at = point.held
        if (drag || !at) return
        out.push({ type: 'focus', at })
        return
      }
      case 'start_drag': {
        // grabs what the canvas focused, wherever the hand is now
        if (busy() || focusKind === null) return
        const hand = pickHand(match)
        if (!hand) return
        drag = { hand, seen: f.t, tips: [] }
        out.push({ type: 'dragStart', hand })
        return
      }
      case 'stop_drag': {
        if (!drag) return
        // the release turn drifts the fingertip too: drop the box where it was when the turn began
        // (the same unclamped index tip the carry followed; only the carrying hand's turn counts)
        const at = match.hand === drag.hand && match.fromT !== null ? tipAt(drag.tips, match.fromT) : null
        if (at) out.push({ type: 'dragMove', at })
        drag = null
        out.push({ type: 'dragEnd', commit: true })
        return
      }
      case 'zoom': {
        if (busy()) return
        const g = zoomGeometry(f)
        if (!g) return
        zoom = { moveId: match.moveId }
        out.push({ type: 'zoomStart', ...g })
        return
      }
      case 'centre_on_focus':
        out.push({ type: 'centreToggle' })
        return
      case 'undo':
        out.push({ type: 'undo' })
        return
      case 'select':
        if (match.at) out.push({ type: 'select', at: match.at })
        return
      case 'open':
      case 'remove':
        if (focusKind === 'node') out.push({ type: fn })
        return
      case 'pan': {
        if (busy()) return
        const hand = pickHand(match)
        if (!hand) return
        pan = { moveId: match.moveId, hand, last: handPointer(f, hand) }
        return
      }
      case 'stop_gestures':
        endActive(out)
        out.push({ type: 'stopGestures' })
        return
    }
  }

  /** The #48 pinch actions the canvas should still see; remembers what it has been given. */
  function passPinch(pinch: GestureAction[]): GestureAction[] {
    const tap = free(PINCH_TAP)
    // A pinch drag is a canvas pan or a node drag; the canvas drops the linked half (`linked`).
    const dragFree = PINCH_DRAG.some((fn) => links[fn] === undefined)
    const zoomFree = free(PINCH_ZOOM)
    const passed = pinch.filter((a) => {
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
    for (const a of passed) {
      switch (a.type) {
        case 'pinchStart':
          openPinch = { hand: a.hand, dragging: false }
          break
        case 'dragStart':
          if (openPinch) openPinch.dragging = true
          break
        case 'tap':
        case 'drop':
        case 'pinchRelease':
        case 'cancel':
          openPinch = null
          break
        case 'zoomStart':
        case 'zoomUpdate':
          openZoom = { x: a.x, y: a.y, separation: a.separation }
          break
        case 'zoomEnd':
          openZoom = null
          break
      }
    }
    return passed
  }

  /** Whether the function would do something in the current state (as act() decides). */
  function canAct(fn: string): boolean {
    if (isPaused) return fn === 'resume'
    if (drag) return fn === 'stop_drag'
    switch (fn) {
      case 'resume':
      case 'stop_drag':
        return false
      case 'focus':
        return point.held !== null
      case 'start_drag':
        return focusKind !== null && !busy()
      case 'open':
      case 'remove':
        return focusKind === 'node'
      case 'zoom':
      case 'pan':
        return !busy()
      default:
        return true
    }
  }

  // The function ids in the backend's order, so one move linked to several acts in a fixed order.
  const ORDER = Object.keys(FUNCTION_INFO)

  return {
    update(f, match, pinch) {
      point = pointer.update(f, !isPaused)
      const out: MoveAction[] = [{ type: 'pointer', at: point.at, held: point.held }]
      const mid = wristMid(f)
      if (mid) trail.push({ t: f.t, p: mid })
      while (trail.length > 1 && trail[0].t < f.t - MATCH_SPAN_MS * 2) trail.shift()

      follow(f, out)
      if (match) {
        const wasPaused = isPaused
        for (const fn of ORDER) if (linked(fn, match.moveId)) act(fn, f, match, wasPaused, out)
      }
      // While paused only the pointer shows.
      const passed = isPaused ? pinch.filter((a) => a.type === 'cursor' || a.type === 'cursorLost') : passPinch(pinch)
      if (passed.length) out.push({ type: 'pinch', actions: passed, linked: linkedPinch() })
      return out
    },
    paused: () => isPaused,
    allowed() {
      const ids = new Set<string>()
      for (const [fn, moveId] of Object.entries(links)) if (canAct(fn)) ids.add(moveId)
      return ids
    },
    canvasSaid(outcome) {
      // What the canvas focused is what a drag, open or remove acts on; a drag the canvas is not
      // carrying is over (it was reverted there), so focus, zoom and workflow changes work again.
      if (outcome.focus !== undefined) focusKind = outcome.focus
      if (outcome.dragEnded) drag = null
    },
    reset() {
      const out: MoveAction[] = [{ type: 'pointer', at: null, held: null }]
      endActive(out)
      out.push({ type: 'sessionEnd' })
      isPaused = true
      focusKind = null
      pointer.reset()
      point = { at: null, held: null }
      trail = []
      return out
    },
  }
}
