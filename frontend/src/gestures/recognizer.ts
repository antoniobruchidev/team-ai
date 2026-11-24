/**
 * Hand-gesture state machine for the desktop canvas.
 *
 * Pure: no camera, DOM, React or clock. The caller (useCameraGestures) feeds
 * one GestureFrame per processed video frame with its own monotonic
 * timestamp; the canvas (CanvasGestures) applies the returned actions. The
 * recognizer never hit-tests nodes and never times double pinches: the canvas
 * owns both, using the positions carried by pinchStart and tap.
 *
 * Gestures:
 * - one hand pinching and releasing with little travel is a tap;
 * - one hand pinching and moving past DRAG_THRESHOLD_PX is a drag
 *   (dragStart, dragMove..., then drop on release);
 * - two hands pinching is a zoom (zoomStart, zoomUpdate..., zoomEnd). A
 *   second hand pinching cancels any single-hand pinch or drag first.
 *
 * Safety rules:
 * - a pinch that ends abnormally (hand lost, zoom takeover, reset) produces
 *   a cancel and never a drop, tap or pinchRelease;
 * - after a zoom ends, no tap, pinch or drag is accepted until every visible
 *   hand has released (a second two-hand grip still zooms);
 * - a hand that is new or reacquired must be seen open before its pinch counts;
 * - a hand whose raw pointer jumps more than REACQUIRE_JUMP_PX from its
 *   smoothed position in one frame is treated as a different hand (lost, then
 *   reacquired), so a tracker id swap ends its gesture with cancel / zoomEnd
 *   instead of a drop or a collapsed zoom.
 *
 * Caller contract (useCameraGestures / CanvasGestures):
 * - call update() for every processed frame, including frames with zero
 *   hands: tracking loss is detected only when a frame arrives;
 * - if no tracker result arrives for about TRACKING_LOSS_MS (stalled camera,
 *   slow model), feed an empty frame stamped now or call reset();
 * - call reset() and apply its actions on stop, when the tab is hidden, on
 *   unmount and when the canvas changes;
 * - pass raw pointers already mirrored into canvas-relative CSS pixels: the
 *   recognizer does the smoothing, so do not smooth them first;
 * - assign hand ids by spatial continuity (nearest neighbour to the previous
 *   frame), not by MediaPipe handedness or result index, which can swap;
 * - timestamps should be monotonic; one that goes backwards is treated as no
 *   time elapsed.
 */

// ---- Tuning constants (initial values; exported so tests can use them) ----

/** Pinch closes when thumb-index distance / palm size drops below this. */
export const PINCH_CLOSE_RATIO = 0.3
/** A closed pinch releases only when the ratio rises above this (hysteresis). */
export const PINCH_RELEASE_RATIO = 0.45
/** Pointer travel from the pinch start, in CSS pixels, that turns a pinch into a drag. */
export const DRAG_THRESHOLD_PX = 12
/** Exponential smoothing weight of the newest pointer sample (1 = no smoothing). */
export const POINTER_SMOOTHING = 0.5
/** A hand missing from frames for longer than this many ms is lost. */
export const TRACKING_LOSS_MS = 150
/**
 * A raw pointer this far (CSS px) from the hand's smoothed position in one
 * frame is a different hand, not motion. With POINTER_SMOOTHING 0.5 the
 * smoothed pointer trails a steadily moving hand by about one frame of travel,
 * so 120 px still admits ~3600 px/s at 30 fps (a fast deliberate sweep), while
 * an id swap between two hands is a jump of their separation, which during a
 * two-hand zoom is normally well above 120 px.
 */
export const REACQUIRE_JUMP_PX = 120
/** Hands beyond this many in one frame are ignored. */
export const MAX_HANDS = 2

// ---- Input ----

/** One tracked hand in a frame. */
export interface GestureHand {
  /**
   * Stable identity across frames. Assign it by spatial continuity (nearest
   * neighbour to the previous frame's hands), not by MediaPipe handedness or
   * result index, which can swap between frames. A jump larger than
   * REACQUIRE_JUMP_PX is still treated as a new hand.
   */
  id: string
  /**
   * Pointer x in canvas-relative CSS pixels, already mirrored by the caller.
   * Raw per-frame value: the recognizer applies its own smoothing.
   */
  x: number
  /** Pointer y in canvas-relative CSS pixels. */
  y: number
  /** Thumb-tip to index-tip distance divided by palm size (scale free). */
  pinch: number
}

/** One processed video frame. */
export interface GestureFrame {
  /** Caller-supplied monotonic timestamp in milliseconds; a backwards step counts as no time elapsed. */
  t: number
  /** Up to MAX_HANDS hands seen in this frame; absent hands are not listed. */
  hands: GestureHand[]
}

// ---- Output ----

/** Why a pinch was abandoned. */
export type GestureCancelReason = 'trackingLost' | 'zoom' | 'reset'

/**
 * Actions for the canvas, in the order they should be applied. All positions
 * are smoothed canvas-relative CSS pixels. Within one update: cursorLost and
 * the state actions first, then one cursor per visible hand.
 */
export type GestureAction =
  /**
   * A visible hand's pointer, sent every frame. `pinched` is true only while
   * the hand drives a pinch, drag or zoom (false for an ignored pinch, e.g.
   * after a zoom or before a fresh release).
   */
  | { type: 'cursor'; hand: string; x: number; y: number; pinched: boolean }
  /** The hand is gone; hide its cursor. */
  | { type: 'cursorLost'; hand: string }
  /** A single-hand pinch began at (x, y); the canvas hit-tests here. */
  | { type: 'pinchStart'; hand: string; x: number; y: number }
  /** The pinch released with little travel; (x, y) is the pinch-start position. Followed by pinchRelease. */
  | { type: 'tap'; hand: string; x: number; y: number }
  /** The pinch ended normally (after a tap or a drop). */
  | { type: 'pinchRelease'; hand: string; x: number; y: number }
  /** The held pinch moved past DRAG_THRESHOLD_PX; origin is the pinch-start position. */
  | { type: 'dragStart'; hand: string; x: number; y: number; originX: number; originY: number }
  /** The drag moved; dx/dy are the total offset from the origin. */
  | { type: 'dragMove'; hand: string; x: number; y: number; dx: number; dy: number }
  /** The drag was released: commit it. Followed by pinchRelease. */
  | { type: 'drop'; hand: string; x: number; y: number; dx: number; dy: number }
  /**
   * The pinch was abandoned: revert any preview and write nothing. No tap,
   * drop or pinchRelease follows for it. `dragging` says whether a drag had started.
   */
  | { type: 'cancel'; hand: string; reason: GestureCancelReason; dragging: boolean }
  /** Two hands pinched; (x, y) is their midpoint, separation their distance in px. */
  | { type: 'zoomStart'; x: number; y: number; separation: number }
  /** The zoom moved; scale is separation / the separation at zoomStart. */
  | { type: 'zoomUpdate'; x: number; y: number; separation: number; scale: number }
  /** The zoom ended (a hand released or was lost, or reset). */
  | { type: 'zoomEnd'; x: number; y: number; separation: number; scale: number }

export interface GestureRecognizer {
  /**
   * Advances the state machine by one frame and returns the resulting actions.
   * Call it for every processed frame, including zero-hand frames, with raw
   * mirrored canvas-relative pixels; feed an empty frame stamped now if the
   * tracker stalls for about TRACKING_LOSS_MS.
   */
  update(frame: GestureFrame): GestureAction[]
  /**
   * Ends any gesture (cancel / zoomEnd), hides cursors and forgets every hand.
   * Call it on stop, hidden tab, unmount and canvas change.
   */
  reset(): GestureAction[]
}

// ---- State ----

interface HandState {
  id: string
  /** Smoothed pointer. */
  x: number
  y: number
  /** Latest raw pointer (drag threshold is measured on raw travel). */
  rx: number
  ry: number
  /** Hysteresis state of the raw pinch ratio. */
  closed: boolean
  /** Seen open since acquisition; until then its pinch does not count. */
  armed: boolean
  lastSeen: number
}

type Mode =
  | { kind: 'idle' }
  | {
      kind: 'pinch'
      hand: string
      /** Smoothed pointer at pinch start (tap position, drag origin). */
      ox: number
      oy: number
      /** Raw pointer at pinch start (drag threshold reference). */
      rox: number
      roy: number
      dragging: boolean
      lx: number
      ly: number
    }
  | { kind: 'zoom'; a: string; b: string; startSep: number; x: number; y: number; sep: number }
  /** After a zoom: ignore single-hand pinches until no hand is down. */
  | { kind: 'latched' }

const isDown = (h: HandState) => h.armed && h.closed

export function createGestureRecognizer(): GestureRecognizer {
  const hands = new Map<string, HandState>()
  let mode: Mode = { kind: 'idle' }

  function zoomGeometry(a: HandState, b: HandState) {
    return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, sep: Math.hypot(b.x - a.x, b.y - a.y) }
  }

  function startZoom(out: GestureAction[], a: HandState, b: HandState) {
    const g = zoomGeometry(a, b)
    mode = { kind: 'zoom', a: a.id, b: b.id, startSep: g.sep, ...g }
    out.push({ type: 'zoomStart', x: g.x, y: g.y, separation: g.sep })
  }

  const zoomScale = (m: Extract<Mode, { kind: 'zoom' }>) => (m.startSep > 0 ? m.sep / m.startSep : 1)

  const anyDown = () => [...hands.values()].some(isDown)

  /** Applies state transitions for the current hand set. `seen` = ids visible this frame. */
  function step(out: GestureAction[], seen: Set<string>) {
    const down = [...hands.values()].filter(isDown)

    switch (mode.kind) {
      case 'zoom': {
        const a = hands.get(mode.a)
        const b = hands.get(mode.b)
        if (a && b && isDown(a) && isDown(b)) {
          if (seen.has(a.id) || seen.has(b.id)) {
            const g = zoomGeometry(a, b)
            if (g.x !== mode.x || g.y !== mode.y || g.sep !== mode.sep) {
              Object.assign(mode, g)
              out.push({ type: 'zoomUpdate', x: g.x, y: g.y, separation: g.sep, scale: zoomScale(mode) })
            }
          }
          return
        }
        out.push({ type: 'zoomEnd', x: mode.x, y: mode.y, separation: mode.sep, scale: zoomScale(mode) })
        mode = anyDown() ? { kind: 'latched' } : { kind: 'idle' }
        return
      }

      case 'pinch': {
        const m = mode
        const h = hands.get(m.hand)
        if (!h) {
          out.push({ type: 'cancel', hand: m.hand, reason: 'trackingLost', dragging: m.dragging })
          mode = anyDown() ? { kind: 'latched' } : { kind: 'idle' }
          return
        }
        const other = down.find((d) => d.id !== m.hand)
        if (other && isDown(h)) {
          out.push({ type: 'cancel', hand: h.id, reason: 'zoom', dragging: m.dragging })
          startZoom(out, h, other)
          return
        }
        if (!isDown(h)) {
          if (m.dragging) {
            out.push({ type: 'drop', hand: h.id, x: h.x, y: h.y, dx: h.x - m.ox, dy: h.y - m.oy })
          } else {
            out.push({ type: 'tap', hand: h.id, x: m.ox, y: m.oy })
          }
          out.push({ type: 'pinchRelease', hand: h.id, x: h.x, y: h.y })
          // A second hand that went down in the same frame did not start a pinch on its own.
          mode = anyDown() ? { kind: 'latched' } : { kind: 'idle' }
          return
        }
        if (!seen.has(h.id)) return
        if (!m.dragging) {
          // Raw travel: smoothing lag after a fast move must not turn a still pinch into a drag.
          if (Math.hypot(h.rx - m.rox, h.ry - m.roy) > DRAG_THRESHOLD_PX) {
            m.dragging = true
            m.lx = h.x
            m.ly = h.y
            out.push({ type: 'dragStart', hand: h.id, x: h.x, y: h.y, originX: m.ox, originY: m.oy })
          }
        } else if (h.x !== m.lx || h.y !== m.ly) {
          m.lx = h.x
          m.ly = h.y
          out.push({ type: 'dragMove', hand: h.id, x: h.x, y: h.y, dx: h.x - m.ox, dy: h.y - m.oy })
        }
        return
      }

      case 'latched':
        if (down.length >= 2) startZoom(out, down[0], down[1])
        else if (down.length === 0) mode = { kind: 'idle' }
        return

      case 'idle':
        // Invariant: no hand is down on entry to idle, so any down hand is a fresh pinch.
        if (down.length >= 2) startZoom(out, down[0], down[1])
        else if (down.length === 1) {
          const h = down[0]
          mode = { kind: 'pinch', hand: h.id, ox: h.x, oy: h.y, rox: h.rx, roy: h.ry, dragging: false, lx: h.x, ly: h.y }
          out.push({ type: 'pinchStart', hand: h.id, x: h.x, y: h.y })
        }
        return
    }
  }

  /**
   * Drops a hand (lost, or reacquired after a jump) and ends whatever gesture
   * it drove through the abnormal paths: cancel for a pinch, zoomEnd for a zoom.
   */
  function forget(out: GestureAction[], id: string) {
    hands.delete(id)
    out.push({ type: 'cursorLost', hand: id })
    if (mode.kind === 'pinch' && mode.hand === id) {
      out.push({ type: 'cancel', hand: id, reason: 'trackingLost', dragging: mode.dragging })
      mode = anyDown() ? { kind: 'latched' } : { kind: 'idle' }
    } else if (mode.kind === 'zoom' && (mode.a === id || mode.b === id)) {
      out.push({ type: 'zoomEnd', x: mode.x, y: mode.y, separation: mode.sep, scale: zoomScale(mode) })
      mode = anyDown() ? { kind: 'latched' } : { kind: 'idle' }
    }
  }

  /** Whether this hand currently drives the active gesture. */
  function drives(h: HandState) {
    if (!isDown(h)) return false
    if (mode.kind === 'pinch') return mode.hand === h.id
    if (mode.kind === 'zoom') return mode.a === h.id || mode.b === h.id
    return false
  }

  let lastT = -Infinity

  function update(frame: GestureFrame): GestureAction[] {
    const out: GestureAction[] = []
    const seen = new Set<string>()
    const t = Math.max(frame.t, lastT)
    lastT = t

    for (const raw of frame.hands) {
      if (seen.size >= MAX_HANDS) break
      if (seen.has(raw.id)) continue
      seen.add(raw.id)
      let h = hands.get(raw.id)
      if (h && Math.hypot(raw.x - h.x, raw.y - h.y) > REACQUIRE_JUMP_PX) {
        forget(out, raw.id)
        h = undefined
      }
      if (!h) {
        // New or reacquired: smoothing restarts; ambiguous ratios count as closed,
        // so the hand must be seen clearly open before a pinch is accepted.
        const closed = !(raw.pinch > PINCH_RELEASE_RATIO)
        h = { id: raw.id, x: raw.x, y: raw.y, rx: raw.x, ry: raw.y, closed, armed: !closed, lastSeen: t }
        hands.set(raw.id, h)
      } else {
        h.x += POINTER_SMOOTHING * (raw.x - h.x)
        h.y += POINTER_SMOOTHING * (raw.y - h.y)
        h.rx = raw.x
        h.ry = raw.y
        if (h.closed) {
          if (raw.pinch > PINCH_RELEASE_RATIO) h.closed = false
        } else if (raw.pinch < PINCH_CLOSE_RATIO) {
          h.closed = true
        }
        if (!h.closed) h.armed = true
        h.lastSeen = t
      }
    }

    for (const h of [...hands.values()]) {
      if (!seen.has(h.id) && t - h.lastSeen > TRACKING_LOSS_MS) forget(out, h.id)
    }

    step(out, seen)

    for (const id of seen) {
      const h = hands.get(id)!
      out.push({ type: 'cursor', hand: h.id, x: h.x, y: h.y, pinched: drives(h) })
    }
    return out
  }

  function reset(): GestureAction[] {
    const out: GestureAction[] = []
    if (mode.kind === 'pinch') {
      out.push({ type: 'cancel', hand: mode.hand, reason: 'reset', dragging: mode.dragging })
    } else if (mode.kind === 'zoom') {
      out.push({ type: 'zoomEnd', x: mode.x, y: mode.y, separation: mode.sep, scale: zoomScale(mode) })
    }
    for (const id of hands.keys()) out.push({ type: 'cursorLost', hand: id })
    hands.clear()
    mode = { kind: 'idle' }
    lastT = -Infinity
    return out
  }

  return { update, reset }
}
